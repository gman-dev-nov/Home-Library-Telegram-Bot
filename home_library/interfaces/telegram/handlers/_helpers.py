"""Общие константы, протоколы и вспомогательные функции Telegram-хендлеров."""

import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime
from io import BytesIO
from typing import Any, Protocol, cast

from telegram import (
    BotCommand,
    CallbackQuery,
    Chat,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
    Update,
)
from telegram.ext import ContextTypes

from home_library.services.export import export_library

logger = logging.getLogger(__name__)

PENDING_ISBN_HINT_KEY = "pending_isbn_hint"
PENDING_SCAN_DRAFT_KEY = "pending_scan_draft"
SCAN_DRAFT_EDITING_KEY = "scan_draft_editing"
PENDING_BOOK_EDITING_KEY = "pending_book_editing"
PENDING_MANUAL_BOOK_KEY = "pending_manual_book"


@dataclass(frozen=True)
class PendingIsbnHint:
    """Состояние ожидания подсказки от пользователя по не найденному ISBN."""

    isbn: str
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))


@dataclass(slots=True)
class PendingScanDraft:
    """Черновик данных книги, распознанных с фото до запуска поиска."""

    token: str
    isbn: str = ""
    author: str = ""
    title: str = ""
    awaiting_verso_photo: bool = False
    recognized_from_verso: bool = False
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))


@dataclass(slots=True)
class PendingBookEdit:
    """Состояние ручной правки книги перед добавлением в каталог."""

    field: str
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))


MANUAL_BOOK_FIELDS: tuple[tuple[str, str, bool], ...] = (
    ("title", "Название книги", True),
    ("author", "Автор", True),
    ("publisher", "Издатель (можно `-` для пропуска)", False),
    ("topics", "Темы (можно `-` для пропуска)", False),
    ("isbn", "ISBN (можно `-` для пропуска)", False),
)


@dataclass(slots=True)
class PendingManualBook:
    """Состояние пошагового ручного ввода книги через ``/addmanually``."""

    next_field_index: int = 0
    values: dict[str, str] = field(default_factory=dict)
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))

    @property
    def is_complete(self) -> bool:
        """Возвращает ``True``, когда все поля заполнены."""
        return self.next_field_index >= len(MANUAL_BOOK_FIELDS)

    def current_field(self) -> tuple[str, str, bool]:
        """Возвращает (имя, человекочитаемая подпись, обязательность) текущего поля."""
        return MANUAL_BOOK_FIELDS[self.next_field_index]


EDIT_CALLBACK_MIN_PARTS = 3
OPTIONAL_USER_ID_INDEX = 3
SET_CALLBACK_MIN_PARTS = 5
EXPORT_CALLBACK_MIN_PARTS = 2
ACCESS_SELECT_CALLBACK_MIN_PARTS = 3

BOT_COMMANDS = [
    BotCommand("start", "Краткая справка"),
    BotCommand("search", "Поиск книги в каталоге"),
    BotCommand("addmanually", "Добавить книгу вручную"),
    BotCommand("stats", "Статистика каталога"),
    BotCommand("users", "Список пользователей"),
    BotCommand("add_library_member", "Добавить пользователя библиотеки"),
    BotCommand("add_access_to_library", "Выдать Telegram-доступ"),
    BotCommand("remove_access_to_library", "Удалить Telegram-доступ"),
    BotCommand("export", "Экспорт каталога в файл"),
    BotCommand("cancel", "Отменить редактирование"),
]


class ReplyDocumentTarget(Protocol):
    """Минимальный интерфейс объекта, умеющего отвечать документом."""

    async def reply_text(self, text: str, **kwargs: object) -> None:
        """Отправляет текстовый ответ."""
        ...

    async def reply_document(self, document: object, **kwargs: object) -> None:
        """Отправляет документ пользователю."""
        ...


class CommandRegistrar(Protocol):
    """Минимальный интерфейс Telegram bot для регистрации команд."""

    async def set_my_commands(self, commands: object) -> None:
        """Регистрирует команды бота в клиенте Telegram."""
        ...


class PostInitApplication(Protocol):
    """Минимальный интерфейс application для post_init-хука."""

    bot: CommandRegistrar


