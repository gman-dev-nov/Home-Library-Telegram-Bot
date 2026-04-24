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

    return _parse_yandex_serp(titles, snippets, isbn)
