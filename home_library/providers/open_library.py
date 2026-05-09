"""Open Library provider via isbnlib.

Open Library (Internet Archive) — открытая wiki-база метаданных книг.
Покрытие сильно англоязычное и местами неполное, но как fallback
после Google Books она часто закрывает дыры. Используется через
``isbnlib.meta(isbn, 'openl')`` — это снимает с нас обязательство
писать собственного клиента OpenLibrary REST API.

Синхронный ``isbnlib.meta`` оборачивается в ``asyncio.to_thread``,
чтобы не блокировать event loop.
"""

import asyncio
import logging
from typing import TYPE_CHECKING

import isbnlib

from home_library.domain.models import BookRecord
from home_library.providers.google_books import _build_record

if TYPE_CHECKING:
    import httpx

logger = logging.getLogger(__name__)

ISBNLIB_SERVICE = "openl"


def _meta_blocking(isbn: str) -> dict[str, object] | None:
    """Синхронная обёртка для ``asyncio.to_thread``."""
    try:
        result = isbnlib.meta(isbn, ISBNLIB_SERVICE)
    except (isbnlib.NotValidISBNError, isbnlib.NotRecognizedServiceError) as exc:
        logger.warning("Open Library (isbnlib): %s — %s", type(exc).__name__, exc)
        return None
    except Exception as exc:  # noqa: BLE001
        logger.warning("Open Library (isbnlib): неожиданная ошибка: %s — %s", type(exc).__name__, exc)
        return None
    return result if isinstance(result, dict) else None


async def fetch_from_open_library(
    isbn: str,
    client: "httpx.AsyncClient",
) -> BookRecord | None:
    """Ищет книгу по ISBN через ``isbnlib.meta(isbn, 'openl')``.

    Args:
        isbn: ISBN-код книги.
        client: Async HTTP-клиент. Не используется (isbnlib управляет
            сетью сам), оставлен ради совместимости с остальными
            провайдерами.

    Returns:
        ``BookRecord`` или ``None``, если Open Library не нашла книгу
        или isbnlib бросил исключение.
    """
    del client  # not used
    meta = await asyncio.to_thread(_meta_blocking, isbn)
    if not meta:
        return None
    return _build_record(isbn, meta)
