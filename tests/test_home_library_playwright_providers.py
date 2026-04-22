"""Tests for Playwright benchmark provider helpers."""

from home_library.providers._playwright_fetch import choose_best_book_candidate
from home_library.providers._playwright_fetch import clean_provider_title
from home_library.providers._playwright_fetch import extract_book_candidates_from_html


def test_extract_book_candidates_from_html_json_ld() -> None:
    html = """
    <html>
      <head>
        <script type="application/ld+json">
          {"@type": "Book", "name": "Принципы юнит-тестирования", "author": {"name": "Владимир Хориков"}}
        </script>
      </head>
    </html>
    """
    candidates = extract_book_candidates_from_html(html)
    assert candidates
    assert candidates[0].title == "Принципы юнит-тестирования"
    assert candidates[0].author == "Владимир Хориков"


def test_clean_provider_title_strips_site_suffix() -> None:
    assert clean_provider_title("Книга - Ozon") == "Книга"


def test_choose_best_book_candidate_prefers_author() -> None:
    candidates = extract_book_candidates_from_html(
        """
        <meta property="og:title" content="Книга | MyBook">
        <meta name="description" content="Автор: Иван Иванов">
        <script type="application/ld+json">{"name": "Книга", "author": {"name": "Иван Иванов"}}</script>
        """,
    )
    book = choose_best_book_candidate(candidates, isbn="9785446116836")
    assert book is not None
    assert book.title == "Книга"
    assert book.author == "Иван Иванов"
