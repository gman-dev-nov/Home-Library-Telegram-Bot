"""SQLite storage adapter for Home Library."""

import importlib
import logging
import re
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from typing import cast

from home_library import config
from home_library.config import BookEditableField, UserEditableField
from home_library.domain.models import (
    BookRecord,
    UserBookDataRecord,
    UserRecord,
)

logger = logging.getLogger(__name__)

_state: dict[str, bool] = {"db_ready": False}


def ensure_working_db() -> None:
    """Создаёт локальную рабочую БД из демо-базы, если она ещё не существует.

    Проверяет наличие ``library.db``. Если база отсутствует — создаёт её
    из ``example_library.xlsx`` через модуль ``init_db``.

    Raises:
        FileNotFoundError: Если ``example_library.xlsx`` не найден
            и создать БД невозможно.
    """
    if _state["db_ready"]:
        return
    if config.DB_PATH.exists():
        logger.info("Используется существующая БД: %s", config.DB_PATH)
        _state["db_ready"] = True
        return
    if not config.EXAMPLE_XLSX_PATH.exists():
        msg = (
            f"Демо-файл не найден: {config.EXAMPLE_XLSX_PATH}. "
            f"Положите example_library.xlsx в корень проекта ({config.BASE_DIR}) "
            f"и перезапустите приложение."
        )
        raise FileNotFoundError(msg)
    logger.info("Создаю рабочую БД из %s", config.EXAMPLE_XLSX_PATH)
    init_db = importlib.import_module("init_db")
    init_db.init(config.DB_PATH, config.EXAMPLE_XLSX_PATH)
    _state["db_ready"] = True
    logger.info("Рабочая БД успешно создана: %s", config.DB_PATH)


def get_conn() -> sqlite3.Connection:
    """Возвращает настроенное SQLite-соединение.

    Соединение использует ``sqlite3.Row`` для доступа к колонкам
    по имени и регистрирует кастомную функцию ``LOWER`` для корректной
    работы с кириллицей.

    Returns:
        Настроенное соединение SQLite.

    Example::

        >>> conn = get_conn()
        >>> row = conn.execute("SELECT * FROM books LIMIT 1").fetchone()
        >>> row["title"]
        'Война и мир'
    """
    ensure_working_db()
    conn = sqlite3.connect(config.DB_PATH)
    conn.execute("PRAGMA foreign_keys = ON")
    conn.row_factory = sqlite3.Row
    # Стандартный LOWER в SQLite не поддерживает кириллицу — переопределяем
    conn.create_function("LOWER", 1, lambda s: s.lower() if s else s)
    return conn


@contextmanager
def get_conn_cm(conn: sqlite3.Connection | None = None) -> Iterator[sqlite3.Connection]:
    """Контекстный менеджер для SQLite-соединения с гарантированным закрытием.

    Если ``conn`` передан — использует его без закрытия. Иначе — создаёт
    новое соединение и закрывает по выходу из контекста.
    """
    if conn is not None:
        yield conn
    else:
        new_conn = get_conn()
        try:
            yield new_conn
        finally:
            new_conn.close()


def slugify(display_name: str) -> str:
    """Преобразует имя пользователя в базовый URL-friendly slug (без проверки уникальности)."""
    return re.sub(r"[^\w]+", "-", display_name.casefold()).strip("-") or "user"


def make_slug(display_name: str, conn: sqlite3.Connection) -> str:
    """Генерирует уникальный URL-friendly slug для пользователя.

    Берёт ``display_name``, приводит к нижнему регистру, заменяет
    не-алфанумерные символы на дефис. При коллизии добавляет
    числовой суффикс (``-2``, ``-3`` и т.д.).

    Args:
        display_name: Отображаемое имя пользователя.
        conn: Открытое соединение с БД для проверки уникальности.

    Returns:
        Уникальный slug.

    Example::

        >>> make_slug("Иван Петров", conn)
        'иван-петров'
        >>> # Если 'иван-петров' уже занят:
        >>> make_slug("Иван Петров", conn)
        'иван-петров-2'
    """
    base = slugify(display_name)
    slug = base
    index = 2
    while conn.execute("SELECT 1 FROM users WHERE slug = ?", (slug,)).fetchone():
        slug = f"{base}-{index}"
        index += 1
    return slug


