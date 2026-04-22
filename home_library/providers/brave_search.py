"""Brave Search Playwright provider for benchmark-only ISBN lookup."""

from __future__ import annotations

import httpx

from home_library.providers._playwright_fetch import build_search_url
from home_library.providers._playwright_fetch import fetch_page_snapshot
from home_library.providers._serp_parser import extract_book_from_serp

BRAVE_SEARCH_URL = "https://search.brave.com/search?q={query_plus}&source=web"


async def fetch_from_brave_search(isbn: str, _client: httpx.AsyncClient) -> object | None:
    """Ищет книгу по ISBN через Brave Search SERP."""
    del _client
    snapshot = await fetch_page_snapshot(
        build_search_url(BRAVE_SEARCH_URL, f"ISBN {isbn}"),
        heading_selectors=("h2", "h3"),
        snippet_selectors=("p.snippet", "div.snippet", "div[slot=description]"),
    )
    if snapshot is None:
        return None
    return extract_book_from_serp(snapshot.headings, isbn, snippets=snapshot.snippets)
