"""Tests for Telegram handlers."""

import importlib
from io import BytesIO
from types import SimpleNamespace

import pytest

from home_library.interfaces.telegram import handlers
from home_library.services.export import ExportFile
from tests.conftest import make_book
from tests.helpers.telegram import (
    FakeCallbackQuery,
    FakeMessage,
    make_callback_update,
    make_context,
    make_message_update,
)


@pytest.mark.asyncio
async def test_search_command_requires_query(monkeypatch) -> None:
    """Checks validation for empty `/search` command."""
    message = FakeMessage()
    update = make_message_update(message)
    context = make_context(args=[])

    async def allow_access(_update):
        return True

    # _ensure_access живёт в access-модуле; commands вызывает его через _access.
    monkeypatch.setattr(handlers.access, "_ensure_access", allow_access)

    await handlers.search_command(update, context)

    assert message.replies[0]["text"] == "Укажи запрос: /search <название или автор>"


@pytest.mark.asyncio
async def test_do_search_reports_not_found(monkeypatch) -> None:
    """Checks empty search response path."""
    message = FakeMessage()
    update = make_message_update(message)
    monkeypatch.setattr(handlers.commands, "search_books", lambda query: [])

    await handlers.do_search(update, "не найдено")

    assert "ничего не найдено" in message.replies[0]["text"]


@pytest.mark.asyncio
async def test_do_search_formats_single_book(monkeypatch) -> None:
    """Checks single search result response path."""
    message = FakeMessage()
    update = make_message_update(message)
    monkeypatch.setattr(
        handlers.commands,
        "search_books",
        lambda query: [make_book(id=1, title="Книга")],
    )

    await handlers.do_search(update, "книга")

    assert "Книга" in message.replies[0]["text"]


@pytest.mark.asyncio
async def test_export_command_requires_format(monkeypatch) -> None:
    """Checks inline format picker for empty `/export` command."""
    message = FakeMessage()
    update = make_message_update(message)
    context = make_context(args=[])

    async def allow_admin(_update):
        return True

    monkeypatch.setattr(handlers.access, "_ensure_admin", allow_admin)

    await handlers.export_command(update, context)

    assert message.replies[0]["text"] == "Выбери формат экспорта библиотеки:"
    reply_markup = message.replies[0]["kwargs"]["reply_markup"]
    assert reply_markup.inline_keyboard[0][0].callback_data == "export:json"
    assert reply_markup.inline_keyboard[1][1].callback_data == "export:yaml"
    assert reply_markup.inline_keyboard[2][0].callback_data == "export:db"


@pytest.mark.asyncio
async def test_export_command_sends_document(monkeypatch) -> None:
    """Checks successful export response path."""
    message = FakeMessage()
    update = make_message_update(message)
    context = make_context(args=["json"])

    async def allow_admin(_update):
        return True

    monkeypatch.setattr(handlers.access, "_ensure_admin", allow_admin)

    monkeypatch.setattr(
        handlers._helpers,
        "export_library",
        lambda export_format: ExportFile(
            filename="library_export.json",
            content=b'{"ok": true}',
            mime_type="application/json",
        ),
    )

    await handlers.export_command(update, context)

    assert not message.replies
    assert len(message.documents) == 1
    document = message.documents[0]["document"]
    assert isinstance(document, BytesIO)
    assert document.name == "library_export.json"
    assert document.getvalue() == b'{"ok": true}'
    assert message.documents[0]["kwargs"]["caption"] == "Экспорт библиотеки в формате JSON готов."


