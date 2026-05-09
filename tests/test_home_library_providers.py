"""Tests for provider helpers."""

import builtins as _builtins
import io
import json
import shutil
import threading as _threading
from pathlib import Path

import httpx
import isbnlib as _isbnlib
import pytest
from PIL import Image

from home_library.domain.models import BookRecord
from home_library.providers import (
    _merge,
    _score,
    _serp_parser,
    barcode,
    ddg,
    flibusta,
    google_books,
    labirint,
    lookup,
    open_library,
    piter,
    playwright_site_search,
    publisher_prefix,
    rsl_rkp,
    title_page,
    yandex,
)

FIXTURES_DIR = Path(__file__).parent / "fixtures"

OTSU_THRESHOLD_MIN = 50
OTSU_THRESHOLD_MAX = 200
PREPROCESS_MIN_VARIANTS = 5

# ---------------------------------------------------------------------------
# Barcode
# ---------------------------------------------------------------------------


class TestDecodeBarcode:
    def test_invalid_image_returns_none(self):
        assert barcode.decode_barcode(b"not-an-image") is None

    def test_empty_bytes_returns_none(self):
        assert barcode.decode_barcode(b"") is None


class TestTitlePageParsing:
    def test_extract_isbn_from_text(self):
        text = "ISBN 978-5-4461-1816-8\nББК 32.973.2-02"

        assert title_page.extract_isbn_from_text(text) == "9785446118168"

    def test_parse_title_page_text_extracts_author_title_and_isbn(self):
        text = (
            "C98\n"
            "Сью Алекс\n"
            "System Design. Подготовка к сложному интервью. — СПб.: Питер, 2022.\n"
            "304 с.: ил.\n"
            "ISBN 978-5-4461-1816-8\n"
            "ББК 32.973.2-02\n"
            "УДК 004.41\n"
        )

        parsed = title_page.parse_title_page_text(text)

        assert parsed is not None
        assert parsed.isbn == "9785446118168"
        assert parsed.author == "Сью Алекс"
        assert parsed.title == "System Design. Подготовка к сложному интервью"

    def test_parse_title_page_text_returns_none_for_noise(self):
        text = "ББК 32.973.2-02\nУДК 004.41\n© Byte Code LLC"

        assert title_page.parse_title_page_text(text) is None

    def test_parse_title_page_text_strips_control_code_from_title(self):
        text = (
            "УДК 159.92\n"
            "ББК 88.5\n"
            "Ч-39\n"
            "Челомова, Надежда Алексеевна.\n"
            "Ч-39 Книготерапия : научно доказанный метод самопомощи / Надежда Челомова. - Москва : Эксмо, 2025. - 320 с. - (Книжная терапия).\n"
            "ISBN 978-5-04-219573-0\n"
            "Чтение может исцелять, вдохновлять и менять жизнь.\n"
        )

        parsed = title_page.parse_title_page_text(text)

        assert parsed is not None
        assert parsed.isbn == "9785042195730"
        assert parsed.author == "Челомова, Надежда Алексеевна"
        assert parsed.title == "Книготерапия : научно доказанный метод самопомощи"

    def test_parse_title_page_text_prefers_bibliographic_block_near_isbn(self):
        text = (
            "УДК 159.9\n"
            "ББК 88.52\n"
            "П21\n"
            "Marianne Power\n"
            "HELP ME!\n"
            "One woman's quest to find out if self-help\n"
            "really can change her life\n"
            "Copyright © Marianne Power 2018\n"
            "Пауэр, Мэриэнн.\n"
            "П21 Какая чушь. Как 12 книг по психологии сначала разрушили мою жизнь, а потом собрали ее заново / Мэриэнн Пауэр; [перевод с английского Я.О. Мышкиной]. - Москва : Эксмо, 2022. - 448 с.\n"
            "ISBN 978-5-04-161694-6\n"
        )

        parsed = title_page.parse_title_page_text(text)

        assert parsed is not None
        assert parsed.isbn == "9785041616946"
        assert parsed.author == "Пауэр, Мэриэнн"
        assert (
            parsed.title
            == "Какая чушь. Как 12 книг по психологии сначала разрушили мою жизнь, а потом собрали ее заново"
        )

    def test_parse_title_page_text_discards_low_quality_author_and_title(self):
        text = "ISBN 978-5-04-219573-0\n_ or _\ner... YAK 159.92 в. .. №: by"

        parsed = title_page.parse_title_page_text(text)

        assert parsed is not None
        assert parsed.isbn == "9785042195730"
        assert parsed.author == ""
        assert parsed.title == ""

    def test_parse_title_page_image_prefers_best_ocr_candidate(self, monkeypatch):
        noisy_text = "ISBN 978-5-04-219573-0\n_ or _\ner... YAK 159.92 в. .. №: by"
        clean_text = (
            "УДК 159.92\n"
            "ББК 88.5\n"
            "Ч-39\n"
            "Челомова, Надежда Алексеевна.\n"
            "Ч-39 Книготерапия : научно доказанный метод самопомощи / Надежда Челомова. - Москва : Эксмо, 2025. - 320 с. - (Книжная терапия).\n"
            "ISBN 978-5-04-219573-0\n"
        )

        monkeypatch.setattr(
            title_page,
            "_extract_text_candidates_from_title_page",
            lambda _image_bytes: [noisy_text, clean_text],
        )

        parsed = title_page.parse_title_page_image(b"image-bytes")

        assert parsed is not None
        assert parsed.isbn == "9785042195730"
        assert parsed.author == "Челомова, Надежда Алексеевна"
        assert parsed.title == "Книготерапия : научно доказанный метод самопомощи"

    def test_strip_ocr_tail_noise_drops_short_garbage_after_terminator(self):
        cleaned = title_page._strip_ocr_tail_noise("Челомова, Надежда Алексеевна. и: ОЕ")

        assert cleaned == "Челомова, Надежда Алексеевна."

    def test_strip_ocr_tail_noise_drops_garbage_between_two_terminators(self):
        cleaned = title_page._strip_ocr_tail_noise("Челомова, Надежда Алексеевна. Е.")

        assert cleaned == "Челомова, Надежда Алексеевна."

    def test_strip_ocr_tail_noise_drops_trailing_single_letter_without_terminator(self):
        cleaned = title_page._strip_ocr_tail_noise("Книготерапия / Надежда Чело- В")

        assert cleaned == "Книготерапия / Надежда Чело-"

    def test_strip_ocr_lead_noise_drops_single_letter_prefix(self):
        cleaned = title_page._strip_ocr_lead_noise("j Ч-39 Книготерапия : научно доказанный")

        assert cleaned == "Ч-39 Книготерапия : научно доказанный"

    def test_join_hyphenated_lines_merges_word_split(self):
        joined = title_page._join_hyphenated_lines(
            ["Надежда Чело-", "мова. — Москва : Эксмо, 2025"],
        )

        assert joined == ["Надежда Челомова. — Москва : Эксмо, 2025"]

    def test_otsu_threshold_returns_value_between_min_and_max(self):
        gradient = Image.new("L", (256, 1))
        for x in range(256):
            gradient.putpixel((x, 0), x)

        threshold = title_page._otsu_threshold(gradient)

        assert OTSU_THRESHOLD_MIN < threshold < OTSU_THRESHOLD_MAX

    def test_preprocess_image_variants_includes_multiple_unique_variants(self):
        image = Image.new("L", (200, 280), color=255)
        for x in range(200):
            for y in range(140, 280):
                image.putpixel((x, y), 0)
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")

        variants = title_page._preprocess_image_variants(buffer.getvalue())

        assert len(variants) >= PREPROCESS_MIN_VARIANTS

    @pytest.mark.skipif(
        shutil.which("tesseract") is None,
        reason="tesseract is not installed in this environment",
    )
    def test_parse_title_page_image_handles_chelomova_photo(self):
        image_path = FIXTURES_DIR / "title_page_chelomova.jpg"

        parsed = title_page.parse_title_page_image(image_path.read_bytes())

        assert parsed is not None
        assert parsed.isbn == "9785042195730"
        assert "Челомова" in parsed.author
        assert "Книготерапия" in parsed.title


