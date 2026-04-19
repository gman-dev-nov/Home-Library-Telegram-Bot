"""Create the local working database from the committed demo Excel raw source.

Скрипт читает ``example_library.xlsx`` как raw source, валидирует данные через
Pydantic-модели и создаёт рабочую SQLite-базу ``library.db``.

Запуск напрямую::

    python init_db.py
"""

import logging
import re
import sqlite3
from dataclasses import dataclass
from enum import Enum
from hashlib import sha256
from pathlib import Path
from typing import TYPE_CHECKING, Any, Self

from openpyxl import load_workbook
from pydantic import BaseModel, ConfigDict, model_validator

from home_library.storage.schema import create_schema
from home_library.storage.sqlite import slugify

if TYPE_CHECKING:
    from openpyxl.worksheet.worksheet import Worksheet
else:
    Worksheet = Any


class BookColumn(Enum):
    """Поддерживаемые общие колонки книги в raw source."""

    id = "id"
    author = "author"
    title = "title"
    topics = "topics"
    publisher = "publisher"
    link = "link"
    livelib_url = "livelib_url"
    location = "location"
    post_links = "post_links"
    isbn = "isbn"


class UserColumnPrefix(Enum):
    """Поддерживаемые префиксы пользовательских колонок в raw source."""

    status = "status"
    rating = "rating"
    comment = "comment"
    status_ru = "статус"
    rating_ru = "оценка"
    comment_ru = "комментарий"

    @property
    def field_name(self) -> str:
        """Возвращает canonical field name для user_book_data."""
        match self:
            case UserColumnPrefix.status | UserColumnPrefix.status_ru:
                return "status"
            case UserColumnPrefix.rating | UserColumnPrefix.rating_ru:
                return "rating"
            case UserColumnPrefix.comment | UserColumnPrefix.comment_ru:
                return "comment"


BOOK_COLUMN_NAMES = tuple(column.value for column in BookColumn)
USER_COLUMN_PREFIXES = tuple(prefix.value for prefix in UserColumnPrefix)
USER_NAME_ALIASES = {
    "anna": "Анна",
    "max": "Макс",
}
USER_COLUMN_PATTERN = re.compile(
    rf"^({'|'.join(re.escape(prefix) for prefix in USER_COLUMN_PREFIXES)})[ _]+(.+)$",
    re.IGNORECASE,
)

logger = logging.getLogger(__name__)

BASE_DIR = Path(__file__).resolve().parent
RAW_SOURCE_XLSX = BASE_DIR / "example_library.xlsx"
TARGET_DB = BASE_DIR / "library.db"
DEFAULT_RAW_SOURCE_SHA256 = "4b26e35c2a6d6803cc18b03b9ac061aec340e7ad77b1a3ffd74abacae20c5bef"


# ---------------------------------------------------------------------------
# Базовый класс моделей raw source
# ---------------------------------------------------------------------------


class SheetRowModel(BaseModel):
    """Базовая Pydantic-модель для строк Excel-листа.

    Содержит общий ``model_validator``, который приводит «сырые» значения
    ячеек Excel к типам, ожидаемым дочерними моделями. Это заменяет
    внешнюю функцию ``_normalize_cell`` — нормализация происходит внутри
    самой модели перед обычной Pydantic-валидацией полей.

    Правила нормализации:
    * ``None`` → ``""`` (пустая строка);
    * ``bool`` → ``int`` (True → 1, False → 0);
    * ``float`` с нулевой дробной частью → ``int`` (Excel хранит числа как float);
    * всё остальное → ``str``.

    Example::

        >>> class DemoRawSource(SheetRowModel):
        ...     id: int
        ...     name: str
        >>> DemoRawSource.model_validate({"id": 3.0, "name": None})
        DemoRawSource(id=3, name='')
    """

    model_config = ConfigDict(extra="forbid")

    @model_validator(mode="before")
    @classmethod
    def normalize_cell_values(cls, data: object) -> object:
        """Нормализует значения ячеек Excel перед валидацией полей.

        Вызывается Pydantic автоматически в режиме ``mode='before'``,
        т.е. до приведения типов отдельных полей.

        Args:
            data: Словарь ``{имя_колонки: значение_ячейки}``.

        Returns:
            Словарь с нормализованными значениями.

        Example::

            >>> SheetRowModel.normalize_cell_values(
            ...     {"id": 5.0, "name": None, "active": True}
            ... )
            {'id': 5, 'name': '', 'active': 1}
        """
        if not isinstance(data, dict):
            return data

        normalized: dict[str, object] = {}
        for key, value in data.items():
            # None → пустая строка (Excel оставляет незаполненные ячейки как None)
            if value is None:
                normalized[key] = ""
            # bool проверяем ДО int, т.к. bool — подкласс int в Python
            elif isinstance(value, bool):
                normalized[key] = int(value)
            # Целое число — оставляем как есть
            elif isinstance(value, int):
                normalized[key] = value
            # Excel хранит все числа как float; если дробная часть нулевая — int
            elif isinstance(value, float) and value.is_integer():
                normalized[key] = int(value)
            # Всё остальное приводим к строке
            else:
                normalized[key] = str(value)
        return normalized


