"""Google Books provider adapter.

Ищет книгу через открытый Google Books API по ISBN.
"""

import logging
from http import HTTPStatus

import httpx

from home_library import config
from home_library.domain.models import BookRecord, GoogleBooksResponse

logger = logging.getLogger(__name__)


async def fetch_from_google_books(
    isbn: str,
    client: httpx.AsyncClient,
) -> BookRecord | None:
    """Ищет книгу по ISBN через Google Books API.

    Использует эндпоинт ``volumes`` с параметром ``q=isbn:<isbn>``.
    Из первого результата извлекает title, authors, publisher,
    categories и infoLink.

    Args:
        isbn: ISBN-код книги.
        client: Async HTTP-клиент (httpx).

    Returns:
        ``BookRecord`` или ``None``, если Google не нашёл книгу.

    Example::

        >>> async with httpx.AsyncClient() as client:
        ...     book = await fetch_from_google_books("9780451524935", client)
        ...     if book:
        ...         print(book.title)  # "1984"
    """
    try:
        resp = await client.get(config.GOOGLE_BOOKS_URL, params={"q": f"isbn:{isbn}"})
        if resp.status_code != HTTPStatus.OK:
            logger.warning(
                "Google Books API вернул HTTP %s для ISBN %s",
                resp.status_code,
                isbn,
            )
            return None

        data = GoogleBooksResponse.model_validate(resp.json())
        if data.total_items == 0 or not data.items:
            return None

        # Берём первый результат
        info = data.items[0].volume_info
        return BookRecord(
            title=info.title,
            author=", ".join(info.authors),
            publisher=info.publisher,
            topics=", ".join(info.categories),
            link=info.info_link,
            isbn=isbn,
        )

    except httpx.HTTPError as exc:
        logger.warning(
            "Google Books: сетевая ошибка при поиске ISBN %s: %s — %s",
            isbn,
            type(exc).__name__,
            exc,
        )
        return None
    except (KeyError, TypeError, ValueError) as exc:
        logger.warning(
            "Google Books: ошибка парсинга для ISBN %s: %s — %s",
            isbn,
            type(exc).__name__,
            exc,
        )
        return None