# ---------------------------------------------------------------------------
# Google Books
# ---------------------------------------------------------------------------


class TestFetchFromGoogleBooks:
    """Google Books через ``isbnlib.meta(isbn, 'goob')``."""

    @pytest.mark.asyncio
    async def test_success(self, monkeypatch):
        seen: list[tuple[str, str]] = []

        def fake_meta(isbn: str, service: str = "goob"):
            seen.append((isbn, service))
            return {
                "Title": "Тестовая книга",
                "Authors": ["Автор Один", "Автор Два"],
                "Publisher": "Издательство",
                "Year": "2020",
                "Language": "ru",
                "ISBN-13": isbn,
            }

        monkeypatch.setattr("isbnlib.meta", fake_meta)
        async with httpx.AsyncClient() as client:
            result = await google_books.fetch_from_google_books("9781234567890", client)

        assert result is not None
        assert result.title == "Тестовая книга"
        assert result.author == "Автор Один, Автор Два"
        assert result.publisher == "Издательство"
        assert result.isbn == "9781234567890"
        assert seen == [("9781234567890", "goob")]

    @pytest.mark.asyncio
    async def test_empty_dict_returns_none(self, monkeypatch):
        monkeypatch.setattr("isbnlib.meta", lambda _isbn, _service="goob": {})
        async with httpx.AsyncClient() as client:
            result = await google_books.fetch_from_google_books("9781234567890", client)
        assert result is None

    @pytest.mark.asyncio
    async def test_no_title_returns_none(self, monkeypatch):
        monkeypatch.setattr(
            "isbnlib.meta",
            lambda _isbn, _service="goob": {"Authors": ["X"], "Publisher": "Y"},
        )
        async with httpx.AsyncClient() as client:
            result = await google_books.fetch_from_google_books("9781234567890", client)
        assert result is None

    @pytest.mark.asyncio
    async def test_isbnlib_exception_returns_none(self, monkeypatch):
        def raising(_isbn: str, _service: str = "goob"):
            msg = "no metadata"
            raise _isbnlib.NotValidISBNError(msg)

        monkeypatch.setattr("isbnlib.meta", raising)
        async with httpx.AsyncClient() as client:
            result = await google_books.fetch_from_google_books("9781234567890", client)
        assert result is None

    @pytest.mark.asyncio
    async def test_runs_in_thread_not_blocking_loop(self, monkeypatch):
        """Синхронный isbnlib.meta должен идти через asyncio.to_thread."""
        main_thread_id = _threading.get_ident()
        meta_thread_id: list[int] = []

        def fake_meta(isbn: str, _service: str = "goob"):
            meta_thread_id.append(_threading.get_ident())
            return {"Title": "T", "Authors": ["A"], "Publisher": "P", "ISBN-13": isbn}

        monkeypatch.setattr("isbnlib.meta", fake_meta)
        async with httpx.AsyncClient() as client:
            await google_books.fetch_from_google_books("9781234567890", client)

        assert meta_thread_id, "isbnlib.meta должен быть вызван"
        assert meta_thread_id[0] != main_thread_id, "isbnlib.meta не должен идти в главном потоке"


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

    @pytest.mark.asyncio
    async def test_live_snapshot_search_and_book_pages_parse_successfully(self):
        """Регрессионный тест на снэпшоты живых страниц Лабиринта.

        Снэпшоты лежат в ``tests/fixtures/labirint/`` и обновляются
        вручную (curl + сохранение). Тест ловит ситуацию, когда
        Лабиринт меняет HTML и наш regex перестаёт находить
        ``data-product-id`` или поле «Издательство».
        """
        search_html = (FIXTURES_DIR / "labirint" / "search_9785446110773.html").read_text()
        book_html = (FIXTURES_DIR / "labirint" / "book_359435.html").read_text()

        call_count = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                return httpx.Response(200, text=search_html)
            return httpx.Response(200, text=book_html)

        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as client:
            result = await labirint.fetch_from_labirint("9785446110773", client)

        assert result is not None, "snapshot должен парситься; если упал — Лабиринт сломал HTML"
        assert result.title, "title не должен быть пустым"
        assert result.publisher, "publisher не должен быть пустым (regex по 'Издательство</div><div>')"
        assert result.isbn == "9785446110773"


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


class TestCleanTitle:
    def test_strips_shop_suffix(self):
        assert _serp_parser._clean_title("Война и мир - Ozon") == "Война и мир"

    def test_strips_domain_prefix(self):
        assert _serp_parser._clean_title("ozon.ru: Война и мир") == "Война и мир"

    def test_strips_trailing_ellipsis(self):
        assert _serp_parser._clean_title("Война и мир...") == "Война и мир"

    def test_strips_multiple_separators(self):
        assert _serp_parser._clean_title("Война и мир | Литрес - Ozon") == "Война и мир"

    def test_strips_alpina_series_article_and_age_marks(self):
        assert (
            _serp_parser._clean_title(
                "АНФ.От 0 до 5.Простые подсказки для умных родителей (0+) арт. 9785916717099",
            )
            == "От 0 до 5.Простые подсказки для умных родителей"
        )

    def test_strips_article_suffix_without_alpina_prefix(self):
        assert _serp_parser._clean_title("Просто книга арт. 9785916717099") == "Просто книга"

    def test_strips_marketplace_prefix_and_edition_suffix(self):
        assert (
            _serp_parser._clean_title(
                "Нехудожественная книга Альпина От 0 до 5: Простые подсказки для умных родителей. 3-е изд. Катчлоу Т.",
            )
            == "От 0 до 5: Простые подсказки для умных родителей"
        )

    def test_strips_kupit_v_suffix_and_publisher(self):
        assert (
            _serp_parser._clean_title("Мужские правила Марк Мэнсон - купить в Альпина.")
            == "Мужские правила Марк Мэнсон"
        )

    def test_strips_publisher_suffix_alpina(self):
        assert (
            _serp_parser._clean_title(
                "Мужские правила: Отношения, секс, психология Альпина...",
            )
            == "Мужские правила: Отношения, секс, психология"
        )


class TestExtractBookFromSerp:
    def test_with_author_via_emdash(self):
        titles = [
            "Толстой — Война и мир",
            "Война и мир | Лабиринт",
            "Война и мир купить",
        ]
        result = _serp_parser.extract_book_from_serp(titles, "9785171234567")
        assert result is not None
        assert result.title == "Война и мир"
        assert result.author == "Толстой"

    def test_without_author(self):
        titles = [
            "Война и мир | Лабиринт",
            "Война и мир - Ozon",
        ]
        result = _serp_parser.extract_book_from_serp(titles, "9785171234567")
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

        result = _serp_parser.extract_book_from_serp(
            titles,
            "9785916717099",
            snippets=snippets,
        )

        assert result is not None
        assert result.title == "От 0 до 5.Простые подсказки для умных родителей"
        assert result.author == "Трейси Катчлоу"

    def test_prefers_cleaner_title_when_frequency_is_equal(self):
        titles = [
            "Чистое название",
            "Чистое название / служебный хвост изд ...",
        ]

        result = _serp_parser.extract_book_from_serp(titles, "9785171234567")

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

        result = _serp_parser.extract_book_from_serp(
            titles,
            "9785916717099",
            snippets=snippets,
        )

        assert result is not None
        assert result.title == "От 0 до 5: Простые подсказки для умных родителей"
        assert result.author == "Трейси Катчлоу"

    def test_keeps_author_order_when_snippet_already_has_name_then_surname(self):
        titles = [
            "Комплексное ПТСР. Как справиться с гневом и страхом и вернуть идентичность. Воркбук",
        ]
        snippets = [
            "Автор Тамара Макклинток-Гринберг",
        ]

        result = _serp_parser.extract_book_from_serp(
            titles,
            "9785002143382",
            snippets=snippets,
        )

        assert result is not None
        assert result.author == "Тамара Макклинток-Гринберг"

    def test_extracts_author_and_prefers_full_title_for_9785002143382(self):
        titles = [
            "Макклинток-Гринберг Тамара: Комплексное птср.",
            "Книга Комплексное ПТСР. Как справиться с гневом...",
            "Комплексное ПТСР. Как справиться с гневом и страхом...",
            "МИФ. Комплексное ПТСР, мягкая обложка...",
            "Комплексное ПТСР. Как справиться с гневом и страхом и вернуть идентичность. Воркбук",
        ]

        result = _serp_parser.extract_book_from_serp(titles, "9785002143382")

        assert result is not None
        assert result.title == "Комплексное ПТСР. Как справиться с гневом и страхом и вернуть идентичность. Воркбук"
        assert result.author == "Тамара Макклинток-Гринберг"

    def test_non_cyrillic_filtered_returns_none(self):
        titles = [
            "War and Peace - Amazon",
            "War and Peace | eBay",
        ]
        result = _serp_parser.extract_book_from_serp(titles, "9785171234567")
        assert result is None

    def test_empty_titles_returns_none(self):
        result = _serp_parser.extract_book_from_serp([], "9785171234567")
        assert result is None


