"""Российская государственная библиотека (РКП) provider adapter.

Ищет книгу по ISBN через каталог `search.rsl.ru`. РГБ — национальный
депозитарий, и при префиксе ISBN ``978-5-…`` обеспечивает самое
полное покрытие в ру-сегменте по сравнению со всеми остальными
источниками. Endpoint требует CSRF-токен и cookies, которые
выдаются одним bootstrap-`GET`.

Поведение управляется флагом ``RSL_RKP_ENABLED``: значение ``"0"``
выключает провайдера. Любое другое значение или отсутствие
переменной — провайдер активен по умолчанию (CSRF-bootstrap дешёвый,
сайт не требует Playwright).
"""

from __future__ import annotations

import html
import logging
import os
import re
from http import HTTPStatus

import httpx

from home_library import config
from home_library.domain.models import BookRecord

logger = logging.getLogger(__name__)

CSRF_META_PATTERN = re.compile(r'name="csrf-token"\s+content="([^"]+)"')
SEARCH_CONTAINER_PATTERN = re.compile(
    r'<div\s+class="row\s+search-container[^"]*"\s+data-id="(?P<record_id>\d+)"'
    r"(?P<body>.*?)"
    r"(?=<div\s+class=\"row\s+search-container|<div\s+id=\"page-separator|</div>\s*</div>\s*</div>\s*</div>\s*$)",
    re.DOTALL,
)
MAIN_INFO_PATTERN = re.compile(
    r'class="js-item-maininfo"[^>]*>(?P<value>.*?)</span>',
    re.DOTALL,
)
AUTHOR_INFO_PATTERN = re.compile(
    r'class="js-item-authorinfo"[^>]*>(?P<value>.*?)</b>',
    re.DOTALL,
)
TOPIC_PATTERN = re.compile(
    r'rsl-item-otherinfo-item-name">\s*Тема\s*</div>\s*'
    r'<div\s+class="rsl-item-otherinfo-item-value">(?P<value>.*?)</div>',
    re.DOTALL,
)

MATERIAL_MARKER_PATTERN = re.compile(r"\[(?:Текст|Электронный\s+ресурс|Изоматериал|Видео|Звукозапись)\]")
AGE_RATING_PATTERN = re.compile(r"\[\d+\+\]")
SQUARE_BRACKET_NOTE_PATTERN = re.compile(r"\[[^\[\]]+\]")
COPYRIGHT_PREFIX_PATTERN = re.compile(r"\bcop\.\s*", re.IGNORECASE)


def _strip_html(text: str) -> str:
    """Удаляет HTML-теги и нормализует пробелы."""
    no_tags = re.sub(r"<[^>]+>", "", text)
    return re.sub(r"\s+", " ", html.unescape(no_tags)).strip()


def _normalize_segment(segment: str) -> str:
    """Чистит сегмент библиографического описания."""
    cleaned = MATERIAL_MARKER_PATTERN.sub("", segment)
    cleaned = AGE_RATING_PATTERN.sub("", cleaned)
    cleaned = COPYRIGHT_PREFIX_PATTERN.sub("", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned)
    return cleaned.strip(" .,:;\"'«»")


