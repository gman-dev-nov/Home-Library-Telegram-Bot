"""Tests for provider helpers."""

import httpx
import pytest

from home_library.domain.models import BookRecord
from home_library.providers import barcode, ddg, google_books, labirint, lookup, piter

# ---------------------------------------------------------------------------
# Barcode
# ---------------------------------------------------------------------------


class TestDecodeBarcode:
    def test_invalid_image_returns_none(self):
        assert barcode.decode_barcode(b"not-an-image") is None

    def test_empty_bytes_returns_none(self):
        assert barcode.decode_barcode(b"") is None


# ---------------------------------------------------------------------------
# Google Books
# ---------------------------------------------------------------------------


class TestFetchFromGoogleBooks:
    @pytest.mark.asyncio
    async def test_success(self):
        response_json = {
            "totalItems": 1,
            "items": [
                {
                    "volumeInfo": {
                        "title": "Тестовая книга",
                        "authors": ["Автор Один", "Автор Два"],
                        "publisher": "Издательство",
                        "categories": ["Психология"],
                        "infoLink": "https://books.google.com/123",
                    },
                },
            ],
        }
        transport = httpx.MockTransport(
            lambda req: httpx.Response(200, json=response_json),
        )
        async with httpx.AsyncClient(transport=transport) as client:
            result = await google_books.fetch_from_google_books("9781234567890", client)
        assert result is not None
        assert result.author == "Автор Один, Автор Два"
        assert result.publisher == "Издательство"
        assert result.topics == "Психология"

    @pytest.mark.asyncio
    async def test_http_error_returns_none(self):
        transport = httpx.MockTransport(
            lambda req: httpx.Response(500),
        )
        async with httpx.AsyncClient(transport=transport) as client:
            result = await google_books.fetch_from_google_books("9781234567890", client)
        assert result is None

    @pytest.mark.asyncio
    async def test_empty_items_returns_none(self):
        response_json = {"totalItems": 0, "items": []}
        transport = httpx.MockTransport(
            lambda req: httpx.Response(200, json=response_json),
        )
        async with httpx.AsyncClient(transport=transport) as client:
            result = await google_books.fetch_from_google_books("9781234567890", client)
        assert result is None

    @pytest.mark.asyncio
    async def test_no_items_key_returns_none(self):
        response_json = {"totalItems": 0}
        transport = httpx.MockTransport(
            lambda req: httpx.Response(200, json=response_json),
        )
        async with httpx.AsyncClient(transport=transport) as client:
            result = await google_books.fetch_from_google_books("9781234567890", client)
        assert result is None


# ---------------------------------------------------------------------------
# Piter
# ---------------------------------------------------------------------------