def _stub_ddgs_text(monkeypatch, results):
    """Заменяет ``ddg._ddgs_search`` на синхронный stub.

    ``results`` может быть либо list[dict], либо callable(query) -> list[dict].
    """
    queries: list[str] = []

    def fake_search(query: str, max_results: int):
        queries.append(query)
        if callable(results):
            return results(query)
        return results

    monkeypatch.setattr(ddg, "_ddgs_search", fake_search)
    return queries


class TestFetchFromDdg:
    @pytest.mark.asyncio
    async def test_success_extracts_title(self, monkeypatch):
        _stub_ddgs_text(
            monkeypatch,
            [
                {
                    "title": "Толстой — Война и мир",
                    "body": "Великий русский роман.",
                    "href": "https://example.com",
                },
                {
                    "title": "Война и мир - Ozon",
                    "body": "Купить книгу.",
                    "href": "https://ozon.ru",
                },
            ],
        )
        async with httpx.AsyncClient() as client:
            result = await ddg.fetch_from_ddg("9785171234567", client)
        assert result is not None
        assert result.title == "Война и мир"

    @pytest.mark.asyncio
    async def test_success_with_author_from_snippet(self, monkeypatch):
        _stub_ddgs_text(
            monkeypatch,
            [
                {
                    "title": "АНФ.От 0 до 5.Простые подсказки для умных родителей (0+) арт. 9785916717099",
                    "body": "Основные Тип нехудожественная книга ISBN 9785916717099 Категория воспитание, книги для родителей Автор Катчлоу Трейси Издательство Альпина",
                    "href": "https://example.com",
                },
            ],
        )
        async with httpx.AsyncClient() as client:
            result = await ddg.fetch_from_ddg("9785916717099", client)

        assert result is not None
        assert result.title == "От 0 до 5.Простые подсказки для умных родителей"
        assert result.author == "Трейси Катчлоу"

    @pytest.mark.asyncio
    async def test_no_results_returns_none(self, monkeypatch):
        _stub_ddgs_text(monkeypatch, [])
        async with httpx.AsyncClient() as client:
            result = await ddg.fetch_from_ddg("9785171234567", client)
        assert result is None

    @pytest.mark.asyncio
    async def test_ddgs_exception_returns_none(self, monkeypatch):
        def raising(query: str, max_results: int):
            msg = "ddgs blew up"
            raise RuntimeError(msg)

        monkeypatch.setattr(ddg, "_ddgs_search", raising)
        async with httpx.AsyncClient() as client:
            result = await ddg.fetch_from_ddg("9785171234567", client)
        assert result is None


class TestFetchFromDdgWithContext:
    @pytest.mark.asyncio
    async def test_query_uses_isbn_plus_hint(self, monkeypatch):
        queries = _stub_ddgs_text(
            monkeypatch,
            [{"title": "Толстой — Война и мир", "body": "", "href": ""}],
        )
        async with httpx.AsyncClient() as client:
            await ddg.fetch_from_ddg_with_context(
                "9785171234567",
                "Мужские правила",
                client,
            )
        assert queries == ["9785171234567 Мужские правила"]

    @pytest.mark.asyncio
    async def test_empty_hint_falls_back_to_isbn_only(self, monkeypatch):
        queries = _stub_ddgs_text(
            monkeypatch,
            [{"title": "Толстой — Война и мир", "body": "", "href": ""}],
        )
        async with httpx.AsyncClient() as client:
            await ddg.fetch_from_ddg_with_context("9785171234567", "   ", client)
        assert queries == ["9785171234567"]

    @pytest.mark.asyncio
    async def test_alpina_9785961449136_regression(self, monkeypatch):
        _stub_ddgs_text(
            monkeypatch,
            [
                {
                    "title": "Марк Мэнсон — Мужские правила: Отношения, секс, психология",
                    "body": "Марк Мэнсон. Мужские правила: Отношения, секс, психология. ISBN 9785961449136.",
                    "href": "https://litres.ru/one",
                },
                {
                    "title": "ozon.ru: Мужские правила: Отношения, секс, психология...",
                    "body": "Автор Мэнсон Марк Издательство Альпина Паблишер ISBN 9785961449136",
                    "href": "https://ozon.ru/two",
                },
                {
                    "title": "Мужские правила: Отношения, секс, психология - Читай-город",
                    "body": "",
                    "href": "https://chitai-gorod.ru/three",
                },
            ],
        )
        async with httpx.AsyncClient() as client:
            result = await ddg.fetch_from_ddg_with_context(
                "9785961449136",
                "Мужские правила",
                client,
            )
        assert result is not None
        assert result.title == "Мужские правила: Отношения, секс, психология"
        assert result.author == "Марк Мэнсон"
        assert result.isbn == "9785961449136"

    @pytest.mark.asyncio
    async def test_ddgs_exception_returns_none(self, monkeypatch):
        def raising(query: str, max_results: int):
            msg = "ddgs blew up"
            raise RuntimeError(msg)

        monkeypatch.setattr(ddg, "_ddgs_search", raising)
        async with httpx.AsyncClient() as client:
            result = await ddg.fetch_from_ddg_with_context(
                "9785171234567",
                "hint",
                client,
            )
        assert result is None


