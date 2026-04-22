"""Tests for benchmark CLI helpers."""

from home_library.benchmark import (
    PROVIDER_DISABLED,
    PROVIDER_MISSING_DEPS,
    SearchIsbnStats,
    _author_matches,
    _build_resolve_rows,
    _build_search_rows,
    _normalize_text,
    _pick_isbn,
    _render_table,
    _title_matches,
    _yandex_precheck,
    get_benchmark_providers,
)


def test_get_benchmark_providers_contains_yandex() -> None:
    names = [provider.name for provider in get_benchmark_providers()]
    assert names == [
        "Labirint",
        "Piter",
        "Google Books",
        "Yandex",
        "DuckDuckGo",
        "Google Search",
        "Brave Search",
        "Litres",
        "Ozon",
        "Wildberries",
        "Yandex Books",
        "MyBook",
    ]


def test_normalize_text_handles_yo_and_punctuation() -> None:
    assert _normalize_text(" Ёжик,   в тумане! ") == "ежик в тумане"


def test_title_matches_by_containment() -> None:
    assert _title_matches(
        "Когнитивно-поведенческая терапия", "Когнитивно-поведенческая терапия. От основ к направлениям"
    )


def test_author_matches_by_token_overlap() -> None:
    assert _author_matches("Владимир Хориков", "Хориков В.")


def test_pick_isbn_prefers_13_digit_candidate() -> None:
    text = "ISBN 5446116836 и ISBN-13 9785446116836"
    assert _pick_isbn(text) == "9785446116836"


def test_render_table_renders_ascii_table() -> None:
    table = _render_table(["A", "B"], [[1, 2], [10, 20]])
    assert "+" in table
    assert "| A" in table
    assert "| 10" in table


def test_build_search_rows_sorted_by_verified_then_raw() -> None:
    rows = _build_search_rows(
        [
            SearchIsbnStats(provider_name="B", raw_found=10, verified=4),
            SearchIsbnStats(provider_name="A", raw_found=9, verified=5),
        ],
    )
    assert rows[0][0] == "A"
    assert rows[1][0] == "B"


def test_build_resolve_rows_sorted_by_full_match_then_coverage() -> None:
    rows = _build_resolve_rows(
        [
            type(
                "Stats",
                (),
                {
                    "provider_name": "B",
                    "coverage": 8,
                    "title_match": 8,
                    "author_match": 8,
                    "full_match": 6,
                    "not_found": 0,
                    "disabled": 0,
                    "missing_deps": 0,
                    "errors": 0,
                },
            )(),
            type(
                "Stats",
                (),
                {
                    "provider_name": "A",
                    "coverage": 7,
                    "title_match": 7,
                    "author_match": 7,
                    "full_match": 7,
                    "not_found": 0,
                    "disabled": 0,
                    "missing_deps": 0,
                    "errors": 0,
                },
            )(),
        ],
    )
    assert rows[0][0] == "A"
    assert rows[1][0] == "B"


def test_yandex_precheck_disabled_without_env(monkeypatch) -> None:
    monkeypatch.delenv("YANDEX_ENABLED", raising=False)
    assert _yandex_precheck() == PROVIDER_DISABLED


def test_yandex_precheck_missing_deps(monkeypatch) -> None:
    monkeypatch.setenv("YANDEX_ENABLED", "1")
    monkeypatch.setattr("importlib.util.find_spec", lambda _name: None)
    assert _yandex_precheck() == PROVIDER_MISSING_DEPS
