"""Access control helpers for Home Library Telegram bot."""

import logging
from typing import Any, cast

from telegram import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message, Update

from home_library import config
from home_library.interfaces.telegram.handlers._helpers import (
    ACCESS_SELECT_CALLBACK_MIN_PARTS,
    _format_telegram_username,
    _update_context_repr,
)
from home_library.storage.sqlite import delete_member, get_users
from home_library.storage.users_sqlite import (
    complete_pending_access_link,
    delete_pending_access_link,
    delete_user_link,
    get_admin_link,
    get_admin_telegram_user_id,
    get_all_user_links,
    get_pending_access_links,
    get_user_link_by_telegram_user_id,
    normalize_telegram_username,
    set_admin_link,
)

logger = logging.getLogger(__name__)

REMOVE_ACCESS_USERNAME_INDEX = 2
REMOVE_ACCESS_MEMBER_ID_INDEX = 3


def _is_configured_admin_user(update: Update) -> bool:
    """Проверяет, что Telegram user совпадает с админом из ``.env``."""
    user = update.effective_user
    if user is None or not user.username or not config.ADMIN_USERNAME:
        return False
    return normalize_telegram_username(user.username) == config.ADMIN_USERNAME


def _build_access_keyboard() -> InlineKeyboardMarkup:
    """Строит клавиатуру управления доступом."""
    buttons = [
        [InlineKeyboardButton("Добавить Telegram-доступ", callback_data="access:add")],
    ]

    buttons.extend(
        [
            [
                InlineKeyboardButton(
                    f"Отменить ожидание: {_format_telegram_username(pending_link.expected_telegram_username)}",
                    callback_data=f"access:cancel_pending:{pending_link.expected_telegram_username}",
                ),
            ]
            for pending_link in get_pending_access_links()
        ],
    )

    buttons.append([InlineKeyboardButton("Обновить", callback_data="access:menu")])
    return InlineKeyboardMarkup(buttons)


def _render_access_summary() -> str:
    """Формирует сводку текущих настроек доступа."""
    admin = get_admin_link()
    user_links = get_all_user_links()
    pending = get_pending_access_links()

    lines = [
        "Настройки доступа:",
        "",
        (
            "Админ Telegram: "
            f"{admin.telegram_user_id if admin.telegram_user_id is not None else 'ещё не назначен'}"
            f" ({_format_telegram_username(admin.telegram_username)})"
        ),
        "",
        "Разрешённые Telegram-аккаунты:",
    ]

    linked_lines = [
        f"- {_format_telegram_username(link.telegram_username)} ({link.telegram_user_id})"
        for link in user_links
        if link.telegram_user_id is not None
    ]
    lines.extend(linked_lines or ["- пока никого"])

    lines.append("")
    lines.append("Ожидают первое сообщение:")
    pending_lines = [f"- {_format_telegram_username(link.expected_telegram_username)}" for link in pending]
    lines.extend(pending_lines or ["- никого"])
    return "\n".join(lines)


def _build_remove_access_keyboard(admin_telegram_user_id: int | None) -> InlineKeyboardMarkup:
    """Строит клавиатуру выбора Telegram-аккаунта для удаления доступа."""
    buttons = [
        [
            InlineKeyboardButton(
                _format_telegram_username(link.telegram_username),
                callback_data=f"remove_access:select:{link.telegram_username}",
            ),
        ]
        for link in get_all_user_links()
        if link.telegram_user_id != admin_telegram_user_id
    ]
    buttons.append([InlineKeyboardButton("⬅️ Назад", callback_data="remove_access:cancel")])
    return InlineKeyboardMarkup(buttons)


def _build_remove_member_choice_keyboard(telegram_username: str) -> InlineKeyboardMarkup:
    """Строит клавиатуру выбора удаляемого пользователя библиотеки."""
    buttons = [
        [
            InlineKeyboardButton(
                user.display_name,
                callback_data=f"remove_access:delete_member:{telegram_username}:{user.id}",
            ),
        ]
        for user in get_users()
    ]
    buttons.append(
        [
            InlineKeyboardButton(
                "Никого не удалять",
                callback_data=f"remove_access:delete_only:{telegram_username}",
            ),
        ],
    )
    buttons.append([InlineKeyboardButton("⬅️ Назад", callback_data="remove_access:start")])
    return InlineKeyboardMarkup(buttons)


