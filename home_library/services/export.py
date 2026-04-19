"""Library export use cases.

Готовит экспорт каталога библиотеки в несколько форматов:
JSON, XLSX, CSV, YAML и SQLite DB.
"""

from __future__ import annotations

import csv
import json
import os
import sqlite3
import tempfile
from dataclasses import dataclass
from io import BytesIO, StringIO
from pathlib import Path
from typing import TYPE_CHECKING

import yaml  # type: ignore[import-untyped]
from openpyxl import Workbook

from home_library import config
from home_library.storage.sqlite import ensure_working_db, get_all_books, get_users

if TYPE_CHECKING:
    from home_library.domain.models import BookRecord, UserRecord

SUPPORTED_EXPORT_FORMATS = ("json", "xlsx", "csv", "yaml", "db")
BOOK_EXPORT_COLUMNS = (
    "id",
    "title",
    "author",
    "topics",
    "publisher",
    "link",
    "livelib_url",
    "location",
    "post_links",
    "isbn",
)


@dataclass(slots=True)
class ExportFile:
    """Файл экспорта, готовый к отправке пользователю."""

    filename: str
    content: bytes
    mime_type: str


@dataclass(slots=True)
class LibraryExportData:
    """Нормализованные данные каталога для сериализации."""

    users: list[UserRecord]
    books: list[BookRecord]


def export_library(export_format: str) -> ExportFile:
    """Экспортирует библиотеку в указанный формат.

    Args:
        export_format: Один из форматов ``json``, ``xlsx``, ``csv``, ``yaml``, ``db``.

    Returns:
        Объект ``ExportFile`` с именем файла и байтами содержимого.

    Raises:
        ValueError: Если формат не поддерживается.
    """
    normalized_format = export_format.strip().lower().lstrip(".")
    if normalized_format == "yml":
        normalized_format = "yaml"
    if normalized_format not in SUPPORTED_EXPORT_FORMATS:
        supported_formats = ", ".join(SUPPORTED_EXPORT_FORMATS)
        msg = f"Неподдерживаемый формат экспорта: {export_format!r}. Поддерживаются: {supported_formats}."
        raise ValueError(msg)

    if normalized_format == "db":
        ensure_working_db()
        return _export_db()

    data = _get_library_export_data()
    if normalized_format == "json":
        return _export_json(data)
    if normalized_format == "csv":
        return _export_csv(data)
    if normalized_format == "xlsx":
        return _export_xlsx(data)
    return _export_yaml(data)


def _get_library_export_data() -> LibraryExportData:
    """Собирает полные данные каталога для экспорта."""
    return LibraryExportData(users=get_users(), books=get_all_books())


def _get_payload(data: LibraryExportData) -> dict[str, object]:
    """Готовит общий словарь для JSON/YAML-экспорта."""
    return {
        "users": [user.model_dump() for user in data.users],
        "books": [book.model_dump() for book in data.books],
    }


def _get_tabular_rows(data: LibraryExportData) -> tuple[list[str], list[list[str | int | None]]]:
    """Строит плоское табличное представление каталога."""
    headers = list(BOOK_EXPORT_COLUMNS)
    for user in data.users:
        headers.extend(
            [
                f"статус {user.display_name}",
                f"оценка {user.display_name}",
                f"комментарий {user.display_name}",
            ],
        )

    rows: list[list[str | int | None]] = []
    for book in data.books:
        user_data_by_id = {item.user_id: item for item in book.user_data}
        row: list[str | int | None] = [getattr(book, column) for column in BOOK_EXPORT_COLUMNS]
        for user in data.users:
            user_data = user_data_by_id.get(user.id)
            row.extend(
                [
                    user_data.status if user_data else "",
                    user_data.rating if user_data else "",
                    user_data.comment if user_data else "",
                ],
            )
        rows.append(row)
    return headers, rows


def _export_json(data: LibraryExportData) -> ExportFile:
    """Сериализует каталог в JSON."""
    content = json.dumps(_get_payload(data), ensure_ascii=False, indent=2).encode("utf-8")
    return ExportFile(
        filename="library_export.json",
        content=content,
        mime_type="application/json",
    )


def _export_yaml(data: LibraryExportData) -> ExportFile:
    """Сериализует каталог в YAML."""
    content = yaml.safe_dump(
        _get_payload(data),
        allow_unicode=True,
        sort_keys=False,
    ).encode("utf-8")
    return ExportFile(
        filename="library_export.yaml",
        content=content,
        mime_type="application/yaml",
    )


def _export_csv(data: LibraryExportData) -> ExportFile:
    """Сериализует каталог в CSV."""
    headers, rows = _get_tabular_rows(data)
    buffer = StringIO()
    writer = csv.writer(buffer)
    writer.writerow(headers)
    writer.writerows(rows)
    return ExportFile(
        filename="library_export.csv",
        content=buffer.getvalue().encode("utf-8"),
        mime_type="text/csv",
    )


def _export_xlsx(data: LibraryExportData) -> ExportFile:
    """Сериализует каталог в XLSX."""
    headers, rows = _get_tabular_rows(data)
    workbook = Workbook()
    sheet = workbook.active
    if sheet is None:
        msg = "openpyxl не создал активный лист для экспорта."
        raise RuntimeError(msg)
    sheet.title = "library"
    sheet.append(headers)
    for row in rows:
        sheet.append(row)

    buffer = BytesIO()
    workbook.save(buffer)
    return ExportFile(
        filename="library_export.xlsx",
        content=buffer.getvalue(),
        mime_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


def _export_db() -> ExportFile:
    """Атомарно копирует library.db через SQLite backup API."""
    source = sqlite3.connect(config.DB_PATH)
    try:
        fd, tmp_path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        try:
            dest = sqlite3.connect(tmp_path)
            try:
                source.backup(dest)
            finally:
                dest.close()
            content = Path(tmp_path).read_bytes()
        finally:
            Path(tmp_path).unlink(missing_ok=True)
    finally:
        source.close()

    return ExportFile(
        filename="library_export.db",
        content=content,
        mime_type="application/x-sqlite3",
    )
