"""Константы и конфигурация проекта Home Library."""

import os
import re
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Self, cast

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
ENV_PATH = BASE_DIR / ".env"
load_dotenv(ENV_PATH)
DB_PATH = BASE_DIR / "library.db"
USERS_DB_PATH = BASE_DIR / "users.db"
EXAMPLE_XLSX_PATH = BASE_DIR / "example_library.xlsx"
BOT_TOKEN = os.environ.get("LIBRARY_BOT_TOKEN", "")
ADMIN_USERNAME = os.environ.get("LIBRARY_BOT_ADMIN_USERNAME", "").strip().lstrip("@").lower()
_raw_admin_user_id = os.environ.get("LIBRARY_BOT_ADMIN_TELEGRAM_USER_ID", "").strip()
ADMIN_TELEGRAM_USER_ID: int | None = int(_raw_admin_user_id) if _raw_admin_user_id.isdigit() else None


GOOGLE_BOOKS_URL = "https://www.googleapis.com/books/v1/volumes"
RSL_RKP_BASE_URL = "https://search.rsl.ru"
RSL_RKP_BOOTSTRAP_PATH = "/"
RSL_RKP_AJAX_SEARCH_PATH = "/site/ajax-search?language=ru"
RSL_RKP_RECORD_URL_TEMPLATE = "https://search.rsl.ru/ru/record/{record_id}"
RSL_RKP_ENABLED_ENV = "RSL_RKP_ENABLED"
FLIBUSTA_OPDS_BASE_URL = "https://flibusta.is"
FLIBUSTA_OPDS_SEARCH_PATH = "/opds/search"
FLIBUSTA_ENABLED_ENV = "FLIBUSTA_ENABLED"
LABIRINT_SEARCH_URL = "https://www.labirint.ru/search/{isbn}/"
LABIRINT_HEADERS = {"User-Agent": "Mozilla/5.0"}
PITER_SEARCH_URL = "https://www.piter.com/search.json"
PITER_BOOK_URL = "https://www.piter.com{url}"
PITER_AUTHOR_PROPERTY_ID = 962916
PITER_TOPIC_PROPERTY_ID = 962917
SEARCH_LIMIT = 15
ISBN13_LENGTH = 13
ISBN10_LENGTH = 10
CONFIDENCE_THRESHOLD = 0.6


@dataclass(frozen=True)
class EditableFieldMeta:
    """Общие метаданные редактируемого поля."""

    label: str


class EditableFieldEnum(Enum):
    """Базовое перечисление редактируемых полей."""

    @property
    def meta(self) -> EditableFieldMeta:
        """Возвращает типизированные метаданные поля."""
        return cast("EditableFieldMeta", self.value)

    @property
    def field_name(self) -> str:
        """Возвращает имя поля, совпадающее с именем элемента enum."""
        return self.name

    @property
    def label(self) -> str:
        """Возвращает подпись поля для интерфейса."""
        return self.meta.label

    @classmethod
    def from_field_name(cls, name: str) -> Self | None:
        """Находит элемент перечисления по имени поля в БД."""
        return cls.__members__.get(name)


class BookEditableField(EditableFieldEnum):
    """Редактируемые поля, относящиеся непосредственно к книге."""

    location = EditableFieldMeta("Где книга")
    topics = EditableFieldMeta("Темы")

    @property
    def update_sql(self) -> str:
        """Возвращает SQL-запрос обновления поля книги."""
        return f"UPDATE books SET {self.field_name} = ? WHERE id = ?"


class UserEditableField(EditableFieldEnum):
    """Редактируемые пользовательские поля для пары user + book."""

    status = EditableFieldMeta("Статус")
    rating = EditableFieldMeta("Оценка")
    comment = EditableFieldMeta("Комментарий")

    @property
    def upsert_sql(self) -> str:
        """Возвращает SQL-запрос upsert пользовательского поля."""
        f = self.field_name
        return (
            f"INSERT INTO user_book_data (user_id, book_id, {f}) "
            f"VALUES (?, ?, ?) "
            f"ON CONFLICT(user_id, book_id) DO UPDATE SET {f} = excluded.{f}"
        )


TITLE_PREFIX_PATTERN = re.compile(r"^[A-Za-z][A-Za-z0-9.]*\.(?:com|ru|ua):\s*")
TITLE_SUFFIX_PATTERN = re.compile(r"\s*\.{2,}\s*$")
TITLE_HTML_PATTERN = re.compile(r"<[^>]+>")
CYRILLIC_PATTERN = re.compile(r"[а-яё]", re.IGNORECASE)
STRIP_CHARS = " " + "«»\"'…."
