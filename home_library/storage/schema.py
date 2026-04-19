"""SQLite schema definition for Home Library."""

import sqlite3


def create_schema(conn: sqlite3.Connection) -> None:
    """Создаёт схему рабочей SQLite-базы (таблицы и индексы).

    Вызывается как из ``init_db.py`` при первоначальном создании БД,
    так и из тестовой фикстуры ``test_db``.

    Args:
        conn: Открытое соединение с SQLite.

    Raises:
        sqlite3.OperationalError: Если таблицы уже существуют или SQL невалиден.
    """
    conn.executescript(
        """
        CREATE TABLE books (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            author TEXT NOT NULL DEFAULT '',
            title TEXT NOT NULL DEFAULT '',
            topics TEXT NOT NULL DEFAULT '',
            publisher TEXT NOT NULL DEFAULT '',
            link TEXT NOT NULL DEFAULT '',
            livelib_url TEXT NOT NULL DEFAULT '',
            location TEXT NOT NULL DEFAULT '',
            post_links TEXT NOT NULL DEFAULT '',
            isbn TEXT NOT NULL DEFAULT ''
        );

        CREATE UNIQUE INDEX idx_books_isbn
            ON books (isbn) WHERE isbn != '';

        CREATE TABLE users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            slug TEXT NOT NULL UNIQUE,
            display_name TEXT NOT NULL,
            sort_order INTEGER NOT NULL DEFAULT 1,
            is_active INTEGER NOT NULL DEFAULT 1
        );

        CREATE TABLE user_book_data (
            user_id INTEGER NOT NULL,
            book_id INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT '',
            rating TEXT NOT NULL DEFAULT '',
            comment TEXT NOT NULL DEFAULT '',
            PRIMARY KEY (user_id, book_id),
            FOREIGN KEY(user_id) REFERENCES users(id),
            FOREIGN KEY(book_id) REFERENCES books(id)
        );
        """,
    )