@pytest.mark.asyncio
async def test_export_callback_sends_document(monkeypatch) -> None:
    """Checks export callback flow."""
    message = FakeMessage()
    query = FakeCallbackQuery("export:csv", message=message)
    update = make_callback_update(query)

    async def allow_admin(_update):
        return True

    monkeypatch.setattr(handlers.access, "_ensure_admin", allow_admin)

    monkeypatch.setattr(
        handlers._helpers,
        "export_library",
        lambda export_format: ExportFile(
            filename="library_export.csv",
            content=b"id,title\n1,test\n",
            mime_type="text/csv",
        ),
    )

    await handlers.handle_export_callback(update, make_context())

    assert query.answered is True
    assert query.edits[0]["text"] == "Готовлю экспорт в формате CSV..."
    assert len(message.documents) == 1
    document = message.documents[0]["document"]
    assert isinstance(document, BytesIO)
    assert document.name == "library_export.csv"


@pytest.mark.asyncio
async def test_add_library_member_command_is_denied_for_non_admin(monkeypatch) -> None:
    """Checks `/add_library_member` requires admin privileges."""
    message = FakeMessage()
    update = make_message_update(message)
    context = make_context(args=["Ольга"])

    async def deny_admin(_update):
        return False

    monkeypatch.setattr(handlers.access, "_ensure_admin", deny_admin)

    await handlers.add_library_member_command(update, context)

    assert message.replies == []


@pytest.mark.asyncio
async def test_export_command_is_denied_for_non_admin(monkeypatch) -> None:
    """Checks `/export` requires admin privileges."""
    message = FakeMessage()
    update = make_message_update(message)
    context = make_context(args=["json"])

    async def deny_admin(_update):
        return False

    monkeypatch.setattr(handlers.access, "_ensure_admin", deny_admin)

    await handlers.export_command(update, context)

    assert message.replies == []
    assert message.documents == []


@pytest.mark.asyncio
async def test_post_init_registers_bot_commands() -> None:
    """Checks Telegram command registration on startup."""
    recorded_commands: list[object] = []

    async def set_my_commands(commands: list[object]) -> None:
        recorded_commands.extend(commands)

    application = SimpleNamespace(bot=SimpleNamespace(set_my_commands=set_my_commands))

    await handlers.post_init(application)

    assert [command.command for command in recorded_commands] == [
        "start",
        "search",
        "addmanually",
        "stats",
        "users",
        "add_library_member",
        "add_access_to_library",
        "remove_access_to_library",
        "export",
        "cancel",
    ]


def test_main_returns_when_bot_token_missing(monkeypatch) -> None:
    """Checks bot startup exits early without Telegram token."""

    monkeypatch.setattr(handlers.main, "ensure_working_db", lambda: None)
    monkeypatch.setattr(handlers.main, "ensure_users_db", lambda: None)
    monkeypatch.setattr(handlers.main, "get_admin_telegram_user_id", lambda: 123)
    monkeypatch.setattr(handlers.config, "BOT_TOKEN", "")

    handlers.main.main()


def test_main_returns_when_first_run_admin_username_missing(monkeypatch, caplog) -> None:
    """Checks first run requires admin username before polling starts."""

    monkeypatch.setattr(handlers.main, "ensure_working_db", lambda: None)
    monkeypatch.setattr(handlers.main, "ensure_users_db", lambda: None)
    monkeypatch.setattr(handlers.main, "get_admin_telegram_user_id", lambda: None)
    monkeypatch.setattr(handlers.config, "BOT_TOKEN", "token")
    monkeypatch.setattr(handlers.config, "ADMIN_USERNAME", "")
    monkeypatch.setattr(handlers.config, "ADMIN_TELEGRAM_USER_ID", None)

    class FailingBuilder:
        def token(self, _token: str):
            raise AssertionError("run_polling builder must not be reached")

    monkeypatch.setattr(handlers.main, "ApplicationBuilder", FailingBuilder)

    with caplog.at_level("ERROR"):
        handlers.main.main()

    assert "LIBRARY_BOT_ADMIN_USERNAME" in caplog.text
    assert "LIBRARY_BOT_ADMIN_TELEGRAM_USER_ID" in caplog.text