def _find_existing_book_row(
    conn: sqlite3.Connection,
    title: str,
    author: str,
    isbn: str = "",
) -> sqlite3.Row | None:
    """Ищет существующую строку книги в рамках текущего соединения."""
    row = None

    if isbn:
        row = conn.execute("SELECT * FROM books WHERE isbn = ?", (isbn,)).fetchone()

    if row is None:
        row = conn.execute(
            "SELECT * FROM books WHERE LOWER(title) = LOWER(?) AND LOWER(author) = LOWER(?)",
            (title, author),
        ).fetchone()

    return cast("sqlite3.Row | None", row)


def get_users(*, active_only: bool = True, conn: sqlite3.Connection | None = None) -> list[UserRecord]:
    """Возвращает список пользователей, отсортированный по ``sort_order``.

    Args:
        active_only: Если ``True`` — только активных (``is_active = 1``).
        conn: Необязательное соединение.

    Returns:
        Список ``UserRecord``.
    """
    with get_conn_cm(conn) as c:
        query = "SELECT * FROM users"
        if active_only:
            query += " WHERE is_active = 1"
        query += " ORDER BY sort_order, id"
        rows = c.execute(query).fetchall()
        return [UserRecord.model_validate(dict(row)) for row in rows]


def get_user_by_id(user_id: int) -> UserRecord | None:
    """Возвращает пользователя по идентификатору или ``None``."""
    with get_conn_cm() as conn:
        row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        return UserRecord.model_validate(dict(row)) if row else None


def add_member(display_name: str) -> UserRecord | None:
    """Создаёт нового активного пользователя библиотеки.

    Проверяет уникальность имени (case-insensitive). Если пользователь
    с таким именем уже существует — возвращает ``None``.

    Args:
        display_name: Отображаемое имя (лишние пробелы будут убраны).

    Returns:
        Созданный ``UserRecord`` или ``None``, если имя занято.

    Raises:
        ValueError: Если ``display_name`` пустой после нормализации.
        RuntimeError: Если созданный пользователь не может быть
            перечитан из БД (внутренняя ошибка).
    """
    clean_name = " ".join(display_name.split())
    if not clean_name:
        msg = "Имя пользователя библиотеки не может быть пустым. Передайте непустую строку в display_name."
        raise ValueError(msg)

    with get_conn_cm() as conn:
        # Проверяем, нет ли уже такого пользователя (без учёта регистра)
        existing = conn.execute(
            "SELECT * FROM users WHERE LOWER(display_name) = LOWER(?)",
            (clean_name,),
        ).fetchone()
        if existing:
            logger.info(
                "Пользователь библиотеки с именем %r уже существует (id=%s)",
                clean_name,
                existing["id"],
            )
            return None

        # Определяем sort_order — следующий за максимальным
        next_order = conn.execute(
            "SELECT COALESCE(MAX(sort_order), 0) + 1 FROM users",
        ).fetchone()[0]

        slug = make_slug(clean_name, conn)

        cur = conn.execute(
            ("INSERT INTO users (slug, display_name, sort_order, is_active) VALUES (?, ?, ?, 1)"),
            (slug, clean_name, next_order),
        )
        user_id = cur.lastrowid
        conn.commit()

        # Перечитываем запись, чтобы вернуть полный объект
        row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        if row is None:
            msg = (
                f"Не удалось перечитать только что созданного пользователя "
                f"(id={user_id}, name={clean_name!r}). Возможно, проблема с БД."
            )
            raise RuntimeError(msg)

    logger.info(
        "Создан пользователь библиотеки: id=%s, display_name=%r, slug=%r",
        user_id,
        clean_name,
        slug,
    )
    return UserRecord.model_validate(dict(row))


