"""Tests for domain models."""

import sqlite3

from home_library.domain.access_models import UserTelegramLinkRecord
from home_library.domain.models import (
    BookRecord,
    GoogleBooksResponse,
    PiterProduct,
    UserRecord,
)

LINK_TELEGRAM_USER_ID = 123


def test_user_record_model_validate_from_sqlite_row_dict() -> None:
    """Checks SQLite row conversion to pydantic model."""
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        ("CREATE TABLE users (id INTEGER, slug TEXT, display_name TEXT, sort_order INTEGER, is_active INTEGER)"),
    )
    conn.execute("INSERT INTO users VALUES (?, ?, ?, ?, ?)", (1, "maksim", "Максим", 1, 1))
    row = conn.execute("SELECT * FROM users").fetchone()
    conn.close()

    assert row is not None
    user = UserRecord.model_validate(dict(row))
    assert user.display_name == "Максим"


def test_user_telegram_link_model_validate_from_sqlite_row_dict() -> None:
    """Checks SQLite row conversion for Telegram access model."""
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        "CREATE TABLE user_links (telegram_username TEXT, telegram_user_id INTEGER)",
    )
    conn.execute("INSERT INTO user_links VALUES (?, ?)", ("maks_home", LINK_TELEGRAM_USER_ID))
    row = conn.execute("SELECT * FROM user_links").fetchone()
    conn.close()

    assert row is not None
    link = UserTelegramLinkRecord.model_validate(dict(row))
    assert link.telegram_username == "maks_home"
    assert link.telegram_user_id == LINK_TELEGRAM_USER_ID


def test_book_record_model_validate_keeps_defaults_for_missing_fields() -> None:
    """Проверяет конвертацию SQLite row dict для книги."""
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        (
            "CREATE TABLE books ("
            "id INTEGER, title TEXT, author TEXT, topics TEXT, publisher TEXT, "
            "link TEXT, livelib_url TEXT, location TEXT, post_links TEXT, isbn TEXT)"
        ),
    )
    conn.execute(
        ("INSERT INTO books VALUES (1, 'Чистый код', 'Robert C. Martin', '', '', '', '', 'дома', '', '9780132350884')"),
    )
    row = conn.execute("SELECT id, title, author, isbn FROM books").fetchone()
    conn.close()

    assert row is not None
    book = BookRecord.model_validate(dict(row))
    assert book.id == 1
    assert book.title == "Чистый код"
    assert book.author == "Robert C. Martin"
    assert book.isbn == "9780132350884"
    assert book.location == ""
    assert book.user_data == []


def test_google_books_response_aliases() -> None:
    """Checks alias parsing for Google Books model."""
    response = GoogleBooksResponse.model_validate(
        {
            "totalItems": 1,
            "items": [{"volumeInfo": {"title": "Книга", "infoLink": "https://x"}}],
        },
    )
    assert response.total_items == 1
    assert response.items[0].volume_info.info_link == "https://x"


def test_piter_product_parses_characteristics() -> None:
    """Checks pydantic parsing of Piter product."""
    product = PiterProduct.model_validate(
        {
            "title": "Книга",
            "url": "/collection/product/123",
            "characteristics": [{"property_id": 1, "title": "Автор"}],
        },
    )
    assert product.characteristics[0].title == "Автор"
