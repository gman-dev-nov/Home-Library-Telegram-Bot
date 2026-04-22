"""CLI-бенчмарк книжных провайдеров.

Поддерживает два режима:
- ``search-isbn``: поиск ISBN по ``author`` + ``title``;
- ``resolve-metadata``: поиск метаданных по ISBN.

Скрипт читает книги из ``library.db`` и печатает только таблицы,
без JSON-выгрузок.
"""

from __future__ import annotations

import argparse
import asyncio
import importlib.util
import logging
import os
import re
from collections import Counter
from dataclasses import dataclass
from typing import Callable

import httpx

from home_library import config
from home_library.domain.models import BookRecord
from home_library.providers.brave_search import fetch_from_brave_search
from home_library.providers import yandex
from home_library.providers.google_search import fetch_from_google_search
from home_library.providers.litres import fetch_from_litres
from home_library.providers.mybook import fetch_from_mybook
from home_library.providers.ozon import fetch_from_ozon
from home_library.providers._playwright_fetch import playwright_available
from home_library.providers._serp_parser import extract_book_from_serp
from home_library.providers.google_books import fetch_from_google_books
from home_library.providers.labirint import _parse_labirint_book_page
from home_library.providers.labirint import fetch_from_labirint
from home_library.providers.piter import fetch_from_piter
from home_library.providers.wildberries import fetch_from_wildberries
from home_library.providers.yandex_books import fetch_from_yandex_books
from home_library.storage.sqlite import get_all_books

logger = logging.getLogger(__name__)

PROVIDER_ERROR = "error"
PROVIDER_NOT_FOUND = "not_found"
PROVIDER_FOUND = "found"
PROVIDER_DISABLED = "disabled"
PROVIDER_MISSING_DEPS = "missing_deps"

SEARCH_FETCH_LIMIT = 3
BENCHMARK_CONCURRENCY = 8
ISBN13_PATTERN = re.compile(r"\b97[89](?:[\-\s]?\d){10}\b")
ISBN10_PATTERN = re.compile(r"\b\d(?:[\-\s]?\d){8}[\dXx]\b")
NON_ALNUM_PATTERN = re.compile(r"[^\w\s]+", re.UNICODE)
SPACE_PATTERN = re.compile(r"\s+")


@dataclass(slots=True)
class ProviderRunResult:
    """Результат одного провайдера для одной книги."""

    provider_name: str
    status: str
    book: BookRecord | None = None
    detail: str = ""


@dataclass(slots=True)
class BenchmarkProvider:
    """Провайдер, участвующий в бенчмарке."""

    name: str
    search_isbn: Callable[[BookRecord, httpx.AsyncClient], asyncio.Future]
    resolve_metadata: Callable[[str, httpx.AsyncClient], asyncio.Future]
    supports_search_isbn: bool = True
    supports_resolve_metadata: bool = True


@dataclass(slots=True)
class SearchIsbnStats:
    """Агрегированная статистика поиска ISBN."""

    provider_name: str
    raw_found: int = 0
    verified: int = 0
    not_found: int = 0
    disabled: int = 0
    missing_deps: int = 0
    errors: int = 0

    @property
    def precision(self) -> float:
        if self.raw_found == 0:
            return 0.0
        return self.verified / self.raw_found


@dataclass(slots=True)
class ResolveMetadataStats:
    """Агрегированная статистика обратного поиска метаданных."""

    provider_name: str
    coverage: int = 0
    title_match: int = 0
    author_match: int = 0
    full_match: int = 0
    not_found: int = 0
    disabled: int = 0
    missing_deps: int = 0
    errors: int = 0


def _normalize_text(value: str) -> str:
    """Нормализует строку для грубого сопоставления."""
    normalized = value.casefold().replace("ё", "е")
    normalized = NON_ALNUM_PATTERN.sub(" ", normalized)
    normalized = SPACE_PATTERN.sub(" ", normalized)
    return normalized.strip()


