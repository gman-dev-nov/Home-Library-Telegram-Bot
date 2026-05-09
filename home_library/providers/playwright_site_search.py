"""Playwright fallback for site-specific ISBN search.

Провайдер ходит напрямую на книжные сайты с поиском по ISBN через
Playwright и вытаскивает книгу из серверного HTML без зависимости от
поисковых движков.
"""

from __future__ import annotations

import asyncio
import contextlib
import html
import logging
import os
import re
from typing import TYPE_CHECKING

from home_library.domain.models import BookRecord
from home_library.providers.labirint import _parse_labirint_book_page
from home_library.providers.yandex import YANDEX_STEALTH_SETTLE_SECONDS, YANDEX_USER_AGENT

if TYPE_CHECKING:
    import httpx

logger = logging.getLogger(__name__)

PLAYWRIGHT_SITE_SEARCH_ENABLED_ENV = "PLAYWRIGHT_SITE_SEARCH_ENABLED"
PLAYWRIGHT_SITE_TIMEOUT_MS = 20_000

LIVELIB_SEARCH_URL = "https://www.livelib.ru/find/{isbn}"
MYBOOK_SEARCH_URL = "https://mybook.ru/search/books/?q={isbn}"
LABIRINT_SEARCH_URL = "https://www.labirint.ru/search/{isbn}/"

BOOK_LINK_PATTERN = re.compile(r'href="(?P<href>[^"]+)"')
LIVELIB_RESULT_PATTERN = re.compile(
    r'href="(?P<href>/book/[^"]+)"[^>]*title="(?P<full>[^"]+)"[^>]*>'
    r"(?P<title>[^<]+)</a>.*?"
    r'href="(?P<author_href>/author/[^"]+)"[^>]*title="(?P<author>[^<]+)"',
    re.DOTALL,
)
MYBOOK_RESULT_PATTERN = re.compile(
    r'href="(?P<href>/author/[^"#?]+/[^"#?]+/)"[^>]*>.*?'
    r"<p[^>]*>(?P<title>[^<]+?)</p>.*?"
    r'href="(?P<author_href>/author/[^"#?]+/)"[^>]*>.*?'
    r"<div[^>]*>(?P<author>[^<]+?)</div>",
    re.DOTALL,
)
LABIRINT_BOOK_URL_PATTERN = re.compile(r'href="(?P<href>/books/\d+/)"')
LABIRINT_RESULT_PATTERN = re.compile(
    r'(?:class="product-title-link"[^>]*href|href)="(?P<href>/books/\d+/)"[^>]*>\s*(?P<title>[^<]+?)\s*</a>.*?'
    r'href="/authors/\d+/"[^>]*>\s*(?:<span>)?(?P<author>[^<]+?)(?:</span>)?\s*</a>.*?'
    r'href="/pubhouse/\d+/"[^>]*>\s*(?P<publisher>[^<]+?)\s*</a>',
    re.DOTALL,
)


def _clean_html_text(value: str) -> str:
    """Нормализует текст, извлечённый из HTML."""
    normalized = html.unescape(value)
    normalized = re.sub(r"\s+", " ", normalized)
    return normalized.strip(" \n\t\r\"'«»")


def _normalize_href(href: str, base_url: str) -> str:
    """Преобразует относительную ссылку в абсолютную."""
    if href.startswith("http"):
        return href
    return f"{base_url.rstrip('/')}{href}"


def _build_book_record(
    *,
    title: str,
    author: str,
    isbn: str,
    link: str,
    publisher: str = "",
) -> BookRecord | None:
    """Собирает ``BookRecord`` из сырых полей сайта."""
    cleaned_title = _clean_html_text(title)
    cleaned_author = _clean_html_text(author)
    cleaned_publisher = _clean_html_text(publisher)
    if not cleaned_title:
        return None

    return BookRecord(
        title=cleaned_title,
        author=cleaned_author,
        publisher=cleaned_publisher,
        topics="",
        link=link,
        isbn=isbn,
    )


def _parse_livelib_search_page(text: str, isbn: str) -> BookRecord | None:
    """Извлекает первую книгу из HTML LiveLib поиска по ISBN."""
    match = LIVELIB_RESULT_PATTERN.search(text)
    if not match:
        return None

    return _build_book_record(
        title=match.group("title") or match.group("full"),
        author=match.group("author"),
        isbn=isbn,
        link=_normalize_href(match.group("href"), "https://www.livelib.ru"),
    )


def _parse_mybook_search_page(text: str, isbn: str) -> BookRecord | None:
    """Извлекает первую книгу из HTML MyBook поиска по ISBN."""
    match = MYBOOK_RESULT_PATTERN.search(text)
    if not match:
        return None

    return _build_book_record(
        title=match.group("title"),
        author=match.group("author"),
        isbn=isbn,
        link=_normalize_href(match.group("href"), "https://mybook.ru"),
    )