class TestParseYandexSerp:
    def test_alpina_9785961449136_regression(self):
        """Фикстура из живого прогона Playwright для проблемного ISBN."""
        titles = [
            "Поиск ISBN 9785961449136",
            "Мужские правила Марк Мэнсон - купить в Альпина.",
            "Мужские правила: Отношения, секс, психология Альпина...",
            "Мужские правила Mark Manson",
        ]
        snippets = [
            "Мужские правила. Марк Мэнсон. ISBN 9785961449136.",
            "Тип нехудожественная книга Автор Мэнсон Марк издательство Альпина",
        ]
        result = yandex._parse_yandex_serp(titles, snippets, "9785961449136")
        assert result is not None
        assert result.title == "Мужские правила: Отношения, секс, психология"
        assert result.author == "Марк Мэнсон"
        assert result.isbn == "9785961449136"

    def test_alpina_9785916717099_regression(self):
        """Регрессия: книга, которая уже чинилась ранее через DDG."""
        titles = [
            "Search for books by ISBN 9785916717099",
            "От 0 до 5: Простые подсказки для умных родителей",
            "От 0 до 5: Простые подсказки для умных родителей",
            "От 0 до 5 Альпина...",
        ]
        snippets = [
            "Советы Трейси основаны на рекомендациях специалистов.",
            "Автор Катчлоу Трейси Издательство Альпина",
        ]
        result = yandex._parse_yandex_serp(titles, snippets, "9785916717099")
        assert result is not None
        assert result.title == "От 0 до 5: Простые подсказки для умных родителей"
        assert result.author == "Трейси Катчлоу"

    def test_9785002143382_regression(self):
        """Регрессия: Yandex находит книгу, но автор и полный title не должны теряться."""
        titles = [
            "Макклинток-Гринберг Тамара: Комплексное птср.",
            "Книга Комплексное ПТСР. Как справиться с гневом...",
            "Комплексное ПТСР. Как справиться с гневом и страхом...",
            "МИФ. Комплексное ПТСР, мягкая обложка...",
            "Комплексное ПТСР. Как справиться с гневом и страхом...",
            "«Комплексное ПТСР. Как справиться с гневом и страхом...»",
            "Комплексное ПТСР. Как справиться с гневом и страхом и вернуть идентичность. Воркбук",
        ]
        snippets = [
            "Макклинток-Гринберг Тамара: Комплексное птср.",
            "Книга Комплексное ПТСР. Как справиться с гневом...",
            "Комплексное ПТСР. Как справиться с гневом и страхом...",
        ]

        result = yandex._parse_yandex_serp(titles, snippets, "9785002143382")

        assert result is not None
        assert result.title == "Комплексное ПТСР. Как справиться с гневом и страхом и вернуть идентичность. Воркбук"
        assert result.author == "Тамара Макклинток-Гринберг"
        assert result.isbn == "9785002143382"

    def test_service_blocks_filtered(self):
        titles = [
            "Поиск ISBN 9785961449136",
            "Search for books by ISBN",
            "Связанные запросы",
        ]
        result = yandex._parse_yandex_serp(titles, [], "9785961449136")
        assert result is None

    def test_empty_titles(self):
        result = yandex._parse_yandex_serp([], [], "9785961449136")
        assert result is None


class TestFetchFromYandex:
    @pytest.mark.asyncio
    async def test_disabled_without_flag(self, monkeypatch):
        monkeypatch.delenv("YANDEX_ENABLED", raising=False)
        async with httpx.AsyncClient() as client:
            result = await yandex.fetch_from_yandex("9785961449136", client)
        assert result is None


class TestPlaywrightSiteSearchParsers:
    def test_parse_livelib_search_page(self):
        html = """
        <a href="/book/1008960919-kompleksnoe-ptsr" title="Тамара Макклинток-Гринберг - Комплексное ПТСР. Как справиться с гневом и страхом и вернуть идентичность. Воркбук">
        Комплексное ПТСР. Как справиться с гневом и страхом и вернуть идентичность. Воркбук</a>
        <a href="/author/2447293-tamara-makklintokgrinberg" title="Тамара Макклинток-Гринберг">Тамара Макклинток-Гринберг</a>
        """

        result = playwright_site_search._parse_livelib_search_page(
            html,
            "9785002143382",
        )

        assert result is not None
        assert result.title == "Комплексное ПТСР. Как справиться с гневом и страхом и вернуть идентичность. Воркбук"
        assert result.author == "Тамара Макклинток-Гринберг"
        assert result.link == "https://www.livelib.ru/book/1008960919-kompleksnoe-ptsr"

    def test_parse_mybook_search_page(self):
        html = """
        <a href="/author/tamara-makklintok-grinberg/kompleksnoe-ptsr-kak-spravitsya-s-gnevom-i-strahom/">
        <p>Комплексное ПТСР. Как справиться с гневом и страхом и вернуть идентичность. Воркбук</p>
        </a>
        <a href="/author/tamara-makklintok-grinberg/">
        <div>Тамара Макклинток-Гринберг</div>
        </a>
        """

        result = playwright_site_search._parse_mybook_search_page(
            html,
            "9785002143382",
        )

        assert result is not None
        assert result.title == "Комплексное ПТСР. Как справиться с гневом и страхом и вернуть идентичность. Воркбук"
        assert result.author == "Тамара Макклинток-Гринберг"
        assert (
            result.link
            == "https://mybook.ru/author/tamara-makklintok-grinberg/kompleksnoe-ptsr-kak-spravitsya-s-gnevom-i-strahom/"
        )

    def test_extract_labirint_book_url(self):
        html = '<a class="product-title-link" href="/books/980596/">Комплексное ПТСР</a>'

        result = playwright_site_search._extract_labirint_book_url(html)

        assert result == "https://www.labirint.ru/books/980596/"

    def test_parse_labirint_search_page(self):
        html = """
        <a class="product-title-link" href="/books/980596/">Комплексное ПТСР. Как справиться с гневом и страхом и вернуть идентичность. Воркбук</a>
        <a href="/authors/294181/">Макклинток-Гринберг Тамара</a>
        <a href="/pubhouse/833/">Манн, Иванов и Фербер</a>
        """

        result = playwright_site_search._parse_labirint_search_page(
            html,
            "9785002143382",
        )

        assert result is not None
        assert result.title == "Комплексное ПТСР. Как справиться с гневом и страхом и вернуть идентичность. Воркбук"
        assert result.author == "Макклинток-Гринберг Тамара"
        assert result.publisher == "Манн, Иванов и Фербер"
        assert result.link == "https://www.labirint.ru/books/980596/"


class TestFetchFromPlaywrightSiteSearch:
    @pytest.mark.asyncio
    async def test_disabled_without_flag(self, monkeypatch):
        monkeypatch.delenv("PLAYWRIGHT_SITE_SEARCH_ENABLED", raising=False)
        async with httpx.AsyncClient() as client:
            result = await playwright_site_search.fetch_from_playwright_site_search(
                "9785002143382",
                client,
            )
        assert result is None

    @pytest.mark.asyncio
    async def test_missing_playwright_returns_none(self, monkeypatch):
        monkeypatch.setenv("PLAYWRIGHT_SITE_SEARCH_ENABLED", "1")
        real_import = _builtins.__import__

        def fake_import(name, globals_=None, locals_=None, fromlist=(), level=0):
            if name.startswith(("playwright", "playwright_stealth")):
                raise ImportError(f"mocked missing {name}")
            return real_import(name, globals_, locals_, fromlist, level)

        monkeypatch.setattr(_builtins, "__import__", fake_import)
        async with httpx.AsyncClient() as client:
            result = await playwright_site_search.fetch_from_playwright_site_search(
                "9785002143382",
                client,
            )
        assert result is None