def parse_bibliographic_description(text: str) -> dict[str, str]:
    """Разбирает строку описания книги в формате ГОСТ 7.1.

    Args:
        text: исходная строка с библиографическим описанием РГБ.

    Returns:
        Словарь с ключами ``title``, ``author``, ``publisher``, ``year``,
        ``series``. Отсутствующее поле — пустая строка.

    Example::

        >>> parse_bibliographic_description(
        ...     "Никто не заплачет : [16+] / Полина Дашкова. - "
        ...     "Москва : АСТ, cop. 2020. - 411 с."
        ... )["author"]
        'Полина Дашкова'
    """
    if not text:
        return {"title": "", "author": "", "publisher": "", "year": "", "series": ""}

    normalized = re.sub(r"\s+", " ", text).strip()

    # Серия — последний блок в круглых скобках после ". - "
    series = ""
    series_match = re.search(r"\.\s*-\s*\(([^()]+)\)", normalized)
    if series_match:
        series = _normalize_segment(series_match.group(1))

    # Откидываем хвост от первого ". - " (это импринт + физ. характеристики + серия)
    head_tail = re.split(r"\.\s*-\s*", normalized, maxsplit=1)
    head = head_tail[0]
    tail = head_tail[1] if len(head_tail) > 1 else ""

    # Title / authors из head: до '/' — title, после — авторы (до ';' или конца)
    if "/" in head:
        title_part, author_part = head.split("/", 1)
    else:
        title_part, author_part = head, ""

    # Если title содержит ' : ' — берём до первого подзаголовка-в-кавычках/возрастного маркера
    title_clean = title_part
    title_clean = re.sub(r"\s*:\s*\[[^\[\]]+\].*$", "", title_clean)
    title_clean = re.sub(r"\s*:\s*[^/]*$", "", title_clean) if " : " in title_clean else title_clean
    title = _normalize_segment(title_clean)

    # Author: всё до первого ';' (там обычно идут переводчики/иллюстраторы)
    author_main = author_part.split(";", 1)[0]
    author = _normalize_segment(author_main)

    publisher = ""
    year = ""
    if tail:
        imprint = tail
        imprint = re.split(r"\.\s*-\s*", imprint, maxsplit=1)[0]
        imprint = COPYRIGHT_PREFIX_PATTERN.sub("", imprint)
        match = re.match(
            r"\s*(?P<city>[^:,]+?)\s*:\s*(?P<publisher>.+?)\s*,\s*(?P<year>\d{4})\s*\.?",
            imprint,
        )
        if match:
            publisher = _normalize_segment(match.group("publisher"))
            year = match.group("year")
        else:
            # Без года: "<Город> : <Издатель>."
            no_year_match = re.match(r"\s*(?P<city>[^:,]+?)\s*:\s*(?P<publisher>[^.,]+?)\s*\.?\s*$", imprint)
            if no_year_match:
                publisher = _normalize_segment(no_year_match.group("publisher"))

    return {
        "title": title,
        "author": author,
        "publisher": publisher,
        "year": year,
        "series": series,
    }


def parse_search_content(content_html: str) -> list[dict[str, str]]:
    """Извлекает карточки книг из поля ``content`` ответа ``ajax-search``.

    Args:
        content_html: HTML-фрагмент из JSON-ответа РГБ.

    Returns:
        Список словарей по каждой найденной карточке с ключами
        ``record_id``, ``main_info``, ``author_info``, ``topic``.
    """
    if not content_html:
        return []

    cards: list[dict[str, str]] = []
    for match in SEARCH_CONTAINER_PATTERN.finditer(content_html):
        record_id = match.group("record_id")
        body = match.group("body")
        main_match = MAIN_INFO_PATTERN.search(body)
        author_match = AUTHOR_INFO_PATTERN.search(body)
        topic_match = TOPIC_PATTERN.search(body)
        cards.append(
            {
                "record_id": record_id,
                "main_info": _strip_html(main_match.group("value")) if main_match else "",
                "author_info": _strip_html(author_match.group("value")) if author_match else "",
                "topic": _strip_html(topic_match.group("value")) if topic_match else "",
            },
        )
    return cards


def _is_enabled() -> bool:
    """Возвращает ``True``, когда провайдер не выключен через env."""
    return os.environ.get(config.RSL_RKP_ENABLED_ENV, "1") != "0"


async def _bootstrap_csrf(client: httpx.AsyncClient) -> str | None:
    """Получает CSRF-токен и расставляет session cookies для дальнейшего поиска."""
    bootstrap_url = config.RSL_RKP_BASE_URL + config.RSL_RKP_BOOTSTRAP_PATH
    resp = await client.get(bootstrap_url, follow_redirects=True)
    if resp.status_code != HTTPStatus.OK:
        return None
    match = CSRF_META_PATTERN.search(resp.text)
    return match.group(1) if match else None


