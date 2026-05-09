"""E2E-like tests for Telegram bot flows."""

import pytest

from home_library import config
from home_library.domain.models import BookRecord, EditState
from home_library.interfaces.telegram import handlers
from home_library.providers.title_page import ParsedTitlePage
from home_library.storage import sqlite as db
from home_library.storage import users_sqlite as access_db
from tests.conftest import make_book
from tests.helpers.bot_driver import BotDriver

OWNER_TELEGRAM_USER_ID = 900
ANNA_TELEGRAM_USER_ID = 901
ANNA_NEW_TELEGRAM_USER_ID = 902
STRANGER_TELEGRAM_USER_ID = 999


@pytest.mark.asyncio
async def test_search_command_finds_book_by_title_in_demo_db(test_db) -> None:
    """Проверяет поиск по названию через команду /search."""

    driver = BotDriver()

    await driver.command_search("Спиноза")

    assert len(driver.replies()) == 1
    assert "Найдено: 1" in driver.reply()["text"]
    assert "Спиноза и попкорн" in driver.reply()["text"]
    reply_markup = driver.reply()["kwargs"]["reply_markup"]
    assert reply_markup.inline_keyboard[0][0].callback_data == "edit:1:menu"


@pytest.mark.asyncio
async def test_search_command_reports_missing_title_in_demo_db(test_db) -> None:
    """Проверяет отрицательную ветку поиска по названию."""

    driver = BotDriver()

    await driver.command_search("Несуществующая книга")

    assert driver.last_reply_text() == "По запросу «Несуществующая книга» ничего не найдено."


@pytest.mark.asyncio
async def test_text_search_finds_book_by_author_in_demo_db(test_db) -> None:
    """Проверяет поиск по автору обычным текстовым сообщением."""

    driver = BotDriver()

    await driver.send_text("Гузенюк")

    assert len(driver.replies()) == 1
    assert "Найдено: 1" in driver.reply()["text"]
    assert "Филипп Гузенюк" in driver.reply()["text"]
    assert "Счастье в деятельности" in driver.reply()["text"]


@pytest.mark.asyncio
async def test_text_search_reports_missing_author_in_demo_db(test_db) -> None:
    """Проверяет отрицательную ветку поиска по автору."""

    driver = BotDriver()

    await driver.text_search("Неизвестный Автор")

    assert driver.last_reply_text() == "По запросу «Неизвестный Автор» ничего не найдено."


@pytest.mark.asyncio
async def test_handle_photo_reports_unreadable_barcode(test_db, monkeypatch) -> None:
    """Даже без штрихкода бот показывает черновик для ручной проверки."""
    monkeypatch.setattr(handlers.callbacks, "decode_barcode", lambda _image_bytes: None)
    driver = BotDriver()

    await driver.send_photo()

    assert "Что удалось распознать:" in driver.last_reply_text()
    assert "ISBN: не найден" in driver.last_reply_text()
    assert driver.user_data.get("pending_scan_draft") is not None


@pytest.mark.asyncio
async def test_scan_draft_keyboard_separates_confirm_lookup_and_cancel_buttons(test_db, monkeypatch) -> None:
    """Кнопки подтверждения, поиска и отмены должны быть в отдельных строках."""
    monkeypatch.setattr(handlers.callbacks, "decode_barcode", lambda _image_bytes: "9785446110773")
    driver = BotDriver()

    await driver.send_photo()

    reply_markup = driver.reply()["kwargs"]["reply_markup"]
    assert reply_markup.inline_keyboard[3][0].text == "✅ Всё верно, добавить в библиотеку"
    assert reply_markup.inline_keyboard[4][0].text == "🔎 Искать информацию"
    assert reply_markup.inline_keyboard[5][0].text == "❌ Отмена"


@pytest.mark.asyncio
async def test_scan_draft_confirm_adds_book_without_lookup(test_db, monkeypatch) -> None:
    """Подтверждение scan draft сразу добавляет книгу и не запускает внешний поиск."""
    calls = 0

    async def fake_fetch_book_by_isbn(_isbn: str) -> BookRecord:
        nonlocal calls
        calls += 1
        return make_book(title="Чистая архитектура", author="Роберт Мартин", isbn="9785446110773")

    monkeypatch.setattr(handlers.callbacks, "decode_barcode", lambda _image_bytes: "9785446110773")
    monkeypatch.setattr(handlers.callbacks, "fetch_book_by_isbn", fake_fetch_book_by_isbn)
    driver = BotDriver()

    await driver.send_photo()
    confirm_callback = driver.reply()["kwargs"]["reply_markup"].inline_keyboard[3][0].callback_data

    callback = await driver.click(confirm_callback)

    assert callback.answered is True
    assert "✅ Книга добавлена в каталог" in callback.edits[0]["text"]
    assert "📦 ISBN: 9785446110773" in callback.edits[0]["text"]
    assert calls == 0
    assert driver.user_data.get("pending_book") is None
    assert db.find_existing_book("", "", isbn="9785446110773") is not None


