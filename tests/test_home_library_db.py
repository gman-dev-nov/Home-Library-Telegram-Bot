"""Tests for SQLite storage helpers."""

import sqlite3

import pytest

from home_library.storage import sqlite as db
from home_library.storage import users_sqlite as access_db
from tests.conftest import make_book

EXPECTED_USER_DATA_COUNT = 2
ADMIN_TELEGRAM_USER_ID = 777
ANNA_USER_ID = 2
ANNA_TELEGRAM_USER_ID = 555


class TestUsers:
    def test_get_users_returns_sorted_active_users(self, test_db):
        users = db.get_users()
        assert [user.display_name for user in users] == ["Максим", "Анна"]

    def test_add_member_creates_new_user(self, test_db):
        user = db.add_member("Ольга")
        assert user is not None
        assert user.display_name == "Ольга"

    def test_add_member_rejects_duplicate_name(self, test_db):
        assert db.add_member("максим") is None


class TestAccessControl:
    def test_set_admin_link_persists_value(self, test_db):
        access_db.set_admin_link("", None)
        assert access_db.get_admin_telegram_user_id() is None

        access_db.set_admin_link("owner", ADMIN_TELEGRAM_USER_ID)

        assert access_db.get_admin_telegram_user_id() == ADMIN_TELEGRAM_USER_ID

    def test_create_and_complete_pending_access_link(self, test_db):
        pending_link = access_db.upsert_pending_access_link(
            "@anna_family",
            created_by_admin_telegram_user_id=ADMIN_TELEGRAM_USER_ID,
        )

        assert pending_link.expected_telegram_username == "anna_family"

        linked_user = access_db.complete_pending_access_link(ANNA_TELEGRAM_USER_ID, "Anna_Family")

        assert linked_user is not None
        assert linked_user.telegram_user_id == ANNA_TELEGRAM_USER_ID
        assert linked_user.telegram_username == "anna_family"
        assert access_db.get_pending_access_links() == []

    def test_pending_access_rejects_existing_username(self, test_db):
        access_db.upsert_pending_access_link(
            "@anna_old",
            created_by_admin_telegram_user_id=ADMIN_TELEGRAM_USER_ID,
        )
        access_db.complete_pending_access_link(ANNA_TELEGRAM_USER_ID, "anna_old")

        with pytest.raises(ValueError, match="уже имеет доступ"):
            access_db.upsert_pending_access_link(
                "@anna_old",
                created_by_admin_telegram_user_id=ADMIN_TELEGRAM_USER_ID,
            )

    def test_delete_user_link_removes_existing_access(self, test_db):
        access_db.upsert_pending_access_link(
            "@anna_old",
            created_by_admin_telegram_user_id=ADMIN_TELEGRAM_USER_ID,
        )
        access_db.complete_pending_access_link(ANNA_TELEGRAM_USER_ID, "anna_old")

        assert access_db.delete_user_link("@anna_old") is True
        assert access_db.get_user_link_by_telegram_user_id(ANNA_TELEGRAM_USER_ID) is None

    def test_foreign_keys_are_enforced_for_user_book_data(self, test_db):
        conn = sqlite3.connect(test_db)
        conn.execute("PRAGMA foreign_keys = ON")

        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO user_book_data (user_id, book_id, status) VALUES (?, ?, ?)",
                (999, 999, "прочитана"),
            )

        conn.close()

    def test_delete_member_removes_user_and_related_user_book_data(self, test_db):
        user = db.delete_member("Анна")

        assert user is not None
        assert [item.display_name for item in db.get_users()] == ["Максим"]

        conn = sqlite3.connect(test_db)
        user_row = conn.execute("SELECT 1 FROM users WHERE id = ?", (ANNA_USER_ID,)).fetchone()
        data_row = conn.execute("SELECT 1 FROM user_book_data WHERE user_id = ?", (ANNA_USER_ID,)).fetchone()
        conn.close()

        assert user_row is None
        assert data_row is None


class TestSearchBooks:
    def test_search_by_title(self, test_db):
        results = db.search_books("Спиноза")
        assert len(results) == 1
        assert results[0].title == "Спиноза и попкорн"

    def test_search_by_author(self, test_db):
        results = db.search_books("Гузенюк")
        assert len(results) == 1
        assert results[0].author == "Филипп Гузенюк"


class TestBooks:
    def test_add_book_returns_id(self, test_db):
        book_id = db.add_book(make_book(author="Тест Автор", title="Тестовая книга"))
        assert isinstance(book_id, int)
        assert book_id > 0

    def test_add_book_default_location(self, test_db):
        book_id = db.add_book(make_book(author="Тест", title="Книга"))
        conn = sqlite3.connect(test_db)
        row = conn.execute(
            "SELECT location FROM books WHERE id = ?",
            (book_id,),
        ).fetchone()
        conn.close()
        assert row[0] == "дома"

    def test_get_book_by_id(self, test_db):
        result = db.get_book_by_id(1)
        assert result is not None
        assert result.title == "Спиноза и попкорн"
        assert len(result.user_data) == EXPECTED_USER_DATA_COUNT


class TestExistingBook:
    def test_find_by_isbn(self, test_db):
        result = db.find_existing_book("", "", isbn="9785604012000")
        assert result is not None
        assert result.author == "Гибсон Линдси К."

    def test_find_by_title_and_author(self, test_db):
        result = db.find_existing_book("Спиноза и попкорн", "Рик Дюффер")
        assert result is not None
        assert result.publisher == "МИФ"


class TestUpdateBookField:
    def test_update_status(self, test_db):
        db.update_book_field(1, "status", "в процессе", user_id=1)
        book = db.get_book_by_id(1)
        assert book.user_data[0].status == "в процессе"

    def test_update_rating(self, test_db):
        db.update_book_field(1, "rating", "4", user_id=2)
        book = db.get_book_by_id(1)
        assert book.user_data[1].rating == "4"

    def test_update_comment(self, test_db):
        db.update_book_field(1, "comment", "отличная книга!", user_id=2)
        book = db.get_book_by_id(1)
        assert book.user_data[1].comment == "отличная книга!"

    def test_update_location(self, test_db):
        db.update_book_field(1, "location", "у друзей")
        book = db.get_book_by_id(1)
        assert book.location == "у друзей"
