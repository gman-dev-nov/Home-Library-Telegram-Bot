"""Provider orchestration for Home Library.

Координирует поиск по ISBN через несколько провайдеров с fallback-логикой:
Labirint → Piter → Google Books → Yandex (опционально) параллельно,
затем Playwright-поиск по книжным сайтам и DuckDuckGo.
"""

import asyncio
import logging

import httpx

from home_library.domain.models import BookRecord
from home_library.providers import publisher_prefix
from home_library.providers._merge import merge_book_records
from home_library.providers._score import score_book_record
from home_library.providers.ddg import fetch_from_ddg
from home_library.providers.flibusta import fetch_from_flibusta
from home_library.providers.google_books import fetch_from_google_books
from home_library.providers.labirint import fetch_from_labirint
from home_library.providers.open_library import fetch_from_open_library
from home_library.providers.piter import fetch_from_piter
from home_library.providers.playwright_site_search import (
    fetch_from_playwright_site_search,
)
from home_library.providers.rsl_rkp import fetch_from_rsl_rkp
from home_library.providers.yandex import fetch_from_yandex

logger = logging.getLogger(__name__)


def _with_confidence(record: BookRecord, *, source: str) -> BookRecord:
    """Возвращает копию ``record`` с проставленным confidence.

    Если провайдер сам выставил ``confidence`` (отличный от дефолта 1.0)
    — мы его уважаем. Иначе считаем по реестру источников.
    """
    if record.confidence != 1.0:
        return record
    score = score_book_record(record, source=source)
    return record.model_copy(update={"confidence": score})


async def fetch_book_by_isbn(isbn: str) -> BookRecord | None:
    """Ищет книгу по ISBN, параллельно опрашивая основные провайдеры.

    Основные провайдеры (Labirint, Piter, Google Books) запускаются
    параллельно. Результат выбирается по приоритету. Если ни один
    не вернул данных — делается fallback на DuckDuckGo.

    Args:
        isbn: ISBN-код книги (10 или 13 цифр).

    Returns:
        ``BookRecord`` с данными или ``None``, если ни один
        провайдер не нашёл книгу.

    Example::

        >>> book = await fetch_book_by_isbn("9785389073814")
        >>> if book:
        ...     print(f"{book.author} — {book.title}")
    """
    logger.info("Начинаю поиск книги по ISBN %s", isbn)

    # Порядок приоритета: результат первого по индексу побеждает.
    # РГБ — национальный депозитарий, для префикса 978-5-… покрывает
    # больше, чем любой одиночный коммерческий каталог. Яндекс подключён
    # опционально через env YANDEX_ENABLED=1 — без флага провайдер
    # мгновенно возвращает None и не замедляет гонку. При известном
    # префиксе ISBN провайдер издательства идёт первым.
    default_chain: list[publisher_prefix.NamedProvider] = [
        ("РГБ", fetch_from_rsl_rkp),
        ("Лабиринт", fetch_from_labirint),
        ("Piter", fetch_from_piter),
        ("Google Books", fetch_from_google_books),
        ("Open Library", fetch_from_open_library),
        ("Яндекс", fetch_from_yandex),
    ]
    primary_providers = publisher_prefix.provider_chain_for_isbn(default_chain, isbn)

    async with httpx.AsyncClient(timeout=10) as client:
        # Запускаем основные провайдеры параллельно
        results = await asyncio.gather(
            *(provider(isbn, client) for _name, provider in primary_providers),
            return_exceptions=True,
        )

        # Собираем все успешные результаты в порядке приоритета и
        # склеиваем поля. Так мы получаем «лучшее из всех» — например,
        # ru-title от Лабиринта и тематику от Google Books.
        successful: list[BookRecord] = []
        for (name, _provider), result in zip(primary_providers, results, strict=False):
            if isinstance(result, BaseException):
                logger.warning("Провайдер %s вернул ошибку для ISBN %s: %s", name, isbn, result)
                continue
            if result is not None:
                logger.info("ISBN %s найден через %s: %r", isbn, name, result.title)
                successful.append(_with_confidence(result, source=name))

        merged = merge_book_records(successful)
        if merged is not None:
            return merged

        logger.info("Основные провайдеры не нашли ISBN %s, пробую Playwright site search", isbn)
        book = await fetch_from_playwright_site_search(isbn, client)
        if book:
            logger.info("ISBN %s найден через Playwright site search: %r", isbn, book.title)
            return _with_confidence(book, source="Playwright site search")

        # Flibusta — опциональный OPDS-источник для редких/самиздат-книг
        logger.info("Playwright site search не нашел ISBN %s, пробую Flibusta OPDS", isbn)
        book = await fetch_from_flibusta(isbn, client)
        if book:
            logger.info("ISBN %s найден через Flibusta: %r", isbn, book.title)
            return _with_confidence(book, source="Flibusta")

        # DuckDuckGo — менее надёжный fallback, запускаем отдельно
        logger.info("Flibusta не нашла ISBN %s, пробую DuckDuckGo", isbn)
        book = await fetch_from_ddg(isbn, client)
        if book:
            logger.info("ISBN %s найден через DuckDuckGo: %r", isbn, book.title)
            return _with_confidence(book, source="DuckDuckGo")

    logger.info("ISBN %s не найден ни в одном из провайдеров", isbn)
    return None
