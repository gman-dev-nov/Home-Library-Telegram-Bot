"""Labirint.ru provider adapter.

Скрапит страницу книги на Labirint.ru по ISBN для извлечения
названия, автора и издательства.
"""

import logging
import re
from http import HTTPStatus

import httpx

from home_library import config
from home_library.domain.models import BookRecord

logger = logging.getLogger(__name__)


async def _fetch_labirint_book_page(
    isbn: str,
    client: httpx.AsyncClient,
) -> tuple[str, str] | None:
    """Возвращает HTML страницы книги и её URL или ``None``."""
    resp = await client.get(
        config.LABIRINT_SEARCH_URL.format(isbn=isbn),
        headers=config.LABIRINT_HEADERS,
        follow_redirects=True,
    )
    if resp.status_code != HTTPStatus.OK:
        logger.warning(
            "Лабиринт: поиск вернул HTTP %s для ISBN %s",
            resp.status_code,
            isbn,
        )
        return None

    book_ids = re.findall(r'data-product-id="(\d+)"', resp.text)
    if not book_ids:
        return None

    book_url = f"https://www.labirint.ru/books/{book_ids[0]}/"
    resp = await client.get(
        book_url,
        headers=config.LABIRINT_HEADERS,
        follow_redirects=True,
    )
    if resp.status_code != HTTPStatus.OK:
        logger.warning(
            "Лабиринт: страница книги %s вернула HTTP %s",
            book_url,
            resp.status_code,
        )
        return None

    return resp.text, book_url


def _parse_labirint_book_page(text: str, book_url: str, isbn: str) -> BookRecord | None:
    """Извлекает данные книги из HTML страницы Лабиринта."""
    title_tag = re.findall(r"<title>([^<]+)</title>", text)
    if not title_tag:
        logger.info("Лабиринт: не удалось извлечь название для ISBN %s", isbn)
        return None

    raw = re.sub(r"^Книга:\s*", "", title_tag[0])
    raw = re.split(r"\.\s*Купить", raw)[0]
    if " - " in raw:
        title, author = raw.rsplit(" - ", 1)
        title = title.strip()
        author = author.strip()
    else:
        title = raw.strip()
        author = ""

    if not title:
        logger.info("Лабиринт: не удалось извлечь название для ISBN %s", isbn)
        return None

    publisher = ""
    pub_match = re.search(
        r'Издательство</div><div>.*?class="text-blue-800">([^<]+)</a',
        text,
        re.DOTALL,
    )
    if pub_match:
        publisher = pub_match.group(1).strip()

    return BookRecord(
        title=title,
        author=author,
        publisher=publisher,
        topics="",
        link=book_url,
        isbn=isbn,
    )


async def fetch_from_labirint(
    isbn: str,
    client: httpx.AsyncClient,
) -> BookRecord | None:
    """Ищет книгу по ISBN на Labirint.ru через scraping HTML-страницы.

    Алгоритм:
    1. Ищем ISBN через поиск Лабиринта.
    2. Берём первый ``data-product-id`` из результатов.
    3. Переходим на страницу книги и парсим ``<title>`` и издательство.

    Args:
        isbn: ISBN-код книги.
        client: Async HTTP-клиент (httpx).

    Returns:
        ``BookRecord`` с данными или ``None``, если книга не найдена.

    Example::

        >>> async with httpx.AsyncClient() as client:
        ...     book = await fetch_from_labirint("9785389073814", client)
        ...     if book:
        ...         print(f"{book.author} — {book.title}")
        'Толкин Дж.Р.Р. — Хоббит, или Туда и Обратно'
    """
    try:
        page = await _fetch_labirint_book_page(isbn, client)
        if page is None:
            return None
        text, book_url = page
        return _parse_labirint_book_page(text, book_url, isbn)

    except httpx.HTTPError as exc:
        logger.warning(
            "Лабиринт: сетевая ошибка при поиске ISBN %s: %s — %s",
            isbn,
            type(exc).__name__,
            exc,
        )
        return None
    except (KeyError, TypeError, ValueError) as exc:
        logger.warning(
            "Лабиринт: ошибка парсинга для ISBN %s: %s — %s",
            isbn,
            type(exc).__name__,
            exc,
        )
        return None