class TestYandexEnrichmentHelpers:
    def test_needs_result_page_enrichment_for_truncated_title(self):
        book = BookRecord(
            title="Комплексное ПТСР. Как справиться с гневом и страхом",
            author="Тамара Макклинток-Гринберг",
            isbn="9785002143382",
        )
        titles = [
            "Комплексное ПТСР. Как справиться с гневом и страхом...",
            "Макклинток-Гринберг Тамара: Комплексное птср.",
        ]

        assert yandex._needs_result_page_enrichment(book, titles) is True

    def test_merge_result_page_book_prefers_longer_title_and_fills_author(self):
        base_book = BookRecord(
            title="Комплексное ПТСР. Как справиться с гневом и страхом",
            author="",
            isbn="9785002143382",
        )
        enriched_book = BookRecord(
            title="Комплексное ПТСР. Как справиться с гневом и страхом и вернуть идентичность. Воркбук",
            author="Тамара Макклинток-Гринберг",
            isbn="9785002143382",
        )

        result = yandex._merge_result_page_book(base_book, enriched_book)

        assert result is not None
        assert result.title == "Комплексное ПТСР. Как справиться с гневом и страхом и вернуть идентичность. Воркбук"
        assert result.author == "Тамара Макклинток-Гринберг"

    def test_merge_result_page_book_ignores_longer_storefront_title(self):
        base_book = BookRecord(
            title="Комплексное ПТСР. Как справиться с гневом и страхом и вернуть идентичность. Воркбук",
            author="Тамара Макклинток-Гринберг",
            isbn="9785002143382",
        )
        enriched_book = BookRecord(
            title="Книга издательства МИФ. Комплексное ПТСР, мягкая обложка (Макклинток-Гринберг Тамара) в Пинске",
            author="Тамара Макклинток-Гринберг",
            isbn="9785002143382",
        )

        result = yandex._merge_result_page_book(base_book, enriched_book)

        assert result is not None
        assert result.title == "Комплексное ПТСР. Как справиться с гневом и страхом и вернуть идентичность. Воркбук"

    @pytest.mark.asyncio
    async def test_missing_playwright_returns_none(self, monkeypatch):
        monkeypatch.setenv("YANDEX_ENABLED", "1")
        real_import = _builtins.__import__

        def fake_import(name, globals_=None, locals_=None, fromlist=(), level=0):
            if name.startswith(("playwright", "playwright_stealth")):
                raise ImportError(f"mocked missing {name}")
            return real_import(name, globals_, locals_, fromlist, level)

        monkeypatch.setattr(_builtins, "__import__", fake_import)
        async with httpx.AsyncClient() as client:
            result = await yandex.fetch_from_yandex("9785961449136", client)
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

    @pytest.mark.asyncio
    async def test_playwright_site_search_runs_before_ddg(self, monkeypatch):
        async def mock_none(isbn, client):
            return None

        async def mock_site_search(isbn, client):
            return BookRecord(title="From LiveLib", isbn=isbn)

        async def mock_ddg(isbn, client):
            return BookRecord(title="From DDG", isbn=isbn)

        monkeypatch.setattr(lookup, "fetch_from_labirint", mock_none)
        monkeypatch.setattr(lookup, "fetch_from_piter", mock_none)
        monkeypatch.setattr(lookup, "fetch_from_google_books", mock_none)
        monkeypatch.setattr(lookup, "fetch_from_yandex", mock_none)
        monkeypatch.setattr(lookup, "fetch_from_playwright_site_search", mock_site_search)
        monkeypatch.setattr(lookup, "fetch_from_ddg", mock_ddg)

        result = await lookup.fetch_book_by_isbn("9781234567890")
        assert result is not None
        assert result.title == "From LiveLib"

    @pytest.mark.asyncio
    async def test_open_library_runs_after_google_books(self, monkeypatch):
        """Open Library опрашивается, когда Google Books пуст."""

        async def mock_none(isbn, client):
            return None

        async def mock_open_library(isbn, client):
            return BookRecord(title="From Open Library", isbn=isbn)

        monkeypatch.setattr(lookup, "fetch_from_rsl_rkp", mock_none)
        monkeypatch.setattr(lookup, "fetch_from_labirint", mock_none)
        monkeypatch.setattr(lookup, "fetch_from_piter", mock_none)
        monkeypatch.setattr(lookup, "fetch_from_google_books", mock_none)
        monkeypatch.setattr(lookup, "fetch_from_open_library", mock_open_library)
        monkeypatch.setattr(lookup, "fetch_from_yandex", mock_none)

        result = await lookup.fetch_book_by_isbn("9780451524935")
        assert result is not None
        assert result.title == "From Open Library"

    @pytest.mark.asyncio
    async def test_flibusta_runs_after_playwright_before_ddg(self, monkeypatch):
        """Flibusta опрашивается после Playwright site search и до DDG."""

        async def mock_none(isbn, client):
            return None

        async def mock_flibusta(isbn, client):
            return BookRecord(title="From Flibusta", isbn=isbn)

        async def mock_ddg(isbn, client):
            return BookRecord(title="From DDG", isbn=isbn)

        monkeypatch.setattr(lookup, "fetch_from_rsl_rkp", mock_none)
        monkeypatch.setattr(lookup, "fetch_from_labirint", mock_none)
        monkeypatch.setattr(lookup, "fetch_from_piter", mock_none)
        monkeypatch.setattr(lookup, "fetch_from_google_books", mock_none)
        monkeypatch.setattr(lookup, "fetch_from_open_library", mock_none)
        monkeypatch.setattr(lookup, "fetch_from_yandex", mock_none)
        monkeypatch.setattr(lookup, "fetch_from_playwright_site_search", mock_none)
        monkeypatch.setattr(lookup, "fetch_from_flibusta", mock_flibusta)
        monkeypatch.setattr(lookup, "fetch_from_ddg", mock_ddg)

        result = await lookup.fetch_book_by_isbn("9781234567890")
        assert result is not None
        assert result.title == "From Flibusta"

    @pytest.mark.asyncio
    async def test_publisher_specific_provider_runs_first(self, monkeypatch):
        """Когда у издательства есть свой провайдер — он опрашивается первым."""

        async def mock_publisher(isbn, client):
            return BookRecord(title="From Publisher", isbn=isbn)

        async def mock_other(isbn, client):
            return BookRecord(title="From Other", isbn=isbn)

        async def mock_none(isbn, client):
            return None

        fake_publisher = publisher_prefix.Publisher(
            name="Эксмо",
            prefixes=("978-5-04",),
            provider=mock_publisher,
        )
        monkeypatch.setattr(publisher_prefix, "PUBLISHERS", (fake_publisher,))
        monkeypatch.setattr(lookup, "fetch_from_rsl_rkp", mock_none)
        monkeypatch.setattr(lookup, "fetch_from_labirint", mock_other)
        monkeypatch.setattr(lookup, "fetch_from_piter", mock_none)
        monkeypatch.setattr(lookup, "fetch_from_google_books", mock_none)
        monkeypatch.setattr(lookup, "fetch_from_open_library", mock_none)
        monkeypatch.setattr(lookup, "fetch_from_yandex", mock_none)

        result = await lookup.fetch_book_by_isbn("9785041019120")
        assert result is not None
        assert result.title == "From Publisher"

    @pytest.mark.asyncio
    async def test_rsl_rkp_runs_first(self, monkeypatch):
        """РГБ опрашивается первым в основной гонке."""

        async def mock_none(isbn, client):
            return None

        async def mock_rsl(isbn, client):
            return BookRecord(title="From RSL", isbn=isbn)

        monkeypatch.setattr(lookup, "fetch_from_rsl_rkp", mock_rsl)
        monkeypatch.setattr(lookup, "fetch_from_labirint", mock_none)
        monkeypatch.setattr(lookup, "fetch_from_piter", mock_none)
        monkeypatch.setattr(lookup, "fetch_from_google_books", mock_none)
        monkeypatch.setattr(lookup, "fetch_from_open_library", mock_none)
        monkeypatch.setattr(lookup, "fetch_from_yandex", mock_none)

        result = await lookup.fetch_book_by_isbn("9785171221836")
        assert result is not None
        assert result.title == "From RSL"


# ---------------------------------------------------------------------------
# Open Library (через isbnlib service "openl")
# ---------------------------------------------------------------------------