def _build_search_payload(isbn: str) -> dict[str, str | list[str]]:
    return {
        "SearchFilterForm[elfunds]": "0",
        "SearchFilterForm[nofile]": "0",
        "SearchFilterForm[accessFree]": "0",
        "SearchFilterForm[accessLimited]": "0",
        "SearchFilterForm[pubyearfrom]": "",
        "SearchFilterForm[pubyearto]": "",
        "SearchFilterForm[digitizedDateFrom]": "",
        "SearchFilterForm[digitizedDateTo]": "",
        "SearchFilterForm[enterdatefrom]": "",
        "SearchFilterForm[enterdateto]": "",
        "SearchFilterForm[sortby]": "default",
        "SearchFilterForm[page]": "1",
        "SearchFilterForm[inDodRoom]": "0",
        "SearchFilterForm[search]": isbn,
        "SearchFilterForm[fulltext]": "0",
        "SearchFilterForm[updatedFields][]": "search",
    }


async def _query_rsl(
    isbn: str,
    client: httpx.AsyncClient,
) -> dict[str, object] | None:
    """Делает bootstrap-GET и POST к ajax-search; возвращает dict или ``None``."""
    try:
        csrf = await _bootstrap_csrf(client)
    except (httpx.HTTPError, OSError) as exc:
        logger.warning("РГБ: bootstrap упал по ISBN %s: %s — %s", isbn, type(exc).__name__, exc)
        return None
    if not csrf:
        logger.warning("РГБ: CSRF-токен не получен для ISBN %s", isbn)
        return None

    search_url = config.RSL_RKP_BASE_URL + config.RSL_RKP_AJAX_SEARCH_PATH
    try:
        resp = await client.post(
            search_url,
            data=_build_search_payload(isbn),
            headers={
                "X-CSRF-Token": csrf,
                "X-Requested-With": "XMLHttpRequest",
                "Referer": config.RSL_RKP_BASE_URL + "/ru/search",
                "Accept": "application/json, text/javascript, */*; q=0.01",
            },
        )
    except (httpx.HTTPError, OSError) as exc:
        logger.warning("РГБ: сеть упала по ISBN %s: %s — %s", isbn, type(exc).__name__, exc)
        return None

    if resp.status_code != HTTPStatus.OK:
        logger.warning("РГБ: HTTP %s по ISBN %s", resp.status_code, isbn)
        return None

    try:
        payload = resp.json()
    except ValueError as exc:
        logger.warning("РГБ: невалидный JSON по ISBN %s: %s", isbn, exc)
        return None
    return payload if isinstance(payload, dict) else None


async def fetch_from_rsl_rkp(isbn: str, client: httpx.AsyncClient) -> BookRecord | None:
    """Ищет книгу в каталоге РГБ по ISBN.

    Args:
        isbn: ISBN-код книги (10 или 13 цифр).
        client: Async HTTP-клиент (``httpx.AsyncClient``).

    Returns:
        ``BookRecord`` с найденными метаданными или ``None``, если книга
        не найдена или провайдер выключен.
    """
    if not _is_enabled():
        return None

    payload = await _query_rsl(isbn, client)
    if payload is None:
        return None
    if not payload.get("TotalHits"):
        return None

    cards = parse_search_content(str(payload.get("content") or ""))
    if not cards:
        return None

    card = cards[0]
    parsed = parse_bibliographic_description(card["main_info"])
    title = parsed["title"]
    if not title:
        return None

    return BookRecord(
        title=title,
        author=parsed["author"] or card["author_info"].rstrip("."),
        publisher=parsed["publisher"],
        topics=card["topic"],
        link=config.RSL_RKP_RECORD_URL_TEMPLATE.format(record_id=card["record_id"]),
        isbn=isbn,
    )
