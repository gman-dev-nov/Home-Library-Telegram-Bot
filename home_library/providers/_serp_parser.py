"""Парсер поисковой выдачи (SERP).

Общая логика для извлечения названия и автора книги из заголовков и
сниппетов поисковых движков. Используется провайдерами DuckDuckGo и
Yandex: они отличаются только способом получения ``titles``/``snippets``,
а очистка и выбор лучшего кандидата одинаковые.
"""

import html
import re

from home_library import config
from home_library.domain.models import BookRecord

MIN_MEANINGFUL_TITLE_LENGTH = 3
AUTHOR_LABEL_WORD_COUNT = 2

ALPINA_SERIES_PREFIX_PATTERN = re.compile(r"^АНФ\.", re.IGNORECASE)
MARKETPLACE_BOOK_PREFIX_PATTERN = re.compile(
    r"^Нехудожественная книга\s+[А-ЯЁA-Za-z-]+\s+",
    re.IGNORECASE,
)
AGE_MARK_PATTERN = re.compile(r"\s*\(\d+\+\)")
ARTICLE_SUFFIX_PATTERN = re.compile(r"\s+арт\.\s*\d{10,13}\s*$", re.IGNORECASE)
EDITION_SUFFIX_PATTERN = re.compile(r"\.\s*\d+-е изд\..*$", re.IGNORECASE)
PUBLISHER_SUFFIX_PATTERN = re.compile(
    r"\s+Альпина(?:\s*\.{2,}|\.|$).*",
    re.IGNORECASE,
)
AUTHOR_LABEL_PATTERN = re.compile(
    r"\bавтор\s+(?P<author>[А-ЯЁ][а-яё-]+(?:\s+[А-ЯЁ][а-яё-]+){1,2}?)(?=\s+(?:издательство|isbn|категория)\b|[.,;]|$)",
    re.IGNORECASE,
)
AMAZON_AUTHOR_PATTERN = re.compile(
    r":\s*97[89]\d{10}\s*:\s*(?P<author>[A-Z][A-Za-z.'-]+(?:\s+[A-Z][A-Za-z.'-]+){1,2})\s*:\s*Books",
)
TITLE_NOISE_PATTERN = re.compile(r"/|\bизд\b", re.IGNORECASE)


def _clean_title(raw_title: str) -> str:
    """Очищает заголовок результата поиска от шумовых суффиксов.

    Убирает названия магазинов (Ozon, Amazon, Wildberries, ...),
    доменные префиксы, marketplace-префиксы, возрастные метки,
    артикульные и edition-суффиксы, а также завершающие многоточия.

    Args:
        raw_title: Сырой заголовок из поисковой выдачи.

    Returns:
        Очищенный заголовок.

    Example::

        >>> _clean_title("Война и мир - Ozon")
        'Война и мир'
        >>> _clean_title("ozon.ru: Война и мир...")
        'Война и мир'
    """
    cleaned_title = raw_title

    # Отсекаем всё после разделителей магазинов и маркетплейсов
    for separator in (
        " | ",
        " - Ozon",
        " - Amazon",
        " - Wildberries",
        " - Читай-город",
        " - Лабиринт",
        " - купить в",
        " купить",
        " Купить",
    ):
        cleaned_title = cleaned_title.split(separator)[0]

    cleaned_title = cleaned_title.strip(config.STRIP_CHARS)
    cleaned_title = config.TITLE_PREFIX_PATTERN.sub("", cleaned_title)
    cleaned_title = ALPINA_SERIES_PREFIX_PATTERN.sub("", cleaned_title)
    cleaned_title = MARKETPLACE_BOOK_PREFIX_PATTERN.sub("", cleaned_title)
    cleaned_title = AGE_MARK_PATTERN.sub("", cleaned_title)
    cleaned_title = ARTICLE_SUFFIX_PATTERN.sub("", cleaned_title)
    cleaned_title = EDITION_SUFFIX_PATTERN.sub("", cleaned_title)
    cleaned_title = PUBLISHER_SUFFIX_PATTERN.sub("", cleaned_title)
    cleaned_title = config.TITLE_SUFFIX_PATTERN.sub("", cleaned_title)
    return cleaned_title.strip(config.STRIP_CHARS)