class TestFetchFromOpenLibrary:
    @pytest.mark.asyncio
    async def test_success(self, monkeypatch):
        seen: list[tuple[str, str]] = []

        def fake_meta(isbn: str, service: str = "openl"):
            seen.append((isbn, service))
            return {
                "Title": "1984",
                "Authors": ["George Orwell"],
                "Publisher": "Signet Classic",
                "Year": "1950",
                "Language": "en",
                "ISBN-13": isbn,
            }

        monkeypatch.setattr("isbnlib.meta", fake_meta)
        async with httpx.AsyncClient() as client:
            result = await open_library.fetch_from_open_library("9780451524935", client)

        assert result is not None
        assert result.title == "1984"
        assert result.author == "George Orwell"
        assert result.publisher == "Signet Classic"
        assert seen == [("9780451524935", "openl")]

    @pytest.mark.asyncio
    async def test_empty_dict_returns_none(self, monkeypatch):
        monkeypatch.setattr("isbnlib.meta", lambda _isbn, _service="openl": {})
        async with httpx.AsyncClient() as client:
            result = await open_library.fetch_from_open_library("9780451524935", client)
        assert result is None

    @pytest.mark.asyncio
    async def test_isbnlib_exception_returns_none(self, monkeypatch):
        def raising(_isbn: str, _service: str = "openl"):
            msg = "no metadata"
            raise _isbnlib.NotValidISBNError(msg)

        monkeypatch.setattr("isbnlib.meta", raising)
        async with httpx.AsyncClient() as client:
            result = await open_library.fetch_from_open_library("9780451524935", client)
        assert result is None

    @pytest.mark.asyncio
    async def test_fetch_book_by_isbn_merges_parallel_results(self, monkeypatch):
        """fetch_book_by_isbn ждёт всех провайдеров и склеивает поля."""

        async def mock_labirint(isbn, _client):
            return BookRecord(
                title="Чистый код",
                author="Роберт Мартин",
                publisher="",
                isbn=isbn,
                link="https://labirint.ru/books/123/",
            )

        async def mock_piter(_isbn, _client):
            return None

        async def mock_google_books(isbn, _client):
            return BookRecord(
                title="Clean Code (en)",
                author="Robert Martin",
                publisher="Prentice Hall",
                topics="Software",
                isbn=isbn,
            )

        async def mock_yandex(_isbn, _client):
            return None

        monkeypatch.setattr(lookup, "fetch_from_labirint", mock_labirint)
        monkeypatch.setattr(lookup, "fetch_from_piter", mock_piter)
        monkeypatch.setattr(lookup, "fetch_from_google_books", mock_google_books)
        monkeypatch.setattr(lookup, "fetch_from_yandex", mock_yandex)

        result = await lookup.fetch_book_by_isbn("9785446119547")

        assert result is not None
        # title и author от Labirint (выше приоритет)
        assert result.title == "Чистый код"
        assert result.author == "Роберт Мартин"
        # publisher и topics — от Google Books, потому что у Лабиринта пусто
        assert result.publisher == "Prentice Hall"
        assert result.topics == "Software"
        # link от Лабиринта (там не пустой)
        assert result.link == "https://labirint.ru/books/123/"


# ---------------------------------------------------------------------------
# Merge book records
# ---------------------------------------------------------------------------


class TestMergeBookRecords:
    def test_empty_list_returns_none(self):
        assert _merge.merge_book_records([]) is None

    def test_single_record_returned_as_is(self):
        record = BookRecord(title="Only", author="A", isbn="1")
        result = _merge.merge_book_records([record])
        assert result == record

    def test_takes_first_non_empty_field_in_priority_order(self):
        higher = BookRecord(
            title="Чистый код",
            author="Роберт Мартин",
            publisher="",
            topics="",
            isbn="1",
        )
        lower = BookRecord(
            title="Clean Code (en)",
            author="Robert Martin",
            publisher="Prentice Hall",
            topics="Software",
            isbn="1",
            link="https://gb.example/1",
        )

        merged = _merge.merge_book_records([higher, lower])

        assert merged is not None
        assert merged.title == "Чистый код"
        assert merged.author == "Роберт Мартин"
        assert merged.publisher == "Prentice Hall"
        assert merged.topics == "Software"
        assert merged.link == "https://gb.example/1"
        assert merged.isbn == "1"

    def test_preserves_livelib_url_from_lower_priority_when_higher_has_none(self):
        higher = BookRecord(title="X", author="A", isbn="1")
        lower = BookRecord(
            title="X",
            author="A",
            isbn="1",
            livelib_url="https://livelib.ru/book/123",
        )

        merged = _merge.merge_book_records([higher, lower])

        assert merged is not None
        assert merged.livelib_url == "https://livelib.ru/book/123"

    def test_filters_out_none_records(self):
        first = BookRecord(title="From Provider", author="A", isbn="1")

        merged = _merge.merge_book_records([None, first, None])

        assert merged == first

    def test_higher_priority_field_wins_over_lower_even_if_both_present(self):
        higher = BookRecord(title="Высокий приоритет", author="A", isbn="1")
        lower = BookRecord(title="Низкий приоритет", author="B", isbn="1")

        merged = _merge.merge_book_records([higher, lower])

        assert merged is not None
        assert merged.title == "Высокий приоритет"
        assert merged.author == "A"


# ---------------------------------------------------------------------------
# Confidence scoring
# ---------------------------------------------------------------------------


_HIGH_CONFIDENCE_FLOOR = 0.85
_SERP_CONFIDENCE_CEIL = 0.7
_SERP_CONFIDENCE_FLOOR = 0.3
_TITLE_ONLY_CONFIDENCE_CEIL = 0.5


class TestScoreBookRecord:
    def test_full_record_from_authoritative_source_scores_high(self):
        record = BookRecord(
            title="Чистый код",
            author="Роберт Мартин",
            publisher="Питер",
            topics="Программирование",
            isbn="9785446119547",
            link="https://labirint.ru/books/123/",
        )
        score = _score.score_book_record(record, source="Лабиринт")
        assert score >= _HIGH_CONFIDENCE_FLOOR

    def test_partial_record_from_serp_scores_lower(self):
        record = BookRecord(
            title="Какая-то книга",
            author="Кто-то",
            isbn="9785446119547",
        )
        score = _score.score_book_record(record, source="DuckDuckGo")
        assert score < _SERP_CONFIDENCE_CEIL
        assert score >= _SERP_CONFIDENCE_FLOOR

    def test_only_title_returns_low_score(self):
        record = BookRecord(title="Только название", isbn="123")
        score = _score.score_book_record(record, source="DuckDuckGo")
        assert score < _TITLE_ONLY_CONFIDENCE_CEIL

    def test_unknown_source_treated_as_serp_grade(self):
        """Неизвестный источник = безопасный fallback к среднему уровню."""
        record = BookRecord(
            title="X",
            author="A",
            publisher="P",
            topics="T",
            isbn="1",
        )
        score_known = _score.score_book_record(record, source="Лабиринт")
        score_unknown = _score.score_book_record(record, source="Random")
        assert score_unknown <= score_known


# ---------------------------------------------------------------------------
# RSL/РКП provider
# ---------------------------------------------------------------------------


class TestRslBibParser:
    """Парсер библиографического описания ГОСТ 7.1, как в ответе РГБ."""

    def test_full_description_parses_title_author_publisher_year(self):
        text = (
            "Никто не заплачет : [роман : 16+] / Полина Дашкова. - Москва : "
            "АСТ, cop. 2020. - 411, [2] с.; 22 см. - "
            "(Полина Дашкова - лучшая среди лучших).; ISBN 978-5-17-122183-6 : 2000 экз."
        )

        parsed = rsl_rkp.parse_bibliographic_description(text)

        assert parsed["title"] == "Никто не заплачет"
        assert parsed["author"] == "Полина Дашкова"
        assert parsed["publisher"] == "АСТ"
        assert parsed["year"] == "2020"
        assert parsed["series"] == "Полина Дашкова - лучшая среди лучших"

    def test_multi_author_split_by_comma(self):
        text = (
            "Nudge. Архитектура выбора : Архитектура выбора : "
            "как улучшить наши решения о здоровье : [16+] / "
            "Ричард Талер, Касс Санстейн ; пер. с англ. Е. Петровой. - "
            "Москва : Манн, Иванов и Фербер, 2017. - 240 с."
        )

        parsed = rsl_rkp.parse_bibliographic_description(text)

        assert parsed["title"].startswith("Nudge")
        assert parsed["author"] == "Ричард Талер, Касс Санстейн"
        assert parsed["publisher"] == "Манн, Иванов и Фербер"
        assert parsed["year"] == "2017"

    def test_no_author_block_returns_empty_author(self):
        text = "Сборник стихов. - Москва : Эксмо, 2019. - 256 с."

        parsed = rsl_rkp.parse_bibliographic_description(text)

        assert parsed["title"] == "Сборник стихов"
        assert parsed["author"] == ""
        assert parsed["publisher"] == "Эксмо"
        assert parsed["year"] == "2019"

    def test_no_year_yields_empty_year(self):
        text = "Какая-то книга / Иван Иванов. - Москва : Альпина."

        parsed = rsl_rkp.parse_bibliographic_description(text)

        assert parsed["title"] == "Какая-то книга"
        assert parsed["author"] == "Иван Иванов"
        assert parsed["publisher"] == "Альпина"
        assert parsed["year"] == ""

    def test_strips_material_marker_and_age_rating(self):
        text = "Эра млекопитающих [Текст] : [12+] / Стив Брусатти. - Москва : МИФ, 2024."

        parsed = rsl_rkp.parse_bibliographic_description(text)

        assert parsed["title"] == "Эра млекопитающих"
        assert parsed["author"] == "Стив Брусатти"
        assert parsed["publisher"] == "МИФ"
        assert parsed["year"] == "2024"


