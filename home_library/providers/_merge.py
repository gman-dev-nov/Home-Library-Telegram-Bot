"""Слияние BookRecord из разных провайдеров.

Стратегия: для каждого поля берётся первое непустое значение в
порядке приоритета провайдеров. Это даёт «лучшие из всех» данные —
например, ru-title от Лабиринта и аннотацию/тематику от Google Books.

Записи ``None`` отфильтровываются автоматически, чтобы вызывающая
сторона могла передавать сразу результат ``asyncio.gather`` без
предварительной фильтрации.
"""

from __future__ import annotations

from collections.abc import Sequence

from home_library.domain.models import BookRecord

_MERGE_FIELDS: tuple[str, ...] = (
    "title",
    "author",
    "topics",
    "publisher",
    "link",
    "livelib_url",
    "location",
    "post_links",
    "isbn",
)


def merge_book_records(records: Sequence[BookRecord | None]) -> BookRecord | None:
    """Сливает несколько ``BookRecord`` в один по приоритету порядка.

    Args:
        records: Записи, отсортированные по убыванию приоритета. ``None``
            элементы пропускаются, чтобы можно было передавать сразу
            результат ``asyncio.gather``.

    Returns:
        ``BookRecord`` с лучшими полями или ``None``, если все записи
        были ``None``.

    Example::

        >>> rsl = BookRecord(title="Чистый код", author="Мартин", isbn="1")
        >>> gb = BookRecord(title="Clean Code", topics="Software", isbn="1")
        >>> merged = merge_book_records([rsl, gb])
        >>> merged.title
        'Чистый код'
        >>> merged.topics
        'Software'
    """
    valid: list[BookRecord] = [r for r in records if r is not None]
    if not valid:
        return None
    if len(valid) == 1:
        return valid[0]

    base = valid[0]
    fields: dict[str, str] = {}
    for field_name in _MERGE_FIELDS:
        for candidate in valid:
            value = getattr(candidate, field_name)
            if value:
                fields[field_name] = value
                break
        else:
            fields[field_name] = ""

    return base.model_copy(update=fields)


__all__ = ["merge_book_records"]
