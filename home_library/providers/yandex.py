"""Yandex provider adapter (Playwright + stealth).

Опциональный провайдер: идёт в ya.ru через headless Chromium с
``playwright-stealth``, что обходит SmartCaptcha для части ISBN,
которые не находятся в основных книжных каталогах.

Активируется только при ``YANDEX_ENABLED=1`` и установленных
``playwright`` и ``playwright-stealth``. Без флага провайдер тихо
возвращает ``None``, бот работает как раньше.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
from typing import TYPE_CHECKING

from home_library.domain.models import BookRecord
from home_library.providers._serp_parser import extract_book_from_serp

if TYPE_CHECKING:
    import httpx

logger = logging.getLogger(__name__)

YANDEX_ENABLED_ENV = "YANDEX_ENABLED"
YANDEX_SEARCH_URL = "https://ya.ru/search/?text=ISBN%3A+{isbn}"
YANDEX_USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
)
YANDEX_NAV_TIMEOUT_MS = 30_000
YANDEX_NETWORK_IDLE_TIMEOUT_MS = 15_000
YANDEX_STEALTH_SETTLE_SECONDS = 2
YANDEX_H2_LIMIT = 10
YANDEX_SNIPPET_LIMIT = 10
YANDEX_LINK_LIMIT = 30
YANDEX_ENRICH_LINK_LIMIT = 6
YANDEX_RESULT_PAGE_TIMEOUT_MS = 12_000

YANDEX_SERVICE_TITLE_MARKERS = (
    "поиск isbn",
    "search for books by isbn",
    "search results",
    "расширенный поиск",
    "связанные запросы",
)

YANDEX_CAPTCHA_MARKERS = (
    "вы не робот",
    "smartcaptcha",
    "captcha",
)

YANDEX_INTERNAL_HOST_MARKERS = (
    "yandex.",
    "ya.ru",
)

YANDEX_TITLE_NOISE_MARKERS = (
    "издательства",
    "обложка",
    "отзывы",
    "рецензии",
    "краткое содержание",
    "где купить",
)


def _looks_like_captcha(title: str, html_text: str) -> bool:
    """Определяет, что Yandex показал страницу SmartCaptcha."""
    lowered_title = title.lower()
    lowered_html = html_text.lower()
    return any(marker in lowered_title or marker in lowered_html for marker in YANDEX_CAPTCHA_MARKERS)


def _filter_service_titles(titles: list[str]) -> list[str]:
    """Убирает из списка h2-текстов служебные блоки Yandex."""
    cleaned: list[str] = []
    for raw in titles:
        lowered = raw.strip().lower()
        if not lowered:
            continue
        if any(marker in lowered for marker in YANDEX_SERVICE_TITLE_MARKERS):
            continue
        cleaned.append(raw.strip())
    return cleaned


def _parse_yandex_serp(
    titles: list[str],
    snippets: list[str],
    isbn: str,
) -> BookRecord | None:
    """Разбирает результаты Yandex SERP в ``BookRecord``.

    Тонкая обёртка над общим ``extract_book_from_serp``: просто
    выбрасывает служебные блоки Yandex перед парсингом.
    """
    return extract_book_from_serp(
        _filter_service_titles(titles),
        isbn,
        snippets=snippets,
    )


def _needs_result_page_enrichment(book: BookRecord | None, titles: list[str]) -> bool:
    """Определяет, стоит ли добирать метаданные со страниц результатов."""
    if book is None:
        return True
    if not book.author:
        return True

    return any(("..." in raw_title or "…" in raw_title) and book.title in raw_title for raw_title in titles)


def _merge_result_page_book(base_book: BookRecord | None, enriched_book: BookRecord | None) -> BookRecord | None:
    """Мержит базовый результат SERP с более полными метаданными страницы."""
    if base_book is None:
        return enriched_book
    if enriched_book is None:
        return base_book

    def title_rank(title: str) -> tuple[int, int]:
        lowered = title.lower()
        penalty = sum(marker in lowered for marker in YANDEX_TITLE_NOISE_MARKERS)
        return penalty, -len(title)

    better_title = min((base_book.title, enriched_book.title), key=title_rank)

    return base_book.model_copy(
        update={
            "title": better_title,
            "author": enriched_book.author or base_book.author,
        },
    )


def _is_external_result_link(href: str | None) -> bool:
    """Оставляет только внешние ссылки на карточки/страницы книг."""
    if not href or not href.startswith("http"):
        return False
    lowered = href.lower()
    return not any(marker in lowered for marker in YANDEX_INTERNAL_HOST_MARKERS)


async def _collect_result_page_candidates(page) -> list[tuple[str, str]]:
    """Собирает верхние внешние ссылки из поисковой выдачи Yandex."""
    links = page.locator("a[href]")
    count = min(await links.count(), YANDEX_LINK_LIMIT)
    candidates: list[tuple[str, str]] = []
    seen_hrefs: set[str] = set()
    for index in range(count):
        link = links.nth(index)
        href = await link.get_attribute("href")
        if not _is_external_result_link(href) or href in seen_hrefs:
            continue
        text = (await link.inner_text()).strip()
        if not text:
            continue
        candidates.append((text, href))
        seen_hrefs.add(href)
        if len(candidates) >= YANDEX_ENRICH_LINK_LIMIT:
            break
    return candidates


async def _fetch_book_from_result_pages(context, isbn: str, result_links: list[tuple[str, str]]) -> BookRecord | None:
    """Пробует добрать title/author с верхних страниц результатов поиска."""
    from playwright.async_api import Error as PlaywrightError  # noqa: PLC0415
    from playwright.async_api import TimeoutError as PlaywrightTimeoutError  # noqa: PLC0415

    best_book: BookRecord | None = None
    for link_text, href in result_links:
        page = await context.new_page()
        try:
            await page.goto(
                href,
                wait_until="domcontentloaded",
                timeout=YANDEX_RESULT_PAGE_TIMEOUT_MS,
            )
            with contextlib.suppress(PlaywrightTimeoutError):
                await page.wait_for_load_state(
                    "networkidle",
                    timeout=YANDEX_RESULT_PAGE_TIMEOUT_MS,
                )

            h1_titles = [text.strip() for text in await page.locator("h1").all_text_contents() if text.strip()]
            titles = [*h1_titles, link_text]
            if not h1_titles:
                titles.insert(0, (await page.title()).strip())

            snippets: list[str] = []
            meta_description = page.locator('meta[name="description"]')
            if await meta_description.count():
                content = await meta_description.first.get_attribute("content")
                if content:
                    snippets.append(content.strip())

            author_texts = await page.locator(
                'a[href*="author"], a[href*="kauthor"], [itemprop="author"]',
            ).all_text_contents()
            snippets.extend(f"Автор {text.strip()}" for text in author_texts if text.strip())

            book = extract_book_from_serp(titles, isbn, snippets=snippets)
            if book is not None:
                best_book = _merge_result_page_book(best_book, book)
        except PlaywrightError as exc:
            logger.warning(
                "Ошибка Playwright при обогащении результата Yandex (ISBN %s, url=%s): %s — %s",
                isbn,
                href,
                type(exc).__name__,
                exc,
            )
        finally:
            await page.close()

    return best_book


async def fetch_from_yandex(
    isbn: str,
    _client: httpx.AsyncClient,
) -> BookRecord | None:
    """Ищет книгу по ISBN через Yandex с помощью Playwright+stealth.

    Аргумент ``_client`` не используется — Yandex нельзя брать через
    обычный HTTP, нужен headless-браузер. Клиент остаётся в сигнатуре
    ради совместимости с другими провайдерами в ``lookup.fetch_book_by_isbn``.

    Guard-условия (любое возвращает ``None`` мгновенно):
    - ``YANDEX_ENABLED`` не равен ``"1"``;
    - ``playwright`` или ``playwright-stealth`` не установлены.
    """
    if os.environ.get(YANDEX_ENABLED_ENV) != "1":
        return None

    try:
        from playwright.async_api import (  # noqa: PLC0415
            Error as PlaywrightError,
        )
        from playwright.async_api import (  # noqa: PLC0415
            TimeoutError as PlaywrightTimeoutError,
        )
        from playwright.async_api import (  # noqa: PLC0415
            async_playwright,
        )
        from playwright_stealth import Stealth  # noqa: PLC0415
    except ImportError as exc:
        logger.warning(
            "YANDEX_ENABLED=1, но не установлен playwright/playwright-stealth: %s",
            exc,
        )
        return None

    url = YANDEX_SEARCH_URL.format(isbn=isbn)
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
                page = await context.new_page()
                await page.goto(
                    url,
                    wait_until="domcontentloaded",
                    timeout=YANDEX_NAV_TIMEOUT_MS,
                )
                with contextlib.suppress(PlaywrightTimeoutError):
                    await page.wait_for_load_state(
                        "networkidle",
                        timeout=YANDEX_NETWORK_IDLE_TIMEOUT_MS,
                    )
                await asyncio.sleep(YANDEX_STEALTH_SETTLE_SECONDS)

                page_title = await page.title()
                page_html = await page.content()
                if _looks_like_captcha(page_title, page_html):
                    logger.warning(
                        "Yandex вернул SmartCaptcha для ISBN %s (title=%r)",
                        isbn,
                        page_title,
                    )
                    return None

                titles = (await page.locator("h2").all_text_contents())[:YANDEX_H2_LIMIT]
                snippets = (
                    await page.locator(
                        "div.OrganicTextContentSpan, .organic__text, .VanillaReact",
                    ).all_text_contents()
                )[:YANDEX_SNIPPET_LIMIT]
                result_links = await _collect_result_page_candidates(page)

                book = _parse_yandex_serp(titles, snippets, isbn)
                if _needs_result_page_enrichment(book, titles):
                    enriched_book = await _fetch_book_from_result_pages(
                        context,
                        isbn,
                        result_links,
                    )
                    book = _merge_result_page_book(book, enriched_book)
                return book
            finally:
                await browser.close()
    except PlaywrightError as exc:
        logger.warning(
            "Ошибка Playwright при поиске через Yandex (ISBN %s): %s — %s",
            isbn,
            type(exc).__name__,
            exc,
        )
        return None
    except (KeyError, TypeError, ValueError) as exc:
        logger.warning(
            "Ошибка парсинга результатов Yandex (ISBN %s): %s — %s",
            isbn,
            type(exc).__name__,
            exc,
        )
        return None