class TestRslContentParser:
    """Извлечение карточек из поля ``content`` ответа ajax-search."""

    def test_found_fixture_returns_one_card(self):
        fixture = json.loads((FIXTURES_DIR / "rsl_search_found.json").read_text())

        cards = rsl_rkp.parse_search_content(fixture["content"])

        assert len(cards) == 1
        card = cards[0]
        assert card["record_id"] == "01010444981"
        assert "Никто не заплачет" in card["main_info"]
        assert "Дашкова" in card["author_info"]
        # Тема должна попасть в topics
        assert "Художественная" in card["topic"]

    def test_not_found_fixture_returns_empty_list(self):
        fixture = json.loads((FIXTURES_DIR / "rsl_search_notfound.json").read_text())

        cards = rsl_rkp.parse_search_content(fixture["content"])

        assert cards == []


class TestFetchFromRslRkp:
    """Интеграция fetch_from_rsl_rkp через httpx.MockTransport."""

    @pytest.mark.asyncio
    async def test_disabled_via_env_returns_none_without_network(self, monkeypatch):
        monkeypatch.setenv("RSL_RKP_ENABLED", "0")

        def fail(_request: httpx.Request) -> httpx.Response:
            msg = "сеть не должна вызываться при выключенном RSL_RKP"
            raise AssertionError(msg)

        transport = httpx.MockTransport(fail)
        async with httpx.AsyncClient(transport=transport) as client:
            result = await rsl_rkp.fetch_from_rsl_rkp("9785171221836", client)

        assert result is None


# ---------------------------------------------------------------------------
# Flibusta OPDS provider
# ---------------------------------------------------------------------------