class UserRawSource(SheetRowModel):
    """Запись пользователя в raw source-файле.

    Example::

        >>> UserRawSource.model_validate({
        ...     "id": 1.0, "slug": "ivan", "display_name": "Иван",
        ...     "sort_order": 1.0, "is_active": True,
        ... })
        UserRawSource(id=1, slug='ivan', display_name='Иван', sort_order=1, is_active=1)
    """

    id: int
    slug: str
    display_name: str
    sort_order: int
    is_active: int


class BookRawSource(SheetRowModel):
    """Запись книги в raw source-файле.

    Example::

        >>> BookRawSource.model_validate({
        ...     "id": 42.0, "author": "Толстой", "title": "Война и мир",
        ...     "topics": "", "publisher": "АСТ", "link": "",
        ...     "livelib_url": "", "location": "дома",
        ...     "post_links": "", "isbn": "9785171234567",
        ... })
        BookRawSource(id=42, author='Толстой', title='Война и мир', ...)
    """

    id: int
    author: str
    title: str
    topics: str
    publisher: str
    link: str
    livelib_url: str
    location: str
    post_links: str
    isbn: str


class UserBookDataRawSource(SheetRowModel):
    """Пользовательские данные по книге в raw source-файле.

    Example::

        >>> UserBookDataRawSource.model_validate({
        ...     "user_id": 1, "book_id": 42,
        ...     "status": "прочитана", "rating": "5", "comment": "Шедевр",
        ... })
        UserBookDataRawSource(user_id=1, book_id=42, status='прочитана', ...)
    """

    user_id: int
    book_id: int
    status: str
    rating: str
    comment: str


@dataclass(slots=True)
class UserColumnSpec:
    """Описание пользовательской колонки в raw source Excel."""

    header: str
    field_name: str
    display_name: str


class LibraryRawSource(BaseModel):
    """Полный raw source библиотеки, собранный из одного Excel-листа.

    Создаётся из workbook через фабричный метод ``from_workbook``.
    """

    model_config = ConfigDict(extra="forbid")

    users: list[UserRawSource]
    books: list[BookRawSource]
    user_book_data: list[UserBookDataRawSource]

    @classmethod
    def from_workbook(cls, raw_source_path: Path) -> Self:
        """Загружает и валидирует raw source из Excel workbook.

        Читает первый лист workbook как единый источник данных: одна строка
        соответствует одной книге, а пользовательские поля задаются отдельными
        колонками вида ``статус Анна`` или ``status_max``.

        Args:
            raw_source_path: Путь к raw source XLSX.

        Returns:
            Полностью валидированный raw source.

        Raises:
            FileNotFoundError: Если raw source-файл не существует по указанному пути.
            pydantic.ValidationError: Если данные строки не проходят валидацию
                (например, отсутствует обязательное поле или неверный тип).
            ValueError: Если повторяющиеся строки конфликтуют между собой
                или пользовательские поля заполнены не полностью.

        Example::

            >>> raw_source = LibraryRawSource.from_workbook(
            ...     Path("example_library.xlsx")
            ... )
            >>> len(raw_source.books)
            42
        """
        if not raw_source_path.exists():
            msg = (
                f"Raw source-файл не найден: {raw_source_path}. "
                f"Убедитесь, что файл example_library.xlsx лежит в корне проекта."
            )
            raise FileNotFoundError(msg)

        logger.info("Открываю raw source-файл: %s", raw_source_path)
        workbook = load_workbook(raw_source_path, read_only=True, data_only=True)

        try:
            sheet = workbook.worksheets[0]
            row_raw_sources = _sheet_rows(sheet)

            logger.info(
                "Прочитано строк на листе %s: %d",
                sheet.title,
                len(row_raw_sources),
            )

            built = _build_library_raw_source(row_raw_sources)
            return cls(users=built.users, books=built.books, user_book_data=built.user_book_data)
        finally:
            workbook.close()


