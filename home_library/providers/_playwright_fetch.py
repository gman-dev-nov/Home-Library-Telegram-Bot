"""Общие helper-функции Playwright для benchmark-only провайдеров."""

from __future__ import annotations

import asyncio
import contextlib
import html
import importlib.util
import json
import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote, urljoin

from home_library.domain.models import BookRecord

PLAYWRIGHT_USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
)
PLAYWRIGHT_NAV_TIMEOUT_MS = 30_000
PLAYWRIGHT_NETWORK_IDLE_TIMEOUT_MS = 10_000
PLAYWRIGHT_SETTLE_SECONDS = 1

JSON_LD_PATTERN = re.compile(
    r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(?P<body>.*?)</script>',
    re.DOTALL | re.IGNORECASE,
)
META_PATTERN = re.compile(
    r'<meta[^>]+(?:property|name)=["\'](?P<name>[^"\']+)["\'][^>]+content=["\'](?P<content>[^"\']*)["\'][^>]*>',
    re.IGNORECASE,
)
TITLE_PATTERN = re.compile(r"<title>(?P<title>.*?)</title>", re.DOTALL | re.IGNORECASE)
HREF_PATTERN = re.compile(r'href=["\'](?P<href>[^"\']+)["\']', re.IGNORECASE)
SITE_SUFFIX_PATTERN = re.compile(
    r"\s*(?:\||-|:|—)\s*(?:Google Search|Brave Search|Литрес|ЛитРес|Ozon|Wildberries|Яндекс Книги|MyBook|Яндекс)\s*$",
    re.IGNORECASE,
)
AUTHOR_DESCRIPTION_PATTERN = re.compile(
    r"(?:автор|author)[:\s]+(?P<author>[A-ZА-ЯЁ][^.;|]{2,120})",
    re.IGNORECASE,
)


@dataclass(slots=True)
class PlaywrightPageSnapshot:
    """Снимок страницы, достаточный для грубого парсинга книги."""

    url: str
    title: str
    html: str
    headings: list[str]
    snippets: list[str]
    description: str = ""


def playwright_available() -> bool:
    """Проверяет наличие playwright и playwright-stealth."""
    try:
        playwright_spec = importlib.util.find_spec("playwright")
        stealth_spec = importlib.util.find_spec("playwright_stealth")
    except ModuleNotFoundError:
        return False
    return playwright_spec is not None and stealth_spec is not None


async def fetch_page_snapshot(
    url: str,
    *,
    heading_selectors: tuple[str, ...] = ("h1", "h2", "h3"),
    snippet_selectors: tuple[str, ...] = (),
    wait_selector: str | None = None,
) -> PlaywrightPageSnapshot | None:
    """Открывает страницу в Playwright и возвращает её снимок."""
    if not playwright_available():
        return None

    from playwright.async_api import TimeoutError as PlaywrightTimeoutError  # noqa: PLC0415
    from playwright.async_api import async_playwright  # noqa: PLC0415
    from playwright_stealth import Stealth  # noqa: PLC0415

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(
            headless=True,
            args=["--disable-blink-features=AutomationControlled"],
        )
        try:
            context = await browser.new_context(
                user_agent=PLAYWRIGHT_USER_AGENT,
                locale="ru-RU",
                timezone_id="Europe/Moscow",
                viewport={"width": 1280, "height": 900},
            )
            await Stealth().apply_stealth_async(context)
            page = await context.new_page()
            await page.goto(url, wait_until="domcontentloaded", timeout=PLAYWRIGHT_NAV_TIMEOUT_MS)
            with contextlib.suppress(PlaywrightTimeoutError):
                await page.wait_for_load_state("networkidle", timeout=PLAYWRIGHT_NETWORK_IDLE_TIMEOUT_MS)
            if wait_selector:
                with contextlib.suppress(PlaywrightTimeoutError):
                    await page.locator(wait_selector).first.wait_for(timeout=5_000)
            await asyncio.sleep(PLAYWRIGHT_SETTLE_SECONDS)

            title = await page.title()
            html_text = await page.content()
            headings: list[str] = []
            for selector in heading_selectors:
                headings.extend(await page.locator(selector).all_text_contents())
            snippets: list[str] = []
            for selector in snippet_selectors:
                snippets.extend(await page.locator(selector).all_text_contents())
            return PlaywrightPageSnapshot(
                url=page.url,
                title=title,
                html=html_text,
                headings=[item.strip() for item in headings if item.strip()],
                snippets=[item.strip() for item in snippets if item.strip()],
                description=_extract_meta_content(html_text, "description"),
            )
        finally:
            await browser.close()


