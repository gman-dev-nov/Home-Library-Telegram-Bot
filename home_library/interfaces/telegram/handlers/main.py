"""Entry point and error handler for Home Library Telegram bot."""

import logging
from typing import cast

from telegram import Update
from telegram.error import TelegramError
from telegram.ext import (
    ApplicationBuilder,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from home_library import config
from home_library.interfaces.telegram.handlers import callbacks as _callbacks
from home_library.interfaces.telegram.handlers import commands as _commands
from home_library.interfaces.telegram.handlers._helpers import (
    BOT_COMMANDS,
    PostInitApplication,
)
from home_library.storage.sqlite import ensure_working_db
from home_library.storage.users_sqlite import ensure_users_db, get_admin_telegram_user_id

logger = logging.getLogger(__name__)


def _validate_admin_bootstrap() -> bool:
    """Проверяет обязательную конфигурацию первого запуска бота.

    Если admin ``telegram_user_id`` ещё не сохранён в ``users.db``,
    запуск разрешается только при заданном ``LIBRARY_BOT_ADMIN_USERNAME``.
    """
    if get_admin_telegram_user_id() is not None:
        return True
    if config.ADMIN_USERNAME or config.ADMIN_TELEGRAM_USER_ID is not None:
        return True

    logger.error(
        "Первый запуск бота требует LIBRARY_BOT_ADMIN_USERNAME или LIBRARY_BOT_ADMIN_TELEGRAM_USER_ID. "
        "Задайте Telegram username или числовой user ID админа в .env или переменной окружения.",
    )
    return False


async def post_init(application: object) -> None:
    """Регистрирует список команд бота в интерфейсе Telegram."""
    await cast("PostInitApplication", application).bot.set_my_commands(BOT_COMMANDS)


async def log_unhandled_error(
    update: object,
    context: ContextTypes.DEFAULT_TYPE,
) -> None:
    """Логирует необработанные ошибки Telegram-хендлеров."""
    logger.exception(
        "Необработанная ошибка в Telegram-хендлере. update=%r, error=%s",
        update,
        context.error,
        exc_info=context.error,
    )

    if isinstance(update, Update) and update.effective_message:
        try:
            await update.effective_message.reply_text(
                "Произошла непредвиденная ошибка. Попробуйте повторить позже.\n"
                "Если проблема повторяется — обратитесь к администратору.",
            )
        except TelegramError:
            logger.warning("Не удалось отправить сообщение об ошибке пользователю")


def main() -> None:
    """Запускает Telegram-бота."""
    logger.info("Запуск бота из %s", config.BASE_DIR)

    try:
        ensure_working_db()
        ensure_users_db()
    except FileNotFoundError:
        logger.exception("Не удалось инициализировать БД")
        return

    if not config.BOT_TOKEN:
        logger.error(
            "LIBRARY_BOT_TOKEN не установлен. Задайте его через переменную окружения или в файле .env в корне проекта.",
        )
        return
    if not _validate_admin_bootstrap():
        return

    app = ApplicationBuilder().token(config.BOT_TOKEN).post_init(post_init).build()

    app.add_handler(CommandHandler("start", _commands.start))
    app.add_handler(CommandHandler("stats", _commands.stats))
    app.add_handler(CommandHandler("users", _commands.users_command))
    app.add_handler(CommandHandler("add_library_member", _commands.add_library_member_command))
    app.add_handler(CommandHandler("add_access_to_library", _commands.add_access_to_library_command))
    app.add_handler(CommandHandler("remove_access_to_library", _commands.remove_access_to_library_command))
    app.add_handler(CommandHandler("search", _commands.search_command))
    app.add_handler(CommandHandler("addmanually", _commands.add_manually_command))
    app.add_handler(CommandHandler("export", _commands.export_command))
    app.add_handler(CommandHandler("cancel", _commands.cancel_command))

    app.add_handler(MessageHandler(filters.PHOTO, _callbacks.handle_photo))

    app.add_handler(
        CallbackQueryHandler(_callbacks.handle_add_book_callback, pattern="^add_book_"),
    )
    app.add_handler(CallbackQueryHandler(_callbacks.handle_scan_draft_callback, pattern="^scan:"))
    app.add_handler(CallbackQueryHandler(_callbacks.handle_access_callback, pattern="^access:"))
    app.add_handler(CallbackQueryHandler(_callbacks.handle_remove_access_callback, pattern="^remove_access:"))
    app.add_handler(CallbackQueryHandler(_callbacks.handle_export_callback, pattern="^export:"))
    app.add_handler(CallbackQueryHandler(_callbacks.handle_edit_callback, pattern="^edit:"))
    app.add_handler(CallbackQueryHandler(_callbacks.handle_set_callback, pattern="^set:"))

    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, _commands.handle_edit_text))

    app.add_error_handler(log_unhandled_error)

    logger.info("Хендлеры зарегистрированы, запускаю polling")
    app.run_polling()
