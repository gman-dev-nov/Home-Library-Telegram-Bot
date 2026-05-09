"""Google Books provider adapter.

Использует библиотеку ``isbnlib`` (service ``goob``) — это снимает
обязательство тащить и поддерживать собственного клиента Google Books,
а также даёт бесплатно доступ к плагинам ``isbnlib`` (BnF, LoC, DnB
и др.) при их установке.

``client: httpx.AsyncClient`` оставлен в сигнатуре ради совместимости
с другими провайдерами; isbnlib управляет HTTP сам, поэтому параметр
не используется. Синхронный ``isbnlib.meta`` оборачивается в
``asyncio.to_thread``, чтобы не блокировать event loop.
"""

import asyncio
import logging
from typing import TYPE_CHECKING

import isbnlib

from home_library.domain.models import BookRecord

if TYPE_CHECKING:
    import httpx

logger = logging.getLogger(__name__)

ISBNLIB_SERVICE = "goob"


def _meta_blocking(isbn: str) -> dict[str, object] | None:
    """Синхронная обёртка над ``isbnlib.meta`` — для ``asyncio.to_thread``."""
    try:
        result = isbnlib.meta(isbn, ISBNLIB_SERVICE)
    except (isbnlib.NotValidISBNError, isbnlib.NotRecognizedServiceError) as exc:
        logger.warning("Google Books (isbnlib): %s — %s", type(exc).__name__, exc)
        return None
    except Exception as exc:  # noqa: BLE001 — isbnlib бросает разные plugin-ошибки
        logger.warning("Google Books (isbnlib): неожиданная ошибка: %s — %s", type(exc).__name__, exc)
        return None
    return result if isinstance(result, dict) else None


def _build_record(isbn: str, meta: dict[str, object]) -> BookRecord | None:
    """Превращает словарь от ``isbnlib`` в ``BookRecord``."""
    title = str(meta.get("Title") or "").strip()
    if not title:
        return None
    raw_authors = meta.get("Authors") or []
    if isinstance(raw_authors, str):
        authors_list = [raw_authors]
    elif isinstance(raw_authors, (list, tuple)):
        authors_list = [str(a).strip() for a in raw_authors]
    else:
        authors_list = []
    return BookRecord(
        title=title,
        author=", ".join(a for a in authors_list if a),
        publisher=str(meta.get("Publisher") or "").strip(),
        isbn=str(meta.get("ISBN-13") or isbn).strip(),
    )


async def fetch_from_google_books(
    isbn: str,
    client: "httpx.AsyncClient",
) -> BookRecord | None:
    """Ищет книгу по ISBN через ``isbnlib.meta(isbn, 'goob')``.

    Args:
        isbn: ISBN-код книги.
        client: Async HTTP-клиент. Не используется — isbnlib сам
            управляет HTTP-запросами; параметр оставлен ради
            совместимости с остальными провайдерами.

    Returns:
        ``BookRecord`` или ``None``, если Google не нашёл книгу либо
        isbnlib бросил исключение.
    """
    del client  # not used
    meta = await asyncio.to_thread(_meta_blocking, isbn)
    if not meta:
        return None
    return _build_record(isbn, meta)