def delete_member(member_name: str) -> UserRecord | None:
    """Полностью удаляет пользователя библиотеки и его пользовательские данные."""
    clean_name = " ".join(member_name.split())
    if not clean_name:
        msg = "Имя пользователя библиотеки не может быть пустым."
        raise ValueError(msg)

    with get_conn_cm() as conn:
        row = conn.execute(
            "SELECT * FROM users WHERE LOWER(display_name) = LOWER(?)",
            (clean_name,),
        ).fetchone()
        if row is None:
            return None

        user = UserRecord.model_validate(dict(row))
        conn.execute("DELETE FROM user_book_data WHERE user_id = ?", (user.id,))
        conn.execute("DELETE FROM users WHERE id = ?", (user.id,))
        conn.commit()
        return user


def get_book_user_data(
    book_id: int,
    conn: sqlite3.Connection | None = None,
) -> list[UserBookDataRecord]:
    """Возвращает пользовательские данные (статус, оценка, комментарий) по книге.

    Для каждого активного пользователя возвращается запись:
    если данных нет — поля будут пустыми строками.

    Args:
        book_id: Идентификатор книги.
        conn: Необязательное соединение (если не передано — откроется новое).

    Returns:
        Список ``UserBookDataRecord`` для всех активных пользователей.
    """
    with get_conn_cm(conn) as c:
        rows = c.execute(
            """
            SELECT
                u.id AS user_id,
                u.display_name,
                u.sort_order,
                COALESCE(ubd.status, '') AS status,
                COALESCE(ubd.rating, '') AS rating,
                COALESCE(ubd.comment, '') AS comment
            FROM users u
            LEFT JOIN user_book_data ubd
                ON ubd.user_id = u.id AND ubd.book_id = ?
            WHERE u.is_active = 1
            ORDER BY u.sort_order, u.id
            """,
            (book_id,),
        ).fetchall()
        return [UserBookDataRecord.model_validate(dict(row)) for row in rows]


def hydrate_books_with_users(
    books: list[BookRecord],
    conn: sqlite3.Connection | None = None,
) -> list[BookRecord]:
    """Добавляет к каждой книге в списке пользовательские данные.

    Args:
        books: Список книг для «гидратации».
        conn: Необязательное соединение.

    Returns:
        Тот же список книг с заполненным ``user_data``.

    Raises:
        RuntimeError: Если у какой-то книги отсутствует ``id``.
    """
    with get_conn_cm(conn) as c:
        book_ids: list[int] = []
        for book in books:
            if book.id is None:
                msg = (
                    f"Книга '{book.title}' (author={book.author!r}) не имеет id. "
                    f"Невозможно загрузить пользовательские данные для книги без id."
                )
                raise RuntimeError(msg)
            book_ids.append(book.id)

        if book_ids:
            placeholders = ",".join("?" * len(book_ids))
            rows = c.execute(
                f"""
                SELECT u.id AS user_id, u.display_name, u.sort_order, b.id AS book_id,
                       COALESCE(ubd.status, '') AS status,
                       COALESCE(ubd.rating, '') AS rating,
                       COALESCE(ubd.comment, '') AS comment
                FROM users u
                CROSS JOIN books b
                LEFT JOIN user_book_data ubd
                    ON ubd.user_id = u.id AND ubd.book_id = b.id
                WHERE u.is_active = 1 AND b.id IN ({placeholders})
                ORDER BY b.id, u.sort_order, u.id
                """,
                book_ids,
            ).fetchall()

            # Группируем строки по book_id
            user_data_map: dict[int, list[UserBookDataRecord]] = {bid: [] for bid in book_ids}
            for row in rows:
                bid = int(row["book_id"])
                user_data_map[bid].append(UserBookDataRecord.model_validate(dict(row)))

            for book in books:
                if book.id is not None:  # already validated above, helps type checker
                    book.user_data = user_data_map[book.id]

        return books