def _build_library_raw_source(rows: list[dict[str, object]]) -> LibraryRawSource:
    """Собирает книги и пользовательские данные из wide-format raw source."""
    if not rows:
        return LibraryRawSource(users=[], books=[], user_book_data=[])

    user_column_specs = _extract_user_column_specs(list(rows[0]))
    books_by_id: dict[int, BookRawSource] = {}
    users_by_display_name: dict[str, UserRawSource] = {}
    user_book_data_by_key: dict[tuple[int, int], UserBookDataRawSource] = {}
    used_slugs: set[str] = set()

    for user_id, display_name in enumerate(
        _ordered_user_names(user_column_specs),
        start=1,
    ):
        slug = _make_user_slug(display_name, used_slugs)
        used_slugs.add(slug)
        users_by_display_name[display_name] = UserRawSource(
            id=user_id,
            slug=slug,
            display_name=display_name,
            sort_order=user_id,
            is_active=1,
        )

    for row in rows:
        book_row = {column_name: row.get(column_name, "") for column_name in BOOK_COLUMN_NAMES}
        book_raw_source = BookRawSource.model_validate(book_row)
        _put_unique_record(
            existing_records=books_by_id,
            record_id=book_raw_source.id,
            record=book_raw_source,
            record_name="книги",
        )

        for spec in user_column_specs:
            user = users_by_display_name[spec.display_name]
            existing = user_book_data_by_key.get((user.id, book_raw_source.id))
            if existing is None:
                existing = UserBookDataRawSource(
                    user_id=user.id,
                    book_id=book_raw_source.id,
                    status="",
                    rating="",
                    comment="",
                )
                user_book_data_by_key[(user.id, book_raw_source.id)] = existing

            value = row.get(spec.header, "")
            if value in ("", None):
                continue
            setattr(existing, spec.field_name, str(value))

    return LibraryRawSource(
        users=list(users_by_display_name.values()),
        books=list(books_by_id.values()),
        user_book_data=[row for row in user_book_data_by_key.values() if row.status or row.rating or row.comment],
    )


def _extract_user_column_specs(headers: list[str]) -> list[UserColumnSpec]:
    """Разбирает пользовательские колонки из заголовков Excel."""
    specs: list[UserColumnSpec] = []
    missing_book_columns = [name for name in BOOK_COLUMN_NAMES if name not in headers]
    if missing_book_columns:
        msg = f"В raw source отсутствуют обязательные колонки книги: {missing_book_columns}."
        raise ValueError(msg)

    for header in headers:
        if header in BOOK_COLUMN_NAMES:
            continue

        match = USER_COLUMN_PATTERN.match(header.strip())
        if match is None:
            msg = (
                f"Неизвестная колонка raw source: {header!r}. "
                "Ожидаются общие поля книги или колонки вида "
                "'статус Анна' / 'оценка Макс' / 'comment_anna'."
            )
            raise ValueError(msg)

        prefix = UserColumnPrefix(match.group(1).lower())
        raw_user_name = _normalize_user_name(match.group(2))
        specs.append(
            UserColumnSpec(
                header=header,
                field_name=prefix.field_name,
                display_name=raw_user_name,
            ),
        )

    return specs