@pytest.mark.asyncio
async def test_handle_photo_finds_existing_book_by_barcode_in_db(test_db, monkeypatch) -> None:
    """Кнопка поиска из черновика находит существующую книгу по ISBN."""

    async def fake_fetch_book_by_isbn(_isbn: str) -> BookRecord:
        return make_book(
            title="Взрослые дети эмоционально незрелых родителей",
            author="Гибсон Линдси К.",
            publisher="Издательство Елены Терещенковой",
            isbn="9785604012000",
        )

    monkeypatch.setattr(handlers.callbacks, "decode_barcode", lambda _image_bytes: "9785604012000")
    monkeypatch.setattr(handlers.callbacks, "fetch_book_by_isbn", fake_fetch_book_by_isbn)
    driver = BotDriver()

    await driver.send_photo()
    reply_markup = driver.reply()["kwargs"]["reply_markup"]
    lookup_callback = reply_markup.inline_keyboard[4][0].callback_data

    callback = await driver.click(lookup_callback)

    assert callback.answered is True
    assert callback.edits[0]["text"] == "Ищу информацию о книге..."
    assert "Книга уже есть в каталоге" in driver.last_reply_text()
    assert "Взрослые дети эмоционально незрелых родителей" in driver.last_reply_text()
    assert "pending_book" not in driver.user_data


@pytest.mark.asyncio
async def test_handle_photo_adds_new_book_by_barcode_after_confirmation(test_db, monkeypatch) -> None:
    """Проверяет полный flow: черновик -> поиск по ISBN -> preview -> добавление."""

    async def fake_fetch_book_by_isbn(_isbn: str) -> BookRecord:
        return make_book(
            title="Чистая архитектура",
            author="Роберт Мартин",
            publisher="Питер",
            topics="архитектура",
            isbn="9785446110773",
            link="https://example.com/books/clean-architecture",
        )

    monkeypatch.setattr(handlers.callbacks, "decode_barcode", lambda _image_bytes: "9785446110773")
    monkeypatch.setattr(handlers.callbacks, "fetch_book_by_isbn", fake_fetch_book_by_isbn)
    driver = BotDriver()

    await driver.send_photo()
    scan_reply_markup = driver.reply()["kwargs"]["reply_markup"]
    lookup_callback = scan_reply_markup.inline_keyboard[4][0].callback_data

    await driver.click(lookup_callback)

    assert "Найдена книга" in driver.last_reply_text()
    pending_book = driver.user_data.get("pending_book")
    assert isinstance(pending_book, BookRecord)
    assert pending_book.title == "Чистая архитектура"
    reply_markup = driver.reply()["kwargs"]["reply_markup"]
    confirm_callback = reply_markup.inline_keyboard[3][0].callback_data

    callback = await driver.click(confirm_callback)

    assert callback.answered is True
    assert "✅ Книга добавлена в каталог" in driver.last_edit_text()
    assert db.find_existing_book("Чистая архитектура", "Роберт Мартин", isbn="9785446110773") is not None
    assert "pending_book" not in driver.user_data


@pytest.mark.asyncio
async def test_handle_photo_rejects_stale_scan_draft_confirmation(test_db, monkeypatch) -> None:
    """Старая кнопка поиска из черновика не должна запускать поиск по новым данным."""
    books_by_isbn = {
        "9785446110773": make_book(
            title="Чистая архитектура",
            author="Роберт Мартин",
            publisher="Питер",
            topics="архитектура",
            isbn="9785446110773",
        ),
        "9780132350884": make_book(
            title="Clean Code",
            author="Robert C. Martin",
            publisher="Prentice Hall",
            topics="programming",
            isbn="9780132350884",
        ),
    }
    decoded_isbns = iter(books_by_isbn)

    async def fake_fetch_book_by_isbn(isbn: str) -> BookRecord:
        return books_by_isbn[isbn]

    monkeypatch.setattr(handlers.callbacks, "decode_barcode", lambda _image_bytes: next(decoded_isbns))
    monkeypatch.setattr(handlers.callbacks, "fetch_book_by_isbn", fake_fetch_book_by_isbn)
    driver = BotDriver()

    await driver.send_photo()
    first_reply_markup = driver.reply()["kwargs"]["reply_markup"]
    stale_lookup_callback = first_reply_markup.inline_keyboard[4][0].callback_data

    await driver.send_photo()
    second_reply_markup = driver.reply()["kwargs"]["reply_markup"]
    current_lookup_callback = second_reply_markup.inline_keyboard[4][0].callback_data

    stale_callback = await driver.click(stale_lookup_callback)

    assert stale_callback.answered is True
    assert stale_callback.edits[0]["text"] == "Данные распознавания устарели. Отправь фото заново."
    assert db.find_existing_book("Чистая архитектура", "Роберт Мартин", isbn="9785446110773") is None
    assert db.find_existing_book("Clean Code", "Robert C. Martin", isbn="9780132350884") is None

    current_callback = await driver.click(current_lookup_callback)

    assert current_callback.answered is True
    assert current_callback.edits[0]["text"] == "Ищу информацию о книге..."
    assert "Найдена книга" in driver.last_reply_text()
    assert db.find_existing_book("Clean Code", "Robert C. Martin", isbn="9780132350884") is None


@pytest.mark.asyncio
async def test_handle_photo_reports_missing_book_outside_db(test_db, monkeypatch) -> None:
    """По кнопке поиска из черновика бот уходит в fallback с ISBN hint."""

    async def fake_fetch_book_by_isbn(_isbn: str) -> None:
        return None

    monkeypatch.setattr(handlers.callbacks, "decode_barcode", lambda _image_bytes: "9789999999999")
    monkeypatch.setattr(handlers.callbacks, "fetch_book_by_isbn", fake_fetch_book_by_isbn)
    driver = BotDriver()

    await driver.send_photo()
    reply_markup = driver.reply()["kwargs"]["reply_markup"]
    lookup_callback = reply_markup.inline_keyboard[4][0].callback_data

    await driver.click(lookup_callback)

    assert driver.last_reply_text() == (
        "Книга с ISBN 9789999999999 не найдена.\n"
        "Напиши название, автора или часть — попробую с подсказкой (или /cancel)."
    )
    pending_hint = driver.user_data.get("pending_isbn_hint")
    assert pending_hint is not None
    assert pending_hint.isbn == "9789999999999"


