"""Shared pytest fixtures and helpers for the test suite."""

import sqlite3

import pytest

from home_library import config
from home_library.domain.models import BookRecord, UserBookDataRecord
from home_library.storage import sqlite as library_db
from home_library.storage import users_sqlite
from home_library.storage.schema import create_schema
from home_library.storage.users_schema import create_users_schema


def make_user_book_data(display_name: str, **kwargs: str | int) -> UserBookDataRecord:
    """Builds user book data for tests."""
    return UserBookDataRecord(
        user_id=int(kwargs.get("user_id", 0)),
        display_name=display_name,
        sort_order=int(kwargs.get("sort_order", 0)),
        status=str(kwargs.get("status", "")),
        rating=str(kwargs.get("rating", "")),
        comment=str(kwargs.get("comment", "")),
    )


def make_book(**kwargs: object) -> BookRecord:
    """Builds a book record for tests."""
    return BookRecord(
        id=kwargs.get("id") if isinstance(kwargs.get("id"), int) else None,
        title=str(kwargs.get("title", "Тест")),
        author=str(kwargs.get("author", "")),
        topics=str(kwargs.get("topics", "")),
        publisher=str(kwargs.get("publisher", "")),
        link=str(kwargs.get("link", "")),
        livelib_url=str(kwargs.get("livelib_url", "")),
        location=str(kwargs.get("location", "")),
        post_links=str(kwargs.get("post_links", "")),
        isbn=str(kwargs.get("isbn", "")),
        user_data=list(kwargs.get("user_data", [])),
    )


@pytest.fixture
def test_db(tmp_path, monkeypatch):
    """Creates temporary library/users DBs with demo-like data."""
    db_path = tmp_path / "library.db"
    users_db_path = tmp_path / "users.db"
    monkeypatch.setattr(config, "DB_PATH", db_path)
    monkeypatch.setattr(config, "USERS_DB_PATH", users_db_path)
    monkeypatch.setattr(config, "EXAMPLE_XLSX_PATH", tmp_path / "example_library.xlsx")
    monkeypatch.setattr(config, "ADMIN_USERNAME", "")
    library_db._state["db_ready"] = False
    users_sqlite._state["db_ready"] = False

    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA foreign_keys = ON")
    create_schema(conn)

    conn.execute(
        "INSERT INTO users (slug, display_name, sort_order, is_active) VALUES ('maksim', 'Максим', 1, 1)",
    )
    conn.execute(
        "INSERT INTO users (slug, display_name, sort_order, is_active) VALUES ('anna', 'Анна', 2, 1)",
    )
    conn.execute(
        """
        INSERT INTO books (author, title, publisher, topics, location, isbn)
        VALUES ('Рик Дюффер', 'Спиноза и попкорн', 'МИФ', 'философия', 'дома', '9785001695882')
        """,
    )
    conn.execute(
        """
        INSERT INTO books (author, title, publisher, topics, location, isbn)
        VALUES ('Филипп Гузенюк', 'Счастье в деятельности', 'МИФ', 'продуктивность', 'полка', '9785001955580')
        """,
    )
    conn.execute(
        """
        INSERT INTO books (author, title, publisher, isbn)
        VALUES ('Гибсон Линдси К.', 'Взрослые дети эмоционально незрелых родителей',
        'Издательство Елены Терещенковой', '9785604012000')
        """,
    )
    conn.execute(
        """
        INSERT INTO user_book_data (user_id, book_id, status, rating, comment)
        VALUES (1, 1, 'прочитана', '5', 'сильная книга')
        """,
    )
    conn.execute(
        """
        INSERT INTO user_book_data (user_id, book_id, status)
        VALUES (2, 1, 'в процессе')
        """,
    )
    conn.commit()
    conn.close()

    users_conn = sqlite3.connect(users_db_path)
    create_users_schema(users_conn)
    users_conn.execute(
        "UPDATE bot_admin SET telegram_username = 'tester', telegram_user_id = 123 WHERE id = 1",
    )
    users_conn.commit()
    users_conn.close()
    return db_path