def _extract_labirint_book_url(text: str) -> str | None:
    """Вытаскивает URL первой карточки книги из поиска Лабиринта."""
    match = LABIRINT_BOOK_URL_PATTERN.search(text)
    if not match:
        return None
    return _normalize_href(match.group("href"), "https://www.labirint.ru")


def _parse_labirint_search_page(text: str, isbn: str) -> BookRecord | None:
    """Извлекает первую книгу из HTML поиска Лабиринта."""
    match = LABIRINT_RESULT_PATTERN.search(text)
    if not match:
        return None

    return _build_book_record(
        title=match.group("title"),
        author=match.group("author"),
        publisher=match.group("publisher"),
        isbn=isbn,
        link=_normalize_href(match.group("href"), "https://www.labirint.ru"),
    )


async def _open_page(context, url: str) -> str | None:
    """Открывает страницу через Playwright и возвращает её HTML."""
    from playwright.async_api import Error as PlaywrightError  # noqa: PLC0415
    from playwright.async_api import TimeoutError as PlaywrightTimeoutError  # noqa: PLC0415

    page = await context.new_page()
    try:
        await page.goto(url, wait_until="domcontentloaded", timeout=PLAYWRIGHT_SITE_TIMEOUT_MS)
        with contextlib.suppress(PlaywrightTimeoutError):
            await page.wait_for_load_state("networkidle", timeout=PLAYWRIGHT_SITE_TIMEOUT_MS)
        await asyncio.sleep(YANDEX_STEALTH_SETTLE_SECONDS)
        return await page.content()
    except PlaywrightError as exc:
        logger.warning(
            "Playwright site search: ошибка загрузки %s: %s — %s",
            url,
            type(exc).__name__,
            exc,
        )
        return None
    finally:
        await page.close()


async def _fetch_from_livelib(context, isbn: str) -> BookRecord | None:
    """Ищет книгу по ISBN на LiveLib."""
    text = await _open_page(context, LIVELIB_SEARCH_URL.format(isbn=isbn))
    if text is None:
        return None
    return _parse_livelib_search_page(text, isbn)


async def _fetch_from_mybook(context, isbn: str) -> BookRecord | None:
    """Ищет книгу по ISBN на MyBook."""
    text = await _open_page(context, MYBOOK_SEARCH_URL.format(isbn=isbn))
    if text is None:
        return None
    return _parse_mybook_search_page(text, isbn)


async def _fetch_from_labirint_playwright(context, isbn: str) -> BookRecord | None:
    """Ищет книгу по ISBN на Лабиринте через Playwright."""
    search_html = await _open_page(context, LABIRINT_SEARCH_URL.format(isbn=isbn))
    if search_html is None:
        return None

    if book := _parse_labirint_search_page(search_html, isbn):
        return book

    book_url = _extract_labirint_book_url(search_html)
    if book_url is None:
        return None

    book_html = await _open_page(context, book_url)
    if book_html is None:
        return None

    return _parse_labirint_book_page(book_html, book_url, isbn)


async def fetch_from_playwright_site_search(
    isbn: str,
    _client: httpx.AsyncClient,
) -> BookRecord | None:
    """Последний Playwright fallback по книжным сайтам.

    Провайдер включается только при ``PLAYWRIGHT_SITE_SEARCH_ENABLED=1``.
    Сначала проверяет LiveLib и MyBook, затем отдельно повторяет
    Labirint через браузерный контекст.
    """
    if os.environ.get(PLAYWRIGHT_SITE_SEARCH_ENABLED_ENV) != "1":
        return None

    try:
        from playwright.async_api import async_playwright  # noqa: PLC0415
        from playwright_stealth import Stealth  # noqa: PLC0415
    except ImportError as exc:
        logger.warning(
            "PLAYWRIGHT_SITE_SEARCH_ENABLED=1, но не установлен playwright/playwright-stealth: %s",
            exc,
        )
        return None

    try:
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(
                headless=True,
                args=["--disable-blink-features=AutomationControlled"],
            )
            try:
                context = await browser.new_context(
                    user_agent=YANDEX_USER_AGENT,
                    locale="ru-RU",
                    timezone_id="Europe/Moscow",
                    viewport={"width": 1280, "height": 900},
                )
                await Stealth().apply_stealth_async(context)

                for site_name, provider in (
                    ("LiveLib", _fetch_from_livelib),
                    ("MyBook", _fetch_from_mybook),
                    ("Лабиринт (Playwright)", _fetch_from_labirint_playwright),
                ):
                    book = await provider(context, isbn)
                    if book is not None:
                        logger.info(
                            "ISBN %s найден через %s Playwright fallback: %r",
                            isbn,
                            site_name,
                            book.title,
                        )
                        return book
            finally:
                await browser.close()
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "Playwright site search: ошибка поиска ISBN %s: %s — %s",
            isbn,
            type(exc).__name__,
            exc,
        )
        return None

    return None