@pytest.mark.asyncio
async def test_isbn_hint_flow_resolves_book_via_ddg(test_db, monkeypatch) -> None:
    """Пользователь подсказал название — книга находится через DDG с контекстом."""

    async def fake_fetch_book_by_isbn(_isbn: str) -> None:
        return None

    async def fake_fetch_from_ddg_with_context(isbn, hint, _client):
        assert isbn == "9785961449136"
        assert hint == "Мужские правила"
        return BookRecord(
            title="Мужские правила: Отношения, секс, психология",
            author="Марк Мэнсон",
            publisher="",
            topics="",
            link="",
            isbn=isbn,
        )

    monkeypatch.setattr(handlers.callbacks, "decode_barcode", lambda _image_bytes: "9785961449136")
    monkeypatch.setattr(handlers.callbacks, "fetch_book_by_isbn", fake_fetch_book_by_isbn)
    monkeypatch.setattr(
        handlers.callbacks,
        "fetch_from_ddg_with_context",
        fake_fetch_from_ddg_with_context,
    )
    driver = BotDriver()

    await driver.send_photo()
    lookup_callback = driver.reply()["kwargs"]["reply_markup"].inline_keyboard[4][0].callback_data
    await driver.click(lookup_callback)
    assert driver.user_data.get("pending_isbn_hint") is not None

    await driver.send_text("Мужские правила")

    assert "Мужские правила: Отношения, секс, психология" in driver.last_reply_text()
    assert "Добавить в каталог?" in driver.last_reply_text()
    assert driver.user_data.get("pending_isbn_hint") is None
    assert driver.user_data.get("pending_book") is not None


@pytest.mark.asyncio
async def test_isbn_hint_flow_reports_missing_book_when_ddg_empty(
    test_db,
    monkeypatch,
) -> None:
    """Если DDG с подсказкой тоже ничего не дал — бот сообщает и очищает state."""

    async def fake_fetch_book_by_isbn(_isbn: str) -> None:
        return None

    async def fake_fetch_from_ddg_with_context(_isbn, _hint, _client):
        return None

    monkeypatch.setattr(handlers.callbacks, "decode_barcode", lambda _image_bytes: "9789999999999")
    monkeypatch.setattr(handlers.callbacks, "fetch_book_by_isbn", fake_fetch_book_by_isbn)
    monkeypatch.setattr(
        handlers.callbacks,
        "fetch_from_ddg_with_context",
        fake_fetch_from_ddg_with_context,
    )
    driver = BotDriver()

    await driver.send_photo()
    lookup_callback = driver.reply()["kwargs"]["reply_markup"].inline_keyboard[4][0].callback_data
    await driver.click(lookup_callback)
    await driver.send_text("Подсказка")

    assert driver.last_reply_text() == (
        "По подсказке тоже ничего не нашлось. Попробуй другой ISBN или добавь книгу вручную."
    )
    assert driver.user_data.get("pending_isbn_hint") is None


@pytest.mark.asyncio
async def test_cancel_clears_pending_isbn_hint(test_db, monkeypatch) -> None:
    """/cancel сбрасывает ожидание подсказки."""

    async def fake_fetch_book_by_isbn(_isbn: str) -> None:
        return None

    monkeypatch.setattr(handlers.callbacks, "decode_barcode", lambda _image_bytes: "9789999999999")
    monkeypatch.setattr(handlers.callbacks, "fetch_book_by_isbn", fake_fetch_book_by_isbn)
    driver = BotDriver()

    await driver.send_photo()
    lookup_callback = driver.reply()["kwargs"]["reply_markup"].inline_keyboard[4][0].callback_data
    await driver.click(lookup_callback)
    assert driver.user_data.get("pending_isbn_hint") is not None

    await driver.cancel()

    assert driver.user_data.get("pending_isbn_hint") is None
    assert driver.last_reply_text() == "Ожидание подсказки по ISBN отменено."


@pytest.mark.asyncio
async def test_scan_draft_accepts_title_page_verso_photo_and_manual_edit(test_db, monkeypatch) -> None:
    """Второе фото оборота титульного листа дополняет черновик и допускает ручную правку."""

    monkeypatch.setattr(handlers.callbacks, "decode_barcode", lambda _image_bytes: "9785446118168")
    driver = BotDriver()

    await driver.send_photo()
    verso_callback = driver.reply()["kwargs"]["reply_markup"].inline_keyboard[2][0].callback_data
    await driver.click(verso_callback)

    monkeypatch.setattr(
        handlers.callbacks,
        "parse_title_page_image",
        lambda _image_bytes: ParsedTitlePage(
            isbn="9785446118168",
            author="Сью Алекс",
            title="System Design. Подготовка к сложному интервью",
            raw_text="raw",
        ),
    )
    await driver.send_photo(payload=b"verso")

    assert "Распознал данные с оборота титульного листа:" in driver.last_reply_text()
    assert "Автор: Сью Алекс" in driver.last_reply_text()

    edit_author_callback = driver.reply()["kwargs"]["reply_markup"].inline_keyboard[0][1].callback_data
    await driver.click(edit_author_callback)
    assert driver.last_edit_text() == "Сью Алекс"
    assert driver.last_reply_text() == "Введи новое значение:\n(или /cancel для отмены)"

    await driver.send_text("Алекс Сью")

    assert "Автор: Алекс Сью" in driver.last_reply_text()
    assert "Распознал данные с оборота титульного листа:" in driver.last_reply_text()
    assert driver.reply()["kwargs"]["reply_markup"].inline_keyboard[2][0].text == "📖 Прислать другое фото оборота"


