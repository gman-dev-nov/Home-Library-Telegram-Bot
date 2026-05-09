"""Маршрутизация ISBN по префиксу к специализированному провайдеру издательства.

Российский книжный рынок поделён между десятком крупных издательств,
каждое из которых имеет свой ISBN-префикс группы ``978-5-…``. Когда у
издательства есть собственный провайдер (например, открытый каталог
МИФ или Альпины) — его имеет смысл опрашивать первым в цепочке. Сейчас
большинство русских издательств не отдают данных по ISBN наружу, поэтому
запись в реестре может содержать ``provider=None`` — это нормально и
просто служит документацией для будущих ребят, которые будут расширять
систему.
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable, Iterable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import httpx

    from home_library.domain.models import BookRecord

ProviderFn = Callable[[str, "httpx.AsyncClient"], Awaitable["BookRecord | None"]]
NamedProvider = tuple[str, ProviderFn]


@dataclass(frozen=True)
class Publisher:
    """Запись реестра издательств.

    ``prefixes`` — список ISBN-префиксов в дефис-нормализованной форме
    (``978-5-04``). ``provider`` — опциональная async-функция с такой же
    сигнатурой, как у других провайдеров каталога.
    """

    name: str
    prefixes: tuple[str, ...]
    provider: ProviderFn | None = None


PUBLISHERS: tuple[Publisher, ...] = (
    Publisher(
        name="Эксмо",
        prefixes=("978-5-04", "978-5-699"),
        provider=None,
    ),
    Publisher(
        name="АСТ",
        prefixes=("978-5-17",),
        provider=None,
    ),
    Publisher(
        name="МИФ",
        prefixes=("978-5-00139", "978-5-00195", "978-5-91671"),
        provider=None,
    ),
    Publisher(
        name="Альпина",
        prefixes=("978-5-9614", "978-5-91671"),
        provider=None,
    ),
    Publisher(
        name="Азбука-Аттикус",
        prefixes=("978-5-389",),
        provider=None,
    ),
    Publisher(
        name="Росмэн",
        prefixes=("978-5-353",),
        provider=None,
    ),
    Publisher(
        name="Питер",
        prefixes=("978-5-4461", "978-5-496"),
        provider=None,
    ),
)


_ISBN13_HEAD_LENGTH = 4  # "978" + одна цифра группы


def _normalize_isbn_for_prefix(isbn: str) -> str:
    """Возвращает ISBN с дефисами после group/registrant для match по префиксу.

    Реестр хранит префиксы в виде ``978-5-04``, а на вход обычно
    приходит чистая строка ``9785041019120``. Простейший способ
    привести к единому виду — вставить дефисы после ``978``, после
    группы ``5`` (российская) и оставить остаток как есть. Этого
    достаточно для startswith-сравнения.
    """
    digits = re.sub(r"[^\d]", "", isbn)
    if len(digits) < _ISBN13_HEAD_LENGTH or not digits.startswith("978"):
        return digits
    return f"978-{digits[3]}-{digits[4:]}"


def match_publisher(
    isbn: str,
    *,
    publishers: Iterable[Publisher] | None = None,
) -> Publisher | None:
    """Находит издательство по префиксу ISBN.

    Args:
        isbn: ISBN-код в любой форме (с дефисами или без).
        publishers: Источник реестра. По умолчанию — текущее значение
            модульного ``PUBLISHERS`` (читается на каждый вызов, чтобы
            корректно работали ``monkeypatch.setattr`` в тестах).

    Returns:
        ``Publisher`` или ``None``, если префикс не известен.
    """
    if not isbn:
        return None
    normalized = _normalize_isbn_for_prefix(isbn)
    if not normalized:
        return None
    catalog = PUBLISHERS if publishers is None else publishers
    for publisher in catalog:
        for prefix in publisher.prefixes:
            if normalized.startswith(prefix):
                return publisher
    return None


def provider_chain_for_isbn(
    default_chain: Sequence[NamedProvider],
    isbn: str,
    *,
    publishers: Iterable[Publisher] | None = None,
) -> list[NamedProvider]:
    """Возвращает порядок провайдеров с учётом префикса издательства.

    Если по префиксу удалось определить издательство и у него
    зарегистрирован собственный provider — он добавляется в начало
    цепочки. Иначе цепочка возвращается без изменений.
    """
    chain = list(default_chain)
    publisher = match_publisher(isbn, publishers=publishers)
    if publisher is None or publisher.provider is None:
        return chain
    return [(publisher.name, publisher.provider), *chain]
