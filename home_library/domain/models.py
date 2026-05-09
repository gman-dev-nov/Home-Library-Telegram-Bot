"""Domain models for Home Library."""

from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict, Field


class SqliteRowModel(BaseModel):
    """Базовая модель с конвертацией из строки SQLite."""

    model_config = ConfigDict(extra="ignore")


class UserRecord(SqliteRowModel):
    """Строка пользователя из базы данных."""

    id: int
    slug: str
    display_name: str
    sort_order: int
    is_active: bool


class UserBookDataRecord(SqliteRowModel):
    """Пользовательские данные по книге."""

    user_id: int
    display_name: str
    sort_order: int
    status: str = ""
    rating: str = ""
    comment: str = ""


class BookRecord(SqliteRowModel):
    """Данные книги, используемые ботом."""

    title: str
    author: str = ""
    topics: str = ""
    publisher: str = ""
    link: str = ""
    livelib_url: str = ""
    location: str = ""
    post_links: str = ""
    isbn: str = ""
    id: int | None = None
    user_data: list[UserBookDataRecord] = Field(default_factory=list)
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)


@dataclass(slots=True)
class EditState:
    """Текущее состояние редактирования через inline-кнопки."""

    book_id: int
    field: str
    user_id: int | None = None


class PiterCharacteristic(BaseModel):
    """Характеристика книги из ответа Piter."""

    model_config = ConfigDict(extra="ignore")

    property_id: int
    title: str = ""


class PiterProduct(BaseModel):
    """Одна книга из ответа Piter."""

    model_config = ConfigDict(extra="ignore")

    title: str = ""
    url: str = ""
    characteristics: list[PiterCharacteristic] = []