def _require_message(update: Update) -> Message:
    """Возвращает сообщение из Telegram update или падает с ошибкой."""
    message = update.message
    if message is None:
        msg = (
            f"Telegram update не содержит сообщения (update_id={update.update_id}). "
            "Этот хендлер ожидает текстовое/фото сообщение, а не callback."
        )
        raise RuntimeError(msg)
    return message


def _require_callback_query(update: Update) -> CallbackQuery:
    """Возвращает callback query из Telegram update или падает с ошибкой."""
    query = update.callback_query
    if query is None:
        msg = "Telegram update не содержит callback_query. Этот хендлер обрабатывает только нажатия на inline-кнопки."
        raise RuntimeError(msg)
    return query


def _require_user_data(context: ContextTypes.DEFAULT_TYPE) -> dict[str, Any]:
    """Возвращает ``user_data`` из Telegram context или падает с ошибкой."""
    user_data = context.user_data
    if user_data is None:
        msg = "context.user_data недоступен. Убедитесь, что бот использует persistence или стандартный context."
        raise RuntimeError(msg)
    return user_data


def _chat_repr(chat: Chat | None) -> str:
    """Формирует компактное текстовое представление чата для логов."""
    if chat is None:
        return "chat=unknown"
    return f"chat_id={chat.id} chat_type={chat.type}"


def _user_repr(update: Update) -> str:
    """Формирует компактное текстовое представление пользователя для логов."""
    user = update.effective_user
    if user is None:
        return "user=unknown"
    username = f" @{user.username}" if user.username else ""
    full_name = user.full_name.replace("\n", " ").strip()
    return f"user_id={user.id} name={full_name!r}{username}"


def _update_context_repr(update: Update) -> str:
    """Собирает строку контекста update для логов."""
    return f"{_user_repr(update)} {_chat_repr(update.effective_chat)}"


def _format_telegram_username(username: str) -> str:
    """Возвращает Telegram username в человекочитаемом виде."""
    return f"@{username}" if username else "не привязан"


async def _parse_edit_callback_data(
    query: CallbackQuery,
) -> tuple[int, str, int | None] | None:
    """Парсит `edit:` callback и сам отвечает пользователю при ошибке."""
    callback_data = query.data or ""
    parts = callback_data.split(":")
    if len(parts) < EDIT_CALLBACK_MIN_PARTS:
        logger.warning(
            "Некорректный формат callback data: %r (ожидается edit:book_id:action)",
            callback_data,
        )
        await query.edit_message_text("Ошибка: некорректные данные кнопки.")
        return None

    try:
        book_id = int(parts[1])
    except ValueError:
        logger.warning("Некорректный book_id в callback data: %r", callback_data)
        await query.edit_message_text("Ошибка: некорректный идентификатор книги.")
        return None

    action = parts[2]
    if len(parts) > OPTIONAL_USER_ID_INDEX:
        try:
            user_id = int(parts[OPTIONAL_USER_ID_INDEX])
        except ValueError:
            logger.warning("Некорректный user_id в callback data: %r", callback_data)
            await query.edit_message_text("Ошибка: некорректный идентификатор пользователя.")
            return None
    else:
        user_id = None

    return book_id, action, user_id


def _build_export_keyboard() -> InlineKeyboardMarkup:
    """Возвращает inline-кнопки выбора формата экспорта."""
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("JSON", callback_data="export:json"),
                InlineKeyboardButton("XLSX", callback_data="export:xlsx"),
            ],
            [
                InlineKeyboardButton("CSV", callback_data="export:csv"),
                InlineKeyboardButton("YAML", callback_data="export:yaml"),
            ],
            [InlineKeyboardButton("DB", callback_data="export:db")],
        ],
    )


async def _send_export_document(message: object, export_format: str) -> None:
    """Готовит и отправляет пользователю файл экспорта."""
    reply_target = cast("ReplyDocumentTarget", message)
    try:
        export_file = export_library(export_format)
    except ValueError:
        await reply_target.reply_text("Укажи формат: /export json|xlsx|csv|yaml|db")
        return
    except Exception:
        logger.exception("Ошибка при экспорте библиотеки в формат %r", export_format)
        await reply_target.reply_text(
            "Не удалось подготовить экспорт. Проверьте, что база данных доступна.",
        )
        return

    document = BytesIO(export_file.content)
    document.name = export_file.filename
    await reply_target.reply_document(
        document=document,
        caption=f"Экспорт библиотеки в формате {export_format.upper()} готов.",
    )
