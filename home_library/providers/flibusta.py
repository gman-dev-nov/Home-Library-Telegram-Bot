"""Flibusta OPDS provider.

OPDS — это структурированный Atom/XML каталог книг. Для каталогов
с открытым OPDS (как Flibusta) парсинг получается заметно проще
и стабильнее, чем регулярки по HTML. Используется как дополнительный
fallback после Playwright-поиска по сайтам издательств — на случай
редких или самиздат-книг, которых нет в основных каталогах.

Активируется флагом ``FLIBUSTA_ENABLED=1``: без него провайдер
мгновенно возвращает ``None`` (сайт может быть заблокирован в
конкретном регионе или временно недоступен).
"""

from __future__ import annotations

import logging
import os
from http import HTTPStatus
from xml.etree.ElementTree import Element, ParseError

import defusedxml.ElementTree as ET  # noqa: N817 — алиас под stdlib API
import httpx

from home_library import config
from home_library.domain.models import BookRecord

logger = logging.getLogger(__name__)

ATOM_NS = "{http://www.w3.org/2005/Atom}"
OPDS_NS = "{http://opds-spec.org/2010/catalog}"


def _is_enabled() -> bool:
    """Возвращает ``True``, когда провайдер не выключен через env."""
    return os.environ.get(config.FLIBUSTA_ENABLED_ENV, "0") == "1"


def _text(element: Element | None) -> str:
    """Безопасно достаёт текст элемента, возвращает пустую строку."""
    if element is None or element.text is None:
        return ""
    return element.text.strip()


def _first_alternate_link(entry: Element) -> str:
    """Находит ссылку на карточку книги (rel=alternate или просто первая)."""
    for link in entry.findall(f"{ATOM_NS}link"):
        rel = link.get("rel", "")
        if rel == "alternate" or rel.startswith("http://opds-spec.org/acquisition"):
            href = link.get("href", "")
            if href:
                return href
    # fallback: любая первая ссылка
    for link in entry.findall(f"{ATOM_NS}link"):
        href = link.get("href", "")
        if href:
            return href
    return ""


def _absolute_link(href: str) -> str:
    """Превращает относительный path в полную URL до Flibusta."""
    if href.startswith("http"):
        return href
    return config.FLIBUSTA_OPDS_BASE_URL + href


def _parse_first_entry(feed_xml: str) -> dict[str, str] | None:
    """Парсит OPDS Atom feed и возвращает данные первой книги."""
    try:
        root = ET.fromstring(feed_xml)
    except ParseError as exc:
        logger.warning("Flibusta: невалидный OPDS XML: %s", exc)
        return None

    entry = root.find(f"{ATOM_NS}entry")
    if entry is None:
        return None

    title = _text(entry.find(f"{ATOM_NS}title"))
    author = _text(entry.find(f"{ATOM_NS}author/{ATOM_NS}name"))
    summary = _text(entry.find(f"{ATOM_NS}summary"))
    category_terms = [cat.get("label") or cat.get("term") or "" for cat in entry.findall(f"{ATOM_NS}category")]
    topics = ", ".join(t for t in category_terms if t)
    href = _first_alternate_link(entry)

    if not title:
        return None

    return {
        "title": title,
        "author": author,
        "topics": topics,
        "summary": summary,
        "link": _absolute_link(href),
    }


async def fetch_from_flibusta(isbn: str, client: httpx.AsyncClient) -> BookRecord | None:
    """Ищет книгу в OPDS-каталоге Flibusta по ISBN.

    Args:
        isbn: ISBN-код книги.
        client: Async HTTP-клиент (``httpx.AsyncClient``).

    Returns:
        ``BookRecord`` или ``None``, если книга не найдена либо
        провайдер выключен.
    """
    if not _is_enabled():
        return None

    url = config.FLIBUSTA_OPDS_BASE_URL + config.FLIBUSTA_OPDS_SEARCH_PATH
    try:
        resp = await client.get(
            url,
            params={"searchType": "isbn", "searchTerm": isbn},
            follow_redirects=True,
        )
    except (httpx.HTTPError, OSError) as exc:
        logger.warning("Flibusta: сетевая ошибка для ISBN %s: %s — %s", isbn, type(exc).__name__, exc)
        return None

    if resp.status_code != HTTPStatus.OK:
        logger.warning("Flibusta: HTTP %s по ISBN %s", resp.status_code, isbn)
        return None

    parsed = _parse_first_entry(resp.text)
    if not parsed:
        return None

    return BookRecord(
        title=parsed["title"],
        author=parsed["author"],
        topics=parsed["topics"],
        link=parsed["link"],
        isbn=isbn,
    )
