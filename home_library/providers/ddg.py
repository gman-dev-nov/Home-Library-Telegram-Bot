"""DuckDuckGo provider adapter.

Ищет книгу по ISBN через HTML-версию DuckDuckGo, парсит результаты
и пытается извлечь название и автора из заголовков.
"""

import logging
import re
from http import HTTPStatus

import httpx

from home_library import config
from home_library.domain.models import BookRecord

MIN_MEANINGFUL_TITLE_LENGTH = 3

logger = logging.getLogger(__name__)


def _clean_ddg_title(raw_title: str) -> str:
    """Очищает заголовок результата DuckDuckGo от шумовых суффиксов.

    Убирает названия магазинов (Ozon, Amazon, Wildberries, ...),
    доменные префиксы и завершающие многоточия.

    Args:
        raw_title: Сырой заголовок из HTML-страницы DuckDuckGo.

    Returns:
        Очищенный заголовок.

    Example::

        >>> _clean_ddg_title("Война и мир - Ozon")
        'Война и мир'
        >>> _clean_ddg_title("ozon.ru: Война и мир...")
        'Война и мир'
    """
    cleaned_title = raw_title

    # Отсекаем всё после разделителей магазинов
    for separator in (
        " | ",
        " - Ozon",
        " - Amazon",
        " - Wildberries",
        " - Читай-город",
        " - Лабиринт",
        " купить",
        " Купить",
    ):
        cleaned_title = cleaned_title.split(separator)[0]

    # Убираем кавычки, многоточия и т.п. по краям
    cleaned_title = cleaned_title.strip(config.STRIP_CHARS)
    # Убираем доменный префикс вроде "ozon.ru: "
    cleaned_title = config.TITLE_PREFIX_PATTERN.sub("", cleaned_title)
    # Убираем завершающие многоточия "..."
    return config.TITLE_SUFFIX_PATTERN.sub("", cleaned_title)


def _extract_ddg_book(titles: list[str], isbn: str) -> BookRecord | None:
    """Пытается извлечь книгу из набора заголовков результатов DuckDuckGo.

    Алгоритм:
    1. Отбираем заголовки с кириллицей (русскоязычные книги).
    2. Очищаем каждый от шума через ``_clean_ddg_title``.
    3. Разбиваем заголовки с «—» на пару (автор, название).
    4. Выбираем наиболее частый очищенный заголовок как название.
    5. Автора берём из пар «автор — название», если есть.

    Args:
        titles: Список заголовков результатов поиска.
        isbn: ISBN для записи в результат.

    Returns:
        ``BookRecord`` с извлечёнными данными или ``None``,
        если не удалось найти подходящий заголовок.

    Example::

        >>> titles = [
        ...     "Толстой — Война и мир",
        ...     "Война и мир | Лабиринт",
        ...     "Война и мир купить",
        ... ]
        >>> book = _extract_ddg_book(titles, "9785171234567")
        >>> book.title
        'Война и мир'
        >>> book.author
        'Толстой'
    """
    # Шаг 1: оставляем только кириллические заголовки
    russian_titles = [title for title in titles if config.CYRILLIC_PATTERN.search(title)]
    if not russian_titles:
        return None

    cleaned: list[str] = []
    em_dash_parts: list[tuple[str, str]] = []  # (автор, название)
    for raw_title in russian_titles:
        cleaned_title = _clean_ddg_title(raw_title)
        # Слишком короткие — скорее всего мусор
        if len(cleaned_title) <= MIN_MEANINGFUL_TITLE_LENGTH:
            continue
        # Формат «Автор — Название» встречается на Ozon, Лабиринте и т.д.
        if " — " in cleaned_title:
            left, right = cleaned_title.split(" — ", 1)
            em_dash_parts.append((left.strip(), right.strip()))
            cleaned.append(right.strip())
        else:
            cleaned.append(cleaned_title)

    if not cleaned:
        return None

    # Шаг 3: выбираем наиболее частый заголовок как лучший кандидат
    lowered = [title.lower() for title in cleaned]
    best = max(
        cleaned,
        key=lambda candidate: (lowered.count(candidate.lower()), len(candidate)),
    )

    # Шаг 4: ищем автора из пар «автор — название»
    author = ""
    for left, right in em_dash_parts:
        if right.lower() == best.lower():
            author = left
            break
    # Если точного совпадения нет — берём первого автора из пар
    if not author and em_dash_parts:
        author = em_dash_parts[0][0]

    return BookRecord(
        title=best,
        author=author,
        publisher="",
        topics="",
        link="",
        isbn=isbn,
    )


async def fetch_from_ddg(isbn: str, client: httpx.AsyncClient) -> BookRecord | None:
    """Ищет книгу по ISBN через HTML-версию DuckDuckGo.

    Использует ``html.duckduckgo.com`` (без JS), парсит заголовки
    результатов регулярным выражением и передаёт в ``_extract_ddg_book``.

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
    try:
        resp = await client.get(
            "https://html.duckduckgo.com/html/",
            params={"q": isbn},
            headers={"User-Agent": "Mozilla/5.0"},
            follow_redirects=True,
        )
        if resp.status_code != HTTPStatus.OK:
            logger.warning(
                "DuckDuckGo вернул HTTP %s для ISBN %s",
                resp.status_code,
                isbn,
            )
            return None

        # Извлекаем текст заголовков из HTML результатов
        titles_html = re.findall(
            r'class="result__a"[^>]*>(.*?)</a',
            resp.text,
            re.DOTALL,
        )
        # Убираем HTML-теги из заголовков и ограничиваем количество
        titles = [config.TITLE_HTML_PATTERN.sub("", title).strip() for title in titles_html[: config.SEARCH_LIMIT]]
        return _extract_ddg_book(titles, isbn)

    except httpx.HTTPError as exc:
        logger.warning(
            "Сетевая ошибка при поиске через DuckDuckGo (ISBN %s): %s — %s",
            isbn,
            type(exc).__name__,
            exc,
        )
        return None
    except (KeyError, TypeError, ValueError) as exc:
        logger.warning(
            "Ошибка парсинга результатов DuckDuckGo (ISBN %s): %s — %s",
            isbn,
            type(exc).__name__,
            exc,
        )
        return None