@pytest.mark.asyncio
async def test_scan_draft_accepts_manual_edit_for_isbn_and_title_after_verso(test_db, monkeypatch) -> None:
    """После OCR с оборота можно вручную исправить ISBN и название без потери verso-режима."""

    monkeypatch.setattr(handlers.callbacks, "decode_barcode", lambda _image_bytes: "")
    driver = BotDriver()

    await driver.send_photo()
    verso_callback = driver.reply()["kwargs"]["reply_markup"].inline_keyboard[2][0].callback_data
    await driver.click(verso_callback)

    monkeypatch.setattr(
        handlers.callbacks,
        "parse_title_page_image",
        lambda _image_bytes: ParsedTitlePage(
            isbn="9785042195730",
            author="Челомова, Надежда Алексеевна",
            title="Книготерапия : научно доказанный метод самопомощи",
            raw_text="raw",
        ),
    )
    await driver.send_photo(payload=b"verso")

    edit_isbn_callback = driver.reply()["kwargs"]["reply_markup"].inline_keyboard[0][0].callback_data
    await driver.click(edit_isbn_callback)
    assert driver.last_edit_text() == "9785042195730"
    assert driver.last_reply_text() == "Введи новое значение:\n(или /cancel для отмены)"
    await driver.send_text("978-5-04-219573-1")

    assert "ISBN: 9785042195731" in driver.last_reply_text()
    assert "Распознал данные с оборота титульного листа:" in driver.last_reply_text()

    edit_title_callback = driver.reply()["kwargs"]["reply_markup"].inline_keyboard[1][0].callback_data
    await driver.click(edit_title_callback)
    assert driver.last_edit_text() == "Книготерапия : научно доказанный метод самопомощи"
    assert driver.last_reply_text() == "Введи новое значение:\n(или /cancel для отмены)"
    await driver.send_text("Книготерапия")

    assert "Название: Книготерапия" in driver.last_reply_text()
    assert "Всё верно?" in driver.last_reply_text()


@pytest.mark.asyncio
async def test_scan_draft_confirm_after_verso_edit_adds_book_directly(test_db, monkeypatch) -> None:
    """После OCR с оборота и ручной правки автора подтверждение сразу добавляет книгу."""

    monkeypatch.setattr(handlers.callbacks, "decode_barcode", lambda _image_bytes: "")
    driver = BotDriver()

    await driver.send_photo()
    verso_callback = driver.reply()["kwargs"]["reply_markup"].inline_keyboard[2][0].callback_data
    await driver.click(verso_callback)

    monkeypatch.setattr(
        handlers.callbacks,
        "parse_title_page_image",
        lambda _image_bytes: ParsedTitlePage(
            isbn="9785042195730",
            author="Челомова, Надежда Алексеевна",
            title="Книготерапия : научно доказанный метод самопомощи",
            raw_text="raw",
        ),
    )
    await driver.send_photo(payload=b"verso")

    edit_author_callback = driver.reply()["kwargs"]["reply_markup"].inline_keyboard[0][1].callback_data
    await driver.click(edit_author_callback)
    await driver.send_text("Челомова Надежда Алексеевна")

    confirm_callback = driver.reply()["kwargs"]["reply_markup"].inline_keyboard[3][0].callback_data
    callback = await driver.click(confirm_callback)

    assert "✅ Книга добавлена в каталог" in callback.edits[0]["text"]
    assert "Челомова Надежда Алексеевна" in callback.edits[0]["text"]
    assert "Добавить в каталог?" not in callback.edits[0]["text"]
    assert driver.user_data.get("pending_book") is None


@pytest.mark.asyncio
async def test_scan_draft_blocks_continue_while_field_edit_is_active(test_db, monkeypatch) -> None:
    """Во время ручной правки scan draft кнопка поиска не должна срабатывать."""

    monkeypatch.setattr(handlers.callbacks, "decode_barcode", lambda _image_bytes: "9785042195730")
    driver = BotDriver()

    await driver.send_photo()
    reply_markup = driver.reply()["kwargs"]["reply_markup"]
    lookup_callback = reply_markup.inline_keyboard[4][0].callback_data
    edit_author_callback = reply_markup.inline_keyboard[0][1].callback_data

    await driver.click(edit_author_callback)
    callback = await driver.click(lookup_callback)

    assert callback.answer_kwargs == {
        "text": "Сначала заверши редактирование поля.",
        "show_alert": True,
    }
    assert callback.edits == []


