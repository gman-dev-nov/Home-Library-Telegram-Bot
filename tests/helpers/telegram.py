"""Test helpers for Telegram handler tests."""

from types import SimpleNamespace


class FakeMessage:
    """Собирает исходящие сообщения хендлера."""

    def __init__(self, text: str = "", photo: list[object] | None = None) -> None:
        self.text = text
        self.photo = photo or []
        self.replies: list[dict[str, object]] = []
        self.documents: list[dict[str, object]] = []

    async def reply_text(self, text: str, **kwargs: object) -> None:
        self.replies.append({"text": text, "kwargs": kwargs})

    async def reply_document(self, document: object, **kwargs: object) -> None:
        self.documents.append({"document": document, "kwargs": kwargs})


class FakeFile:
    """Возвращает подготовленные байты изображения."""

    def __init__(self, payload: bytes = b"image") -> None:
        self.payload = payload

    async def download_as_bytearray(self) -> bytearray:
        return bytearray(self.payload)


class FakePhotoSize:
    """Минимальная заглушка Telegram PhotoSize."""

    def __init__(self, payload: bytes = b"image") -> None:
        self.file = FakeFile(payload)

    async def get_file(self) -> FakeFile:
        return self.file


class FakeCallbackQuery:
    """Собирает ответы callback-хендлеров."""

    def __init__(self, data: str, message: FakeMessage | None = None) -> None:
        self.data = data
        self.message = message or FakeMessage()
        self.answered = False
        self.answer_kwargs: dict[str, object] = {}
        self.edits: list[dict[str, object]] = []

    async def answer(self, text: str | None = None, **kwargs: object) -> None:
        self.answered = True
        if text is not None:
            self.answer_kwargs["text"] = text
        self.answer_kwargs.update(kwargs)

    async def edit_message_text(self, text: str, **kwargs: object) -> None:
        self.edits.append({"text": text, "kwargs": kwargs})


def make_message_update(
    message: FakeMessage,
    *,
    user_id: int = 123,
    username: str | None = "tester",
    full_name: str = "Test User",
) -> SimpleNamespace:
    """Строит update для message-based хендлеров."""

    user = SimpleNamespace(id=user_id, username=username, full_name=full_name)
    chat = SimpleNamespace(id=456, type="private")
    return SimpleNamespace(
        message=message,
        callback_query=None,
        effective_user=user,
        effective_chat=chat,
        effective_message=message,
    )


def make_callback_update(
    query: FakeCallbackQuery,
    *,
    user_id: int = 123,
    username: str | None = "tester",
    full_name: str = "Test User",
) -> SimpleNamespace:
    """Строит update для callback-based хендлеров."""

    user = SimpleNamespace(id=user_id, username=username, full_name=full_name)
    chat = SimpleNamespace(id=456, type="private")
    return SimpleNamespace(
        message=None,
        callback_query=query,
        effective_user=user,
        effective_chat=chat,
        effective_message=query.message,
    )


def make_context(
    *,
    args: list[str] | None = None,
    user_data: dict[str, object] | None = None,
) -> SimpleNamespace:
    """Строит минимальный Telegram context для тестов."""

    return SimpleNamespace(
        args=args if args is not None else [],
        user_data=user_data if user_data is not None else {},
    )
