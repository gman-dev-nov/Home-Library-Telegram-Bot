"""SQLite schema for Telegram access data."""

import sqlite3


def create_users_schema(conn: sqlite3.Connection) -> None:
    """Создаёт схему отдельной БД с Telegram-пользователями и доступом."""
    conn.executescript(
        """
        CREATE TABLE bot_admin (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            telegram_username TEXT NOT NULL DEFAULT '',
            telegram_user_id INTEGER,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );

        INSERT INTO bot_admin (id, telegram_username, telegram_user_id)
        VALUES (1, '', NULL);

        CREATE TABLE user_links (
            telegram_username TEXT PRIMARY KEY,
            telegram_user_id INTEGER,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );

        CREATE UNIQUE INDEX idx_user_links_username
            ON user_links (telegram_username)
            WHERE telegram_username != '';

        CREATE UNIQUE INDEX idx_user_links_user_id
            ON user_links (telegram_user_id)
            WHERE telegram_user_id IS NOT NULL;

        CREATE TABLE pending_access_links (
            expected_telegram_username TEXT NOT NULL UNIQUE,
            created_by_admin_telegram_user_id INTEGER NOT NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
        """,
    )
