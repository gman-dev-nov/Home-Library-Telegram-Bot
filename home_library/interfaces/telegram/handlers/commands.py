"""Command handlers for Home Library Telegram bot."""

import logging

from telegram import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Update,
)
from telegram.ext import ContextTypes

from home_library import config
from home_library.domain.models import EditState
from home_library.interfaces.telegram.formatters import format_book, get_field_label
from home_library.interfaces.telegram.handlers import access as _access
from home_library.interfaces.telegram.handlers import callbacks as _callbacks
from home_library.interfaces.telegram.handlers._helpers import (
    PENDING_BOOK_EDITING_KEY,
    PENDING_ISBN_HINT_KEY,
    PENDING_SCAN_DRAFT_KEY,
    SCAN_DRAFT_EDITING_KEY,
    PendingBookEdit,
    PendingIsbnHint,
    PendingScanDraft,
    _build_export_keyboard,
    _format_telegram_username,
    _require_message,
    _require_user_data,
    _send_export_document,
    _update_context_repr,
)
from home_library.interfaces.telegram.keyboards import edit_keyboard
from home_library.services.stats import get_library_stats
from home_library.storage.sqlite import (
    add_member,
    get_book_by_id,
    get_users,
    search_books,
    update_book_field,
)
from home_library.storage.users_sqlite import upsert_pending_access_link

logger = logging.getLogger(__name__)


async def start(update: Update, _context: ContextTypes.DEFAULT_TYPE) -> None:
    """Отправляет стартовое сообщение и краткую справку."""
    if not await _access._ensure_access(update):
        return
    message = _require_message(update)
    logger.info("Handling /start for %s", _update_context_repr(update))
    await message.reply_text(
        "Привет!\n\n"
        "Я бот домашнего каталога книг.\n"
        "Отправь название книги или имя автора, и я поищу совпадения.\n\n"
        "Команды:\n"
        "/search <запрос> - поиск книги\n"
        "/stats - статистика каталога\n"
        "/users - список пользователей\n"
        "/add_library_member <имя> - добавить пользователя библиотеки (только админ)\n"
        "/add_access_to_library - выдать Telegram-доступ (только админ)\n"
        "/remove_access_to_library - удалить Telegram-доступ и при необходимости члена библиотеки (только админ)\n"
        "/export <json|xlsx|csv|yaml|db> - экспорт каталога (только админ)\n\n"
        "Также можно отправить фото штрихкода, чтобы добавить книгу по ISBN.",
    )


async def stats(update: Update, _context: ContextTypes.DEFAULT_TYPE) -> None:
    """Отправляет базовую статистику по библиотеке."""
    if not await _access._ensure_access(update):
        return
    message = _require_message(update)
    logger.info("Handling /stats for %s", _update_context_repr(update))

    try:
        library_stats = get_library_stats()
    except Exception:
        logger.exception("Ошибка при получении статистики библиотеки")
        await message.reply_text(
            "Не удалось загрузить статистику. Проверьте, что база данных доступна.",
        )
        return

    lines = [f"📚 Всего книг: {library_stats.total_books}"]
    lines.extend(f"📗 {row.display_name}: {row.read_count}" for row in library_stats.user_counts)
    if library_stats.top_publishers:
        lines.append("")
        lines.append("Топ издательств:")
        lines.extend(f"  • {row.publisher}: {row.count}" for row in library_stats.top_publishers)
    await message.reply_text("\n".join(lines))


async def users_command(update: Update, _context: ContextTypes.DEFAULT_TYPE) -> None:
    """Отправляет список активных пользователей."""
    if not await _access._ensure_access(update):
        return
    message = _require_message(update)
    logger.info("Handling /users for %s", _update_context_repr(update))
    users = get_users()
    if not users:
        await message.reply_text("Пользователей пока нет.")
        return
    lines = ["Пользователи:"]
    lines.extend(f"{index}. {user.display_name}" for index, user in enumerate(users, start=1))
    await message.reply_text("\n".join(lines))


async def add_library_member_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Создаёт нового пользователя библиотеки из аргументов команды."""
    if not await _access._ensure_admin(update):
        return
    message = _require_message(update)
    args = context.args or []
    name = " ".join(args).strip()
    logger.info("Handling /add_library_member name=%r for %s", name, _update_context_repr(update))
    if not name:
        await message.reply_text(
            "Добавление пользователя библиотеки.\n\nИспользование:\n/add_library_member <имя>",
        )
        return

    try:
        user = add_member(name)
    except ValueError as exc:
        logger.warning("Ошибка при добавлении пользователя библиотеки %r: %s", name, exc)
        await message.reply_text(f"Ошибка: {exc}")
        return

    if user is None:
        await message.reply_text(f"Пользователь библиотеки «{name}» уже существует.")
        return
    await message.reply_text(f"✅ Пользователь библиотеки добавлен: {user.display_name}")


async def search_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Запускает поиск из команды ``/search``."""
    if not await _access._ensure_access(update):
        return
    message = _require_message(update)
    args = context.args or []
    query = " ".join(args)
    logger.info("Handling /search query=%r for %s", query, _update_context_repr(update))
    if not query:
        await message.reply_text("Укажи запрос: /search <название или автор>")
        return
    await do_search(update, query)