@pytest.mark.asyncio
async def test_pending_book_preview_supports_editing_before_add(test_db, monkeypatch) -> None:
    """Перед добавлением книги можно исправить ISBN, автора и название."""

    async def fake_fetch_book_by_isbn(_isbn: str) -> BookRecord:
        return make_book(
            title="System Design. Подготовка к сложному интервью",
            author="Сью Алекс",
            publisher="Питер",
            isbn="9785446118168",
        )

    monkeypatch.setattr(handlers.callbacks, "decode_barcode", lambda _image_bytes: "9785446118168")
    monkeypatch.setattr(handlers.callbacks, "fetch_book_by_isbn", fake_fetch_book_by_isbn)
    driver = BotDriver()

    await driver.send_photo()
    lookup_callback = driver.reply()["kwargs"]["reply_markup"].inline_keyboard[4][0].callback_data
    await driver.click(lookup_callback)

    preview_markup = driver.reply()["kwargs"]["reply_markup"]
    edit_author_callback = preview_markup.inline_keyboard[0][1].callback_data
    await driver.click(edit_author_callback)
    assert driver.last_edit_text() == "Сью Алекс"
    assert driver.last_reply_text() == "Введи новое значение:\n(или /cancel для отмены)"

    await driver.send_text("Алекс Сью")
    assert "✍️ Алекс Сью" in driver.last_reply_text()
    updated_preview_markup = driver.reply()["kwargs"]["reply_markup"]

    edit_isbn_callback = updated_preview_markup.inline_keyboard[0][0].callback_data
    stale_confirm_callback = preview_markup.inline_keyboard[3][0].callback_data
    await driver.click(edit_isbn_callback)
    assert driver.last_edit_text() == "9785446118168"
    assert driver.last_reply_text() == "Введи новое значение:\n(или /cancel для отмены)"
    await driver.send_text("978-5-4461-1816-0")
    assert "📦 ISBN: 9785446118160" in driver.last_reply_text()

    updated_preview_markup = driver.reply()["kwargs"]["reply_markup"]
    edit_title_callback = updated_preview_markup.inline_keyboard[1][0].callback_data
    await driver.click(edit_title_callback)
    assert driver.last_edit_text() == "System Design. Подготовка к сложному интервью"
    assert driver.last_reply_text() == "Введи новое значение:\n(или /cancel для отмены)"
    await driver.send_text("System Design")
    assert "📖 <b>System Design</b>" in driver.last_reply_text()

    stale_callback = await driver.click(stale_confirm_callback)
    assert stale_callback.edits[0]["text"] == "Данные книги устарели. Попробуй отправить фото заново."

    confirm_callback = driver.reply()["kwargs"]["reply_markup"].inline_keyboard[3][0].callback_data
    callback = await driver.click(confirm_callback)

    assert "✅ Книга добавлена в каталог" in callback.edits[0]["text"]
    assert "System Design" in callback.edits[0]["text"]
    assert "Алекс Сью" in callback.edits[0]["text"]
    assert "9785446118160" in callback.edits[0]["text"]


@pytest.mark.asyncio
async def test_pending_book_lookup_preserves_manual_fields(test_db, monkeypatch) -> None:
    """Поиск из preview дополняет книгу, но не затирает ручные правки."""

    async def fake_fetch_book_by_isbn(_isbn: str) -> BookRecord:
        return make_book(
            title="System Design. Подготовка к сложному интервью",
            author="Сью Алекс",
            publisher="Питер",
            isbn="9785446118168",
        )

    monkeypatch.setattr(handlers.callbacks, "decode_barcode", lambda _image_bytes: "9785446118168")
    monkeypatch.setattr(handlers.callbacks, "fetch_book_by_isbn", fake_fetch_book_by_isbn)
    driver = BotDriver()

    await driver.send_photo()
    lookup_scan_callback = driver.reply()["kwargs"]["reply_markup"].inline_keyboard[4][0].callback_data
    await driver.click(lookup_scan_callback)

    preview_markup = driver.reply()["kwargs"]["reply_markup"]
    edit_author_callback = preview_markup.inline_keyboard[0][1].callback_data
    await driver.click(edit_author_callback)
    await driver.send_text("Алекс Сью")

    lookup_callback = driver.reply()["kwargs"]["reply_markup"].inline_keyboard[2][0].callback_data
    callback = await driver.click(lookup_callback)

    assert callback.edits[0]["text"] == "Ищу информацию о книге..."
    assert "📖 <b>System Design. Подготовка к сложному интервью</b>" in driver.last_reply_text()
    assert "✍️ Алекс Сью" in driver.last_reply_text()
    assert "🏢 Питер" in driver.last_reply_text()
    pending_book = driver.user_data.get("pending_book")
    assert isinstance(pending_book, BookRecord)
    assert pending_book.author == "Алекс Сью"
    assert pending_book.publisher == "Питер"


@pytest.mark.asyncio
async def test_pending_book_preview_blocks_add_while_field_edit_is_active(test_db, monkeypatch) -> None:
    """Во время ручной правки preview книги кнопка добавления не должна срабатывать."""

    async def fake_fetch_book_by_isbn(_isbn: str) -> BookRecord:
        return make_book(
            title="System Design. Подготовка к сложному интервью",
            author="Сью Алекс",
            publisher="Питер",
            isbn="9785446118168",
        )

    monkeypatch.setattr(handlers.callbacks, "decode_barcode", lambda _image_bytes: "9785446118168")
    monkeypatch.setattr(handlers.callbacks, "fetch_book_by_isbn", fake_fetch_book_by_isbn)
    driver = BotDriver()

    await driver.send_photo()
    lookup_callback = driver.reply()["kwargs"]["reply_markup"].inline_keyboard[4][0].callback_data
    await driver.click(lookup_callback)

    preview_markup = driver.reply()["kwargs"]["reply_markup"]
    confirm_callback = preview_markup.inline_keyboard[3][0].callback_data
    edit_author_callback = preview_markup.inline_keyboard[0][1].callback_data

    await driver.click(edit_author_callback)
    callback = await driver.click(confirm_callback)

    assert callback.answer_kwargs == {
        "text": "Сначала заверши редактирование поля.",
        "show_alert": True,
    }
    assert callback.edits == []