def test_main_allows_startup_when_admin_username_provided_on_first_run(monkeypatch) -> None:
    """Checks first run can start when admin username is configured."""

    monkeypatch.setattr(handlers.main, "ensure_working_db", lambda: None)
    monkeypatch.setattr(handlers.main, "ensure_users_db", lambda: None)
    monkeypatch.setattr(handlers.main, "get_admin_telegram_user_id", lambda: None)
    monkeypatch.setattr(handlers.config, "BOT_TOKEN", "token")
    monkeypatch.setattr(handlers.config, "ADMIN_USERNAME", "owner")

    events: list[str] = []

    class FakeApp:
        def add_handler(self, _handler: object) -> None:
            return None

        def add_error_handler(self, _handler: object) -> None:
            return None

        def run_polling(self) -> None:
            events.append("run_polling")

    class FakeBuilder:
        def token(self, _token: str):
            return self

        def post_init(self, _callback: object):
            return self

        def build(self) -> FakeApp:
            return FakeApp()

    monkeypatch.setattr(handlers.main, "ApplicationBuilder", FakeBuilder)

    handlers.main.main()

    assert events == ["run_polling"]


def test_main_allows_startup_when_admin_is_already_bound(monkeypatch) -> None:
    """Checks startup no longer depends on env username after admin binding."""

    monkeypatch.setattr(handlers.main, "ensure_working_db", lambda: None)
    monkeypatch.setattr(handlers.main, "ensure_users_db", lambda: None)
    monkeypatch.setattr(handlers.main, "get_admin_telegram_user_id", lambda: 777)
    monkeypatch.setattr(handlers.config, "BOT_TOKEN", "token")
    monkeypatch.setattr(handlers.config, "ADMIN_USERNAME", "")

    events: list[str] = []

    class FakeApp:
        def add_handler(self, _handler: object) -> None:
            return None

        def add_error_handler(self, _handler: object) -> None:
            return None

        def run_polling(self) -> None:
            events.append("run_polling")

    class FakeBuilder:
        def token(self, _token: str):
            return self

        def post_init(self, _callback: object):
            return self

        def build(self) -> FakeApp:
            return FakeApp()

    monkeypatch.setattr(handlers.main, "ApplicationBuilder", FakeBuilder)

    handlers.main.main()

    assert events == ["run_polling"]


def test_barcode_module_imports_without_syntax_error() -> None:
    """Smoke test: barcode.py should import cleanly (guards against Python 2-style except)."""
    barcode_module = importlib.import_module("home_library.providers.barcode")

    importlib.reload(barcode_module)


@pytest.mark.asyncio
async def test_require_message_raises_on_callback_update() -> None:
    """Checks _require_message raises RuntimeError when update has no message."""

    query = FakeCallbackQuery("some:data")
    update = make_callback_update(query)
    update.update_id = 999  # required for error message formatting

    with pytest.raises(RuntimeError, match="не содержит сообщения"):
        handlers._helpers._require_message(update)


@pytest.mark.asyncio
async def test_require_callback_query_raises_on_message_update() -> None:
    """Checks _require_callback_query raises RuntimeError when update has no callback."""
    message = FakeMessage()
    update = make_message_update(message)

    with pytest.raises(RuntimeError, match="callback_query"):
        handlers._helpers._require_callback_query(update)


@pytest.mark.asyncio
async def test_parse_edit_callback_reports_invalid_user_id() -> None:
    """Checks malformed optional user_id in edit callback."""
    query = FakeCallbackQuery("edit:1:status:not-an-int")

    result = await handlers._helpers._parse_edit_callback_data(query)

    assert result is None
    assert query.edits[0]["text"] == "Ошибка: некорректный идентификатор пользователя."


@pytest.mark.asyncio
async def test_log_unhandled_error_does_not_raise(monkeypatch) -> None:
    """Checks log_unhandled_error handles errors gracefully."""
    context = SimpleNamespace(error=ValueError("test error"))
    update = SimpleNamespace()

    await handlers.main.log_unhandled_error(update, context)
