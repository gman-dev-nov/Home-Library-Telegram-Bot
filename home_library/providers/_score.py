"""Оценка достоверности (confidence) BookRecord по источнику и заполненности.

Каждый провайдер имеет свой «уровень доверия» (verified-каталог vs.
SERP-парсинг), а каждая запись — сколько ключевых полей удалось
заполнить. Произведение этих двух факторов даёт итоговый score
от 0.0 до 1.0, который потом используется в ``callbacks`` для
маршрутизации: высокая уверенность → preview карточки, низкая →
scan-draft с просьбой проверить вручную.

Все источники, не указанные в реестре, трактуются как SERP-уровень
(самый низкий) — это безопасный fallback.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from home_library.domain.models import BookRecord


_SOURCE_WEIGHTS: dict[str, float] = {
    "РГБ": 0.95,
    "RSL": 0.95,
    "Лабиринт": 0.9,
    "Labirint": 0.9,
    "Piter": 0.9,
    "МИФ": 0.9,
    "Альпина": 0.9,
    "Эксмо": 0.9,
    "АСТ": 0.9,
    "Open Library": 0.85,
    "Google Books": 0.85,
    "OpenLibrary": 0.85,
    "Flibusta": 0.7,
    "Яндекс": 0.6,
    "Yandex": 0.6,
    "LiveLib": 0.6,
    "MyBook": 0.6,
    "Playwright site search": 0.6,
    "DuckDuckGo": 0.5,
    "DDG": 0.5,
}

_FIELD_WEIGHTS: tuple[tuple[str, float], ...] = (
    ("title", 0.5),
    ("author", 0.3),
    ("publisher", 0.1),
    ("topics", 0.1),
)


def score_book_record(record: BookRecord, *, source: str) -> float:
    """Считает confidence для записи по источнику и заполненности полей.

    Args:
        record: Найденная карточка книги.
        source: Имя провайдера (как в ``primary_providers`` в
            ``lookup.fetch_book_by_isbn``). Неизвестный источник
            трактуется как SERP-уровень.

    Returns:
        ``float`` в диапазоне ``[0.0, 1.0]``. ``1.0`` оставлен как
        потенциальный «верифицированный человеком» уровень и не
        выдаётся ни одним провайдером автоматически.
    """
    source_weight = _SOURCE_WEIGHTS.get(source, 0.5)

    fill_score = 0.0
    for field_name, field_weight in _FIELD_WEIGHTS:
        if getattr(record, field_name, ""):
            fill_score += field_weight

    score = source_weight * fill_score
    return max(0.0, min(1.0, score))


__all__ = ["score_book_record"]