@pytest.mark.asyncio
async def test_cancel_clears_pending_preview_book_edit(test_db, monkeypatch) -> None:
    """/cancel сбрасывает режим ручной правки книги перед добавлением."""

    async def fake_fetch_book_by_isbn(_isbn: str) -> BookRecord:
        return make_book(
            title="Чистая архитектура",
            author="Роберт Мартин",
            publisher="Питер",
            isbn="9785446110773",
        )

    monkeypatch.setattr(handlers.callbacks, "decode_barcode", lambda _image_bytes: "9785446110773")
    monkeypatch.setattr(handlers.callbacks, "fetch_book_by_isbn", fake_fetch_book_by_isbn)
    driver = BotDriver()

    await driver.send_photo()
    lookup_callback = driver.reply()["kwargs"]["reply_markup"].inline_keyboard[4][0].callback_data
    await driver.click(lookup_callback)

    edit_author_callback = driver.reply()["kwargs"]["reply_markup"].inline_keyboard[0][1].callback_data
    await driver.click(edit_author_callback)
    assert driver.last_edit_text() == "Роберт Мартин"
    assert driver.last_reply_text() == "Введи новое значение:\n(или /cancel для отмены)"

    await driver.cancel()

    assert driver.user_data.get("pending_book_editing") is None
    assert driver.last_reply_text() == "Редактирование книги перед добавлением отменено."


@pytest.mark.asyncio
async def test_cancel_clears_pending_scan_draft(test_db, monkeypatch) -> None:
    """/cancel сбрасывает ожидание проверки распознанных данных."""

    monkeypatch.setattr(handlers.callbacks, "decode_barcode", lambda _image_bytes: "9785446118168")
    driver = BotDriver()

    await driver.send_photo()
    assert driver.user_data.get("pending_scan_draft") is not None

    await driver.cancel()

    assert driver.user_data.get("pending_scan_draft") is None
    assert driver.last_reply_text() == "Проверка распознанных данных отменена."


@pytest.mark.asyncio
async def test_start_users_stats_and_add_library_member_commands(test_db, monkeypatch) -> None:
    """Проверяет базовые команды бота на реальной временной БД."""

    monkeypatch.setattr(config, "ADMIN_USERNAME", "owner")
    access_db.set_admin_link("", None)

    driver = BotDriver(user_id=OWNER_TELEGRAM_USER_ID, username="owner")

    await driver.command("start")
    assert "/search <запрос> - поиск книги" in driver.last_reply_text()

    await driver.command("users")
    assert driver.last_reply_text() == "Пользователи:\n1. Максим\n2. Анна"

    await driver.command("stats")
    assert "📚 Всего книг: 3" in driver.last_reply_text()
    assert "📗 Максим: 1" in driver.last_reply_text()
    assert "📗 Анна: 0" in driver.last_reply_text()

    await driver.command("add_library_member", "Ольга")
    assert driver.last_reply_text() == "✅ Пользователь библиотеки добавлен: Ольга"

    await driver.command("add_library_member", "максим")
    assert driver.last_reply_text() == "Пользователь библиотеки «максим» уже существует."


@pytest.mark.asyncio
async def test_edit_flow_updates_book_and_cancel_returns_to_menu(test_db) -> None:
    """Проверяет callback-редактирование, сохранение и отмену."""

    driver = BotDriver()

    await driver.click("edit:1:menu")
    assert "Редактирование:" in driver.last_edit_text()

    await driver.click("edit:1:location")
    assert driver.last_edit_text() == "Введи значение для «Где книга»:\n\n(или /cancel для отмены)"
    editing = driver.user_data.get("editing")
    assert editing == EditState(book_id=1, field="location", user_id=None)

    await driver.send_text("в кабинете")
    assert "✅ Где книга: в кабинете" in driver.last_reply_text()
    assert db.get_book_by_id(1).location == "в кабинете"

    driver.user_data["editing"] = EditState(book_id=1, field="topics")
    await driver.cancel()
    assert driver.last_reply_text().startswith("Отменено.")
    assert "Ещё что-нибудь?" in driver.last_reply_text()


@pytest.mark.asyncio
async def test_edit_flow_asks_for_library_user_before_setting_status(test_db) -> None:
    """Проверяет двухшаговый выбор пользователя перед статусом."""

    driver = BotDriver()

    callback = await driver.click("edit:1:status")

    assert callback.answered is True
    assert "За кого изменить поле «Статус»?" == driver.last_edit_text()

    callback = await driver.click("set:1:status:2:прочитана")

    assert callback.answered is True
    assert "✅ Статус: Анна: прочитана" in driver.last_edit_text()
    updated_book = db.get_book_by_id(1)
    assert updated_book is not None
    assert updated_book.user_data[1].status == "прочитана"


@pytest.mark.asyncio
async def test_add_access_to_library_command_uses_admin_username_from_env(test_db, monkeypatch) -> None:
    """Админ из .env видит меню доступа и фиксируется в users.db."""

    monkeypatch.setattr(config, "ADMIN_USERNAME", "owner")
    access_db.set_admin_link("", None)

    driver = BotDriver(user_id=OWNER_TELEGRAM_USER_ID, username="owner")

    await driver.command("add_access_to_library")

    assert access_db.get_admin_telegram_user_id() == OWNER_TELEGRAM_USER_ID
    assert "Настройки доступа:" in driver.last_reply_text()
    reply_markup = driver.reply()["kwargs"]["reply_markup"]
    assert reply_markup.inline_keyboard[0][0].callback_data == "access:add"