class TestFetchFromPiter:
    @pytest.mark.asyncio
    async def test_success(self):
        response_json = [
            {
                "title": "Когнитивно-поведенческая терапия",
                "url": "/collection/product/123",
                "characteristics": [
                    {"property_id": 962916, "title": "Автор Книги"},
                    {"property_id": 962917, "title": "Психология"},
                ],
            },
        ]
        transport = httpx.MockTransport(
            lambda req: httpx.Response(200, json=response_json),
        )
        async with httpx.AsyncClient(transport=transport) as client:
            result = await piter.fetch_from_piter("9785446129607", client)
        assert result is not None
        assert result.title == "Когнитивно-поведенческая терапия"
        assert result.topics == "Психология"
        assert result.publisher == "Питер"

    @pytest.mark.asyncio
    async def test_http_error_returns_none(self):
        transport = httpx.MockTransport(
            lambda req: httpx.Response(500),
        )
        async with httpx.AsyncClient(transport=transport) as client:
            result = await piter.fetch_from_piter("9785446129607", client)
        assert result is None

    @pytest.mark.asyncio
    async def test_empty_products_returns_none(self):
        transport = httpx.MockTransport(
            lambda req: httpx.Response(200, json=[]),
        )
        async with httpx.AsyncClient(transport=transport) as client:
            result = await piter.fetch_from_piter("9785446129607", client)
        assert result is None

    @pytest.mark.asyncio
    async def test_network_error_returns_none(self):
        def raise_error(_request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("connection refused")

        transport = httpx.MockTransport(raise_error)
        async with httpx.AsyncClient(transport=transport) as client:
            result = await piter.fetch_from_piter("9785446129607", client)
        assert result is None


# ---------------------------------------------------------------------------
# Labirint
# ---------------------------------------------------------------------------


LABIRINT_SEARCH_HTML = """
<html>
<body>
<div data-product-id="12345"></div>
</body>
</html>
"""

LABIRINT_BOOK_HTML = """
<html>
<head><title>Книга: Война и мир - Толстой Л.Н.. Купить в Лабиринте</title></head>
<body>
<div>Издательство</div><div><a class="text-blue-800">АСТ</a></div>
</body>
</html>
"""


class TestFetchFromLabirint:
    @pytest.mark.asyncio
    async def test_success(self):
        call_count = 0

        def mock_handler(request: httpx.Request) -> httpx.Response:
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                return httpx.Response(200, text=LABIRINT_SEARCH_HTML)
            return httpx.Response(200, text=LABIRINT_BOOK_HTML)

        transport = httpx.MockTransport(mock_handler)
        async with httpx.AsyncClient(transport=transport) as client:
            result = await labirint.fetch_from_labirint("9785171234567", client)

        assert result is not None
        assert result.title == "Война и мир"
        assert result.author == "Толстой Л.Н."
        assert result.publisher == "АСТ"
        assert result.isbn == "9785171234567"

    @pytest.mark.asyncio
    async def test_search_http_error_returns_none(self):
        transport = httpx.MockTransport(
            lambda req: httpx.Response(500),
        )
        async with httpx.AsyncClient(transport=transport) as client:
            result = await labirint.fetch_from_labirint("9785171234567", client)
        assert result is None

    @pytest.mark.asyncio
    async def test_no_product_id_returns_none(self):
        transport = httpx.MockTransport(
            lambda req: httpx.Response(200, text="<html><body>no products</body></html>"),
        )
        async with httpx.AsyncClient(transport=transport) as client:
            result = await labirint.fetch_from_labirint("9785171234567", client)
        assert result is None

    @pytest.mark.asyncio
    async def test_network_error_returns_none(self):
        def raise_error(_request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("connection refused")

        transport = httpx.MockTransport(raise_error)
        async with httpx.AsyncClient(transport=transport) as client:
            result = await labirint.fetch_from_labirint("9785171234567", client)
        assert result is None


class TestParseLabirintBookPage:
    def test_title_without_author(self):
        html = "<html><head><title>Книга: Просто название. Купить</title></head></html>"
        result = labirint._parse_labirint_book_page(html, "http://example.com", "123")
        assert result is not None
        assert result.title == "Просто название"
        assert result.author == ""

    def test_no_title_tag_returns_none(self):
        html = "<html><head></head></html>"
        result = labirint._parse_labirint_book_page(html, "http://example.com", "123")
        assert result is None


# ---------------------------------------------------------------------------
# DuckDuckGo
# ---------------------------------------------------------------------------


class TestCleanDdgTitle:
    def test_strips_shop_suffix(self):
        assert ddg._clean_ddg_title("Война и мир - Ozon") == "Война и мир"

    def test_strips_domain_prefix(self):
        assert ddg._clean_ddg_title("ozon.ru: Война и мир") == "Война и мир"

    def test_strips_trailing_ellipsis(self):
        assert ddg._clean_ddg_title("Война и мир...") == "Война и мир"

    def test_strips_multiple_separators(self):
        assert ddg._clean_ddg_title("Война и мир | Литрес - Ozon") == "Война и мир"

    def test_strips_alpina_series_article_and_age_marks(self):
        assert (
            ddg._clean_ddg_title(
                "АНФ.От 0 до 5.Простые подсказки для умных родителей (0+) арт. 9785916717099",
            )
            == "От 0 до 5.Простые подсказки для умных родителей"
        )

    def test_strips_article_suffix_without_alpina_prefix(self):
        assert ddg._clean_ddg_title("Просто книга арт. 9785916717099") == "Просто книга"

    def test_strips_marketplace_prefix_and_edition_suffix(self):
        assert (
            ddg._clean_ddg_title(
                "Нехудожественная книга Альпина От 0 до 5: Простые подсказки для умных родителей. 3-е изд. Катчлоу Т.",
            )
            == "От 0 до 5: Простые подсказки для умных родителей"
        )


class TestExtractDdgBook:
    def test_with_author_via_emdash(self):
        titles = [
            "Толстой — Война и мир",
            "Война и мир | Лабиринт",
            "Война и мир купить",
        ]
        result = ddg._extract_ddg_book(titles, "9785171234567")
        assert result is not None
        assert result.title == "Война и мир"
        assert result.author == "Толстой"

    def test_without_author(self):
        titles = [
            "Война и мир | Лабиринт",
            "Война и мир - Ozon",
        ]
        result = ddg._extract_ddg_book(titles, "9785171234567")
        assert result is not None
        assert result.title == "Война и мир"
        assert result.author == ""

    def test_extracts_author_from_snippet(self):
        titles = [
            "АНФ.От 0 до 5.Простые подсказки для умных родителей (0+) арт. 9785916717099",
            "От 0 до 5: Простые подсказки для умных родителей / Раннее развитие изд ...",
        ]
        snippets = [
            "Основные Тип нехудожественная книга ISBN 9785916717099 Категория воспитание, книги для родителей Автор Катчлоу Трейси Издательство Альпина",
        ]

        result = ddg._extract_ddg_book(titles, "9785916717099", snippets=snippets)

        assert result is not None
        assert result.title == "От 0 до 5.Простые подсказки для умных родителей"
        assert result.author == "Трейси Катчлоу"

    def test_prefers_cleaner_title_when_frequency_is_equal(self):
        titles = [
            "Чистое название",
            "Чистое название / служебный хвост изд ...",
        ]

        result = ddg._extract_ddg_book(titles, "9785171234567")

        assert result is not None
        assert result.title == "Чистое название"

    def test_extracts_specific_alpina_non_fiction_book(self):
        titles = [
            "Amazon.com: Ot 0 do 5 : prostye podskazki dlya umnyh roditeley ...",
            "От 0 до 5: Простые подсказки для умных родителей. 3-е изд. Катчлоу Т.",
            "Нехудожественная книга Альпина От 0 до 5. Простые подсказки для умных ...",
            "От 0 до 5: Простые подсказки для умных родителей / Раннее развитие изд ...",
            "АНФ.От 0 до 5.Простые подсказки для умных родителей (0+) арт. 9785916717099",
        ]
        snippets = [
            "Amazon.com: Ot 0 do 5 : prostye podskazki dlya umnyh roditeley: 9785916717099: Trejsi Katchlou: Books",
            "Купить Учебники.Словари.Энциклопедии От 0 до 5: Простые подсказки для умных родителей. 3-е изд. Катчлоу Т. Катчлоу Трейси 9785916717099",
            "Основные Тип нехудожественная книга ISBN 9785916717099 Категория воспитание, книги для родителей Автор Катчлоу Трейси Издательство Альпина",
            "От 0 до 5: Простые подсказки для умных родителей / Раннее развитие изд-во, Автор 0, книга, isbn:9785916717099,",
        ]

        result = ddg._extract_ddg_book(titles, "9785916717099", snippets=snippets)

        assert result is not None
        assert result.title == "От 0 до 5: Простые подсказки для умных родителей"
        assert result.author == "Трейси Катчлоу"

    def test_non_cyrillic_filtered_returns_none(self):
        titles = [
            "War and Peace - Amazon",
            "War and Peace | eBay",
        ]
        result = ddg._extract_ddg_book(titles, "9785171234567")
        assert result is None

    def test_empty_titles_returns_none(self):
        result = ddg._extract_ddg_book([], "9785171234567")
        assert result is None


DDG_SEARCH_HTML = """
<html>
<body>
<a class="result__a" href="https://example.com">Толстой — Война и мир</a>
<a class="result__a" href="https://example.com">Война и мир - Ozon</a>
</body>
</html>
"""


class TestFetchFromDdg:
    @pytest.mark.asyncio
    async def test_success(self):
        transport = httpx.MockTransport(
            lambda req: httpx.Response(200, text=DDG_SEARCH_HTML),
        )
        async with httpx.AsyncClient(transport=transport) as client:
            result = await ddg.fetch_from_ddg("9785171234567", client)
        assert result is not None
        assert result.title == "Война и мир"

    @pytest.mark.asyncio
    async def test_success_with_author_from_snippet(self):
        html = """
        <html>
        <body>
        <a class="result__a" href="https://example.com">АНФ.От 0 до 5.Простые подсказки для умных родителей (0+) арт. 9785916717099</a>
        <a class="result__snippet" href="https://example.com">Основные Тип нехудожественная книга ISBN 9785916717099 Категория воспитание, книги для родителей Автор Катчлоу Трейси Издательство Альпина</a>
        </body>
        </html>
        """
        transport = httpx.MockTransport(
            lambda req: httpx.Response(200, text=html),
        )
        async with httpx.AsyncClient(transport=transport) as client:
            result = await ddg.fetch_from_ddg("9785916717099", client)

        assert result is not None
        assert result.title == "От 0 до 5.Простые подсказки для умных родителей"
        assert result.author == "Трейси Катчлоу"

    @pytest.mark.asyncio
    async def test_http_error_returns_none(self):
        transport = httpx.MockTransport(
            lambda req: httpx.Response(500),
        )
        async with httpx.AsyncClient(transport=transport) as client:
            result = await ddg.fetch_from_ddg("9785171234567", client)
        assert result is None

    @pytest.mark.asyncio
    async def test_no_results_returns_none(self):
        transport = httpx.MockTransport(
            lambda req: httpx.Response(200, text="<html><body></body></html>"),
        )
        async with httpx.AsyncClient(transport=transport) as client:
            result = await ddg.fetch_from_ddg("9785171234567", client)
        assert result is None

    @pytest.mark.asyncio
    async def test_network_error_returns_none(self):
        def raise_error(_request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("connection refused")

        transport = httpx.MockTransport(raise_error)
        async with httpx.AsyncClient(transport=transport) as client:
            result = await ddg.fetch_from_ddg("9785171234567", client)
        assert result is None


# ---------------------------------------------------------------------------
# Lookup orchestrator
# ---------------------------------------------------------------------------


class TestFetchBookByIsbn:
    @pytest.mark.asyncio
    async def test_returns_highest_priority_result(self, monkeypatch):
        """Лабиринт имеет приоритет даже когда все провайдеры возвращают результат."""

        async def mock_labirint(isbn, client):
            return BookRecord(title="From Labirint", isbn=isbn)

        async def mock_piter(isbn, client):
            return BookRecord(title="From Piter", isbn=isbn)

        async def mock_google(isbn, client):
            return BookRecord(title="From Google", isbn=isbn)

        monkeypatch.setattr(lookup, "fetch_from_labirint", mock_labirint)
        monkeypatch.setattr(lookup, "fetch_from_piter", mock_piter)
        monkeypatch.setattr(lookup, "fetch_from_google_books", mock_google)

        result = await lookup.fetch_book_by_isbn("9781234567890")
        assert result is not None
        assert result.title == "From Labirint"

    @pytest.mark.asyncio
    async def test_all_fail_returns_none(self, monkeypatch):
        async def mock_none(isbn, client):
            return None

        monkeypatch.setattr(lookup, "fetch_from_labirint", mock_none)
        monkeypatch.setattr(lookup, "fetch_from_piter", mock_none)
        monkeypatch.setattr(lookup, "fetch_from_google_books", mock_none)
        monkeypatch.setattr(lookup, "fetch_from_ddg", mock_none)

        result = await lookup.fetch_book_by_isbn("9781234567890")
        assert result is None

    @pytest.mark.asyncio
    async def test_fallback_to_second_provider(self, monkeypatch):
        async def mock_none(isbn, client):
            return None

        async def mock_piter(isbn, client):
            return BookRecord(title="From Piter", isbn=isbn)

        monkeypatch.setattr(lookup, "fetch_from_labirint", mock_none)
        monkeypatch.setattr(lookup, "fetch_from_piter", mock_piter)
        monkeypatch.setattr(lookup, "fetch_from_google_books", mock_none)

        result = await lookup.fetch_book_by_isbn("9781234567890")
        assert result is not None
        assert result.title == "From Piter"

    @pytest.mark.asyncio
    async def test_ddg_fallback_when_primary_fail(self, monkeypatch):
        """DuckDuckGo используется только если все основные провайдеры не нашли."""

        async def mock_none(isbn, client):
            return None

        async def mock_ddg(isbn, client):
            return BookRecord(title="From DDG", isbn=isbn)

        monkeypatch.setattr(lookup, "fetch_from_labirint", mock_none)
        monkeypatch.setattr(lookup, "fetch_from_piter", mock_none)
        monkeypatch.setattr(lookup, "fetch_from_google_books", mock_none)
        monkeypatch.setattr(lookup, "fetch_from_ddg", mock_ddg)

        result = await lookup.fetch_book_by_isbn("9781234567890")
        assert result is not None
        assert result.title == "From DDG"
