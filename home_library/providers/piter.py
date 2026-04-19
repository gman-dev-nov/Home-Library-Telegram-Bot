"""Piter.com provider adapter.

Ищет книгу через JSON API издательства «Питер» (piter.com).
"""

import logging
from http import HTTPStatus

import httpx

from home_library import config
from home_library.domain.models import BookRecord, PiterProduct

logger = logging.getLogger(__name__)


async def fetch_from_piter(isbn: str, client: httpx.AsyncClient) -> BookRecord | None:
    """Ищет книгу по ISBN через JSON API Piter.com.

    API возвращает массив продуктов; берём первый и извлекаем
    автора и тему из ``characteristics`` по ``property_id``.

    Args:
        isbn: ISBN-код книги.
        client: Async HTTP-клиент (httpx).

    Returns:
        ``BookRecord`` или ``None``, если книга не найдена.

    Example::

        >>> async with httpx.AsyncClient() as client:
        ...     book = await fetch_from_piter("9785446114153", client)
        ...     if book:
        ...         print(book.publisher)  # "Питер"
    """
    try:
        resp = await client.get(config.PITER_SEARCH_URL, params={"q": isbn})
        if resp.status_code != HTTPStatus.OK:
            logger.warning(
                "Piter API вернул HTTP %s для ISBN %s",
                resp.status_code,
                isbn,
            )
            return None

        # Валидируем каждый элемент ответа через Pydantic-модель
        data = [PiterProduct.model_validate(item) for item in resp.json()]
        if not data:
            return None

        product = data[0]
        title = product.title
        if not title:
            return None

        # Извлекаем автора и тему из характеристик продукта
        authors: list[str] = []
        topic = ""
        for characteristic in product.characteristics:
            if characteristic.property_id == config.PITER_AUTHOR_PROPERTY_ID:
                authors.append(characteristic.title)
            elif characteristic.property_id == config.PITER_TOPIC_PROPERTY_ID:
                topic = characteristic.title

        return BookRecord(
            title=title,
            author=", ".join(authors),
            publisher="Питер",
            topics=topic,
            link=config.PITER_BOOK_URL.format(url=product.url),
            isbn=isbn,
        )

    except httpx.HTTPError as exc:
        logger.warning(
            "Piter: сетевая ошибка при поиске ISBN %s: %s — %s",
            isbn,
            type(exc).__name__,
            exc,
        )
        return None
    except (KeyError, TypeError, ValueError) as exc:
        logger.warning(
            "Piter: ошибка парсинга для ISBN %s: %s — %s",
            isbn,
            type(exc).__name__,
            exc,
        )
        return None
