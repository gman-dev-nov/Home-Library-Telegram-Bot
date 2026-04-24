"""Wildberries Playwright provider for benchmark-only ISBN lookup."""

from __future__ import annotations

import httpx

from home_library.providers._playwright_fetch import fetch_page_snapshot
from home_library.providers.yandex import _parse_yandex_serp

WILDBERRIES_SEARCH_URL = "https://ya.ru/search/?text=site%3Awildberries.ru%20ISBN%20{isbn}"


async def fetch_from_wildberries(isbn: str, _client: httpx.AsyncClient) -> object | None:
    """Ищет книгу по ISBN через Wildberries."""
    del _client
    snapshot = await fetch_page_snapshot(
        WILDBERRIES_SEARCH_URL.format(isbn=isbn),
        heading_selectors=("h2",),
        snippet_selectors=("div.OrganicTextContentSpan", ".organic__text", ".VanillaReact"),
        wait_selector="body",
    )
    if snapshot is None:
        return None
    return _parse_yandex_serp(snapshot.headings, snapshot.snippets, isbn)