@pytest.mark.asyncio
async def test_admin_can_log_in_by_saved_telegram_user_id(test_db, monkeypatch) -> None:
    """После первой фиксации админ распознаётся по Telegram user id из users.db."""

    monkeypatch.setattr(config, "ADMIN_USERNAME", "owner")
    access_db.set_admin_link("owner", OWNER_TELEGRAM_USER_ID)

    driver = BotDriver(user_id=OWNER_TELEGRAM_USER_ID, username="renamed_owner")

    await driver.command("add_access_to_library")

    assert "Настройки доступа:" in driver.last_reply_text()


@pytest.mark.asyncio
async def test_access_flow_links_user_and_blocks_strangers_when_whitelist_enabled(test_db, monkeypatch) -> None:
    """Админ вручную указывает username, после чего чужие остаются заблокированными."""

    monkeypatch.setattr(config, "ADMIN_USERNAME", "owner")
    access_db.set_admin_link("", None)

    admin = BotDriver(user_id=OWNER_TELEGRAM_USER_ID, username="owner")
    await admin.command("start")

    await admin.command("add_access_to_library")
    await admin.click("access:add")
    assert "Введи Telegram username" in admin.last_edit_text()

    await admin.send_text("@anna_family")
    assert "Ожидаю первое сообщение" in admin.last_reply_text()
    assert access_db.get_pending_access_links()[0].expected_telegram_username == "anna_family"

    family = BotDriver(user_id=ANNA_TELEGRAM_USER_ID, username="anna_family")
    await family.command("start")
    assert "✅ Доступ к боту подключён." in family.reply(0)["text"]
    assert "Я бот домашнего каталога книг." in family.reply(1)["text"]

    stranger = BotDriver(user_id=STRANGER_TELEGRAM_USER_ID, username="stranger")
    await stranger.command("start")
    assert stranger.last_reply_text() == "Извини, у тебя нет доступа к этому боту."

    await family.command("users")
    assert family.last_reply_text() == "Пользователи:\n1. Максим\n2. Анна"


@pytest.mark.asyncio
async def test_remove_access_flow_can_delete_telegram_access_and_library_member(test_db, monkeypatch) -> None:
    """Админ может удалить Telegram-доступ и затем удалить члена библиотеки."""

    monkeypatch.setattr(config, "ADMIN_USERNAME", "owner")
    access_db.set_admin_link("", None)

    admin = BotDriver(user_id=OWNER_TELEGRAM_USER_ID, username="owner")
    await admin.command("start")

    await admin.command("add_access_to_library")
    await admin.click("access:add")
    await admin.send_text("@anna_old")

    old_family = BotDriver(user_id=ANNA_TELEGRAM_USER_ID, username="anna_old")
    await old_family.command("start")
    assert "✅ Доступ к боту подключён." in old_family.reply(0)["text"]

    await admin.command("remove_access_to_library")
    await admin.click("remove_access:select:anna_old")
    await admin.click("remove_access:confirm:anna_old")
    await admin.click("remove_access:delete_member:anna_old:2")

    await old_family.command("start")
    assert old_family.last_reply_text() == "Извини, у тебя нет доступа к этому боту."

    await admin.command("users")
    assert admin.last_reply_text() == "Пользователи:\n1. Максим"


@pytest.mark.asyncio
async def test_access_callback_is_denied_for_non_admin(test_db, monkeypatch) -> None:
    """Управление доступом через callback доступно только админу."""

    monkeypatch.setattr(config, "ADMIN_USERNAME", "owner")
    access_db.set_admin_link("", None)

    admin = BotDriver(user_id=OWNER_TELEGRAM_USER_ID, username="owner")
    await admin.command("start")

    stranger = BotDriver(user_id=ANNA_TELEGRAM_USER_ID, username="outsider")
    callback = await stranger.click("access:menu")

    assert callback.answered is True
    assert callback.answer_kwargs["text"] == "Извини, у тебя нет доступа к этому боту."
    assert callback.answer_kwargs["show_alert"] is True


@pytest.mark.asyncio
async def test_non_admin_cannot_add_library_member_or_export(test_db, monkeypatch) -> None:
    """Не-админ не может пользоваться `/add_library_member` и `/export`."""

    monkeypatch.setattr(config, "ADMIN_USERNAME", "owner")
    access_db.set_admin_link("", None)

    admin = BotDriver(user_id=OWNER_TELEGRAM_USER_ID, username="owner")
    await admin.command("start")

    stranger = BotDriver(user_id=STRANGER_TELEGRAM_USER_ID, username="stranger")

    await stranger.command("add_library_member", "Ольга")
    assert stranger.last_reply_text() == "Извини, у тебя нет доступа к этому боту."

    await stranger.command("export", "json")
    assert stranger.last_reply_text() == "Извини, у тебя нет доступа к этому боту."