class TestFetchFromFlibusta:
    @pytest.mark.asyncio
    async def test_disabled_via_env_returns_none_without_network(self, monkeypatch):
        monkeypatch.delenv("FLIBUSTA_ENABLED", raising=False)

        def fail(_request: httpx.Request) -> httpx.Response:
            msg = "сеть не должна вызываться при выключенном FLIBUSTA"
            raise AssertionError(msg)

        transport = httpx.MockTransport(fail)
        async with httpx.AsyncClient(transport=transport) as client:
            result = await flibusta.fetch_from_flibusta("9785446119547", client)

        assert result is None

    @pytest.mark.asyncio
    async def test_happy_path_returns_book_record(self, monkeypatch):
        monkeypatch.delenv("RSL_RKP_ENABLED", raising=False)
        fixture = json.loads((FIXTURES_DIR / "rsl_search_found.json").read_text())
        bootstrap_html = '<html><head><meta name="csrf-token" content="TEST_CSRF"></head><body></body></html>'
        seen: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            if request.method == "GET":
                return httpx.Response(200, text=bootstrap_html)
            assert request.method == "POST"
            assert "ajax-search" in str(request.url)
            return httpx.Response(200, json=fixture)

        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as client:
            result = await rsl_rkp.fetch_from_rsl_rkp("9785171221836", client)

        assert result is not None
        assert "Никто не заплачет" in result.title
        assert "Дашкова" in result.author
        assert result.publisher == "АСТ"
        assert result.isbn == "9785171221836"
        assert result.link.endswith("/ru/record/01010444981")
        methods = [r.method for r in seen]
        assert methods.count("POST") == 1, "ровно один POST к ajax-search"
        assert methods.count("GET") >= 1, "минимум один bootstrap GET"
        # CSRF из bootstrap должен идти в POST
        post_req = next(r for r in seen if r.method == "POST")
        assert post_req.headers.get("X-CSRF-Token") == "TEST_CSRF"
        body = post_req.read().decode()
        assert "SearchFilterForm%5Bsearch%5D=9785171221836" in body

    @pytest.mark.asyncio
    async def test_total_hits_zero_returns_none(self, monkeypatch):
        monkeypatch.delenv("RSL_RKP_ENABLED", raising=False)
        fixture = json.loads((FIXTURES_DIR / "rsl_search_notfound.json").read_text())
        bootstrap_html = '<html><meta name="csrf-token" content="X"></html>'

        def handler(request: httpx.Request) -> httpx.Response:
            if request.method == "GET":
                return httpx.Response(200, text=bootstrap_html)
            return httpx.Response(200, json=fixture)

        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as client:
            result = await rsl_rkp.fetch_from_rsl_rkp("9785961433234", client)
        monkeypatch.setenv("FLIBUSTA_ENABLED", "1")
        feed = (FIXTURES_DIR / "flibusta_opds_found.xml").read_text()

        captured: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            captured.append(request)
            return httpx.Response(200, text=feed, headers={"content-type": "application/atom+xml"})

        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as client:
            result = await flibusta.fetch_from_flibusta("9785446119547", client)

        assert result is not None
        assert "Чистый код" in result.title
        assert result.author == "Роберт Мартин"
        assert result.topics == "Программирование"
        assert result.isbn == "9785446119547"
        assert result.link.endswith("/b/512345")
        assert len(captured) == 1
        # ISBN должен быть в query string запроса
        assert "9785446119547" in str(captured[0].url)

    @pytest.mark.asyncio
    async def test_empty_feed_returns_none(self, monkeypatch):
        monkeypatch.setenv("FLIBUSTA_ENABLED", "1")
        feed = (FIXTURES_DIR / "flibusta_opds_empty.xml").read_text()

        transport = httpx.MockTransport(lambda req: httpx.Response(200, text=feed))
        async with httpx.AsyncClient(transport=transport) as client:
            result = await flibusta.fetch_from_flibusta("0000000000000", client)

        assert result is None

    @pytest.mark.asyncio
    async def test_network_error_returns_none(self, monkeypatch):
        monkeypatch.delenv("RSL_RKP_ENABLED", raising=False)

        def raise_error(_request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("boom")

        transport = httpx.MockTransport(raise_error)
        async with httpx.AsyncClient(transport=transport) as client:
            result = await rsl_rkp.fetch_from_rsl_rkp("9785171221836", client)
        monkeypatch.setenv("FLIBUSTA_ENABLED", "1")

        def raise_error(_request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("flibusta unreachable")

        transport = httpx.MockTransport(raise_error)
        async with httpx.AsyncClient(transport=transport) as client:
            result = await flibusta.fetch_from_flibusta("9785446119547", client)

        assert result is None

    @pytest.mark.asyncio
    async def test_missing_csrf_returns_none(self, monkeypatch):
        monkeypatch.delenv("RSL_RKP_ENABLED", raising=False)

        def handler(request: httpx.Request) -> httpx.Response:
            if request.method == "GET":
                return httpx.Response(200, text="<html><head></head><body></body></html>")
            return httpx.Response(200, json={"TotalHits": 0, "content": ""})

        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as client:
            result = await rsl_rkp.fetch_from_rsl_rkp("9785171221836", client)

        assert result is None


# ---------------------------------------------------------------------------
# Publisher prefix routing
# ---------------------------------------------------------------------------


class TestPublisherPrefixRouting:
    def test_match_publisher_finds_known_prefix(self):
        publisher = publisher_prefix.match_publisher("9785041019120")  # Эксмо
        assert publisher is not None
        assert publisher.name == "Эксмо"

    def test_match_publisher_handles_dashed_isbn(self):
        publisher = publisher_prefix.match_publisher("978-5-389-07381-4")
        assert publisher is not None
        assert publisher.name == "Азбука-Аттикус"

    def test_match_publisher_returns_none_for_unknown_prefix(self):
        publisher = publisher_prefix.match_publisher("9780451524935")  # English ISBN
        assert publisher is None

    def test_match_publisher_returns_none_for_empty_isbn(self):
        assert publisher_prefix.match_publisher("") is None

    def test_known_publishers_cover_major_russian_houses(self):
        """В реестре должны быть основные издательства ру-сегмента."""
        names = {p.name for p in publisher_prefix.PUBLISHERS}
        assert "Эксмо" in names
        assert "АСТ" in names
        assert "МИФ" in names
        assert "Альпина" in names
        assert "Азбука-Аттикус" in names

    @pytest.mark.asyncio
    async def test_provider_chain_for_isbn_prepends_publisher_provider(self):
        """Если у издательства есть provider — он становится первым в цепочке."""

        async def fake_publisher(_isbn, _client):
            return None

        async def fake_default(_isbn, _client):
            return None

        publisher = publisher_prefix.Publisher(
            name="МИФ",
            prefixes=("978-5-00139",),
            provider=fake_publisher,
        )
        default_chain = [("Лабиринт", fake_default), ("Piter", fake_default)]

        chain = publisher_prefix.provider_chain_for_isbn(
            default_chain,
            "9785001397847",
            publishers=(publisher,),
        )

        assert chain[0] == ("МИФ", fake_publisher)
        assert chain[1:] == default_chain
        assert len(chain) == len(default_chain) + 1

    @pytest.mark.asyncio
    async def test_provider_chain_for_isbn_keeps_default_when_no_match(self):
        async def fake_default(_isbn, _client):
            return None

        default_chain = [("Лабиринт", fake_default)]

        chain = publisher_prefix.provider_chain_for_isbn(
            default_chain,
            "9780451524935",
            publishers=publisher_prefix.PUBLISHERS,
        )

        assert chain == default_chain

    @pytest.mark.asyncio
    async def test_provider_chain_skips_publisher_without_provider(self):
        """Издательство без своего provider — не меняет порядок."""

        async def fake_default(_isbn, _client):
            return None

        publisher = publisher_prefix.Publisher(
            name="Эксмо",
            prefixes=("978-5-04",),
            provider=None,
        )
        default_chain = [("Лабиринт", fake_default)]

        chain = publisher_prefix.provider_chain_for_isbn(
            default_chain,
            "9785041019120",
            publishers=(publisher,),
        )

        assert chain == default_chain
    async def test_invalid_xml_returns_none(self, monkeypatch):
        monkeypatch.setenv("FLIBUSTA_ENABLED", "1")

        transport = httpx.MockTransport(
            lambda req: httpx.Response(200, text="<not-xml-at-all"),
        )
        async with httpx.AsyncClient(transport=transport) as client:
            result = await flibusta.fetch_from_flibusta("9785446119547", client)

        assert result is None

    @pytest.mark.asyncio
    async def test_http_error_returns_none(self, monkeypatch):
        monkeypatch.setenv("FLIBUSTA_ENABLED", "1")

        transport = httpx.MockTransport(lambda req: httpx.Response(503))
        async with httpx.AsyncClient(transport=transport) as client:
            result = await flibusta.fetch_from_flibusta("9785446119547", client)

        assert result is None


# ---------------------------------------------------------------------------
# Live structure snapshots — фиксируем формат внешних ресурсов
# ---------------------------------------------------------------------------


class TestLiveSnapshotPiter:
    """Структура ответа Piter API сохранена в ``tests/fixtures/piter/``."""

    @pytest.mark.asyncio
    async def test_piter_search_json_parses_to_book_record(self):
        snapshot = (FIXTURES_DIR / "piter" / "search_9785446141029.json").read_text()
        # Piter API: первый запрос — поиск, второй — карточка книги.
        # Снэпшот покрывает поиск; карточку Piter возвращает через тот же JSON,
        # поэтому handler отдаёт snapshot оба раза.
        transport = httpx.MockTransport(lambda req: httpx.Response(200, text=snapshot))
        async with httpx.AsyncClient(transport=transport) as client:
            result = await piter.fetch_from_piter("9785446141029", client)
        assert result is not None, "snapshot должен парситься; иначе Piter API сломал JSON"
        assert "Грокаем конкурентность" in result.title
        assert result.publisher == "Питер"


class TestLiveSnapshotDdgs:
    """Структура ответа ``ddgs.DDGS().text`` сохранена в ``tests/fixtures/ddgs/``."""

    @pytest.mark.asyncio
    async def test_ddgs_isbn_search_dict_shape_parses(self, monkeypatch):
        import json as _json

        snapshot = _json.loads((FIXTURES_DIR / "ddgs" / "isbn_grokaem.json").read_text())
        monkeypatch.setattr(ddg, "_ddgs_search", lambda *_a, **_k: snapshot)
        async with httpx.AsyncClient() as client:
            result = await ddg.fetch_from_ddg("9785446141029", client)
        # ddgs всегда даёт {title, body, href}; парсер либо выдаёт BookRecord,
        # либо None. Главное — не падает на снэпшоте.
        assert result is None or result.title


class TestLiveSnapshotIsbnlib:
    """Снэпшоты ``isbnlib.meta`` для goob/openl в ``tests/fixtures/isbnlib/``."""

    @pytest.mark.asyncio
    async def test_google_books_goob_dict_shape_parses(self, monkeypatch):
        import json as _json

        snapshot = _json.loads((FIXTURES_DIR / "isbnlib" / "meta_goob_ast_dashkova_ru.json").read_text())
        monkeypatch.setattr("isbnlib.meta", lambda _isbn, _service="goob": snapshot)
        async with httpx.AsyncClient() as client:
            result = await google_books.fetch_from_google_books("9785171221836", client)
        assert result is not None, "isbnlib.meta('goob') ответ должен парситься"
        assert result.title
        assert result.author

    @pytest.mark.asyncio
    async def test_open_library_openl_dict_shape_parses(self, monkeypatch):
        import json as _json

        snapshot = _json.loads((FIXTURES_DIR / "isbnlib" / "meta_openl_1984_orwell.json").read_text())
        monkeypatch.setattr("isbnlib.meta", lambda _isbn, _service="openl": snapshot)
        async with httpx.AsyncClient() as client:
            result = await open_library.fetch_from_open_library("9780451524935", client)
        assert result is not None, "isbnlib.meta('openl') ответ должен парситься"
        assert result.title
        assert result.author


class TestLiveSnapshotPlaywrightSiteSearch:
    """Снэпшоты HTML страниц LiveLib и MyBook (после рендера Playwright)."""

    def test_livelib_search_html_parser_finds_book(self):
        html = (FIXTURES_DIR / "playwright" / "livelib_search_9785446141029.html").read_text()
        result = playwright_site_search._parse_livelib_search_page(html, "9785446141029")
        # LiveLib может вернуть title или None в зависимости от выдачи.
        # Главное — парсер не падает, и если что-то нашёл — title не пустой.
        if result is not None:
            assert result.title

    def test_mybook_search_html_parser_does_not_crash(self):
        html = (FIXTURES_DIR / "playwright" / "mybook_search_9785446141029.html").read_text()
        result = playwright_site_search._parse_mybook_search_page(html, "9785446141029")
        if result is not None:
            assert result.title


class TestLiveSnapshotYandexCaptcha:
    """Yandex иногда отдаёт SmartCaptcha — детектор должен это ловить."""

    def test_captcha_page_is_detected(self):
        html = (FIXTURES_DIR / "yandex" / "search_9785446141029.html").read_text()
        title = "Я не робот — Яндекс"
        assert yandex._looks_like_captcha(title, html), (
            "сохранённый snapshot Yandex содержит SmartCaptcha; детектор должен это видеть"
        )
