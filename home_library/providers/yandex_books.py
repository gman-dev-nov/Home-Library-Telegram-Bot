"""Yandex Books benchmark-only provider via Yandex site search."""

from __future__ import annotations

import httpx

from home_library.providers._playwright_fetch import fetch_page_snapshot
from home_library.providers.yandex import _parse_yandex_serp

YANDEX_BOOKS_SEARCH_URL = "https://ya.ru/search/?text=site%3Abooks.yandex.ru%20ISBN%20{isbn}"


async def fetch_from_yandex_books(isbn: str, _client: httpx.AsyncClient) -> object | None:
    """Ищет книгу по ISBN по домену Яндекс Книг через Yandex Search."""
    del _client
    snapshot = await fetch_page_snapshot(
        YANDEX_BOOKS_SEARCH_URL.format(isbn=isbn),
        heading_selectors=("h2",),
        snippet_selectors=("div.OrganicTextContentSpan", ".organic__text", ".VanillaReact"),
    )
    if snapshot is None:
        return None
    return _parse_yandex_serp(snapshot.headings, snapshot.snippets, isbn)
