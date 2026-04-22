"""E2E-like tests for Telegram bot flows."""

import pytest

from home_library import config
from home_library.domain.models import BookRecord, EditState
from home_library.interfaces.telegram import handlers
from home_library.storage import sqlite as db
from home_library.storage import users_sqlite as access_db
from tests.conftest import make_book
from tests.helpers.bot_driver import BotDriver

PHOTO_FLOW_REPLY_COUNT = 2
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
    """Проверяет отрицательную ветку распознавания штрихкода."""
    monkeypatch.setattr(handlers.callbacks, "decode_barcode", lambda _image_bytes: None)
    driver = BotDriver()

    await driver.send_photo()

    assert driver.last_reply_text().startswith("Не удалось распознать штрихкод")


@pytest.mark.asyncio
async def test_handle_photo_finds_existing_book_by_barcode_in_db(test_db, monkeypatch) -> None:
    """Проверяет ветку ISBN, который уже есть в каталоге."""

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

    assert len(driver.replies()) == PHOTO_FLOW_REPLY_COUNT
    assert "📦 Найден ISBN" in driver.reply(0)["text"]
    assert "Книга уже есть в каталоге" in driver.reply(1)["text"]
    assert "Взрослые дети эмоционально незрелых родителей" in driver.reply(1)["text"]
    assert "pending_book" not in driver.user_data


@pytest.mark.asyncio
async def test_handle_photo_adds_new_book_by_barcode_after_confirmation(test_db, monkeypatch) -> None:
    """Проверяет полный flow добавления новой книги по ISBN."""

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

    assert len(driver.replies()) == PHOTO_FLOW_REPLY_COUNT
    assert "Найдена книга" in driver.reply(1)["text"]
    pending_book = driver.user_data.get("pending_book")
    assert isinstance(pending_book, BookRecord)
    assert pending_book.title == "Чистая архитектура"
    reply_markup = driver.reply(1)["kwargs"]["reply_markup"]
    confirm_callback = reply_markup.inline_keyboard[0][0].callback_data

    callback = await driver.click(confirm_callback)

    assert callback.answered is True
    assert "✅ Книга добавлена в каталог" in driver.last_edit_text()
    assert db.find_existing_book("Чистая архитектура", "Роберт Мартин", isbn="9785446110773") is not None
    assert "pending_book" not in driver.user_data


@pytest.mark.asyncio
async def test_handle_photo_rejects_stale_add_book_confirmation(test_db, monkeypatch) -> None:
    """Старая кнопка подтверждения не должна добавлять новую pending-книгу."""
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
    first_reply_markup = driver.reply(1)["kwargs"]["reply_markup"]
    stale_confirm_callback = first_reply_markup.inline_keyboard[0][0].callback_data

    await driver.send_photo()
    second_reply_markup = driver.reply(1)["kwargs"]["reply_markup"]
    current_confirm_callback = second_reply_markup.inline_keyboard[0][0].callback_data

    stale_callback = await driver.click(stale_confirm_callback)

    assert stale_callback.answered is True
    assert stale_callback.edits[0]["text"] == "Данные книги устарели. Попробуй отправить фото заново."
    assert db.find_existing_book("Чистая архитектура", "Роберт Мартин", isbn="9785446110773") is None
    assert db.find_existing_book("Clean Code", "Robert C. Martin", isbn="9780132350884") is None

    current_callback = await driver.click(current_confirm_callback)

    assert current_callback.answered is True
    assert "✅ Книга добавлена в каталог" in current_callback.edits[0]["text"]
    assert db.find_existing_book("Clean Code", "Robert C. Martin", isbn="9780132350884") is not None


@pytest.mark.asyncio
async def test_handle_photo_reports_missing_book_outside_db(test_db, monkeypatch) -> None:
    """Проверяет отрицательную ветку ISBN вне каталога и вне провайдеров."""

    async def fake_fetch_book_by_isbn(_isbn: str) -> None:
        return None

    monkeypatch.setattr(handlers.callbacks, "decode_barcode", lambda _image_bytes: "9789999999999")
    monkeypatch.setattr(handlers.callbacks, "fetch_book_by_isbn", fake_fetch_book_by_isbn)
    driver = BotDriver()

    await driver.send_photo()

    assert len(driver.replies()) == PHOTO_FLOW_REPLY_COUNT
    assert driver.reply(1)["text"] == (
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
    assert driver.user_data.get("pending_isbn_hint") is not None

    await driver.cancel()

    assert driver.user_data.get("pending_isbn_hint") is None
    assert driver.last_reply_text() == "Ожидание подсказки по ISBN отменено."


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
