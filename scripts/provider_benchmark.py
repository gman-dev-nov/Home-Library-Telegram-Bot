"""CLI-бенчмарк всех провайдеров поиска книг по ISBN.

Берёт ISBN из ``library.db`` (таблица ``books``), параллельно опрашивает
каждый провайдер и печатает таблицу:

- кто как часто попал;
- средняя латентность;
- покрытие полей (title/author/publisher/topics);
- score через ``score_book_record``.

Использование::

    venv/bin/python scripts/provider_benchmark.py            # все провайдеры
    venv/bin/python scripts/provider_benchmark.py --limit 5  # первые 5 ISBN
    venv/bin/python scripts/provider_benchmark.py --providers Лабиринт,РГБ
    venv/bin/python scripts/provider_benchmark.py --pipeline # ещё и end-to-end

Опциональные провайдеры (Yandex, Playwright site search, Flibusta)
включаются через свои env-флаги (``YANDEX_ENABLED=1`` и т.п.); если флаг
выключен — бенчмарк просто помечает их как ``disabled``.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path

# Скрипт лежит в scripts/ — добавляем корень репо в PYTHONPATH
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import httpx  # noqa: E402

# bot token не требуется для бенчмарка, но config читает его на импорте
os.environ.setdefault("LIBRARY_BOT_TOKEN", "benchmark-stub")

from home_library.domain.models import BookRecord  # noqa: E402
from home_library.providers._score import score_book_record  # noqa: E402
from home_library.providers.ddg import fetch_from_ddg  # noqa: E402
from home_library.providers.flibusta import fetch_from_flibusta  # noqa: E402
from home_library.providers.google_books import fetch_from_google_books  # noqa: E402
from home_library.providers.labirint import fetch_from_labirint  # noqa: E402
from home_library.providers.lookup import fetch_book_by_isbn  # noqa: E402
from home_library.providers.open_library import fetch_from_open_library  # noqa: E402
from home_library.providers.piter import fetch_from_piter  # noqa: E402
from home_library.providers.playwright_site_search import fetch_from_playwright_site_search  # noqa: E402
from home_library.providers.rsl_rkp import fetch_from_rsl_rkp  # noqa: E402
from home_library.providers.yandex import fetch_from_yandex  # noqa: E402
from home_library.storage.sqlite import get_all_books  # noqa: E402


ProviderFn = Callable[[str, httpx.AsyncClient], Awaitable[BookRecord | None]]


@dataclass(frozen=True)
class Provider:
    name: str
    fetch: ProviderFn
    enabled_env: str | None = None  # если задан и в env != "1", провайдер пропускается
    default_on_when_unset: bool = False  # для RSL: по умолчанию включён, если env пуст


@dataclass
class ProviderRun:
    provider: str
    isbn: str
    found: bool
    latency_ms: float
    error: str = ""
    title: str = ""
    author: str = ""
    publisher: str = ""
    topics: str = ""
    confidence: float = 0.0


@dataclass
class ProviderStats:
    name: str
    total: int = 0
    found: int = 0
    errors: int = 0
    skipped: int = 0  # выключен через env
    latencies_ms: list[float] = field(default_factory=list)
    confidences: list[float] = field(default_factory=list)
    field_hits: dict[str, int] = field(default_factory=lambda: {"title": 0, "author": 0, "publisher": 0, "topics": 0})


PROVIDERS: tuple[Provider, ...] = (
    Provider("РГБ", fetch_from_rsl_rkp, enabled_env="RSL_RKP_ENABLED", default_on_when_unset=True),
    Provider("Лабиринт", fetch_from_labirint),
    Provider("Piter", fetch_from_piter),
    Provider("Google Books", fetch_from_google_books),
    Provider("Open Library", fetch_from_open_library),
    Provider("Яндекс", fetch_from_yandex, enabled_env="YANDEX_ENABLED"),
    Provider(
        "Playwright site search",
        fetch_from_playwright_site_search,
        enabled_env="PLAYWRIGHT_SITE_SEARCH_ENABLED",
    ),
    Provider("Flibusta", fetch_from_flibusta, enabled_env="FLIBUSTA_ENABLED"),
    Provider("DuckDuckGo", fetch_from_ddg),
)


def _is_enabled(provider: Provider) -> bool:
    """Возвращает ``True`` если провайдер не выключен через env."""
    if provider.enabled_env is None:
        return True
    value = os.environ.get(provider.enabled_env)
    if value is None:
        return provider.default_on_when_unset
    return value == "1"


async def _run_provider(provider: Provider, isbn: str, client: httpx.AsyncClient) -> ProviderRun:
    """Опрашивает один провайдер и возвращает ``ProviderRun``."""
    start = time.perf_counter()
    try:
        result = await provider.fetch(isbn, client)
    except Exception as exc:  # noqa: BLE001 — бенчмарк должен проглатывать любые ошибки
        latency_ms = (time.perf_counter() - start) * 1000
        return ProviderRun(provider=provider.name, isbn=isbn, found=False, latency_ms=latency_ms, error=str(exc)[:80])
    latency_ms = (time.perf_counter() - start) * 1000
    if result is None:
        return ProviderRun(provider=provider.name, isbn=isbn, found=False, latency_ms=latency_ms)
    confidence = score_book_record(result, source=provider.name)
    return ProviderRun(
        provider=provider.name,
        isbn=isbn,
        found=True,
        latency_ms=latency_ms,
        title=result.title,
        author=result.author,
        publisher=result.publisher,
        topics=result.topics,
        confidence=confidence,
    )


async def _bench_isbn(providers: list[Provider], isbn: str) -> list[ProviderRun]:
    """Прогоняет один ISBN через все включённые провайдеры параллельно."""
    runs: list[ProviderRun] = []
    skipped_runs: list[ProviderRun] = []
    enabled: list[Provider] = []
    for p in providers:
        if _is_enabled(p):
            enabled.append(p)
        else:
            skipped_runs.append(ProviderRun(provider=p.name, isbn=isbn, found=False, latency_ms=0.0, error="disabled"))
    async with httpx.AsyncClient(timeout=15) as client:
        runs = list(await asyncio.gather(*(_run_provider(p, isbn, client) for p in enabled)))
    return runs + skipped_runs


def _print_runs_per_isbn(isbn_label: str, runs: list[ProviderRun]) -> None:
    """Подробная таблица результатов для одного ISBN."""
    print(f"\n=== ISBN {isbn_label} ===")
    name_width = max((len(r.provider) for r in runs), default=10)
    header = f"  {'Provider':<{name_width}}  {'Found':<6}  {'ms':>7}  {'Title (first 50)'}"
    print(header)
    print("  " + "-" * (len(header) - 2))
    for r in runs:
        status = "✓" if r.found else ("disabled" if r.error == "disabled" else "✗")
        title_preview = r.title[:50] + ("…" if len(r.title) > 50 else "")
        if r.error and r.error != "disabled":
            title_preview = f"<error: {r.error[:40]}>"
        print(f"  {r.provider:<{name_width}}  {status:<6}  {r.latency_ms:>7.0f}  {title_preview}")


def _aggregate(stats: dict[str, ProviderStats], runs: list[ProviderRun]) -> None:
    for r in runs:
        s = stats.setdefault(r.provider, ProviderStats(name=r.provider))
        s.total += 1
        if r.error == "disabled":
            s.skipped += 1
            continue
        s.latencies_ms.append(r.latency_ms)
        if r.error:
            s.errors += 1
        elif r.found:
            s.found += 1
            s.confidences.append(r.confidence)
            for fname in ("title", "author", "publisher", "topics"):
                if getattr(r, fname):
                    s.field_hits[fname] += 1


def _print_summary(stats: dict[str, ProviderStats], total_isbns: int) -> None:
    print(f"\n\n=== Сводная таблица по {total_isbns} ISBN ===")
    name_width = max((len(s.name) for s in stats.values()), default=10)
    header = (
        f"  {'Provider':<{name_width}}  {'Hit %':>6}  {'Avg ms':>8}  "
        f"{'Avg conf':>9}  {'Title':>5}  {'Author':>6}  {'Publ.':>5}  {'Topic':>5}  {'Err':>4}  {'Skip':>4}"
    )
    print(header)
    print("  " + "-" * (len(header) - 2))
    for name in sorted(stats, key=lambda k: -stats[k].found):
        s = stats[name]
        active = max(s.total - s.skipped, 0) or 1
        hit_pct = (s.found / active) * 100 if s.total > s.skipped else 0
        avg_ms = sum(s.latencies_ms) / len(s.latencies_ms) if s.latencies_ms else 0
        avg_conf = sum(s.confidences) / len(s.confidences) if s.confidences else 0
        print(
            f"  {s.name:<{name_width}}  {hit_pct:>5.0f}%  {avg_ms:>8.0f}  {avg_conf:>9.2f}  "
            f"{s.field_hits['title']:>5}  {s.field_hits['author']:>6}  {s.field_hits['publisher']:>5}  "
            f"{s.field_hits['topics']:>5}  {s.errors:>4}  {s.skipped:>4}",
        )


async def _bench_pipeline(isbns: list[str]) -> list[tuple[str, BookRecord | None, float]]:
    """Прогоняет полный pipeline ``fetch_book_by_isbn`` (с merge + confidence)."""
    out: list[tuple[str, BookRecord | None, float]] = []
    for isbn in isbns:
        start = time.perf_counter()
        try:
            book = await fetch_book_by_isbn(isbn)
        except Exception as exc:  # noqa: BLE001
            print(f"pipeline ISBN {isbn} упал: {exc}")
            out.append((isbn, None, (time.perf_counter() - start) * 1000))
            continue
        latency_ms = (time.perf_counter() - start) * 1000
        out.append((isbn, book, latency_ms))
    return out


def _print_pipeline(results: list[tuple[str, BookRecord | None, float]]) -> None:
    print("\n=== Полный pipeline (fetch_book_by_isbn) ===")
    print(f"  {'ISBN':<14}  {'ms':>7}  {'conf':>5}  {'Title (first 60)'}")
    print("  " + "-" * 100)
    for isbn, book, ms in results:
        if book is None:
            print(f"  {isbn:<14}  {ms:>7.0f}  {' --':>5}  <не найдено>")
            continue
        title = book.title[:60] + ("…" if len(book.title) > 60 else "")
        print(f"  {isbn:<14}  {ms:>7.0f}  {book.confidence:>5.2f}  {title}")


async def _main_async(args: argparse.Namespace) -> int:
    requested_names = {n.strip().casefold() for n in args.providers.split(",")} if args.providers else None
    providers = list(PROVIDERS)
    if requested_names:
        providers = [p for p in providers if p.name.casefold() in requested_names]
        if not providers:
            print(f"Ни один провайдер не подошёл под --providers={args.providers!r}")
            return 1

    books = get_all_books()
    isbns = [b.isbn for b in books if b.isbn]
    if args.limit > 0:
        isbns = isbns[: args.limit]
    if not isbns:
        print("В library.db нет ISBN. Запусти init_db или добавь книги.")
        return 1

    print(f"Бенчмарк {len(providers)} провайдеров на {len(isbns)} ISBN")
    enabled_names = [p.name for p in providers if _is_enabled(p)]
    disabled_names = [p.name for p in providers if not _is_enabled(p)]
    print(f"Включены: {', '.join(enabled_names) or '—'}")
    if disabled_names:
        print(f"Пропущены (env): {', '.join(disabled_names)}")

    stats: dict[str, ProviderStats] = {}
    for isbn in isbns:
        runs = await _bench_isbn(providers, isbn)
        if args.verbose:
            _print_runs_per_isbn(isbn, runs)
        _aggregate(stats, runs)
        print(f"  · {isbn}: {sum(1 for r in runs if r.found)}/{len(runs)} попаданий")
    _print_summary(stats, len(isbns))

    if args.pipeline:
        results = await _bench_pipeline(isbns)
        _print_pipeline(results)

    return 0


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Бенчмарк книжных провайдеров Home Library")
    parser.add_argument("--limit", type=int, default=0, help="Ограничить число ISBN (0 — все)")
    parser.add_argument("--providers", default="", help="Comma-separated имена провайдеров")
    parser.add_argument("--pipeline", action="store_true", help="Также прогнать end-to-end fetch_book_by_isbn")
    parser.add_argument("--verbose", "-v", action="store_true", help="Подробная таблица по каждому ISBN")
    return parser.parse_args()


def main() -> int:
    logging.basicConfig(level=logging.WARNING)
    args = _parse_args()
    return asyncio.run(_main_async(args))


if __name__ == "__main__":
    sys.exit(main())