async def _show_remove_access_start(query: object) -> None:
    """Показывает первый шаг удаления Telegram-доступа."""
    q = cast("CallbackQuery", query)
    admin_telegram_user_id = get_admin_telegram_user_id()
    available_links = [link for link in get_all_user_links() if link.telegram_user_id != admin_telegram_user_id]
    if not available_links:
        await q.edit_message_text("Сейчас нет Telegram-пользователей, которым можно удалить доступ.")
        return

    await q.edit_message_text(
        "Выбери Telegram-аккаунт, которому нужно удалить доступ:",
        reply_markup=_build_remove_access_keyboard(admin_telegram_user_id),
    )


async def _show_remove_access_command(message: object) -> None:
    """Показывает админу старт удаления Telegram-доступа."""
    msg = cast("Message", message)
    admin_telegram_user_id = get_admin_telegram_user_id()
    available_links = [link for link in get_all_user_links() if link.telegram_user_id != admin_telegram_user_id]
    if not available_links:
        await msg.reply_text("Сейчас нет Telegram-пользователей, которым можно удалить доступ.")
        return

    await msg.reply_text(
        "Выбери Telegram-аккаунт, которому нужно удалить доступ:",
        reply_markup=_build_remove_access_keyboard(admin_telegram_user_id),
    )


async def _handle_remove_access_select(query: object, parts: list[str]) -> None:
    """Показывает подтверждение выбранного Telegram-аккаунта."""
    q = cast("CallbackQuery", query)

    if len(parts) < ACCESS_SELECT_CALLBACK_MIN_PARTS:
        await q.edit_message_text("Ошибка: не удалось определить Telegram-аккаунт.")
        return

    username = normalize_telegram_username(parts[2])
    if not username:
        await q.edit_message_text("Ошибка: некорректный username.")
        return

    await q.edit_message_text(
        f"Подтвердить удаление доступа для {_format_telegram_username(username)}?",
        reply_markup=InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton(
                        "Да, продолжить",
                        callback_data=f"remove_access:confirm:{username}",
                    ),
                ],
                [InlineKeyboardButton("⬅️ Назад", callback_data="remove_access:start")],
            ],
        ),
    )


async def _handle_remove_access_confirm(query: object, parts: list[str]) -> None:
    """Показывает выбор дополнительного удаления пользователя библиотеки."""
    q = cast("CallbackQuery", query)

    if len(parts) < ACCESS_SELECT_CALLBACK_MIN_PARTS:
        await q.edit_message_text("Ошибка: не удалось определить Telegram-аккаунт.")
        return

    username = normalize_telegram_username(parts[2])
    if not username:
        await q.edit_message_text("Ошибка: некорректный username.")
        return

    await q.edit_message_text(
        (
            f"Telegram-доступ для {_format_telegram_username(username)} будет удалён.\n\n"
            "Теперь выбери, нужно ли дополнительно удалить члена библиотеки."
        ),
        reply_markup=_build_remove_member_choice_keyboard(username),
    )


async def _handle_remove_access_complete(query: object, parts: list[str]) -> None:
    """Удаляет Telegram-доступ и при необходимости члена библиотеки."""
    q = cast("CallbackQuery", query)
    action = parts[1] if len(parts) > 1 else ""
    username = normalize_telegram_username(
        parts[REMOVE_ACCESS_USERNAME_INDEX] if len(parts) > REMOVE_ACCESS_USERNAME_INDEX else "",
    )
    if not username:
        await q.edit_message_text("Ошибка: некорректный username.")
        return

    deleted_access = delete_user_link(username)
    delete_pending_access_link(username)

    if action == "delete_only":
        await q.edit_message_text(
            (
                f"✅ Telegram-доступ для {_format_telegram_username(username)} удалён."
                if deleted_access
                else f"Для {_format_telegram_username(username)} не было активного доступа."
            ),
        )
        return

    if len(parts) <= REMOVE_ACCESS_MEMBER_ID_INDEX:
        await q.edit_message_text("Ошибка: не удалось определить пользователя библиотеки.")
        return

    try:
        member_id = int(parts[REMOVE_ACCESS_MEMBER_ID_INDEX])
    except ValueError:
        await q.edit_message_text("Ошибка: некорректный идентификатор пользователя библиотеки.")
        return

    user = next((item for item in get_users(active_only=False) if item.id == member_id), None)
    if user is None:
        await q.edit_message_text("Пользователь библиотеки не найден.")
        return

    deleted_member = delete_member(user.display_name)
    access_text = (
        f"Telegram-доступ для {_format_telegram_username(username)} удалён."
        if deleted_access
        else f"Для {_format_telegram_username(username)} не было активного доступа."
    )
    member_text = (
        f"Пользователь библиотеки «{user.display_name}» удалён вместе с его данными."
        if deleted_member is not None
        else f"Пользователь библиотеки «{user.display_name}» уже был удалён."
    )
    await q.edit_message_text(f"✅ {access_text}\n{member_text}")


