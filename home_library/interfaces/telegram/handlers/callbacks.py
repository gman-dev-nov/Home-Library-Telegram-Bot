"""Callback и photo handlers for Home Library Telegram bot."""

import hashlib
import logging

import httpx
from telegram import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
    Update,
)
from telegram.ext import ContextTypes

from home_library.domain.models import BookRecord, EditState
from home_library.interfaces.telegram.formatters import escape, format_book, get_field_label
from home_library.interfaces.telegram.handlers import access as _access
from home_library.interfaces.telegram.handlers._helpers import (
    EXPORT_CALLBACK_MIN_PARTS,
    PENDING_ISBN_HINT_KEY,
    SET_CALLBACK_MIN_PARTS,
    PendingIsbnHint,
    _parse_edit_callback_data,
    _require_callback_query,
    _require_message,
    _require_user_data,
    _send_export_document,
    _update_context_repr,
)
from home_library.interfaces.telegram.keyboards import edit_keyboard
from home_library.providers.barcode import decode_barcode
from home_library.providers.ddg import fetch_from_ddg_with_context
from home_library.providers.lookup import fetch_book_by_isbn
from home_library.storage.sqlite import (
    add_book,
    find_existing_book,
    get_book_by_id,
    get_users,
    update_book_field,
)

logger = logging.getLogger(__name__)


def _make_pending_book_token(book: BookRecord) -> str:
    """Строит короткий токен для привязки confirm/cancel к preview книги."""
    token_source = f"{book.isbn}|{book.title}|{book.author}|{book.publisher}"
    return hashlib.blake2s(token_source.encode("utf-8"), digest_size=8).hexdigest()[:12]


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
    """Обрабатывает фото со штрихкодом: распознаёт ISBN и ищет книгу.

    Полный flow: фото → decode_barcode → fetch_book_by_isbn →
    проверка дубликата → подтверждение добавления.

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

    isbn = decode_barcode(image_bytes)
    if not isbn:
        await message.reply_text(
            "Не удалось распознать штрихкод на фото.\nПопробуй сфотографировать его крупнее и ровнее.",
        )
        return

    await message.reply_text(
        f"📦 Найден ISBN: <b>{escape(isbn)}</b>\nИщу книгу...",
        parse_mode="HTML",
    )

    try:
        book_data = await fetch_book_by_isbn(isbn)
    except Exception:
        logger.exception("Ошибка при поиске книги по ISBN %s", isbn)
        await message.reply_text(
            f"Произошла ошибка при поиске книги по ISBN {isbn}.\nПопробуйте позже.",
        )
        return

    if not book_data:
        logger.info("ISBN %s: ни один провайдер не вернул данных", isbn)
        user_data = _require_user_data(context)
        user_data[PENDING_ISBN_HINT_KEY] = PendingIsbnHint(isbn=isbn)
        await message.reply_text(
            f"Книга с ISBN {isbn} не найдена.\n"
            "Напиши название, автора или часть — попробую с подсказкой (или /cancel).",
        )
        return

    await _present_book_for_isbn(update, context, message, book_data, isbn)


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
    pending_book_token = _make_pending_book_token(book_data)
    user_data["pending_book"] = book_data
    user_data["pending_book_token"] = pending_book_token
    logger.info(
        "Подготовлена книга к добавлению: title=%r, isbn=%r, for %s",
        book_data.title,
        isbn,
        _update_context_repr(update),
    )

    keyboard = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(
                    "✅ Добавить",
                    callback_data=f"add_book_yes:{pending_book_token}",
                ),
                InlineKeyboardButton(
                    "❌ Отмена",
                    callback_data=f"add_book_no:{pending_book_token}",
                ),
            ],
        ],
    )
    preview_book = book_data.model_copy()
    await message.reply_text(
        f"Найдена книга:\n\n{format_book(preview_book)}\n\nДобавить в каталог?",
        parse_mode="HTML",
        disable_web_page_preview=True,
        reply_markup=keyboard,
    )


async def handle_add_book_callback(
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
    action, _, callback_token = callback_data.partition(":")
    pending_book_token = user_data.get("pending_book_token")

    if not callback_token or callback_token != pending_book_token:
        await query.edit_message_text(
            "Данные книги устарели. Попробуй отправить фото заново.",
        )
        return

    if action not in {"add_book_yes", "add_book_no"}:
        await query.edit_message_text("Ошибка: некорректные данные кнопки.")
        return

    if action == "add_book_no":
        await query.edit_message_text("Отменено.")
        user_data.pop("pending_book", None)
        user_data.pop("pending_book_token", None)
        return

    book_data_value = user_data.pop("pending_book", None)
    user_data.pop("pending_book_token", None)
    if not isinstance(book_data_value, BookRecord):
        await query.edit_message_text(
            "Данные книги не найдены. Попробуй отправить фото заново.",
        )
        return

    try:
        book_id = add_book(book_data_value)
    except Exception:
        logger.exception(
            "Ошибка при добавлении книги title=%r в БД",
            book_data_value.title,
        )
        await query.edit_message_text(
            "Не удалось добавить книгу в базу данных. Попробуйте позже.",
        )
        return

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