def _title_matches(expected: str, actual: str) -> bool:
    """Проверяет грубое совпадение названия книги."""
    expected_normalized = _normalize_text(expected)
    actual_normalized = _normalize_text(actual)
    if not expected_normalized or not actual_normalized:
        return False
    return (
        expected_normalized == actual_normalized
        or expected_normalized in actual_normalized
        or actual_normalized in expected_normalized
    )


def _author_matches(expected: str, actual: str) -> bool:
    """Проверяет грубое совпадение автора по набору токенов."""
    expected_tokens = {token for token in _normalize_text(expected).split() if len(token) > 1}
    actual_tokens = {token for token in _normalize_text(actual).split() if len(token) > 1}
    if not expected_tokens or not actual_tokens:
        return False
    overlap = expected_tokens & actual_tokens
    return len(overlap) >= min(2, len(expected_tokens), len(actual_tokens))


def _book_match_score(expected: BookRecord, candidate: BookRecord) -> int:
    """Возвращает грубую оценку совпадения книги с кандидатом."""
    score = 0
    if _title_matches(expected.title, candidate.title):
        score += 2
    if expected.author and candidate.author and _author_matches(expected.author, candidate.author):
        score += 2
    elif not expected.author and candidate.author:
        score += 1
    return score


def _pick_isbn(text: str) -> str:
    """Достаёт наиболее правдоподобный ISBN из текста."""
    candidates: list[str] = []
    for pattern in (ISBN13_PATTERN, ISBN10_PATTERN):
        for match in pattern.findall(text):
            normalized = re.sub(r"[^\dXx]", "", match)
            if len(normalized) in {config.ISBN10_LENGTH, config.ISBN13_LENGTH}:
                candidates.append(normalized.upper())

    if not candidates:
        return ""

    counts = Counter(candidates)
    best, _count = max(
        counts.items(),
        key=lambda item: (item[1], len(item[0]) == config.ISBN13_LENGTH, len(item[0]), item[0]),
    )
    return best


def _yandex_precheck() -> str | None:
    """Возвращает причину, по которой Yandex недоступен, или ``None``."""
    if os.environ.get(yandex.YANDEX_ENABLED_ENV) != "1":
        return PROVIDER_DISABLED
    try:
        playwright_spec = importlib.util.find_spec("playwright")
        stealth_spec = importlib.util.find_spec("playwright_stealth")
    except ModuleNotFoundError:
        return PROVIDER_MISSING_DEPS
    if playwright_spec is None:
        return PROVIDER_MISSING_DEPS
    if stealth_spec is None:
        return PROVIDER_MISSING_DEPS
    return None


def _playwright_precheck() -> str | None:
    """Возвращает причину недоступности Playwright benchmark-провайдеров."""
    return None if playwright_available() else PROVIDER_MISSING_DEPS


async def _fetch_labirint_page_by_query(query: str, client: httpx.AsyncClient) -> str:
    """Возвращает HTML поисковой страницы Labirint по текстовому запросу."""
    response = await client.get(
        config.LABIRINT_SEARCH_URL.format(isbn=query),
        headers=config.LABIRINT_HEADERS,
        follow_redirects=True,
    )
    response.raise_for_status()
    return response.text


