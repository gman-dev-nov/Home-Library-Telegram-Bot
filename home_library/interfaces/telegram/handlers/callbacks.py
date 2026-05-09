"""Callback и photo handlers for Home Library Telegram bot."""

import hashlib
import logging
import re
from typing import cast

import httpx
from telegram import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
    Update,
)
from telegram.ext import ContextTypes

from home_library import config
from home_library.domain.models import BookRecord, EditState
from home_library.interfaces.telegram.formatters import escape, format_book, format_scan_draft, get_field_label
from home_library.interfaces.telegram.handlers import access as _access
from home_library.interfaces.telegram.handlers._helpers import (
    EXPORT_CALLBACK_MIN_PARTS,
    PENDING_BOOK_EDITING_KEY,
    PENDING_ISBN_HINT_KEY,
    PENDING_SCAN_DRAFT_KEY,
    SCAN_DRAFT_EDITING_KEY,
    SET_CALLBACK_MIN_PARTS,
    PendingBookEdit,
    PendingIsbnHint,
    PendingScanDraft,
    _parse_edit_callback_data,
    _require_callback_query,
    _require_message,
    _require_user_data,
    _send_export_document,
    _update_context_repr,
)
from home_library.interfaces.telegram.keyboards import edit_keyboard, pending_book_keyboard, scan_draft_keyboard
from home_library.providers.barcode import decode_barcode
from home_library.providers.ddg import fetch_from_ddg_with_context
from home_library.providers.lookup import fetch_book_by_isbn
from home_library.providers.title_page import parse_title_page_image
from home_library.storage.sqlite import (
    add_book,
    find_existing_book,
    get_book_by_id,
    get_users,
    search_books,
    update_book_field,
)

logger = logging.getLogger(__name__)
SCAN_CALLBACK_MIN_PARTS = 3
SCAN_CALLBACK_WITH_FIELD_PARTS = 4
ADD_BOOK_CALLBACK_WITH_FIELD_PARTS = 3


def _make_pending_book_token(book: BookRecord) -> str:
    """Строит короткий токен для привязки confirm/cancel к preview книги."""
    token_source = f"{book.isbn}|{book.title}|{book.author}|{book.publisher}"
    return hashlib.blake2s(token_source.encode("utf-8"), digest_size=8).hexdigest()[:12]


def _make_scan_draft_token(*, isbn: str, author: str, title: str) -> str:
    """Строит токен для привязки callback'ов к текущему черновику скана."""
    token_source = f"{isbn}|{author}|{title}"
    return hashlib.blake2s(token_source.encode("utf-8"), digest_size=8).hexdigest()[:12]


def _clear_scan_draft_state(user_data: dict[str, object]) -> None:
    """Очищает временное состояние проверки распознанных полей."""
    user_data.pop(PENDING_SCAN_DRAFT_KEY, None)
    user_data.pop(SCAN_DRAFT_EDITING_KEY, None)


def _parse_scan_callback_data(callback_data: str) -> tuple[str, str, str] | None:
    """Парсит callback вида ``scan:action:field?:token``."""
    parts = callback_data.split(":")
    if len(parts) == SCAN_CALLBACK_MIN_PARTS:
        return parts[1], "", parts[2]
    if len(parts) == SCAN_CALLBACK_WITH_FIELD_PARTS:
        return parts[1], parts[2], parts[3]
    return None


def _get_pending_scan_draft(user_data: dict[str, object], token: str) -> PendingScanDraft | None:
    """Возвращает черновик скана, если callback относится к актуальному состоянию."""
    draft = user_data.get(PENDING_SCAN_DRAFT_KEY)
    if not isinstance(draft, PendingScanDraft):
        return None
    if draft.token != token:
        return None
    return draft


async def _reply_with_scan_draft(
    message: Message,
    draft: PendingScanDraft,
) -> None:
    """Показывает пользователю текущий черновик распознанных полей."""
    await message.reply_text(
        format_scan_draft(draft, from_verso=draft.recognized_from_verso),
        parse_mode="HTML",
        reply_markup=scan_draft_keyboard(draft.token, from_verso=draft.recognized_from_verso),
    )


def _merge_title_page_into_draft(draft: PendingScanDraft, *, isbn: str, author: str, title: str) -> PendingScanDraft:
    """Объединяет распознанные с оборота титула данные с текущим черновиком."""
    merged_isbn = isbn or draft.isbn
    merged_author = author or draft.author
    merged_title = title or draft.title
    return PendingScanDraft(
        token=_make_scan_draft_token(isbn=merged_isbn, author=merged_author, title=merged_title),
        isbn=merged_isbn,
        author=merged_author,
        title=merged_title,
        recognized_from_verso=True,
    )


