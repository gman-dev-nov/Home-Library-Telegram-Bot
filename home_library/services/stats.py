"""Statistics use cases for Home Library.

Агрегирует статистику по библиотеке: общее количество книг,
прочитанные книги по пользователям, топ издательств.
"""

import logging
from dataclasses import dataclass

from home_library.storage.sqlite import get_conn_cm

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class UserReadStat:
    """Статистика прочитанных книг по одному пользователю."""

    display_name: str
    read_count: int


@dataclass(slots=True)
class PublisherStat:
    """Статистика по издательству (количество книг)."""

    publisher: str
    count: int


@dataclass(slots=True)
class LibraryStats:
    """Агрегированная статистика по каталогу.

    Attributes:
        total_books: Общее количество книг в каталоге.
        user_counts: Количество прочитанных книг по каждому пользователю.
        top_publishers: Топ-5 издательств по количеству книг.
    """

    total_books: int
    user_counts: list[UserReadStat]
    top_publishers: list[PublisherStat]


def get_library_stats() -> LibraryStats:
    """Возвращает агрегированную статистику каталога.

    Выполняет три SQL-запроса: общее количество книг, прочитанные
    книги по пользователям, топ-5 издательств.

    Returns:
        ``LibraryStats`` с заполненными данными.

    Raises:
        sqlite3.Error: Если произошла ошибка при работе с БД.

    Example::

        >>> stats = get_library_stats()
        >>> stats.total_books
        42
        >>> stats.user_counts[0].display_name
        'Иван'
    """
    with get_conn_cm() as conn:
        total_books = conn.execute("SELECT COUNT(*) FROM books").fetchone()[0]

        # Для каждого активного пользователя считаем число прочитанных книг.
        user_rows = conn.execute(
            """
            SELECT u.display_name, COUNT(ubd.book_id) AS read_count
            FROM users u
            LEFT JOIN user_book_data ubd
                ON ubd.user_id = u.id AND ubd.status = 'прочитана'
            WHERE u.is_active = 1
            GROUP BY u.id, u.display_name, u.sort_order
            ORDER BY u.sort_order, u.id
            """,
        ).fetchall()

        # Топ-5 издательств по количеству книг
        publisher_rows = conn.execute(
            """
            SELECT publisher, COUNT(*) AS cnt
            FROM books
            WHERE publisher != ''
            GROUP BY publisher
            ORDER BY cnt DESC, publisher
            LIMIT 5
            """,
        ).fetchall()

    return LibraryStats(
        total_books=int(total_books),
        user_counts=[
            UserReadStat(
                display_name=str(row["display_name"]),
                read_count=int(row["read_count"]),
            )
            for row in user_rows
        ],
        top_publishers=[
            PublisherStat(publisher=str(row["publisher"]), count=int(row["cnt"])) for row in publisher_rows
        ],
    )
