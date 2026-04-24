"""Google Search Playwright provider for benchmark-only ISBN lookup."""

from __future__ import annotations

import httpx

from home_library.providers._playwright_fetch import build_search_url
from home_library.providers._playwright_fetch import fetch_page_snapshot
from home_library.providers._serp_parser import extract_book_from_serp

GOOGLE_SEARCH_URL = "https://www.google.com/search?q={query_plus}&hl=ru"


async def fetch_from_google_search(isbn: str, _client: httpx.AsyncClient) -> object | None:
    """Ищет книгу по ISBN через Google Search SERP."""
    del _client
    snapshot = await fetch_page_snapshot(
        build_search_url(GOOGLE_SEARCH_URL, f"ISBN {isbn}"),
        heading_selectors=("h3",),
        snippet_selectors=("div.VwiC3b", "div[data-sncf='1']"),
    )
    if snapshot is None:
        return None
    return extract_book_from_serp(snapshot.headings, isbn, snippets=snapshot.snippets)