async def _search_isbn_via_labirint(book: BookRecord, client: httpx.AsyncClient) -> ProviderRunResult:
    """Ищет ISBN по автору и названию через Labirint."""
    try:
        query = " ".join(part for part in (book.author, book.title) if part)
        search_html = await _fetch_labirint_page_by_query(query, client)
        book_ids = re.findall(r'data-product-id="(\d+)"', search_html)
        if not book_ids:
            return ProviderRunResult("Labirint", PROVIDER_NOT_FOUND)

        best_match: BookRecord | None = None
        best_score = -1
        for book_id in book_ids[:SEARCH_FETCH_LIMIT]:
            book_url = f"https://www.labirint.ru/books/{book_id}/"
            page = await client.get(book_url, headers=config.LABIRINT_HEADERS, follow_redirects=True)
            if page.status_code != 200:
                continue
            parsed = _parse_labirint_book_page(page.text, book_url, "")
            if parsed is None:
                continue
            isbn = _pick_isbn(page.text)
            if not isbn:
                continue
            parsed.isbn = isbn
            score = _book_match_score(book, parsed)
            if score > best_score:
                best_match = parsed
                best_score = score
            if score >= 4:
                break
        if best_match is not None:
            return ProviderRunResult("Labirint", PROVIDER_FOUND, book=best_match)
        return ProviderRunResult("Labirint", PROVIDER_NOT_FOUND)
    except Exception as exc:  # noqa: BLE001
        return ProviderRunResult("Labirint", PROVIDER_ERROR, detail=str(exc))


async def _search_isbn_via_google(book: BookRecord, client: httpx.AsyncClient) -> ProviderRunResult:
    """Ищет ISBN по автору и названию через Google Books."""
    try:
        query = f"intitle:{book.title} inauthor:{book.author}" if book.author else f"intitle:{book.title}"
        response = await client.get(config.GOOGLE_BOOKS_URL, params={"q": query})
        response.raise_for_status()
        data = response.json()
        items = data.get("items", [])
        best_match: BookRecord | None = None
        best_score = -1
        for item in items[:SEARCH_FETCH_LIMIT]:
            info = item.get("volumeInfo", {})
            identifiers = info.get("industryIdentifiers", [])
            isbn = ""
            for identifier in identifiers:
                candidate = str(identifier.get("identifier", "")).replace("-", "")
                if len(candidate) == config.ISBN13_LENGTH:
                    isbn = candidate
                    break
                if len(candidate) == config.ISBN10_LENGTH and not isbn:
                    isbn = candidate
            if not isbn:
                continue
            candidate = BookRecord(
                title=info.get("title", ""),
                author=", ".join(info.get("authors", [])),
                publisher=info.get("publisher", ""),
                isbn=isbn,
            )
            score = _book_match_score(book, candidate)
            if score > best_score:
                best_match = candidate
                best_score = score
            if score >= 4:
                break
        if best_match is not None:
            return ProviderRunResult("Google Books", PROVIDER_FOUND, book=best_match)
        return ProviderRunResult("Google Books", PROVIDER_NOT_FOUND)
    except Exception as exc:  # noqa: BLE001
        return ProviderRunResult("Google Books", PROVIDER_ERROR, detail=str(exc))


async def _search_isbn_via_piter(book: BookRecord, client: httpx.AsyncClient) -> ProviderRunResult:
    """Пытается найти ISBN по поиску Piter и странице продукта."""
    try:
        query = " ".join(part for part in (book.author, book.title) if part)
        response = await client.get(config.PITER_SEARCH_URL, params={"q": query})
        response.raise_for_status()
        products = response.json()
        if not isinstance(products, list) or not products:
            return ProviderRunResult("Piter", PROVIDER_NOT_FOUND)

        best_match: BookRecord | None = None
        best_score = -1
        for product in products[:SEARCH_FETCH_LIMIT]:
            product_url = str(product.get("url", ""))
            if not product_url:
                continue
            page = await client.get(config.PITER_BOOK_URL.format(url=product_url), follow_redirects=True)
            if page.status_code != 200:
                continue
            isbn = _pick_isbn(page.text)
            if not isbn:
                continue
            candidate = BookRecord(
                title=str(product.get("title", "")),
                author=book.author,
                publisher="Питер",
                isbn=isbn,
                link=config.PITER_BOOK_URL.format(url=product_url),
            )
            score = _book_match_score(book, candidate)
            if score > best_score:
                best_match = candidate
                best_score = score
            if score >= 4:
                break
        if best_match is not None:
            return ProviderRunResult("Piter", PROVIDER_FOUND, book=best_match)
        return ProviderRunResult("Piter", PROVIDER_NOT_FOUND)
    except Exception as exc:  # noqa: BLE001
        return ProviderRunResult("Piter", PROVIDER_ERROR, detail=str(exc))