def build_search_url(base: str, query: str) -> str:
    """Собирает URL поиска с URL-encoded query."""
    return base.format(query=quote(query), query_plus=quote(query, safe=""))


def find_first_matching_link(
    snapshot: PlaywrightPageSnapshot, *, base_url: str, patterns: tuple[str, ...]
) -> str | None:
    """Возвращает первую ссылку, подходящую под паттерны."""
    for href in HREF_PATTERN.findall(snapshot.html):
        normalized_href = html.unescape(href)
        absolute = urljoin(base_url, normalized_href)
        for pattern in patterns:
            if re.search(pattern, absolute, re.IGNORECASE):
                return absolute
    return None


def _extract_meta_content(html_text: str, meta_name: str) -> str:
    for match in META_PATTERN.finditer(html_text):
        if match.group("name").casefold() == meta_name.casefold():
            return html.unescape(match.group("content")).strip()
    return ""


def _normalize_author_value(value: Any) -> str:
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, dict):
        for key in ("name", "title"):
            if isinstance(value.get(key), str):
                return value[key].strip()
    if isinstance(value, list):
        authors = [_normalize_author_value(item) for item in value]
        return ", ".join(item for item in authors if item)
    return ""


def _collect_json_ld_candidates(value: Any) -> list[BookRecord]:
    candidates: list[BookRecord] = []
    if isinstance(value, list):
        for item in value:
            candidates.extend(_collect_json_ld_candidates(item))
        return candidates

    if not isinstance(value, dict):
        return candidates

    title = ""
    for key in ("name", "headline", "title"):
        if isinstance(value.get(key), str):
            title = value[key].strip()
            break

    author = _normalize_author_value(value.get("author"))
    url = value.get("url") if isinstance(value.get("url"), str) else ""
    publisher = _normalize_author_value(value.get("publisher"))
    if title:
        candidates.append(BookRecord(title=title, author=author, publisher=publisher, link=url))

    for nested in value.values():
        candidates.extend(_collect_json_ld_candidates(nested))
    return candidates


def extract_book_candidates_from_html(html_text: str) -> list[BookRecord]:
    """Пытается извлечь кандидатов книги из JSON-LD и meta-тегов HTML."""
    candidates: list[BookRecord] = []
    for match in JSON_LD_PATTERN.finditer(html_text):
        body = html.unescape(match.group("body")).strip()
        if not body:
            continue
        try:
            data = json.loads(body)
        except json.JSONDecodeError:
            continue
        candidates.extend(_collect_json_ld_candidates(data))

    og_title = _extract_meta_content(html_text, "og:title")
    description = _extract_meta_content(html_text, "description") or _extract_meta_content(html_text, "og:description")
    if og_title:
        author_match = AUTHOR_DESCRIPTION_PATTERN.search(description)
        candidates.append(
            BookRecord(
                title=og_title,
                author=author_match.group("author").strip() if author_match else "",
            ),
        )
    return candidates


def clean_provider_title(title: str) -> str:
    """Очищает title/meta title от хвостов сайта."""
    return SITE_SUFFIX_PATTERN.sub("", title).strip(" |:-—")


def choose_best_book_candidate(
    candidates: list[BookRecord],
    *,
    isbn: str,
    fallback_title: str = "",
    fallback_author: str = "",
    fallback_link: str = "",
) -> BookRecord | None:
    """Выбирает лучший кандидат из HTML-метаданных."""
    normalized: list[BookRecord] = []
    for candidate in candidates:
        title = clean_provider_title(candidate.title)
        author = candidate.author.strip()
        if title:
            normalized.append(
                BookRecord(
                    title=title,
                    author=author,
                    publisher=candidate.publisher,
                    link=candidate.link or fallback_link,
                    isbn=isbn,
                ),
            )
    if normalized:
        normalized.sort(key=lambda item: (bool(item.author), len(item.title), len(item.author)), reverse=True)
        return normalized[0]
    if fallback_title:
        return BookRecord(
            title=clean_provider_title(fallback_title), author=fallback_author, link=fallback_link, isbn=isbn
        )
    return None


def extract_book_from_snapshot(snapshot: PlaywrightPageSnapshot, *, isbn: str) -> BookRecord | None:
    """Пытается извлечь книгу из snapshot страницы."""
    candidates = extract_book_candidates_from_html(snapshot.html)
    return choose_best_book_candidate(
        candidates,
        isbn=isbn,
        fallback_title=snapshot.title,
        fallback_author="",
        fallback_link=snapshot.url,
    )