def _ordered_user_names(specs: list[UserColumnSpec]) -> list[str]:
    """Возвращает имена пользователей в порядке первого появления колонок."""
    names: list[str] = []
    for spec in specs:
        if spec.display_name not in names:
            names.append(spec.display_name)
    return names


def _normalize_user_name(raw_user_name: str) -> str:
    """Нормализует имя пользователя из заголовка колонки."""
    normalized = " ".join(raw_user_name.replace("_", " ").split())
    alias = USER_NAME_ALIASES.get(normalized.casefold())
    return alias or normalized


def _make_user_slug(display_name: str, used_slugs: set[str]) -> str:
    """Строит уникальный slug пользователя для raw source импорта."""
    base_slug = slugify(display_name)
    slug = base_slug
    index = 2
    while slug in used_slugs:
        slug = f"{base_slug}-{index}"
        index += 1
    return slug


def _put_unique_record[RecordKeyT, RecordModelT: BaseModel](
    *,
    existing_records: dict[RecordKeyT, RecordModelT],
    record_id: RecordKeyT,
    record: RecordModelT,
    record_name: str,
) -> None:
    """Сохраняет запись по ключу и проверяет конфликты дублей."""
    existing = existing_records.get(record_id)
    if existing is None:
        existing_records[record_id] = record
        return

    if existing.model_dump() != record.model_dump():
        msg = (
            f"Найдены конфликтующие дубли для {record_name} с ключом {record_id!r}. "
            "Повторяющиеся строки в raw source должны содержать одинаковые данные."
        )
        raise ValueError(msg)


# ---------------------------------------------------------------------------
# Вспомогательные функции чтения Excel
# ---------------------------------------------------------------------------


def _sheet_rows(sheet: Worksheet) -> list[dict[str, object]]:
    """Читает лист Excel и возвращает список словарей по заголовкам колонок.

    Первая строка листа считается заголовком — из неё берутся ключи
    словарей. Пустые строки (все ячейки ``None``) пропускаются.
    Колонки с пустым заголовком игнорируются.

    Args:
        sheet: Лист openpyxl workbook.

    Returns:
        Список словарей вида ``[{"id": 1.0, "name": "Иван"}, ...]``.
        Пустой список, если лист не содержит строк.

    Raises:
        ValueError: Если лист не содержит заголовков (полностью пустой).

    Example::

        Допустим, лист ``library`` содержит:

        +---------+---------+----------------+
        | book_id | author  | title          |
        +=========+=========+================+
        | 1       | Толстой | Война и мир    |
        +---------+---------+----------------+
        | 2       | Чехов   | Вишнёвый сад   |
        +---------+---------+----------------+

        >>> rows = _sheet_rows(workbook["library"])
        >>> rows[0]
        {"book_id": 1.0, "author": "Толстой", "title": "Война и мир"}
        >>> rows[1]
        {"book_id": 2.0, "author": "Чехов", "title": "Вишнёвый сад"}
    """
    # Считываем все строки разом — для raw source-файлов это допустимо по памяти
    all_rows = list(sheet.iter_rows(values_only=True))

    if not all_rows:
        return []

    # Первая строка — заголовки колонок
    raw_headers = all_rows[0]
    headers = [str(cell) if cell is not None else "" for cell in raw_headers]

    result: list[dict[str, object]] = []
    for _row_index, row in enumerate(all_rows[1:], start=2):
        # Пропускаем полностью пустые строки
        if row is None or all(cell is None for cell in row):
            continue

        # Собираем словарь, игнорируя колонки без заголовка
        row_dict = {
            header: value
            for header, value in zip(headers, row, strict=False)
            if header  # пустой заголовок — служебная колонка, пропускаем
        }
        result.append(row_dict)

    return result


# ---------------------------------------------------------------------------
# Создание и заполнение SQLite
# ---------------------------------------------------------------------------


def load_raw_source(raw_source_path: Path = RAW_SOURCE_XLSX) -> LibraryRawSource:
    """Загружает demo raw source из Excel-файла.

    Args:
        raw_source_path: Путь к raw source XLSX.

    Returns:
        Загруженный и валидированный raw source.

    Raises:
        FileNotFoundError: Если файл не найден.
        pydantic.ValidationError: Если данные не прошли валидацию.
    """
    return LibraryRawSource.from_workbook(raw_source_path)