async def _search_isbn_via_ddg(book: BookRecord, client: httpx.AsyncClient) -> ProviderRunResult:
    """Ищет ISBN через DuckDuckGo по запросу title/author."""
    try:
        query = " ".join(part for part in (book.author, book.title) if part)
        response = await client.get(
            "https://html.duckduckgo.com/html/",
            params={"q": query},
            headers={"User-Agent": "Mozilla/5.0"},
            follow_redirects=True,
        )
        response.raise_for_status()
        titles = re.findall(r'class="result__a"[^>]*>(.*?)</a', response.text, re.DOTALL)
        snippets = re.findall(r'class="result__snippet"[^>]*>(.*?)</(?:a|div)>', response.text, re.DOTALL)
        isbn = _pick_isbn(response.text)
        if not isbn:
            return ProviderRunResult("DuckDuckGo", PROVIDER_NOT_FOUND)
        parsed = extract_book_from_serp(titles[: config.SEARCH_LIMIT], isbn, snippets=snippets[: config.SEARCH_LIMIT])
        if parsed is None:
            parsed = BookRecord(title=book.title, author=book.author, isbn=isbn)
        return ProviderRunResult("DuckDuckGo", PROVIDER_FOUND, book=parsed)
    except Exception as exc:  # noqa: BLE001
        return ProviderRunResult("DuckDuckGo", PROVIDER_ERROR, detail=str(exc))


async def _search_isbn_via_yandex(book: BookRecord, client: httpx.AsyncClient) -> ProviderRunResult:
    """Ищет ISBN через Yandex по запросу title/author."""
    unavailable = _yandex_precheck()
    if unavailable is not None:
        return ProviderRunResult("Yandex", unavailable)

    try:
        from playwright.async_api import async_playwright  # noqa: PLC0415
        from playwright_stealth import Stealth  # noqa: PLC0415
    except ImportError:
        return ProviderRunResult("Yandex", PROVIDER_MISSING_DEPS)

    query = " ".join(part for part in (book.author, book.title) if part)
    url = f"https://ya.ru/search/?text={httpx.QueryParams({'text': query})['text']}"
    del client

    try:
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(
                headless=True,
                args=["--disable-blink-features=AutomationControlled"],
            )
            try:
                context = await browser.new_context(
                    user_agent=yandex.YANDEX_USER_AGENT,
                    locale="ru-RU",
                    timezone_id="Europe/Moscow",
                    viewport={"width": 1280, "height": 900},
                )
                await Stealth().apply_stealth_async(context)
                page = await context.new_page()
                await page.goto(url, wait_until="domcontentloaded", timeout=yandex.YANDEX_NAV_TIMEOUT_MS)
                page_title = await page.title()
                page_html = await page.content()
                if yandex._looks_like_captcha(page_title, page_html):
                    return ProviderRunResult("Yandex", PROVIDER_NOT_FOUND, detail="captcha")
                titles = (await page.locator("h2").all_text_contents())[: yandex.YANDEX_H2_LIMIT]
                snippets = (
                    await page.locator(
                        "div.OrganicTextContentSpan, .organic__text, .VanillaReact",
                    ).all_text_contents()
                )[: yandex.YANDEX_SNIPPET_LIMIT]
            finally:
                await browser.close()
        isbn = _pick_isbn(page_html)
        if not isbn:
            return ProviderRunResult("Yandex", PROVIDER_NOT_FOUND)
        parsed = yandex._parse_yandex_serp(titles, snippets, isbn)
        if parsed is None:
            parsed = BookRecord(title=book.title, author=book.author, isbn=isbn)
        return ProviderRunResult("Yandex", PROVIDER_FOUND, book=parsed)
    except Exception as exc:  # noqa: BLE001
        return ProviderRunResult("Yandex", PROVIDER_ERROR, detail=str(exc))