def _get_pending_book(user_data: dict[str, object], token: str) -> BookRecord | None:
    """Возвращает preview книги, если callback относится к актуальному состоянию."""
    pending_book = user_data.get("pending_book")
    pending_book_token = user_data.get("pending_book_token")
    if not isinstance(pending_book, BookRecord):
        return None
    if pending_book_token != token:
        return None
    return pending_book


def _build_pending_book(book: BookRecord, *, field: str, value: str) -> BookRecord:
    """Возвращает копию preview книги с обновлённым полем."""
    return book.model_copy(update={field: value})


def _build_pending_book_from_scan_draft(draft: PendingScanDraft) -> BookRecord:
    """Собирает preview книги напрямую из подтверждённого scan draft."""
    return BookRecord(
        title=draft.title,
        author=draft.author,
        isbn=re.sub(r"[^0-9Xx]", "", draft.isbn),
    )


def _merge_lookup_result_with_manual_fields(book_data: BookRecord, manual_book: BookRecord) -> BookRecord:
    """Сохраняет вручную подтверждённые поля поверх данных провайдера."""
    return book_data.model_copy(
        update={
            "isbn": manual_book.isbn or book_data.isbn,
            "author": manual_book.author or book_data.author,
            "title": manual_book.title or book_data.title,
        },
    )


async def _reply_with_pending_book_preview(
    message: Message,
    book: BookRecord,
    user_data: dict[str, object],
) -> None:
    """Показывает preview книги перед добавлением в каталог."""
    pending_book_token = _make_pending_book_token(book)
    user_data["pending_book"] = book
    user_data["pending_book_token"] = pending_book_token
    await message.reply_text(
        f"Найдена книга:\n\n{format_book(book)}\n\nДобавить в каталог?",
        parse_mode="HTML",
        disable_web_page_preview=True,
        reply_markup=pending_book_keyboard(pending_book_token),
    )


async def _show_added_book_result(query: CallbackQuery, book_id: int) -> None:
    """Показывает финальное сообщение после успешного добавления книги."""
    book = get_book_by_id(book_id)
    if book is None:
        msg = (
            f"Книга только что добавлена (id={book_id}), "
            f"но не может быть прочитана обратно из БД. "
            f"Возможно, проблема с файлом базы данных."
        )
        raise RuntimeError(msg)

    keyboard = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(
                    "✏️ Заполнить данные",
                    callback_data=f"edit:{book_id}:menu",
                ),
            ],
        ],
    )
    await query.edit_message_text(
        f"✅ Книга добавлена в каталог (#{book_id}):\n\n{format_book(book)}",
        parse_mode="HTML",
        disable_web_page_preview=True,
        reply_markup=keyboard,
    )


async def _add_book_and_show_result(query: CallbackQuery, book_data: BookRecord) -> None:
    """Добавляет книгу в БД и показывает финальную карточку."""
    try:
        book_id = add_book(book_data)
    except Exception:
        logger.exception(
            "Ошибка при добавлении книги title=%r в БД",
            book_data.title,
        )
        await query.edit_message_text(
            "Не удалось добавить книгу в базу данных. Попробуйте позже.",
        )
        return

    await _show_added_book_result(query, book_id)


async def _prompt_pending_book_field_edit(
    query: CallbackQuery,
    user_data: dict[str, object],
    field: str,
) -> None:
    """Переводит пользователя в режим ручной правки preview книги."""
    pending_book = user_data.get("pending_book")
    if not isinstance(pending_book, BookRecord):
        await query.edit_message_text("Данные книги устарели. Попробуй отправить фото заново.")
        return

    current_value = {
        "isbn": _build_field_edit_value(pending_book.isbn),
        "author": _build_field_edit_value(pending_book.author),
        "title": _build_field_edit_value(pending_book.title),
    }[field]
    user_data[PENDING_BOOK_EDITING_KEY] = PendingBookEdit(field=field)
    await query.edit_message_text(current_value)
    message = _require_callback_message(query)
    await message.reply_text(_build_field_edit_instruction())