async def export_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Экспортирует библиотеку в один из поддерживаемых форматов."""
    if not await _access._ensure_admin(update):
        return
    message = _require_message(update)
    args = context.args or []
    export_format = " ".join(args).strip().lower()
    logger.info(
        "Handling /export format=%r for %s",
        export_format,
        _update_context_repr(update),
    )
    if not export_format:
        await message.reply_text(
            "Выбери формат экспорта библиотеки:",
            reply_markup=_build_export_keyboard(),
        )
        return

    await _send_export_document(message, export_format)


async def add_access_to_library_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Показывает админу whitelist и действия по выдаче Telegram-доступа."""
    if not await _access._ensure_admin(update):
        return

    user_data = _require_user_data(context)
    user_data.pop("awaiting_access_username", None)
    message = _require_message(update)
    await message.reply_text(
        _access._render_access_summary(),
        reply_markup=_access._build_access_keyboard(),
    )


async def remove_access_to_library_command(update: Update, _context: ContextTypes.DEFAULT_TYPE) -> None:
    """Запускает админский flow удаления Telegram-доступа."""
    if not await _access._ensure_admin(update):
        return

    message = _require_message(update)
    await _access._show_remove_access_command(message)


async def cancel_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:  # noqa: PLR0911
    """Отменяет активный режим редактирования."""
    if not await _access._ensure_access(update):
        return
    message = _require_message(update)
    user_data = _require_user_data(context)
    if user_data.pop(PENDING_ISBN_HINT_KEY, None) is not None:
        await message.reply_text("Ожидание подсказки по ISBN отменено.")
        return
    pending_scan_draft = user_data.get(PENDING_SCAN_DRAFT_KEY)
    if isinstance(pending_scan_draft, PendingScanDraft):
        user_data.pop(PENDING_SCAN_DRAFT_KEY, None)
        user_data.pop(SCAN_DRAFT_EDITING_KEY, None)
        await message.reply_text("Проверка распознанных данных отменена.")
        return
    pending_book_editing = user_data.get(PENDING_BOOK_EDITING_KEY)
    if isinstance(pending_book_editing, PendingBookEdit):
        user_data.pop(PENDING_BOOK_EDITING_KEY, None)
        await message.reply_text("Редактирование книги перед добавлением отменено.")
        return
    if user_data.pop("awaiting_access_username", None) is not None:
        await message.reply_text("Привязка Telegram username отменена.")
        return
    editing_value = user_data.pop("editing", None)
    if not isinstance(editing_value, EditState):
        await message.reply_text("Сейчас нечего отменять.")
        return
    book = get_book_by_id(editing_value.book_id)
    if not book:
        await message.reply_text("Редактирование отменено.")
        return
    await message.reply_text(
        f"Отменено.\n\n{format_book(book)}\n\nЕщё что-нибудь?",
        parse_mode="HTML",
        disable_web_page_preview=True,
        reply_markup=edit_keyboard(editing_value.book_id),
    )


async def do_search(update: Update, query: str) -> None:
    """Выполняет поиск и отправляет пользователю результаты.

    Каждая найденная книга отправляется отдельным сообщением
    с inline-кнопкой «Редактировать».

    Args:
        update: Telegram update.
        query: Поисковый запрос.
    """
    message = _require_message(update)

    try:
        results = search_books(query)
    except Exception:
        logger.exception("Ошибка при поиске книг по запросу %r", query)
        await message.reply_text(
            "Произошла ошибка при поиске. Попробуйте позже.",
        )
        return

    logger.info(
        "Sending search response query=%r count=%s for %s",
        query,
        len(results),
        _update_context_repr(update),
    )
    if not results:
        await message.reply_text(f"По запросу «{query}» ничего не найдено.")
        return

    header = f"Найдено: {len(results)}"
    if len(results) == config.SEARCH_LIMIT:
        header += f" (показаны первые {config.SEARCH_LIMIT}, уточни запрос)"

    for index, book in enumerate(results):
        if book.id is None:
            msg = (
                f"Книга из результатов поиска не имеет id "
                f"(title={book.title!r}, query={query!r}). "
                f"Возможно, нарушена целостность БД."
            )
            raise RuntimeError(msg)

        text = format_book(book)
        if index == 0:
            text = f"{header}\n\n{text}"

        keyboard = InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton(
                        "✏️ Редактировать",
                        callback_data=f"edit:{book.id}:menu",
                    ),
                ],
            ],
        )
        await message.reply_text(
            text,
            parse_mode="HTML",
            disable_web_page_preview=True,
            reply_markup=keyboard,
        )


