"""DuckDuckGo provider adapter.

Ищет книгу по ISBN через HTML-версию DuckDuckGo, парсит результаты
и пытается извлечь название и автора из заголовков. Логика разбора
вынесена в ``_serp_parser`` и переиспользуется с Yandex-провайдером.
"""

import html
import logging
import re
from http import HTTPStatus

import httpx

from home_library import config
from home_library.domain.models import BookRecord
from home_library.providers._serp_parser import extract_book_from_serp

logger = logging.getLogger(__name__)

DDG_SEARCH_URL = "https://html.duckduckgo.com/html/"
DDG_USER_AGENT = "Mozilla/5.0"

RESULT_TITLE_PATTERN = re.compile(
    r'class="result__a"[^>]*>(.*?)</a',
    re.DOTALL,
)
RESULT_SNIPPET_PATTERN = re.compile(
    r'class="result__snippet"[^>]*>(.*?)</(?:a|div)>',
    re.DOTALL,
)


def _parse_serp_response(response_text: str, isbn: str) -> BookRecord | None:
    """Разбирает HTML DuckDuckGo и возвращает ``BookRecord``."""
    titles_html = RESULT_TITLE_PATTERN.findall(response_text)
    snippets_html = RESULT_SNIPPET_PATTERN.findall(response_text)
    titles = [
        html.unescape(config.TITLE_HTML_PATTERN.sub("", title)).strip() for title in titles_html[: config.SEARCH_LIMIT]
    ]
    snippets = [
        html.unescape(config.TITLE_HTML_PATTERN.sub("", snippet)).strip()
        for snippet in snippets_html[: config.SEARCH_LIMIT]
    ]
    return extract_book_from_serp(titles, isbn, snippets=snippets)


async def _search_ddg(query: str, isbn: str, client: httpx.AsyncClient) -> BookRecord | None:
    """Выполняет GET-запрос к DuckDuckGo и разбирает ответ."""
    try:
        resp = await client.get(
            DDG_SEARCH_URL,
            params={"q": query},
            headers={"User-Agent": DDG_USER_AGENT},
            follow_redirects=True,
        )
        if resp.status_code != HTTPStatus.OK:
            logger.warning(
                "DuckDuckGo вернул HTTP %s для запроса %r",
                resp.status_code,
                query,
            )
            return None
        return _parse_serp_response(resp.text, isbn)

    except httpx.HTTPError as exc:
        logger.warning(
            "Сетевая ошибка при поиске через DuckDuckGo (%r): %s — %s",
            query,
            type(exc).__name__,
            exc,
        )
        return None
    except (KeyError, TypeError, ValueError) as exc:
        logger.warning(
            "Ошибка парсинга результатов DuckDuckGo (%r): %s — %s",
            query,
            type(exc).__name__,
            exc,
        )
        return None


async def fetch_from_ddg(isbn: str, client: httpx.AsyncClient) -> BookRecord | None:
    """Ищет книгу по ISBN через HTML-версию DuckDuckGo.

    Args:
        isbn: ISBN-код для поиска.
        client: Async HTTP-клиент (httpx).

    Returns:
        ``BookRecord`` или ``None``, если поиск не дал результатов.

    Example::

        >>> async with httpx.AsyncClient() as client:
        ...     book = await fetch_from_ddg("9785171234567", client)
        ...     if book:
        ...         print(book.title)
    """
    return await _search_ddg(isbn, isbn, client)


async def fetch_from_ddg_with_context(
    isbn: str,
    hint: str,
    client: httpx.AsyncClient,
) -> BookRecord | None:
    """Ищет книгу по ISBN + подсказке пользователя через DuckDuckGo.

    Используется как safety-net, когда поиск по одному ISBN не нашёл книгу,
    а пользователь подсказал автора или часть названия.

    Args:
        isbn: ISBN-код для поиска.
        hint: Подсказка от пользователя (часть названия, автор и т.д.).
        client: Async HTTP-клиент (httpx).

    Returns:
        ``BookRecord`` или ``None``, если поиск не дал результатов.
    """
    normalized_hint = hint.strip()
    if not normalized_hint:
        return await fetch_from_ddg(isbn, client)
    query = f"{isbn} {normalized_hint}"
    return await _search_ddg(query, isbn, client)