def is_default_demo_raw_source(raw_source_path: Path) -> bool:
    """Проверяет, что Excel-файл совпадает с закоммиченным demo workbook."""
    file_hash = sha256(raw_source_path.read_bytes()).hexdigest()
    return file_hash == DEFAULT_RAW_SOURCE_SHA256


def populate_raw_source_data(
    conn: sqlite3.Connection,
    raw_source: LibraryRawSource,
) -> None:
    """Заполняет SQLite-базу демонстрационными данными из raw source.

    Args:
        conn: Открытое соединение с SQLite.
        raw_source: Загруженный и валидированный raw source.

    Raises:
        sqlite3.IntegrityError: Если данные нарушают ограничения
            (дублирующиеся ключи, нарушение foreign key и т.д.).
    """
    logger.info(
        "Заполняю базу: %d пользователей, %d книг, %d записей user_book_data",
        len(raw_source.users),
        len(raw_source.books),
        len(raw_source.user_book_data),
    )

    conn.executemany(
        """
        INSERT INTO users (id, slug, display_name, sort_order, is_active)
        VALUES (:id, :slug, :display_name, :sort_order, :is_active)
        """,
        [row.model_dump() for row in raw_source.users],
    )
    conn.executemany(
        """
        INSERT INTO books (
            id, author, title, topics, publisher,
            link, livelib_url, location, post_links, isbn
        )
        VALUES (
            :id, :author, :title, :topics, :publisher,
            :link, :livelib_url, :location, :post_links, :isbn
        )
        """,
        [row.model_dump() for row in raw_source.books],
    )
    conn.executemany(
        """
        INSERT INTO user_book_data (user_id, book_id, status, rating, comment)
        VALUES (:user_id, :book_id, :status, :rating, :comment)
        """,
        [row.model_dump() for row in raw_source.user_book_data],
    )
    conn.commit()


def init(target_db: Path = TARGET_DB, raw_source_path: Path = RAW_SOURCE_XLSX) -> None:
    """Создаёт локальную рабочую БД из demo Excel raw source.

    Если файл базы уже существует — он будет удалён и пересоздан.

    Args:
        target_db: Путь, куда записать SQLite-базу.
        raw_source_path: Путь к Excel raw source-файлу.

    Raises:
        FileNotFoundError: Если raw source-файл не найден.
        pydantic.ValidationError: Если данные raw source не прошли валидацию.
        sqlite3.Error: Если произошла ошибка при работе с SQLite.

    Example::

        >>> from pathlib import Path
        >>> init(Path("/tmp/test.db"), Path("example_library.xlsx"))
    """
    logger.info(
        "Инициализация БД: raw_source=%s → target=%s",
        raw_source_path,
        target_db,
    )

    should_create_empty_db = is_default_demo_raw_source(raw_source_path)
    raw_source = (
        LibraryRawSource(users=[], books=[], user_book_data=[])
        if should_create_empty_db
        else load_raw_source(raw_source_path)
    )

    if target_db.exists():
        logger.info("Удаляю существующую БД: %s", target_db)
        target_db.unlink()

    conn = sqlite3.connect(target_db)
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        create_schema(conn)
        if should_create_empty_db:
            conn.commit()
            logger.info(
                "Demo workbook не изменен, создаю пустую рабочую БД со схемой без стартовых книг",
            )
        else:
            populate_raw_source_data(conn, raw_source)
    except Exception:
        logger.exception(
            "Ошибка при создании БД %s из raw source %s",
            target_db,
            raw_source_path,
        )
        # Удаляем повреждённую БД, чтобы не оставлять «полусозданный» файл
        conn.close()
        if target_db.exists():
            target_db.unlink()
        raise
    finally:
        conn.close()

    logger.info(
        "База данных успешно создана: %s (%d пользователей, %d книг, %d записей user_book_data)",
        target_db,
        len(raw_source.users),
        len(raw_source.books),
        len(raw_source.user_book_data),
    )


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    init()