def search_books(query: str) -> list[BookRecord]:
    """Ищет книги по названию или автору (case-insensitive, LIKE).

    Args:
        query: Поисковый запрос (подстрока названия или имени автора).

    Returns:
        Список найденных ``BookRecord`` с заполненными ``user_data``
        (не более ``config.SEARCH_LIMIT`` записей).

    Example::

        >>> results = search_books("толстой")
        >>> len(results) <= 15
        True
    """
    with get_conn_cm() as conn:
        pattern = f"%{query}%"
        rows = conn.execute(
            """
            SELECT * FROM books
            WHERE LOWER(title) LIKE LOWER(?)
               OR LOWER(author) LIKE LOWER(?)
            ORDER BY title
            LIMIT ?
            """,
            (pattern, pattern, config.SEARCH_LIMIT),
        ).fetchall()
        books = [BookRecord.model_validate(dict(row)) for row in rows]
        hydrate_books_with_users(books, conn)
        logger.info("Поиск: %d результат(ов) по запросу %r", len(books), query)
        return books


def add_book(book: BookRecord) -> int:
    """Добавляет книгу в базу данных.

    Args:
        book: Данные книги для сохранения.

    Returns:
        Идентификатор созданной книги.

    Raises:
        RuntimeError: Если после вставки не удалось получить ``lastrowid``.
    """
    book_id: int | None = None
    with get_conn_cm() as conn:
        conn.execute("BEGIN IMMEDIATE")

        existing_row = _find_existing_book_row(conn, book.title, book.author, book.isbn)
        if existing_row is not None:
            book_id = int(existing_row["id"])
            conn.commit()
            logger.info(
                "Книга уже существует: id=%s, title=%r, author=%r, isbn=%r",
                book_id,
                book.title,
                book.author,
                book.isbn,
            )
            return book_id

        try:
            cur = conn.execute(
                """
                INSERT INTO books (
                    author, title, topics, publisher, link,
                    livelib_url, location, post_links, isbn
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    book.author,
                    book.title,
                    book.topics,
                    book.publisher,
                    book.link,
                    book.livelib_url,
                    book.location or "дома",
                    book.post_links,
                    book.isbn,
                ),
            )
        except sqlite3.IntegrityError:
            # UNIQUE constraint (isbn) сработал при гонке двух параллельных вставок.
            # Откатываем и возвращаем id уже существующей записи.
            conn.rollback()
            existing_row = _find_existing_book_row(conn, book.title, book.author, book.isbn)
            if existing_row is not None:
                book_id = int(existing_row["id"])
                logger.info(
                    "Книга уже существует после IntegrityError: id=%s, isbn=%r",
                    book_id,
                    book.isbn,
                )
                return book_id
            raise
        book_id = cur.lastrowid
        conn.commit()

    if book_id is None:
        msg = (
            f"Не удалось получить id добавленной книги "
            f"(title={book.title!r}, author={book.author!r}). "
            f"SQLite не вернул lastrowid после INSERT."
        )
        raise RuntimeError(msg)
    logger.info(
        "Книга добавлена: id=%s, title=%r, author=%r, isbn=%r",
        book_id,
        book.title,
        book.author,
        book.isbn,
    )
    return book_id


def get_book_by_id(book_id: int) -> BookRecord | None:
    """Возвращает книгу по идентификатору вместе с пользовательскими данными."""
    with get_conn_cm() as conn:
        row = conn.execute("SELECT * FROM books WHERE id = ?", (book_id,)).fetchone()
        if not row:
            return None
        book = BookRecord.model_validate(dict(row))
        book.user_data = get_book_user_data(book_id, conn)
        return book


def get_all_books() -> list[BookRecord]:
    """Возвращает все книги каталога вместе с пользовательскими данными."""
    with get_conn_cm() as conn:
        rows = conn.execute("SELECT * FROM books ORDER BY title, id").fetchall()
        books = [BookRecord.model_validate(dict(row)) for row in rows]
        hydrate_books_with_users(books, conn)
        return books


def update_book_field(
    book_id: int,
    field: str,
    value: str,
    user_id: int | None = None,
) -> None:
    """Обновляет поле книги или пользовательское поле (статус/оценка/комментарий).

    Определяет тип поля через Enum'ы ``BookEditableField`` /
    ``UserEditableField`` и выполняет соответствующий SQL-запрос.

    Args:
        book_id: Идентификатор книги.
        field: Имя поля (``"location"``, ``"topics"``, ``"status"``,
            ``"rating"``, ``"comment"``).
        value: Новое значение поля.
        user_id: Идентификатор пользователя (обязателен для
            пользовательских полей).

    Raises:
        ValueError: Если поле не является редактируемым, книга или
            пользователь не найдены.

    Example::

        >>> update_book_field(42, "location", "на полке")
        >>> update_book_field(42, "status", "прочитана", user_id=1)
    """
    # Пробуем найти поле среди полей книги
    book_field = BookEditableField.from_field_name(field)
    if book_field is not None:
        with get_conn_cm() as conn:
            cursor = conn.execute(book_field.update_sql, (value, book_id))
            if cursor.rowcount == 0:
                msg = f"Книга с id={book_id} не найдена в базе данных. Невозможно обновить поле '{field}'."
                raise ValueError(msg)
            conn.commit()
        logger.info(
            "Обновлено поле книги: book_id=%s, field=%s, value=%r",
            book_id,
            field,
            value,
        )
        return

    # Пробуем найти поле среди пользовательских полей
    user_field = UserEditableField.from_field_name(field)
    if user_field is not None and user_id is not None:
        with get_conn_cm() as conn:
            # Проверяем существование книги
            if not conn.execute("SELECT 1 FROM books WHERE id = ?", (book_id,)).fetchone():
                msg = f"Книга с id={book_id} не найдена в базе данных. Невозможно обновить поле '{field}'."
                raise ValueError(msg)

            # Проверяем существование пользователя
            if not conn.execute("SELECT 1 FROM users WHERE id = ?", (user_id,)).fetchone():
                msg = (
                    f"Пользователь с id={user_id} не найден в базе данных. "
                    f"Невозможно обновить поле '{field}' для книги id={book_id}."
                )
                raise ValueError(msg)

            conn.execute(user_field.upsert_sql, (user_id, book_id, value))
            conn.commit()
        logger.info(
            ("Обновлено пользовательское поле: book_id=%s, user_id=%s, field=%s, value=%r"),
            book_id,
            user_id,
            field,
            value,
        )
        return

    msg = (
        f"Поле '{field}' не является редактируемым. "
        f"Допустимые поля книги: {[f.field_name for f in BookEditableField]}. "
        f"Допустимые пользовательские поля: {[f.field_name for f in UserEditableField]}."
    )
    raise ValueError(msg)


def find_existing_book(title: str, author: str, isbn: str = "") -> BookRecord | None:
    """Ищет существующую книгу по ISBN или по паре название + автор.

    Сначала пробует найти по ISBN (если передан), затем по
    точному совпадению title + author (case-insensitive).

    Args:
        title: Название книги.
        author: Автор книги.
        isbn: ISBN-код (необязательный).

    Returns:
        Найденный ``BookRecord`` с заполненными ``user_data`` или ``None``.

    Raises:
        RuntimeError: Если у найденной книги отсутствует ``id``
            (внутренняя ошибка целостности данных).
    """
    with get_conn_cm() as conn:
        row = _find_existing_book_row(conn, title, author, isbn)

        if not row:
            logger.info(
                "Книга не найдена: title=%r, author=%r, isbn=%r",
                title,
                author,
                isbn,
            )
            return None

        book = BookRecord.model_validate(dict(row))
        if book.id is None:
            msg = (
                f"У найденной книги (title={title!r}, author={author!r}) отсутствует id"
                f" — нарушена целостность данных в БД."
            )
            raise RuntimeError(msg)
        book.user_data = get_book_user_data(book.id, conn)
        logger.info(
            "Найдена существующая книга: id=%s, title=%r, author=%r, isbn=%r",
            book.id,
            title,
            author,
            isbn,
        )
        return book