async def _search_books_from_scan_draft(message: Message, query_text: str) -> None:
    """Выполняет текстовый поиск, запущенный из черновика распознавания."""
    try:
        results = search_books(query_text)
    except Exception:
        logger.exception("Ошибка при поиске книг из scan draft query=%r", query_text)
        await message.reply_text("Произошла ошибка при поиске. Попробуйте позже.")
        return

    if not results:
        await message.reply_text(f"По запросу «{query_text}» ничего не найдено.")
        return

    header = f"Найдено: {len(results)}"
    if len(results) == config.SEARCH_LIMIT:
        header += f" (показаны первые {config.SEARCH_LIMIT}, уточни запрос)"

    for index, book in enumerate(results):
        if book.id is None:
            msg = (
                f"Книга из результатов поиска не имеет id "
                f"(title={book.title!r}, query={query_text!r}). "
                f"Возможно, нарушена целостность БД."
            )
            raise RuntimeError(msg)

        text = format_book(book)
        if index == 0:
            text = f"{header}\n\n{text}"

        keyboard = InlineKeyboardMarkup(
            [[InlineKeyboardButton("✏️ Редактировать", callback_data=f"edit:{book.id}:menu")]],
        )
        await message.reply_text(
            text,
            parse_mode="HTML",
            disable_web_page_preview=True,
            reply_markup=keyboard,
        )


def _build_title_page_verso_prompt() -> str:
    """Возвращает подсказку для фото оборота титульного листа."""
    return (
        "Пришли фото оборота титульного листа.\n\n"
        "На этой странице обычно есть выходные сведения:\n"
        "Сью Алекс\n"
        "System Design. Подготовка к сложному интервью.\n"
        "СПб.: Питер, 2022\n"
        "ISBN 978-5-4461-1816-8\n"
        "ББК 32.973.2-02\n"
        "УДК 004.41\n\n"
        "Постарайся сфотографировать страницу целиком, ровно и без сильных теней."
    )


def _build_field_edit_value(value: str) -> str:
    """Возвращает текущее значение поля для удобного копирования."""
    return value.strip() or "не найден"


def _build_field_edit_instruction() -> str:
    """Возвращает инструкцию для ручной правки поля."""
    return "Введи новое значение:\n(или /cancel для отмены)"


async def _answer_edit_in_progress(query: CallbackQuery) -> None:
    """Сообщает, что нужно завершить активное редактирование поля."""
    await query.answer("Сначала заверши редактирование поля.", show_alert=True)


async def _prompt_scan_draft_field_edit(
    query: CallbackQuery,
    user_data: dict[str, object],
    field: str,
) -> None:
    """Переводит пользователя в режим ручного редактирования одного поля."""
    pending_draft = user_data.get(PENDING_SCAN_DRAFT_KEY)
    if not isinstance(pending_draft, PendingScanDraft):
        await query.edit_message_text("Данные распознавания устарели. Отправь фото заново.")
        return

    current_value = {
        "isbn": _build_field_edit_value(pending_draft.isbn),
        "author": _build_field_edit_value(pending_draft.author),
        "title": _build_field_edit_value(pending_draft.title),
    }[field]
    user_data[SCAN_DRAFT_EDITING_KEY] = field
    await query.edit_message_text(current_value)
    message = _require_callback_message(query)
    await message.reply_text(_build_field_edit_instruction())


def _require_callback_message(query: CallbackQuery) -> Message:
    """Возвращает callback message, если она доступна для ответов."""
    message = cast("Message | None", query.message)
    if message is None:
        raise RuntimeError("Callback scan draft не содержит message для продолжения поиска.")
    return message


async def _continue_scan_draft(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    user_data: dict[str, object],
    query: CallbackQuery,
    draft: PendingScanDraft,
) -> None:
    """Ищет данные книги по текущим полям scan draft."""
    manual_book = _build_pending_book_from_scan_draft(draft)
    await _lookup_book_by_fields(
        update,
        context,
        user_data,
        query,
        message=_require_callback_message(query),
        manual_book=manual_book,
        clear_scan_draft=True,
    )