async def _resolve_via_labirint(isbn: str, client: httpx.AsyncClient) -> ProviderRunResult:
    """Оборачивает Labirint в формат benchmark-результата."""
    try:
        book = await fetch_from_labirint(isbn, client)
        if book is None:
            return ProviderRunResult("Labirint", PROVIDER_NOT_FOUND)
        return ProviderRunResult("Labirint", PROVIDER_FOUND, book=book)
    except Exception as exc:  # noqa: BLE001
        return ProviderRunResult("Labirint", PROVIDER_ERROR, detail=str(exc))


async def _resolve_via_piter(isbn: str, client: httpx.AsyncClient) -> ProviderRunResult:
    """Оборачивает Piter в формат benchmark-результата."""
    try:
        book = await fetch_from_piter(isbn, client)
        if book is None:
            return ProviderRunResult("Piter", PROVIDER_NOT_FOUND)
        return ProviderRunResult("Piter", PROVIDER_FOUND, book=book)
    except Exception as exc:  # noqa: BLE001
        return ProviderRunResult("Piter", PROVIDER_ERROR, detail=str(exc))


async def _resolve_via_google(isbn: str, client: httpx.AsyncClient) -> ProviderRunResult:
    """Оборачивает Google Books в формат benchmark-результата."""
    try:
        book = await fetch_from_google_books(isbn, client)
        if book is None:
            return ProviderRunResult("Google Books", PROVIDER_NOT_FOUND)
        return ProviderRunResult("Google Books", PROVIDER_FOUND, book=book)
    except Exception as exc:  # noqa: BLE001
        return ProviderRunResult("Google Books", PROVIDER_ERROR, detail=str(exc))


async def _resolve_via_ddg(isbn: str, client: httpx.AsyncClient) -> ProviderRunResult:
    """Разрешает ISBN в метаданные через DuckDuckGo."""
    from home_library.providers.ddg import fetch_from_ddg  # noqa: PLC0415

    try:
        book = await fetch_from_ddg(isbn, client)
        if book is None:
            return ProviderRunResult("DuckDuckGo", PROVIDER_NOT_FOUND)
        return ProviderRunResult("DuckDuckGo", PROVIDER_FOUND, book=book)
    except Exception as exc:  # noqa: BLE001
        return ProviderRunResult("DuckDuckGo", PROVIDER_ERROR, detail=str(exc))


async def _resolve_via_yandex(isbn: str, client: httpx.AsyncClient) -> ProviderRunResult:
    """Разрешает ISBN в метаданные через Yandex."""
    unavailable = _yandex_precheck()
    if unavailable is not None:
        return ProviderRunResult("Yandex", unavailable)
    try:
        book = await yandex.fetch_from_yandex(isbn, client)
        if book is None:
            return ProviderRunResult("Yandex", PROVIDER_NOT_FOUND)
        return ProviderRunResult("Yandex", PROVIDER_FOUND, book=book)
    except Exception as exc:  # noqa: BLE001
        return ProviderRunResult("Yandex", PROVIDER_ERROR, detail=str(exc))


async def _search_isbn_unsupported(_book: BookRecord, _client: httpx.AsyncClient) -> ProviderRunResult:
    """Заглушка для провайдеров, поддерживаемых только в resolve benchmark."""
    return ProviderRunResult("unsupported", PROVIDER_DISABLED)


async def _resolve_playwright_provider(
    provider_name: str,
    fetcher: Callable[[str, httpx.AsyncClient], asyncio.Future],
    isbn: str,
    client: httpx.AsyncClient,
) -> ProviderRunResult:
    """Общий wrapper для Playwright-only benchmark providers."""
    unavailable = _playwright_precheck()
    if unavailable is not None:
        return ProviderRunResult(provider_name, unavailable)
    try:
        book = await fetcher(isbn, client)
        if book is None:
            return ProviderRunResult(provider_name, PROVIDER_NOT_FOUND)
        return ProviderRunResult(provider_name, PROVIDER_FOUND, book=book)
    except Exception as exc:  # noqa: BLE001
        return ProviderRunResult(provider_name, PROVIDER_ERROR, detail=str(exc))


