"""Tests for init_db module."""

import sqlite3
from shutil import copyfile

from openpyxl import Workbook

import init_db


def test_create_schema_creates_expected_tables(tmp_path) -> None:
    """Checks schema creation for the working database."""
    db_path = tmp_path / "schema.db"
    conn = sqlite3.connect(db_path)
    init_db.create_schema(conn)

    tables = {
        row[0]
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'",
        ).fetchall()
    }
    conn.close()

    assert {"books", "users", "user_book_data"}.issubset(tables)


def test_load_raw_source_reads_example_workbook() -> None:
    """Checks that demo workbook can be parsed."""
    raw_source = init_db.load_raw_source()
    assert raw_source.users
    assert raw_source.books
    assert raw_source.user_book_data


def test_load_raw_source_builds_entities_from_single_sheet(tmp_path) -> None:
    """Checks wide-format rows with user columns per book."""
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Books"
    sheet.append(
        [
            "id",
            "author",
            "title",
            "topics",
            "publisher",
            "link",
            "livelib_url",
            "location",
            "post_links",
            "isbn",
            "статус Анна",
            "оценка Анна",
            "комментарий Анна",
            "status_max",
            "rating_max",
            "comment_max",
        ],
    )
    sheet.append(
        [
            1,
            "Рик Дюффер",
            "Спиноза и попкорн",
            "философия",
            "МИФ",
            "",
            "",
            "дома",
            "",
            "9785001695882",
            "прочитана",
            "5",
            "сильная книга",
            "в процессе",
            "",
            "",
        ],
    )
    sheet.append(
        [
            2,
            "Филипп Гузенюк",
            "Счастье в деятельности",
            "продуктивность",
            "МИФ",
            "",
            "",
            "полка",
            "",
            "9785001955580",
            "",
            "",
            "",
            "",
            "",
            "",
            "",
            "",
        ],
    )

    raw_source_path = tmp_path / "single-sheet.xlsx"
    workbook.save(raw_source_path)

    raw_source = init_db.load_raw_source(raw_source_path)

    assert [user.display_name for user in raw_source.users] == ["Анна", "Макс"]
    assert [book.title for book in raw_source.books] == [
        "Спиноза и попкорн",
        "Счастье в деятельности",
    ]
    assert [(row.user_id, row.book_id, row.status, row.rating) for row in raw_source.user_book_data] == [
        (1, 1, "прочитана", "5"),
        (2, 1, "в процессе", ""),
    ]


def test_init_creates_empty_db_for_unmodified_demo_workbook(tmp_path) -> None:
    """Checks that unchanged demo workbook creates an empty working database."""
    raw_source_path = tmp_path / "example_library.xlsx"
    copyfile(init_db.RAW_SOURCE_XLSX, raw_source_path)

    db_path = tmp_path / "library.db"
    init_db.init(db_path, raw_source_path)

    conn = sqlite3.connect(db_path)
    books_count = conn.execute("SELECT COUNT(*) FROM books").fetchone()[0]
    users_count = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    user_book_data_count = conn.execute("SELECT COUNT(*) FROM user_book_data").fetchone()[0]
    conn.close()

    assert books_count == 0
    assert users_count == 0
    assert user_book_data_count == 0


def test_init_populates_db_for_modified_workbook(tmp_path) -> None:
    """Checks that custom workbook still populates the database."""
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Books"
    sheet.append(
        [
            "id",
            "author",
            "title",
            "topics",
            "publisher",
            "link",
            "livelib_url",
            "location",
            "post_links",
            "isbn",
            "статус Анна",
            "оценка Анна",
            "комментарий Анна",
        ],
    )
    sheet.append(
        [
            1,
            "Рик Дюффер",
            "Спиноза и попкорн",
            "философия",
            "МИФ",
            "",
            "",
            "дома",
            "",
            "9785001695882",
            "прочитана",
            "5",
            "сильная книга",
        ],
    )

    raw_source_path = tmp_path / "custom.xlsx"
    workbook.save(raw_source_path)

    db_path = tmp_path / "library.db"
    init_db.init(db_path, raw_source_path)

    conn = sqlite3.connect(db_path)
    books_count = conn.execute("SELECT COUNT(*) FROM books").fetchone()[0]
    users_count = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    user_book_data_count = conn.execute("SELECT COUNT(*) FROM user_book_data").fetchone()[0]
    conn.close()

    assert books_count == 1
    assert users_count == 1
    assert user_book_data_count == 1