def _normalize_author(author: str, *, from_author_label: bool = False) -> str:
    """Нормализует автора, извлечённого из поисковой выдачи."""
    normalized_author = html.unescape(author).strip(config.STRIP_CHARS + ":;,")
    if not from_author_label:
        return normalized_author

    parts = normalized_author.split()
    if len(parts) != AUTHOR_LABEL_WORD_COUNT:
        return normalized_author
    if not all(config.CYRILLIC_PATTERN.search(part) for part in parts):
        return normalized_author
    if any("." in part for part in parts):
        return normalized_author

    # Сниппеты каталогов часто отдают автора в формате «Фамилия Имя» — переворачиваем.
    return f"{parts[1]} {parts[0]}"


def _extract_author_from_snippets(snippets: list[str]) -> str:
    """Пытается извлечь автора из сниппетов результатов поиска."""
    for raw_snippet in snippets:
        snippet = html.unescape(raw_snippet)
        author_match = AUTHOR_LABEL_PATTERN.search(snippet)
        if author_match:
            return _normalize_author(
                author_match.group("author"),
                from_author_label=True,
            )

    for raw_snippet in snippets:
        snippet = html.unescape(raw_snippet)
        author_match = AMAZON_AUTHOR_PATTERN.search(snippet)
        if author_match:
            return _normalize_author(author_match.group("author"))

    return ""


def _title_noise_score(title: str) -> int:
    """Возвращает грубую оценку шумности заголовка из поисковой выдачи."""
    return len(TITLE_NOISE_PATTERN.findall(title))


def extract_book_from_serp(
    titles: list[str],
    isbn: str,
    snippets: list[str] | None = None,
) -> BookRecord | None:
    """Пытается извлечь книгу из набора заголовков поисковой выдачи.

    Алгоритм:
    1. Отбираем заголовки с кириллицей (русскоязычные книги).
    2. Очищаем каждый от шума через ``_clean_title``.
    3. Разбиваем заголовки с «—» на пару (автор, название).
    4. Выбираем наиболее частый очищенный заголовок как название.
    5. Автора берём из пар «автор — название» или из сниппетов.

    Args:
        titles: Список заголовков результатов поиска.
        isbn: ISBN для записи в результат.
        snippets: Опциональные сниппеты, из которых пробуем достать автора.

    Returns:
        ``BookRecord`` с извлечёнными данными или ``None``,
        если не удалось найти подходящий заголовок.

    Example::

        >>> titles = [
        ...     "Толстой — Война и мир",
        ...     "Война и мир | Лабиринт",
        ...     "Война и мир купить",
        ... ]
        >>> book = extract_book_from_serp(titles, "9785171234567")
        >>> book.title
        'Война и мир'
        >>> book.author
        'Толстой'
    """
    russian_titles = [title for title in titles if config.CYRILLIC_PATTERN.search(title)]
    if not russian_titles:
        return None

    cleaned: list[str] = []
    em_dash_parts: list[tuple[str, str]] = []
    for raw_title in russian_titles:
        cleaned_title = _clean_title(raw_title)
        if len(cleaned_title) <= MIN_MEANINGFUL_TITLE_LENGTH:
            continue
        if " — " in cleaned_title:
            left, right = cleaned_title.split(" — ", 1)
            em_dash_parts.append((left.strip(), right.strip()))
            cleaned.append(right.strip())
        else:
            cleaned.append(cleaned_title)

    if not cleaned:
        return None

    lowered = [title.lower() for title in cleaned]
    best = max(
        cleaned,
        key=lambda candidate: (
            lowered.count(candidate.lower()),
            -_title_noise_score(candidate),
            len(candidate),
        ),
    )

    author = ""
    for left, right in em_dash_parts:
        if right.lower() == best.lower():
            author = left
            break
    if not author and em_dash_parts:
        author = em_dash_parts[0][0]
    if not author and snippets:
        author = _extract_author_from_snippets(snippets)

    return BookRecord(
        title=best,
        author=author,
        publisher="",
        topics="",
        link="",
        isbn=isbn,
    )