async def _resolve_via_google_search(isbn: str, client: httpx.AsyncClient) -> ProviderRunResult:
    return await _resolve_playwright_provider("Google Search", fetch_from_google_search, isbn, client)


async def _resolve_via_brave_search(isbn: str, client: httpx.AsyncClient) -> ProviderRunResult:
    return await _resolve_playwright_provider("Brave Search", fetch_from_brave_search, isbn, client)


async def _resolve_via_litres(isbn: str, client: httpx.AsyncClient) -> ProviderRunResult:
    return await _resolve_playwright_provider("Litres", fetch_from_litres, isbn, client)


async def _resolve_via_ozon(isbn: str, client: httpx.AsyncClient) -> ProviderRunResult:
    return await _resolve_playwright_provider("Ozon", fetch_from_ozon, isbn, client)


async def _resolve_via_wildberries(isbn: str, client: httpx.AsyncClient) -> ProviderRunResult:
    return await _resolve_playwright_provider("Wildberries", fetch_from_wildberries, isbn, client)


async def _resolve_via_yandex_books(isbn: str, client: httpx.AsyncClient) -> ProviderRunResult:
    return await _resolve_playwright_provider("Yandex Books", fetch_from_yandex_books, isbn, client)


async def _resolve_via_mybook(isbn: str, client: httpx.AsyncClient) -> ProviderRunResult:
    return await _resolve_playwright_provider("MyBook", fetch_from_mybook, isbn, client)


def get_benchmark_providers() -> list[BenchmarkProvider]:
    """Возвращает реестр провайдеров для benchmark-CLI."""
    return [
        BenchmarkProvider("Labirint", _search_isbn_via_labirint, _resolve_via_labirint),
        BenchmarkProvider("Piter", _search_isbn_via_piter, _resolve_via_piter),
        BenchmarkProvider("Google Books", _search_isbn_via_google, _resolve_via_google),
        BenchmarkProvider("Yandex", _search_isbn_via_yandex, _resolve_via_yandex),
        BenchmarkProvider("DuckDuckGo", _search_isbn_via_ddg, _resolve_via_ddg),
        BenchmarkProvider(
            "Google Search", _search_isbn_unsupported, _resolve_via_google_search, supports_search_isbn=False
        ),
        BenchmarkProvider(
            "Brave Search", _search_isbn_unsupported, _resolve_via_brave_search, supports_search_isbn=False
        ),
        BenchmarkProvider("Litres", _search_isbn_unsupported, _resolve_via_litres, supports_search_isbn=False),
        BenchmarkProvider("Ozon", _search_isbn_unsupported, _resolve_via_ozon, supports_search_isbn=False),
        BenchmarkProvider(
            "Wildberries", _search_isbn_unsupported, _resolve_via_wildberries, supports_search_isbn=False
        ),
        BenchmarkProvider(
            "Yandex Books", _search_isbn_unsupported, _resolve_via_yandex_books, supports_search_isbn=False
        ),
        BenchmarkProvider("MyBook", _search_isbn_unsupported, _resolve_via_mybook, supports_search_isbn=False),
    ]


def _format_percent(value: float) -> str:
    """Форматирует долю в проценты."""
    return f"{value * 100:.1f}%"


def _render_table(headers: list[str], rows: list[list[object]]) -> str:
    """Рендерит ASCII-таблицу."""
    string_rows = [[str(cell) for cell in row] for row in rows]
    widths = [len(header) for header in headers]
    for row in string_rows:
        for index, cell in enumerate(row):
            widths[index] = max(widths[index], len(cell))

    def render_row(cells: list[str]) -> str:
        return "| " + " | ".join(cell.ljust(widths[index]) for index, cell in enumerate(cells)) + " |"

    divider = "+-" + "-+-".join("-" * width for width in widths) + "-+"
    lines = [divider, render_row(headers), divider]
    lines.extend(render_row(row) for row in string_rows)
    lines.append(divider)
    return "\n".join(lines)