async def _lookup_book_by_fields(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    user_data: dict[str, object],
    query: CallbackQuery,
    *,
    message: Message,
    manual_book: BookRecord,
    clear_scan_draft: bool = False,
) -> None:
    """Ищет информацию о книге по текущим вручную подтверждённым полям."""
    if not any((manual_book.isbn, manual_book.author, manual_book.title)):
        await query.answer(
            "Заполни хотя бы ISBN, автора или название перед поиском.",
            show_alert=True,
        )
        return

    if clear_scan_draft:
        _clear_scan_draft_state(user_data)
    user_data.pop(PENDING_ISBN_HINT_KEY, None)
    await query.edit_message_text("Ищу информацию о книге...")

    normalized_isbn = re.sub(r"[^0-9Xx]", "", manual_book.isbn)
    if normalized_isbn:
        await message.reply_text(
            f"Ищу книгу по ISBN <b>{escape(normalized_isbn)}</b>...",
            parse_mode="HTML",
        )
        try:
            book_data = await fetch_book_by_isbn(normalized_isbn)
        except Exception:
            logger.exception("Ошибка при поиске книги по ISBN %s из scan draft", normalized_isbn)
            await message.reply_text(
                f"Произошла ошибка при поиске книги по ISBN {normalized_isbn}.\nПопробуйте позже.",
            )
            return

        if book_data:
            merged_book = _merge_lookup_result_with_manual_fields(book_data, manual_book)
            await _present_book_for_isbn(update, context, message, merged_book, merged_book.isbn or normalized_isbn)
            return

        if manual_book.author or manual_book.title:
            query_text = " ".join(part for part in [manual_book.author, manual_book.title] if part).strip()
            await message.reply_text("По ISBN книга не нашлась, пробую поиск по автору и названию...")
            await _search_books_from_scan_draft(message, query_text)
            return

        user_data[PENDING_ISBN_HINT_KEY] = PendingIsbnHint(isbn=normalized_isbn)
        await message.reply_text(
            f"Книга с ISBN {normalized_isbn} не найдена.\n"
            "Напиши название, автора или часть — попробую с подсказкой (или /cancel).",
        )
        return

    query_text = " ".join(part for part in [manual_book.author, manual_book.title] if part).strip()
    await message.reply_text("Ищу книгу по названию и автору...")
    await _search_books_from_scan_draft(message, query_text)


async def handle_export_callback(
    update: Update,
    _context: ContextTypes.DEFAULT_TYPE,
) -> None:
    """Обрабатывает выбор формата экспорта через inline-кнопки."""
    if not await _access._ensure_admin(update):
        return
    query = _require_callback_query(update)
    await query.answer()

    callback_data = query.data or ""
    parts = callback_data.split(":", 1)
    if len(parts) < EXPORT_CALLBACK_MIN_PARTS or not parts[1]:
        logger.warning("Некорректный формат export callback: %r", callback_data)
        await query.edit_message_text("Ошибка: некорректные данные кнопки.")
        return

    export_format = parts[1].strip().lower()
    await query.edit_message_text(f"Готовлю экспорт в формате {export_format.upper()}...")
    await _send_export_document(query.message, export_format)


async def handle_access_callback(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
) -> None:
    """Обрабатывает inline-меню настройки доступа."""
    if not await _access._ensure_admin(update):
        return

    query = _require_callback_query(update)
    await query.answer()
    user_data = _require_user_data(context)
    callback_data = query.data or ""
    parts = callback_data.split(":")
    action = parts[1] if len(parts) > 1 else ""

    match action:
        case "menu":
            await _access._show_access_summary(query, user_data)
            return
        case "add":
            await _access._show_access_add_prompt(query, user_data)
            return
        case "cancel_pending":
            await _access._handle_access_cancel_pending(query, parts)
            return
        case _:
            await query.edit_message_text("Ошибка: неизвестное действие настройки доступа.")


async def handle_remove_access_callback(
    update: Update,
    _context: ContextTypes.DEFAULT_TYPE,
) -> None:
    """Обрабатывает inline-меню удаления Telegram-доступа."""
    if not await _access._ensure_admin(update):
        return

    query = _require_callback_query(update)
    await query.answer()
    callback_data = query.data or ""
    parts = callback_data.split(":")
    action = parts[1] if len(parts) > 1 else ""

    match action:
        case "start" | "cancel":
            await _access._show_remove_access_start(query)
            return
        case "select":
            await _access._handle_remove_access_select(query, parts)
            return
        case "confirm":
            await _access._handle_remove_access_confirm(query, parts)
            return
        case "delete_only" | "delete_member":
            await _access._handle_remove_access_complete(query, parts)
            return
        case _:
            await query.edit_message_text("Ошибка: неизвестное действие удаления доступа.")