async def text_search(update: Update, _context: ContextTypes.DEFAULT_TYPE) -> None:
    """Запускает поиск из обычного текстового сообщения."""
    if not await _access._ensure_access(update):
        return
    message = _require_message(update)
    query = (message.text or "").strip()
    logger.info(
        "Handling text search query=%r for %s",
        query,
        _update_context_repr(update),
    )
    if not query:
        return
    await do_search(update, query)


async def _consume_pending_isbn_hint(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    message_text: str,
    pending: PendingIsbnHint,
) -> None:
    """Обрабатывает подсказку по ISBN: валидирует ввод и делегирует в callbacks."""
    message = _require_message(update)
    user_data = _require_user_data(context)
    user_data.pop(PENDING_ISBN_HINT_KEY, None)
    hint = message_text.strip()
    if not hint:
        await message.reply_text("Пустая подсказка. Попробуй ещё раз или /cancel.")
        return
    await _callbacks.handle_isbn_hint(update, context, hint, pending)


async def _consume_scan_draft_edit(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    field: str,
    message_text: str,
) -> bool:
    """Передаёт ручной ввод в редактирование полей scan draft."""
    return await _callbacks.handle_scan_draft_field_input(update, context, field, message_text)


async def _consume_pending_book_edit(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    field: str,
    message_text: str,
) -> bool:
    """Передаёт ручной ввод в редактирование preview книги перед добавлением."""
    return await _callbacks.handle_pending_book_field_input(update, context, field, message_text)


async def _handle_non_editing_text(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    message_text: str,
) -> bool:
    """Обрабатывает текст вне режима DB-редактирования книги."""
    message = _require_message(update)
    user_data = _require_user_data(context)

    pending_hint = user_data.get(PENDING_ISBN_HINT_KEY)
    if isinstance(pending_hint, PendingIsbnHint):
        await _consume_pending_isbn_hint(update, context, message_text, pending_hint)
        return True

    scan_draft_editing = user_data.get(SCAN_DRAFT_EDITING_KEY)
    if isinstance(scan_draft_editing, str):
        handled = await _consume_scan_draft_edit(update, context, scan_draft_editing, message_text)
        if handled:
            return True

    pending_book_editing = user_data.get(PENDING_BOOK_EDITING_KEY)
    if isinstance(pending_book_editing, PendingBookEdit):
        handled = await _consume_pending_book_edit(update, context, pending_book_editing.field, message_text)
        if handled:
            return True

    awaiting_access_username = user_data.get("awaiting_access_username")
    if awaiting_access_username is True:
        username = message_text.strip()
        admin_user = update.effective_user
        if admin_user is None:
            raise RuntimeError("Telegram update не содержит effective_user для настройки доступа.")
        try:
            pending_link = upsert_pending_access_link(
                username,
                created_by_admin_telegram_user_id=admin_user.id,
            )
        except ValueError as exc:
            await message.reply_text(f"Ошибка: {exc}")
            return True

        user_data.pop("awaiting_access_username", None)
        await message.reply_text(
            f"Ожидаю первое сообщение от {_format_telegram_username(pending_link.expected_telegram_username)}.",
            reply_markup=_access._build_access_keyboard(),
        )
        return True

    return False


async def handle_edit_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Обрабатывает текстовый ввод при редактировании поля.

    Если пользователь не в режиме редактирования — обрабатывает
    текст как поисковый запрос.
    """
    if not await _access._ensure_access(update):
        return
    message = _require_message(update)
    user_data = _require_user_data(context)

    if await _handle_non_editing_text(update, context, message.text or ""):
        return

    editing_value = user_data.get("editing")

    if not isinstance(editing_value, EditState):
        await do_search(update, (message.text or "").strip())
        return

    value = (message.text or "").strip()

    try:
        update_book_field(
            editing_value.book_id,
            editing_value.field,
            value,
            user_id=editing_value.user_id,
        )
    except ValueError as exc:
        logger.warning("Ошибка при обновлении поля: %s", exc)
        await message.reply_text(f"Ошибка: {exc}")
        return

    user_data.pop("editing", None)

    book = get_book_by_id(editing_value.book_id)
    if book is None:
        msg = f"Книга (id={editing_value.book_id}) была обновлена, но не может быть прочитана обратно из БД."
        raise RuntimeError(msg)

    await message.reply_text(
        f"✅ {get_field_label(editing_value.field, editing_value.user_id)}: {value}\n\n"
        f"{format_book(book)}\n\nЕщё что-нибудь?",
        parse_mode="HTML",
        disable_web_page_preview=True,
        reply_markup=edit_keyboard(editing_value.book_id),
    )
