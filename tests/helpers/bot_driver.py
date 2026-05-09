"""Thin driver for bot e2e scenarios."""

from home_library.interfaces.telegram import handlers
from tests.helpers.telegram import (
    FakeCallbackQuery,
    FakeMessage,
    FakePhotoSize,
    make_callback_update,
    make_context,
    make_message_update,
)


class BotDriver:
    """Упрощает сквозные сценарии поверх Telegram fake-объектов."""

    def __init__(
        self,
        *,
        user_id: int = 123,
        username: str | None = "tester",
        full_name: str = "Test User",
    ) -> None:
        self.context = make_context(user_data={})
        self.last_message: FakeMessage | None = None
        self.last_callback: FakeCallbackQuery | None = None
        self.user_id = user_id
        self.username = username
        self.full_name = full_name

    def _make_message_update(self, message: FakeMessage):
        """Строит update текущего пользователя для message-based flow."""
        return make_message_update(
            message,
            user_id=self.user_id,
            username=self.username,
            full_name=self.full_name,
        )

    def _make_callback_update(self, callback: FakeCallbackQuery):
        """Строит update текущего пользователя для callback flow."""
        return make_callback_update(
            callback,
            user_id=self.user_id,
            username=self.username,
            full_name=self.full_name,
        )

    @property
    def user_data(self) -> dict[str, object]:
        """Возвращает текущее пользовательское состояние сценария."""

        return self.context.user_data

    async def command(self, name: str, *args: str) -> FakeMessage:
        """Выполняет bot command по имени без символа `/`."""

        message = FakeMessage()
        update = self._make_message_update(message)
        context = make_context(args=list(args), user_data=self.user_data)

        command_handlers = {
            "start": handlers.start,
            "users": handlers.users_command,
            "stats": handlers.stats,
            "add_library_member": handlers.add_library_member_command,
            "add_access_to_library": handlers.add_access_to_library_command,
            "remove_access_to_library": handlers.remove_access_to_library_command,
            "addmanually": handlers.add_manually_command,
            "search": handlers.search_command,
            "export": handlers.export_command,
            "cancel": handlers.cancel_command,
        }

        handler = command_handlers.get(name)
        if handler is None:
            raise ValueError(f"Unsupported command: {name}")

        await handler(update, context)
        self.last_message = message
        return message

    async def command_search(self, query: str) -> FakeMessage:
        """Выполняет `/search <query>`."""

        return await self.command("search", *query.split())

    async def start(self) -> FakeMessage:
        """Выполняет `/start`."""

        return await self.command("start")

    async def users(self) -> FakeMessage:
        """Выполняет `/users`."""

        return await self.command("users")

    async def stats(self) -> FakeMessage:
        """Выполняет `/stats`."""

        return await self.command("stats")

    async def add_library_member(self, *args: str) -> FakeMessage:
        """Выполняет `/add_library_member`."""

        return await self.command("add_library_member", *args)

    async def cancel(self) -> FakeMessage:
        """Выполняет `/cancel`."""

        return await self.command("cancel")

    async def send_text(self, text: str) -> FakeMessage:
        """Отправляет текст в bot flow."""

        message = FakeMessage(text=text)
        await handlers.handle_edit_text(self._make_message_update(message), self.context)
        self.last_message = message
        return message

    async def send_photo(self, payload: bytes = b"image") -> FakeMessage:
        """Отправляет фото в bot flow."""

        message = FakeMessage(photo=[FakePhotoSize(payload)])
        await handlers.handle_photo(self._make_message_update(message), self.context)
        self.last_message = message
        return message

    async def text_search(self, text: str) -> FakeMessage:
        """Отправляет текст напрямую в текстовый поиск."""

        message = FakeMessage(text=text)
        await handlers.text_search(self._make_message_update(message), self.context)
        self.last_message = message
        return message

    async def click(self, callback_data: str) -> FakeCallbackQuery:
        """Нажимает inline-кнопку по callback data."""

        callback = FakeCallbackQuery(callback_data, self.last_message)
        update = self._make_callback_update(callback)

        if callback_data.startswith("add_book_"):
            await handlers.handle_add_book_callback(update, self.context)
        elif callback_data.startswith("scan:"):
            await handlers.handle_scan_draft_callback(update, self.context)
        elif callback_data.startswith("edit:"):
            await handlers.handle_edit_callback(update, self.context)
        elif callback_data.startswith("set:"):
            await handlers.handle_set_callback(update, self.context)
        elif callback_data.startswith("access:"):
            await handlers.handle_access_callback(update, self.context)
        elif callback_data.startswith("remove_access:"):
            await handlers.handle_remove_access_callback(update, self.context)
        else:
            raise ValueError(f"Unsupported callback: {callback_data}")

        self.last_callback = callback
        return callback

    def replies(self) -> list[dict[str, object]]:
        """Возвращает все reply текущего сообщения."""

        if self.last_message is None:
            raise AssertionError("No message captured")
        return self.last_message.replies

    def reply(self, index: int = -1) -> dict[str, object]:
        """Возвращает один reply по индексу."""

        replies = self.replies()
        if not replies:
            raise AssertionError("No replies captured")
        return replies[index]

    def edits(self) -> list[dict[str, object]]:
        """Возвращает все edit текущего callback."""

        if self.last_callback is None:
            raise AssertionError("No callback captured")
        return self.last_callback.edits

    def edit(self, index: int = -1) -> dict[str, object]:
        """Возвращает один edit по индексу."""

        edits = self.edits()
        if not edits:
            raise AssertionError("No callback edits captured")
        return edits[index]

    def last_reply_text(self) -> str:
        """Возвращает текст последнего reply."""

        return str(self.reply()["text"])

    def last_edit_text(self) -> str:
        """Возвращает текст последнего edit."""

        return str(self.edit()["text"])