async def _show_access_summary(
    query: object,
    user_data: dict[str, Any],
    prefix_text: str = "",
) -> None:
    """Показывает админу актуальную сводку access control."""
    q = cast("CallbackQuery", query)
    user_data.pop("awaiting_access_username", None)
    text = _render_access_summary()
    if prefix_text:
        text = f"{prefix_text}\n\n{text}"
    await q.edit_message_text(text, reply_markup=_build_access_keyboard())


async def _show_access_add_prompt(query: object, user_data: dict[str, Any]) -> None:
    """Переводит админа в режим ввода Telegram username."""
    q = cast("CallbackQuery", query)
    user_data["awaiting_access_username"] = True
    await q.edit_message_text(
        (
            "Введи Telegram username в формате @username.\n\n"
            "После этого бот будет ждать первое сообщение именно от этого аккаунта."
        ),
    )


async def _handle_access_cancel_pending(query: object, parts: list[str]) -> None:
    """Отменяет ожидающую выдачу Telegram-доступа."""
    q = cast("CallbackQuery", query)

    if len(parts) < ACCESS_SELECT_CALLBACK_MIN_PARTS:
        await q.edit_message_text("Ошибка: не удалось определить ожидающую привязку.")
        return

    username = parts[2].strip()
    if not username:
        await q.edit_message_text("Ошибка: некорректный username.")
        return

    deleted = delete_pending_access_link(username)
    await q.edit_message_text(
        ("Ожидание первого сообщения отменено." if deleted else "Для этого username не было активного ожидания.")
        + "\n\n"
        + _render_access_summary(),
        reply_markup=_build_access_keyboard(),
    )


async def _deny_access(update: Update, message: str = "Извини, у тебя нет доступа к этому боту.") -> None:
    """Отправляет дружелюбный отказ в доступе."""
    if update.callback_query is not None:
        await update.callback_query.answer(message, show_alert=True)
        return

    if update.effective_message is not None:
        await update.effective_message.reply_text(message)


async def _ensure_access(update: Update) -> bool:
    """Проверяет доступ пользователя и завершает pending-привязки."""
    user = update.effective_user
    if user is None:
        return False

    if user.username:
        linked_user = complete_pending_access_link(user.id, user.username)
        if linked_user is not None:
            logger.info(
                "Завершена выдача Telegram-доступа username=%s for %s",
                linked_user.telegram_username,
                _update_context_repr(update),
            )
            if update.message is not None:
                await update.message.reply_text(
                    "✅ Доступ к боту подключён.",
                )

    admin_telegram_user_id = get_admin_telegram_user_id()
    if admin_telegram_user_id is None:
        if config.ADMIN_TELEGRAM_USER_ID is not None and user.id == config.ADMIN_TELEGRAM_USER_ID:
            set_admin_link(user.username or "", user.id)
            admin_telegram_user_id = user.id
            logger.info("Назначен админ бота по ADMIN_TELEGRAM_USER_ID и сохранён в users.db: %s", user.id)
        elif _is_configured_admin_user(update) and user.username:
            set_admin_link(user.username, user.id)
            admin_telegram_user_id = user.id
            logger.info("Назначен админ бота из .env username и сохранён в users.db: %s", user.id)

    if user.id == admin_telegram_user_id:
        return True
    if get_user_link_by_telegram_user_id(user.id) is not None:
        return True

    logger.warning("Доступ запрещён для %s", _update_context_repr(update))
    await _deny_access(update)
    return False


async def _ensure_admin(update: Update) -> bool:
    """Проверяет, что пользователь является админом бота."""
    if not await _ensure_access(update):
        return False

    user = update.effective_user
    admin_telegram_user_id = get_admin_telegram_user_id()
    if admin_telegram_user_id is None and not config.ADMIN_USERNAME and config.ADMIN_TELEGRAM_USER_ID is None:
        await _deny_access(update, "Админ бота не настроен. Задайте LIBRARY_BOT_ADMIN_USERNAME в .env.")
        return False

    if user is None or admin_telegram_user_id is None or user.id != admin_telegram_user_id:
        await _deny_access(update, "Только админ бота может управлять доступом.")
        return False
    return True
