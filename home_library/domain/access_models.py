"""Domain models for Telegram access state."""

from home_library.domain.models import SqliteRowModel


class AdminLinkRecord(SqliteRowModel):
    """Состояние привязки Telegram-админа."""

    telegram_username: str = ""
    telegram_user_id: int | None = None


class UserTelegramLinkRecord(SqliteRowModel):
    """Разрешённый Telegram-аккаунт в whitelist бота."""

    telegram_username: str = ""
    telegram_user_id: int | None = None


class PendingAccessLinkRecord(SqliteRowModel):
    """Ожидающая выдача Telegram-доступа по username."""

    expected_telegram_username: str
    created_by_admin_telegram_user_id: int