def _build_search_rows(stats: list[SearchIsbnStats]) -> list[list[object]]:
    """Собирает строки таблицы для режима search-isbn."""
    ordered = sorted(stats, key=lambda item: (-item.verified, -item.raw_found, item.provider_name))
    return [
        [
            item.provider_name,
            item.raw_found,
            item.verified,
            _format_percent(item.precision),
            item.not_found,
            item.disabled,
            item.missing_deps,
            item.errors,
        ]
        for item in ordered
    ]


def _build_resolve_rows(stats: list[ResolveMetadataStats]) -> list[list[object]]:
    """Собирает строки таблицы для режима resolve-metadata."""
    ordered = sorted(stats, key=lambda item: (-item.full_match, -item.coverage, item.provider_name))
    return [
        [
            item.provider_name,
            item.coverage,
            item.title_match,
            item.author_match,
            item.full_match,
            item.not_found,
            item.disabled,
            item.missing_deps,
            item.errors,
        ]
        for item in ordered
    ]


async def _run_search_isbn_benchmark(
    books: list[BookRecord], providers: list[BenchmarkProvider]
) -> list[SearchIsbnStats]:
    """Запускает benchmark поиска ISBN."""
    stats = {provider.name: SearchIsbnStats(provider_name=provider.name) for provider in providers}
    semaphore = asyncio.Semaphore(BENCHMARK_CONCURRENCY)

    async def process(
        provider: BenchmarkProvider,
        book: BookRecord,
        client: httpx.AsyncClient,
    ) -> tuple[str, ProviderRunResult, BookRecord]:
        async with semaphore:
            return provider.name, await provider.search_isbn(book, client), book

    async with httpx.AsyncClient(timeout=20) as client:
        tasks = [process(provider, book, client) for book in books for provider in providers]
        for provider_name, result, book in await asyncio.gather(*tasks):
            item = stats[provider_name]
            if result.status == PROVIDER_FOUND:
                item.raw_found += 1
                if (
                    result.book
                    and _title_matches(book.title, result.book.title)
                    and _author_matches(book.author, result.book.author)
                ):
                    item.verified += 1
            elif result.status == PROVIDER_NOT_FOUND:
                item.not_found += 1
            elif result.status == PROVIDER_DISABLED:
                item.disabled += 1
            elif result.status == PROVIDER_MISSING_DEPS:
                item.missing_deps += 1
            else:
                item.errors += 1
    return list(stats.values())


async def _run_resolve_metadata_benchmark(
    books: list[BookRecord], providers: list[BenchmarkProvider]
) -> list[ResolveMetadataStats]:
    """Запускает benchmark обратного поиска по ISBN."""
    stats = {provider.name: ResolveMetadataStats(provider_name=provider.name) for provider in providers}
    semaphore = asyncio.Semaphore(BENCHMARK_CONCURRENCY)

    async def process(
        provider: BenchmarkProvider,
        book: BookRecord,
        client: httpx.AsyncClient,
    ) -> tuple[str, ProviderRunResult, BookRecord]:
        async with semaphore:
            return provider.name, await provider.resolve_metadata(book.isbn, client), book

    async with httpx.AsyncClient(timeout=20) as client:
        tasks = [process(provider, book, client) for book in books if book.isbn for provider in providers]
        for provider_name, result, book in await asyncio.gather(*tasks):
            item = stats[provider_name]
            if result.status == PROVIDER_FOUND and result.book:
                item.coverage += 1
                title_match = _title_matches(book.title, result.book.title)
                author_match = _author_matches(book.author, result.book.author)
                item.title_match += int(title_match)
                item.author_match += int(author_match)
                item.full_match += int(title_match and author_match)
            elif result.status == PROVIDER_NOT_FOUND:
                item.not_found += 1
            elif result.status == PROVIDER_DISABLED:
                item.disabled += 1
            elif result.status == PROVIDER_MISSING_DEPS:
                item.missing_deps += 1
            else:
                item.errors += 1
    return list(stats.values())


