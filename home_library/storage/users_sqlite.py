"""SQLite helpers for Telegram access state."""

import logging
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager

from home_library import config
from home_library.domain.access_models import (
    AdminLinkRecord,
    PendingAccessLinkRecord,
    UserTelegramLinkRecord,
)
from home_library.storage.users_schema import create_users_schema

logger = logging.getLogger(__name__)

_state: dict[str, bool] = {"db_ready": False}


def normalize_telegram_username(username: str) -> str:
    """Нормализует Telegram username к виду без ``@`` и в lower-case."""
    return username.strip().lstrip("@").lower()


def ensure_users_db() -> None:
    """Создаёт users.db со схемой Telegram-доступа, если файла ещё нет."""
    if _state["db_ready"]:
        return
    if config.USERS_DB_PATH.exists():
        _state["db_ready"] = True
        return

    conn = sqlite3.connect(config.USERS_DB_PATH)
    try:
        create_users_schema(conn)
        conn.commit()
    finally:
        conn.close()
    _state["db_ready"] = True
    logger.info("Создана users DB: %s", config.USERS_DB_PATH)


def get_users_conn() -> sqlite3.Connection:
    """Возвращает соединение с отдельной БД Telegram-доступа."""
    ensure_users_db()
    conn = sqlite3.connect(config.USERS_DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


@contextmanager
def get_users_conn_cm(conn: sqlite3.Connection | None = None) -> Iterator[sqlite3.Connection]:
    """Контекстный менеджер для users.db с гарантированным закрытием.

    Если ``conn`` передан — использует его без закрытия. Иначе — созд��ёт
    новое соединение и закрывает по выходу из контекста.
    """
    if conn is not None:
        yield conn
    else:
        new_conn = get_users_conn()
        try:
            yield new_conn
        finally:
            new_conn.close()


def get_admin_link(conn: sqlite3.Connection | None = None) -> AdminLinkRecord:
    """Возвращает запись Telegram-админа."""
    with get_users_conn_cm(conn) as c:
        row = c.execute("SELECT telegram_username, telegram_user_id FROM bot_admin WHERE id = 1").fetchone()
        if row is None:
            msg = "В users.db отсутствует обязательная запись bot_admin(id=1)."
            raise RuntimeError(msg)
        return AdminLinkRecord.model_validate(dict(row))


def get_admin_telegram_user_id(conn: sqlite3.Connection | None = None) -> int | None:
    """Возвращает Telegram user id администратора бота."""
    return get_admin_link(conn).telegram_user_id


def set_admin_link(telegram_username: str, telegram_user_id: int | None) -> None:
    """Сохраняет Telegram-идентичность администратора бота."""
    normalized_username = normalize_telegram_username(telegram_username)
    with get_users_conn_cm() as conn:
        conn.execute(
            """
            UPDATE bot_admin
            SET telegram_username = ?, telegram_user_id = ?, updated_at = CURRENT_TIMESTAMP
            WHERE id = 1
            """,
            (normalized_username, telegram_user_id),
        )
        conn.commit()


def get_user_link_by_telegram_user_id(telegram_user_id: int) -> UserTelegramLinkRecord | None:
    """Возвращает Telegram-пользователя по Telegram user id."""
    with get_users_conn_cm() as conn:
        row = conn.execute(
            "SELECT telegram_username, telegram_user_id FROM user_links WHERE telegram_user_id = ?",
            (telegram_user_id,),
        ).fetchone()
        return UserTelegramLinkRecord.model_validate(dict(row)) if row else None


def get_user_link_by_telegram_username(telegram_username: str) -> UserTelegramLinkRecord | None:
    """Возвращает Telegram-пользователя по username."""
    normalized_username = normalize_telegram_username(telegram_username)
    if not normalized_username:
        return None

    with get_users_conn_cm() as conn:
        row = conn.execute(
            "SELECT telegram_username, telegram_user_id FROM user_links WHERE telegram_username = ?",
            (normalized_username,),
        ).fetchone()
        return UserTelegramLinkRecord.model_validate(dict(row)) if row else None


def get_all_user_links(conn: sqlite3.Connection | None = None) -> list[UserTelegramLinkRecord]:
    """Возвращает все Telegram-аккаунты, допущенные в бот."""
    with get_users_conn_cm(conn) as c:
        rows = c.execute(
            "SELECT telegram_username, telegram_user_id FROM user_links ORDER BY telegram_username, telegram_user_id",
        ).fetchall()
        return [UserTelegramLinkRecord.model_validate(dict(row)) for row in rows]


def get_pending_access_links(conn: sqlite3.Connection | None = None) -> list[PendingAccessLinkRecord]:
    """Возвращает ожидающие выдачи Telegram-доступа."""
    with get_users_conn_cm(conn) as c:
        rows = c.execute(
            """
            SELECT expected_telegram_username, created_by_admin_telegram_user_id
            FROM pending_access_links
            ORDER BY expected_telegram_username
            """,
        ).fetchall()
    return [PendingAccessLinkRecord.model_validate(dict(row)) for row in rows]


def upsert_pending_access_link(
    telegram_username: str,
    created_by_admin_telegram_user_id: int,
) -> PendingAccessLinkRecord:
    """Создаёт или обновляет ожидающую выдачу доступа по Telegram username."""
    normalized_username = normalize_telegram_username(telegram_username)
    if not normalized_username:
        msg = "Укажи Telegram username в формате @username или username."
        raise ValueError(msg)

    with get_users_conn_cm() as conn:
        if get_user_link_by_telegram_username(normalized_username) is not None:
            msg = f"Username @{normalized_username} уже имеет доступ к боту."
            raise ValueError(msg)

        conn.execute(
            """
            INSERT INTO pending_access_links (expected_telegram_username, created_by_admin_telegram_user_id)
            VALUES (?, ?)
            ON CONFLICT(expected_telegram_username) DO UPDATE SET
                created_by_admin_telegram_user_id = excluded.created_by_admin_telegram_user_id,
                created_at = CURRENT_TIMESTAMP
            """,
            (normalized_username, created_by_admin_telegram_user_id),
        )
        conn.commit()
        row = conn.execute(
            """
            SELECT expected_telegram_username, created_by_admin_telegram_user_id
            FROM pending_access_links
            WHERE expected_telegram_username = ?
            """,
            (normalized_username,),
        ).fetchone()
        if row is None:
            msg = f"Не удалось перечитать pending access link для username=@{normalized_username}."
            raise RuntimeError(msg)
        return PendingAccessLinkRecord.model_validate(dict(row))


def delete_pending_access_link(telegram_username: str) -> bool:
    """Удаляет ожидающую выдачу доступа по username, если она есть."""
    normalized_username = normalize_telegram_username(telegram_username)
    if not normalized_username:
        return False

    with get_users_conn_cm() as conn:
        cursor = conn.execute(
            "DELETE FROM pending_access_links WHERE expected_telegram_username = ?",
            (normalized_username,),
        )
        conn.commit()
        return cursor.rowcount > 0


def delete_user_link(telegram_username: str) -> bool:
    """Удаляет Telegram-доступ по username, если он есть."""
    normalized_username = normalize_telegram_username(telegram_username)
    if not normalized_username:
        return False

    with get_users_conn_cm() as conn:
        cursor = conn.execute(
            "DELETE FROM user_links WHERE telegram_username = ?",
            (normalized_username,),
        )
        conn.commit()
        return cursor.rowcount > 0


def complete_pending_access_link(
    telegram_user_id: int,
    telegram_username: str,
) -> UserTelegramLinkRecord | None:
    """Завершает ожидающую выдачу Telegram-доступа по первому сообщению."""
    normalized_username = normalize_telegram_username(telegram_username)
    if not normalized_username:
        return None

    with get_users_conn_cm() as conn:
        pending_row = conn.execute(
            """
            SELECT expected_telegram_username, created_by_admin_telegram_user_id
            FROM pending_access_links
            WHERE expected_telegram_username = ?
            """,
            (normalized_username,),
        ).fetchone()
        if pending_row is None:
            return None

        conn.execute(
            "DELETE FROM user_links WHERE telegram_user_id = ? AND telegram_username != ?",
            (telegram_user_id, normalized_username),
        )
        conn.execute(
            """
            INSERT INTO user_links (telegram_username, telegram_user_id)
            VALUES (?, ?)
            ON CONFLICT(telegram_username) DO UPDATE SET
                telegram_user_id = excluded.telegram_user_id,
                updated_at = CURRENT_TIMESTAMP
            """,
            (normalized_username, telegram_user_id),
        )
        conn.execute(
            "DELETE FROM pending_access_links WHERE expected_telegram_username = ?",
            (normalized_username,),
        )
        conn.commit()
        row = conn.execute(
            "SELECT telegram_username, telegram_user_id FROM user_links WHERE telegram_username = ?",
            (normalized_username,),
        ).fetchone()
        if row is None:
            msg = f"Не удалось перечитать Telegram-доступ username=@{normalized_username}."
            raise RuntimeError(msg)
        return UserTelegramLinkRecord.model_validate(dict(row))
