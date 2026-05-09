"""DuckDuckGo provider adapter.

Использует библиотеку ``ddgs`` (форк ``duckduckgo-search``) как
мета-обёртку над поисковым API: она прячет работу с HTML/Token-ом
DuckDuckGo, авто-обновляется под изменения движка, и заодно
поддерживает другие движки на будущее. Логика разбора результатов
(заголовок + сниппет → ``BookRecord``) вынесена в ``_serp_parser``
и переиспользуется с Yandex-провайдером.

``client: httpx.AsyncClient`` сохранён в сигнатуре ради совместимости
с остальными провайдерами и orchestration в ``lookup.fetch_book_by_isbn``,
но фактически не используется — ``ddgs`` создаёт собственный HTTP-клиент.
"""

import asyncio
import logging
from typing import TYPE_CHECKING

from ddgs import DDGS

from home_library import config
from home_library.domain.models import BookRecord
from home_library.providers._serp_parser import extract_book_from_serp

if TYPE_CHECKING:
    import httpx

logger = logging.getLogger(__name__)


def _ddgs_search(query: str, max_results: int) -> list[dict[str, str]]:
    """Синхронная обёртка над ``DDGS().text(...)`` — для ``asyncio.to_thread``."""
    with DDGS() as ddgs:
        return list(ddgs.text(query=query, max_results=max_results))


async def _search_ddg(query: str, isbn: str) -> BookRecord | None:
    """Запускает DDGS-поиск и разбирает первые результаты в ``BookRecord``."""
    try:
        results = await asyncio.to_thread(_ddgs_search, query, config.SEARCH_LIMIT)
    except Exception as exc:  # noqa: BLE001 — ddgs может бросать любые исключения
        logger.warning(
            "DuckDuckGo (ddgs): ошибка поиска %r: %s — %s",
            query,
            type(exc).__name__,
            exc,
        )
        return None

    if not results:
        return None

    titles = [str(item.get("title") or "").strip() for item in results]
    snippets = [str(item.get("body") or "").strip() for item in results]
    return extract_book_from_serp(titles, isbn, snippets=snippets)


async def fetch_from_ddg(isbn: str, client: "httpx.AsyncClient") -> BookRecord | None:
    """Ищет книгу по ISBN через ``ddgs``.

    Args:
        isbn: ISBN-код для поиска.
        client: Async HTTP-клиент, оставлен ради совместимости с другими
            провайдерами; фактически не используется (``ddgs`` сам управляет
            сетью).

    Returns:
        ``BookRecord`` или ``None``, если поиск не дал результатов.
    """
    del client  # not used
    return await _search_ddg(isbn, isbn)


async def fetch_from_ddg_with_context(
    isbn: str,
    hint: str,
    client: "httpx.AsyncClient",
) -> BookRecord | None:
    """Ищет книгу по ISBN + подсказке пользователя.

    Используется как safety-net, когда поиск по одному ISBN не нашёл
    книгу, а пользователь подсказал автора или часть названия.

    Args:
        isbn: ISBN-код для поиска.
        hint: Подсказка от пользователя (часть названия, автор и т.д.).
        client: Async HTTP-клиент, оставлен для совместимости.

    Returns:
        ``BookRecord`` или ``None``, если поиск не дал результатов.
    """
    del client  # not used
    normalized_hint = hint.strip()
    if not normalized_hint:
        return await _search_ddg(isbn, isbn)
    query = f"{isbn} {normalized_hint}"
    return await _search_ddg(query, isbn)