async def handle_photo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Обрабатывает фото: собирает черновик ISBN/автора/названия и запускает поиск позже.

    Полный flow: фото штрихкода/оборота титула → черновик распознавания →
    подтверждение пользователя → поиск книги.

    Args:
        update: Telegram update с фото.
        context: Telegram context для хранения pending_book.
    """
    if not await _access._ensure_access(update):
        return
    message = _require_message(update)
    logger.info("Handling photo for %s", _update_context_repr(update))

    if not message.photo:
        await message.reply_text(
            "Не удалось получить фото. Попробуйте отправить ещё раз.",
        )
        return

    photo = message.photo[-1]
    file = await photo.get_file()
    image_bytes = bytes(await file.download_as_bytearray())

    user_data = _require_user_data(context)
    pending_draft = user_data.get(PENDING_SCAN_DRAFT_KEY)
    if isinstance(pending_draft, PendingScanDraft) and pending_draft.awaiting_verso_photo:
        parsed_page = parse_title_page_image(image_bytes)
        if parsed_page is None or not any((parsed_page.isbn, parsed_page.author, parsed_page.title)):
            await message.reply_text(
                "Не удалось распознать данные с оборота титульного листа.\n"
                "Попробуй сфотографировать страницу целиком, ровно и без сильных теней.",
            )
            return

        merged_draft = _merge_title_page_into_draft(
            pending_draft,
            isbn=parsed_page.isbn,
            author=parsed_page.author,
            title=parsed_page.title,
        )
        user_data[PENDING_SCAN_DRAFT_KEY] = merged_draft
        await _reply_with_scan_draft(message, merged_draft)
        return

    isbn = decode_barcode(image_bytes) or ""
    draft = PendingScanDraft(
        token=_make_scan_draft_token(isbn=isbn, author="", title=""),
        isbn=isbn,
    )
    user_data[PENDING_SCAN_DRAFT_KEY] = draft
    user_data.pop(SCAN_DRAFT_EDITING_KEY, None)
    await _reply_with_scan_draft(message, draft)


async def handle_isbn_hint(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    hint: str,
    pending: PendingIsbnHint,
) -> None:
    """Дообходит подсказку от пользователя: ищет книгу по ISBN + hint.

    Используется как safety-net когда первичный поиск по ISBN не нашёл книгу.
    """
    message = _require_message(update)
    logger.info(
        "Handling ISBN hint isbn=%s hint=%r for %s",
        pending.isbn,
        hint,
        _update_context_repr(update),
    )

    try:
        async with httpx.AsyncClient(timeout=10) as client:
            book_data = await fetch_from_ddg_with_context(pending.isbn, hint, client)
    except Exception:
        logger.exception("Ошибка при поиске по подсказке для ISBN %s", pending.isbn)
        await message.reply_text(
            "Произошла ошибка при поиске по подсказке. Попробуй ещё раз.",
        )
        return

    if not book_data:
        await message.reply_text(
            "По подсказке тоже ничего не нашлось. Попробуй другой ISBN или добавь книгу вручную.",
        )
        return

    await _present_book_for_isbn(update, context, message, book_data, pending.isbn)


async def handle_scan_draft_callback(  # noqa: PLR0911
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
) -> None:
    """Обрабатывает inline-действия по проверке распознанных полей книги."""
    if not await _access._ensure_access(update):
        return
    query = _require_callback_query(update)
    await query.answer()
    user_data = _require_user_data(context)
    parsed = _parse_scan_callback_data(query.data or "")
    if parsed is None:
        await query.edit_message_text("Ошибка: некорректные данные кнопки.")
        return

    action, field, token = parsed
    draft = _get_pending_scan_draft(user_data, token)
    if draft is None:
        await query.edit_message_text("Данные распознавания устарели. Отправь фото заново.")
        return

    if action == "cancel":
        _clear_scan_draft_state(user_data)
        await query.edit_message_text("Отменено.")
        return

    if action == "edit" and field in {"isbn", "author", "title"}:
        await _prompt_scan_draft_field_edit(query, user_data, field)
        return

    if action == "verso":
        draft.awaiting_verso_photo = True
        user_data[PENDING_SCAN_DRAFT_KEY] = draft
        await query.edit_message_text(_build_title_page_verso_prompt())
        return

    if isinstance(user_data.get(SCAN_DRAFT_EDITING_KEY), str):
        await _answer_edit_in_progress(query)
        return

    if action == "confirm":
        _clear_scan_draft_state(user_data)
        user_data.pop("pending_book", None)
        user_data.pop("pending_book_token", None)
        user_data.pop(PENDING_BOOK_EDITING_KEY, None)
        user_data.pop(PENDING_ISBN_HINT_KEY, None)
        book_data = _build_pending_book_from_scan_draft(draft)
        existing = find_existing_book(book_data.title, book_data.author, isbn=book_data.isbn)
        if existing is not None:
            if existing.id is None:
                msg = f"Существующая книга (title={existing.title!r}) не имеет id. Нарушена целостность данных в БД."
                raise RuntimeError(msg)

            await query.edit_message_text(
                f"Книга уже есть в каталоге:\n\n{format_book(existing)}",
                parse_mode="HTML",
                disable_web_page_preview=True,
                reply_markup=InlineKeyboardMarkup(
                    [
                        [
                            InlineKeyboardButton(
                                "✏️ Редактировать",
                                callback_data=f"edit:{existing.id}:menu",
                            ),
                        ],
                    ],
                ),
            )
            return

        await _add_book_and_show_result(query, book_data)
        return

    if action == "lookup":
        await _continue_scan_draft(update, context, user_data, query, draft)
        return

    await query.edit_message_text("Ошибка: неизвестное действие проверки данных.")


async def handle_scan_draft_field_input(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    field: str,
    value: str,
) -> bool:
    """Сохраняет ручную правку поля в scan draft и снова показывает черновик."""
    if field not in {"isbn", "author", "title"}:
        return False

    user_data = _require_user_data(context)
    draft = user_data.get(PENDING_SCAN_DRAFT_KEY)
    if not isinstance(draft, PendingScanDraft):
        user_data.pop(SCAN_DRAFT_EDITING_KEY, None)
        return False

    cleaned_value = value.strip()
    if field == "isbn":
        cleaned_value = re.sub(r"[^0-9Xx]", "", cleaned_value)

    updated_isbn = cleaned_value if field == "isbn" else draft.isbn
    updated_author = cleaned_value if field == "author" else draft.author
    updated_title = cleaned_value if field == "title" else draft.title
    updated = PendingScanDraft(
        token=_make_scan_draft_token(isbn=updated_isbn, author=updated_author, title=updated_title),
        isbn=updated_isbn,
        author=updated_author,
        title=updated_title,
        recognized_from_verso=draft.recognized_from_verso,
    )
    user_data[PENDING_SCAN_DRAFT_KEY] = updated
    user_data.pop(SCAN_DRAFT_EDITING_KEY, None)

    message = _require_message(update)
    await _reply_with_scan_draft(message, updated)
    return True


async def handle_pending_book_field_input(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    field: str,
    value: str,
) -> bool:
    """Сохраняет ручную правку preview книги и снова показывает её перед добавлением."""
    if field not in {"isbn", "author", "title"}:
        return False

    user_data = _require_user_data(context)
    pending_book = user_data.get("pending_book")
    if not isinstance(pending_book, BookRecord):
        user_data.pop(PENDING_BOOK_EDITING_KEY, None)
        return False

    cleaned_value = value.strip()
    if field == "isbn":
        cleaned_value = re.sub(r"[^0-9Xx]", "", cleaned_value)

    updated_book = _build_pending_book(pending_book, field=field, value=cleaned_value)
    user_data.pop(PENDING_BOOK_EDITING_KEY, None)

    message = _require_message(update)
    await _reply_with_pending_book_preview(message, updated_book, user_data)
    return True


async def _present_book_for_isbn(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    message: Message,
    book_data: BookRecord,
    isbn: str,
) -> None:
    """Показывает найденную книгу: либо карточку существующей, либо preview для добавления."""
    existing = find_existing_book(book_data.title, book_data.author, isbn=isbn)
    if existing:
        if existing.id is None:
            msg = f"Существующая книга (title={existing.title!r}) не имеет id. Нарушена целостность данных в БД."
            raise RuntimeError(msg)

        logger.info(
            "ISBN %s: совпадение с существующей книгой id=%s",
            isbn,
            existing.id,
        )
        keyboard = InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton(
                        "✏️ Редактировать",
                        callback_data=f"edit:{existing.id}:menu",
                    ),
                ],
            ],
        )
        await message.reply_text(
            f"Книга уже есть в каталоге:\n\n{format_book(existing)}",
            parse_mode="HTML",
            disable_web_page_preview=True,
            reply_markup=keyboard,
        )
        return

    user_data = _require_user_data(context)
    user_data.pop(PENDING_BOOK_EDITING_KEY, None)

    if book_data.confidence < config.CONFIDENCE_THRESHOLD:
        logger.info(
            "ISBN %s: низкий confidence %.2f → scan-draft на проверку (title=%r)",
            isbn,
            book_data.confidence,
            book_data.title,
        )
        await _route_low_confidence_to_scan_draft(message, user_data, book_data, isbn)
        return

    logger.info(
        "Подготовлена книга к добавлению: title=%r, isbn=%r, for %s",
        book_data.title,
        isbn,
        _update_context_repr(update),
    )
    await _reply_with_pending_book_preview(message, book_data.model_copy(), user_data)


async def _route_low_confidence_to_scan_draft(
    message: Message,
    user_data: dict[str, object],
    book_data: BookRecord,
    isbn: str,
) -> None:
    """Создаёт scan-draft с предзаполнёнными полями и просит пользователя проверить.

    Низкий confidence означает, что провайдер ответил, но у нас мало
    оснований доверять (например, это DDG-парсинг без автора). Вместо
    того чтобы сразу предлагать «добавить в каталог», ставим черновик
    и даём пользователю отредактировать поля или подтвердить.
    """
    draft = PendingScanDraft(
        token=_make_scan_draft_token(isbn=isbn, author=book_data.author, title=book_data.title),
        isbn=isbn,
        author=book_data.author,
        title=book_data.title,
    )
    user_data[PENDING_SCAN_DRAFT_KEY] = draft
    await message.reply_text(
        "Нашёл данные, но не уверен в них. Проверь и при необходимости уточни поля:\n\n"
        f"{format_scan_draft(draft, from_verso=False)}",
        parse_mode="HTML",
        reply_markup=scan_draft_keyboard(draft.token, from_verso=False),
    )


async def handle_add_book_callback(  # noqa: PLR0911
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
) -> None:
    """Обрабатывает нажатие inline-кнопок подтверждения/отмены добавления книги."""
    if not await _access._ensure_access(update):
        return
    query = _require_callback_query(update)
    await query.answer()
    user_data = _require_user_data(context)
    logger.info(
        "Handling add book callback data=%r for %s",
        query.data,
        _update_context_repr(update),
    )

    callback_data = query.data or ""
    parts = callback_data.split(":")
    action = parts[0] if parts else ""
    field = parts[1] if len(parts) == ADD_BOOK_CALLBACK_WITH_FIELD_PARTS else ""
    callback_token = (
        parts[2] if len(parts) == ADD_BOOK_CALLBACK_WITH_FIELD_PARTS else (parts[1] if len(parts) > 1 else "")
    )

    if not callback_token or _get_pending_book(user_data, callback_token) is None:
        await query.edit_message_text(
            "Данные книги устарели. Попробуй отправить фото заново.",
        )
        return

    if action == "add_book_edit" and field in {"isbn", "author", "title"}:
        await _prompt_pending_book_field_edit(query, user_data, field)
        return

    if action in {"add_book_yes", "add_book_lookup"} and isinstance(
        user_data.get(PENDING_BOOK_EDITING_KEY),
        PendingBookEdit,
    ):
        await _answer_edit_in_progress(query)
        return

    if action == "add_book_lookup":
        pending_book = _get_pending_book(user_data, callback_token)
        if pending_book is None:
            await query.edit_message_text("Данные книги устарели. Попробуй отправить фото заново.")
            return
        await _lookup_book_by_fields(
            update,
            context,
            user_data,
            query,
            message=_require_callback_message(query),
            manual_book=pending_book,
        )
        return

    if action not in {"add_book_yes", "add_book_no"}:
        await query.edit_message_text("Ошибка: некорректные данные кнопки.")
        return

    if action == "add_book_no":
        await query.edit_message_text("Отменено.")
        user_data.pop("pending_book", None)
        user_data.pop("pending_book_token", None)
        user_data.pop(PENDING_BOOK_EDITING_KEY, None)
        return

    book_data_value = user_data.pop("pending_book", None)
    user_data.pop("pending_book_token", None)
    user_data.pop(PENDING_BOOK_EDITING_KEY, None)
    if not isinstance(book_data_value, BookRecord):
        await query.edit_message_text(
            "Данные книги не найдены. Попробуй отправить фото заново.",
        )
        return

    await _add_book_and_show_result(query, book_data_value)


async def handle_edit_callback(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
) -> None:
    """Обрабатывает выбор поля для редактирования книги."""
    if not await _access._ensure_access(update):
        return
    query = _require_callback_query(update)
    await query.answer()
    user_data = _require_user_data(context)

    parsed_callback = await _parse_edit_callback_data(query)
    if parsed_callback is None:
        return

    book_id, action, user_id = parsed_callback

    logger.info(
        "Handling edit callback action=%s book_id=%s user_id=%s for %s",
        action,
        book_id,
        user_id,
        _update_context_repr(update),
    )

    book = get_book_by_id(book_id)
    if not book:
        await query.edit_message_text(
            f"Книга с id={book_id} не найдена в базе. Возможно, она была удалена.",
        )
        return

    match action:
        case "done":
            user_data.pop("editing", None)
            await query.edit_message_text(
                f"✅ Готово!\n\n{format_book(book)}",
                parse_mode="HTML",
                disable_web_page_preview=True,
            )
        case "menu":
            await query.edit_message_text(
                f"Редактирование:\n\n{format_book(book)}\n\nВыбери поле:",
                parse_mode="HTML",
                disable_web_page_preview=True,
                reply_markup=edit_keyboard(book_id),
            )
        case "status" | "rating" | "comment" if user_id is None:
            buttons = [
                [
                    InlineKeyboardButton(
                        user.display_name,
                        callback_data=f"edit:{book_id}:{action}:{user.id}",
                    ),
                ]
                for user in get_users()
            ]
            buttons.append([InlineKeyboardButton("⬅️ Назад", callback_data=f"edit:{book_id}:menu")])
            await query.edit_message_text(
                f"За кого изменить поле «{get_field_label(action)}»?",
                reply_markup=InlineKeyboardMarkup(buttons),
            )
        case "status" if user_id is not None:
            buttons = [
                [
                    InlineKeyboardButton(
                        "не прочитана",
                        callback_data=f"set:{book_id}:status:{user_id}:не прочитана",
                    ),
                    InlineKeyboardButton(
                        "в процессе",
                        callback_data=f"set:{book_id}:status:{user_id}:в процессе",
                    ),
                ],
                [
                    InlineKeyboardButton(
                        "прочитана",
                        callback_data=f"set:{book_id}:status:{user_id}:прочитана",
                    ),
                ],
                [InlineKeyboardButton("⬅️ Назад", callback_data=f"edit:{book_id}:menu")],
            ]
            await query.edit_message_text(
                f"{get_field_label(action, user_id)}:",
                reply_markup=InlineKeyboardMarkup(buttons),
            )
        case "rating" if user_id is not None:
            buttons = [
                [
                    InlineKeyboardButton(
                        str(i),
                        callback_data=f"set:{book_id}:rating:{user_id}:{i}",
                    )
                    for i in range(1, 6)
                ],
                [InlineKeyboardButton("⬅️ Назад", callback_data=f"edit:{book_id}:menu")],
            ]
            await query.edit_message_text(
                f"{get_field_label(action, user_id)} (1-5):",
                reply_markup=InlineKeyboardMarkup(buttons),
            )
        case _:
            user_data["editing"] = EditState(book_id=book_id, field=action, user_id=user_id)
            field_label = get_field_label(action, user_id)
            await query.edit_message_text(
                f"Введи значение для «{field_label}»:\n\n(или /cancel для отмены)",
            )


async def handle_set_callback(
    update: Update,
    _context: ContextTypes.DEFAULT_TYPE,
) -> None:
    """Обрабатывает быстрое выставление значения через inline-кнопки."""
    if not await _access._ensure_access(update):
        return
    query = _require_callback_query(update)
    await query.answer()

    callback_data = query.data or ""
    parts = callback_data.split(":", 4)
    if len(parts) < SET_CALLBACK_MIN_PARTS:
        logger.warning("Некорректный формат set callback: %r", callback_data)
        await query.edit_message_text("Ошибка: некорректные данные кнопки.")
        return

    try:
        book_id = int(parts[1])
        field = parts[2]
        user_id = int(parts[3])
        value = parts[4]
    except (ValueError, IndexError) as exc:
        logger.warning("Ошибка парсинга set callback %r: %s", callback_data, exc)
        await query.edit_message_text("Ошибка: не удалось обработать нажатие кнопки.")
        return

    try:
        update_book_field(book_id, field, value, user_id=user_id)
    except ValueError as exc:
        logger.warning("Ошибка обновления поля: %s", exc)
        await query.edit_message_text(f"Ошибка: {exc}")
        return

    book = get_book_by_id(book_id)
    if book is None:
        msg = f"Книга (id={book_id}) только что обновлена, но ��е может быть прочитана и�� БД."
        raise RuntimeError(msg)

    reply_text = f"✅ {get_field_label(field, user_id)}: {escape(value)}\n\n{format_book(book)}\n\nЕщё что-нибудь?"
    await query.edit_message_text(
        reply_text,
        parse_mode="HTML",
        disable_web_page_preview=True,
        reply_markup=edit_keyboard(book_id),
    )
