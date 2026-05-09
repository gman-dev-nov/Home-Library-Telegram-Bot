"""Отладочный прогон Yandex lookup через Playwright.

Печатает сырые заголовки выдачи, сниппеты, верхние ссылки и результат
текущего парсера для указанного ISBN.
"""

from __future__ import annotations

import asyncio
import os
import pathlib
import sys

import httpx
from playwright.async_api import TimeoutError as PlaywrightTimeoutError
from playwright.async_api import async_playwright
from playwright_stealth import Stealth

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from home_library.providers.yandex import (
    YANDEX_NAV_TIMEOUT_MS,
    YANDEX_NETWORK_IDLE_TIMEOUT_MS,
    YANDEX_SEARCH_URL,
    YANDEX_SNIPPET_LIMIT,
    YANDEX_STEALTH_SETTLE_SECONDS,
    YANDEX_USER_AGENT,
    fetch_from_yandex,
)


async def main(isbn: str) -> None:
    os.environ["YANDEX_ENABLED"] = "1"

    async with httpx.AsyncClient(timeout=10) as client:
        parsed = await fetch_from_yandex(isbn, client)
        print("PARSED:")
        print(parsed.model_dump() if parsed else None)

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
                YANDEX_SEARCH_URL.format(isbn=isbn),
                wait_until="domcontentloaded",
                timeout=YANDEX_NAV_TIMEOUT_MS,
            )
            try:
                await page.wait_for_load_state(
                    "networkidle",
                    timeout=YANDEX_NETWORK_IDLE_TIMEOUT_MS,
                )
            except PlaywrightTimeoutError:
                pass
            await asyncio.sleep(YANDEX_STEALTH_SETTLE_SECONDS)

            print("\nPAGE TITLE:")
            print(await page.title())

            print("\nH2:")
            for item in (await page.locator("h2").all_text_contents())[:15]:
                print(repr(item))

            print("\nSNIPPETS:")
            for item in (
                await page.locator(
                    "div.OrganicTextContentSpan, .organic__text, .VanillaReact",
                ).all_text_contents()
            )[:YANDEX_SNIPPET_LIMIT]:
                print(repr(item))

            print("\nLINKS:")
            links = page.locator("a[href]")
            count = min(await links.count(), 40)
            for index in range(count):
                link = links.nth(index)
                text = (await link.inner_text()).strip()
                href = await link.get_attribute("href")
                if text:
                    print({"text": text, "href": href})
        finally:
            await browser.close()


if __name__ == "__main__":
    if len(sys.argv) != 2:
        msg = "Usage: venv/bin/python scripts/yandex_lookup_debug.py <isbn>"
        raise SystemExit(msg)
    asyncio.run(main(sys.argv[1]))
