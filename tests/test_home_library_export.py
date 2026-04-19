"""Tests for library export service."""

import json
import sqlite3
from io import BytesIO

import pytest
import yaml
from openpyxl import load_workbook

from home_library.services.export import export_library

EXPECTED_BOOK_COUNT = 3


class TestExportLibrary:
    def test_json_export_contains_books_and_users(self, test_db) -> None:
        export_file = export_library("json")

        payload = json.loads(export_file.content.decode("utf-8"))

        assert export_file.filename == "library_export.json"
        assert [user["display_name"] for user in payload["users"]] == ["Максим", "Анна"]
        assert "telegram_username" not in payload["users"][0]
        assert "telegram_user_id" not in payload["users"][0]
        assert payload["books"][0]["title"] == "Взрослые дети эмоционально незрелых родителей"
        assert payload["books"][1]["user_data"][0]["status"] == "прочитана"

    def test_csv_export_contains_user_columns(self, test_db) -> None:
        export_file = export_library("csv")

        lines = export_file.content.decode("utf-8").splitlines()

        assert export_file.filename == "library_export.csv"
        assert "статус Максим" in lines[0]
        assert "оценка Анна" in lines[0]
        assert "Спиноза и попкорн" in lines[2]
        assert "прочитана" in lines[2]

    def test_yaml_export_contains_same_structure(self, test_db) -> None:
        export_file = export_library("yaml")

        payload = yaml.safe_load(export_file.content.decode("utf-8"))
        titles = [book["title"] for book in payload["books"]]

        assert export_file.filename == "library_export.yaml"
        assert "Счастье в деятельности" in titles
        assert payload["users"][0]["slug"] == "maksim"

    def test_xlsx_export_contains_headers_and_rows(self, test_db) -> None:
        export_file = export_library("xlsx")

        workbook = load_workbook(BytesIO(export_file.content))
        sheet = workbook.active
        header = [cell.value for cell in sheet[1]]

        assert export_file.filename == "library_export.xlsx"
        assert sheet.title == "library"
        assert "статус Максим" in header
        assert sheet.cell(row=3, column=2).value == "Спиноза и попкорн"

    def test_db_export_returns_sqlite_file(self, test_db) -> None:
        export_file = export_library("db")

        assert export_file.filename == "library_export.db"
        assert export_file.content.startswith(b"SQLite format 3\x00")

        exported_db_path = test_db.parent / "exported.db"
        exported_db_path.write_bytes(export_file.content)
        conn = sqlite3.connect(exported_db_path)
        try:
            count = conn.execute("SELECT COUNT(*) FROM books").fetchone()[0]
            columns = {row[1] for row in conn.execute("PRAGMA table_info(users)").fetchall()}
        finally:
            conn.close()

        assert count == EXPECTED_BOOK_COUNT
        assert "telegram_username" not in columns
        assert "telegram_user_id" not in columns

    def test_export_rejects_unknown_format(self, test_db) -> None:
        with pytest.raises(ValueError, match="Неподдерживаемый формат"):
            export_library("xml")