# ---------------------------------------------------------------------------
# Low-confidence routing → scan-draft
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_low_confidence_lookup_routes_to_scan_draft(test_db, monkeypatch) -> None:
    """Если провайдер вернул низкий confidence — бот не показывает preview, а просит подтверждение."""

    async def fake_fetch_book_by_isbn(_isbn: str):
        return BookRecord(
            title="Подозрительный заголовок",
            author="",
            isbn="9785999999999",
            confidence=0.3,
        )

    monkeypatch.setattr(handlers.callbacks, "decode_barcode", lambda _image_bytes: "9785999999999")
    monkeypatch.setattr(handlers.callbacks, "fetch_book_by_isbn", fake_fetch_book_by_isbn)
    driver = BotDriver()

    await driver.send_photo()
    confirm_callback = driver.reply()["kwargs"]["reply_markup"].inline_keyboard[4][0].callback_data
    await driver.click(confirm_callback)

    last = driver.last_message
    assert last is not None
    text_chain = " ".join(str(r["text"]) for r in last.replies)
    assert "Найдена книга" not in text_chain, (
        f"low-confidence результат не должен показываться как pending preview; replies: {text_chain[:300]}"
    )
    assert "проверь" in text_chain.lower() or "уточни" in text_chain.lower(), (
        f"ожидаем приглашение пользователю проверить данные: {text_chain[:300]}"
    )


@pytest.mark.asyncio
async def test_high_confidence_lookup_shows_pending_preview(test_db, monkeypatch) -> None:
    """При confidence >= порога поведение прежнее — preview книги."""

    async def fake_fetch_book_by_isbn(_isbn: str):
        return BookRecord(
            title="Чистая архитектура",
            author="Роберт Мартин",
            publisher="Питер",
            isbn="9785999999999",
            confidence=0.92,
        )

    monkeypatch.setattr(handlers.callbacks, "decode_barcode", lambda _image_bytes: "9785999999999")
    monkeypatch.setattr(handlers.callbacks, "fetch_book_by_isbn", fake_fetch_book_by_isbn)
    driver = BotDriver()

    await driver.send_photo()
    confirm_callback = driver.reply()["kwargs"]["reply_markup"].inline_keyboard[4][0].callback_data
    await driver.click(confirm_callback)

    last = driver.last_message
    assert last is not None
    text_chain = " ".join(str(r["text"]) for r in last.replies)
    assert "Найдена книга" in text_chain or "Добавить в каталог" in text_chain


# ---------------------------------------------------------------------------
# /addmanually — ручное добавление без OCR/lookup
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_addmanually_full_flow_writes_book_to_db(test_db) -> None:
    """Команда /addmanually проводит пользователя по полям и сохраняет книгу."""
    driver = BotDriver()

    await driver.command("addmanually")
    assert "название" in driver.last_reply_text().lower()

    await driver.send_text("Чистый код")
    assert "автор" in driver.last_reply_text().lower()

    await driver.send_text("Роберт Мартин")
    assert "издатель" in driver.last_reply_text().lower()

    await driver.send_text("Питер")
    assert "темы" in driver.last_reply_text().lower()

    await driver.send_text("Программирование")
    assert "isbn" in driver.last_reply_text().lower()

    await driver.send_text("9785446119547")
    assert "✅ Книга добавлена" in driver.last_reply_text()

    saved = db.find_existing_book("Чистый код", "Роберт Мартин", isbn="9785446119547")
    assert saved is not None
    assert saved.publisher == "Питер"
    assert saved.topics == "Программирование"
    assert driver.user_data.get("pending_manual_book") is None


@pytest.mark.asyncio
async def test_addmanually_allows_skipping_isbn_with_dash(test_db) -> None:
    """ISBN можно пропустить через ввод `-`; остальные поля скипом не закрываются."""
    driver = BotDriver()

    await driver.command("addmanually")
    await driver.send_text("Книга без ISBN")
    await driver.send_text("Иван Иванов")
    await driver.send_text("Альпина")
    await driver.send_text("-")  # темы — пусто
    await driver.send_text("-")  # ISBN — пусто

    assert "✅ Книга добавлена" in driver.last_reply_text()
    saved = db.find_existing_book("Книга без ISBN", "Иван Иванов")
    assert saved is not None
    assert saved.isbn == ""
    assert saved.topics == ""


@pytest.mark.asyncio
async def test_addmanually_rejects_empty_required_fields(test_db) -> None:
    """Title и author не пускаются пустыми: бот переспрашивает."""
    driver = BotDriver()

    await driver.command("addmanually")
    await driver.send_text("   ")
    assert "не может быть пустым" in driver.last_reply_text().lower()
    assert driver.user_data.get("pending_manual_book") is not None

    await driver.send_text("Реальное название")
    await driver.send_text("")
    assert "не может быть пустым" in driver.last_reply_text().lower()


@pytest.mark.asyncio
async def test_cancel_clears_pending_manual_book(test_db) -> None:
    """`/cancel` сбрасывает manual-состояние."""
    driver = BotDriver()

    await driver.command("addmanually")
    await driver.send_text("Какое-то название")

    await driver.command("cancel")
    assert "ручное добавление" in driver.last_reply_text().lower()
    assert driver.user_data.get("pending_manual_book") is None


@pytest.mark.asyncio
async def test_addmanually_blocked_by_active_scan_draft(test_db, monkeypatch) -> None:
    """`/addmanually` поверх активного scan-draft даёт явное сообщение."""
    monkeypatch.setattr(handlers.callbacks, "decode_barcode", lambda _image_bytes: "9785446110773")
    driver = BotDriver()

    await driver.send_photo()
    assert driver.user_data.get("pending_scan_draft") is not None

    await driver.command("addmanually")
    assert "сначала закрой" in driver.last_reply_text().lower() or "уже идёт" in driver.last_reply_text().lower()
    assert driver.user_data.get("pending_manual_book") is None