def _parse_args() -> argparse.Namespace:
    """Парсит аргументы CLI."""
    parser = argparse.ArgumentParser(description="Provider benchmark for Home Library")
    parser.add_argument(
        "--mode",
        choices=["search-isbn", "resolve-metadata", "all"],
        default="all",
        help="Какой benchmark запускать",
    )
    parser.add_argument("--limit", type=int, default=0, help="Ограничить число книг для прогона")
    parser.add_argument(
        "--providers",
        nargs="*",
        default=[],
        help="Список провайдеров для запуска. По умолчанию запускаются все.",
    )
    return parser.parse_args()


def _filter_books(mode: str, limit: int) -> list[BookRecord]:
    """Возвращает книги для выбранного режима."""
    books = get_all_books()
    if mode == "search-isbn":
        filtered = [book for book in books if not book.isbn]
    elif mode == "resolve-metadata":
        filtered = [book for book in books if book.isbn]
    else:
        filtered = books
    if limit > 0:
        return filtered[:limit]
    return filtered


def _filter_providers(selected_names: list[str]) -> list[BenchmarkProvider]:
    """Оставляет только выбранные провайдеры."""
    providers = get_benchmark_providers()
    if not selected_names:
        return providers
    selected = {name.casefold() for name in selected_names}
    return [provider for provider in providers if provider.name.casefold() in selected]


def _providers_for_mode(mode: str, providers: list[BenchmarkProvider]) -> list[BenchmarkProvider]:
    """Фильтрует провайдеры по поддерживаемому режиму benchmark."""
    if mode == "search-isbn":
        return [provider for provider in providers if provider.supports_search_isbn]
    if mode == "resolve-metadata":
        return [provider for provider in providers if provider.supports_resolve_metadata]
    return providers


async def _main_async() -> int:
    """Основной async-вход для CLI."""
    args = _parse_args()
    providers = _filter_providers(args.providers)
    if not providers:
        raise SystemExit("Не выбрано ни одного провайдера")

    sections: list[str] = []
    if args.mode in {"search-isbn", "all"}:
        search_books = _filter_books("search-isbn", args.limit)
        search_providers = _providers_for_mode("search-isbn", providers)
        search_stats = await _run_search_isbn_benchmark(search_books, search_providers)
        sections.append(f"Search ISBN Benchmark ({len(search_books)} books)")
        sections.append(
            _render_table(
                ["Provider", "Raw Found", "Verified", "Precision", "Not Found", "Disabled", "Missing Deps", "Errors"],
                _build_search_rows(search_stats),
            ),
        )

    if args.mode in {"resolve-metadata", "all"}:
        resolve_books = _filter_books("resolve-metadata", args.limit)
        resolve_providers = _providers_for_mode("resolve-metadata", providers)
        resolve_stats = await _run_resolve_metadata_benchmark(resolve_books, resolve_providers)
        sections.append(f"Resolve Metadata Benchmark ({len(resolve_books)} books)")
        sections.append(
            _render_table(
                [
                    "Provider",
                    "Coverage",
                    "Title Match",
                    "Author Match",
                    "Full Match",
                    "Not Found",
                    "Disabled",
                    "Missing Deps",
                    "Errors",
                ],
                _build_resolve_rows(resolve_stats),
            ),
        )

    print("\n\n".join(sections))
    return 0


def main() -> int:
    """CLI entrypoint."""
    logging.basicConfig(level=logging.WARNING)
    return asyncio.run(_main_async())


if __name__ == "__main__":
    raise SystemExit(main())
