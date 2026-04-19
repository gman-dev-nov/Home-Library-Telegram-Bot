"""Tests for Telegram UI helpers."""

from telegram import InlineKeyboardMarkup

from home_library.interfaces.telegram import formatters as ui
from home_library.interfaces.telegram.keyboards import edit_keyboard
from tests.conftest import make_book, make_user_book_data


def test_format_book_minimal() -> None:
    """Checks minimal book formatting."""
    text = ui.format_book(make_book(title="Тест", user_data=[]))
    assert "📖 <b>Тест</b>" in text


def test_format_book_full() -> None:
    """Checks full book formatting."""
    text = ui.format_book(
        make_book(
            title="Книга",
            author="Автор",
            topics="тема",
            publisher="Издательство",
            location="дома",
            user_data=[
                make_user_book_data(
                    display_name="Максим",
                    status="прочитана",
                    rating="5",
                    comment="супер",
                ),
                make_user_book_data(display_name="Анна"),
            ],
            link="https://example.com",
            livelib_url="https://livelib.ru/book/123",
            post_links="https://t.me/post",
        ),
    )
    assert "👤 Максим: прочитана (5)" in text
    assert "LiveLib" in text


def test_edit_keyboard_returns_markup(test_db) -> None:
    """Checks edit keyboard shape."""
    keyboard = edit_keyboard(42)
    assert isinstance(keyboard, InlineKeyboardMarkup)
