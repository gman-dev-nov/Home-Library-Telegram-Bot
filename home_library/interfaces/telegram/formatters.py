"""Telegram text formatting for Home Library."""

import html

from home_library.config import BookEditableField, UserEditableField
from home_library.domain.models import BookRecord, UserBookDataRecord
from home_library.interfaces.telegram.handlers._helpers import PendingScanDraft
from home_library.storage.sqlite import get_user_by_id


def escape(text: str) -> str:
    """Экранирует текст для HTML-ответов Telegram.

    Args:
        text: Исходный текст.

    Returns:
        Экранированная строка, безопасная для ``parse_mode='HTML'``.

    Example::

        >>> escape('<script>alert("xss")</script>')
        '&lt;script&gt;alert(&quot;xss&quot;)&lt;/script&gt;'
    """
    return html.escape(text)


def _append_if_present(parts: list[str], icon: str, value: str) -> None:
    """Добавляет строку в список, если значение не пустое.

    Args:
        parts: Мутабельный список строк, куда дописывается результат.
        icon: Эмодзи-иконка (например, ``"✍️"``).
        value: Значение поля; если пустая строка — ничего не добавляется.
    """
    if value:
        parts.append(f"{icon} {escape(value)}")


def _append_user_data(
    parts: list[str],
    user_data_rows: list[UserBookDataRecord],
) -> None:
    """Добавляет пользовательские статусы и комментарии в описание книги.

    Для каждого пользователя формирует одну-две строки:
    статус (с оценкой, если есть) и комментарий.

    Args:
        parts: Мутабельный список строк.
        user_data_rows: Список пользовательских данных по книге.
    """
    for user_data in user_data_rows:
        name = escape(user_data.display_name)
        status = user_data.status
        rating = user_data.rating
        comment = user_data.comment
        if status:
            status_text = escape(status)
            if rating:
                status_text += f" ({escape(rating)})"
            parts.append(f"👤 {name}: {status_text}")
        else:
            parts.append(f"👤 {name}: нет данных")
        if comment:
            parts.append(f"💬 {name}: {escape(comment)}")


def format_book(book: BookRecord) -> str:
    """Форматирует книгу для показа пользователю в Telegram (HTML).

    Собирает многострочное сообщение с эмодзи-иконками для каждого
    заполненного поля книги.

    Args:
        book: Объект книги с опциональными ``user_data``.

    Returns:
        HTML-строка для отправки с ``parse_mode='HTML'``.

    Example::

        >>> from home_library.domain.models import BookRecord
        >>> book = BookRecord(title="Война и мир", author="Толстой")
        >>> text = format_book(book)
        >>> "📖 <b>Война и мир</b>" in text
        True
    """
    parts = [f"📖 <b>{escape(book.title)}</b>"]
    _append_if_present(parts, "✍️", book.author)
    _append_if_present(parts, "🏷", book.topics)
    _append_if_present(parts, "🏢", book.publisher)
    _append_if_present(parts, "📍", book.location)
    _append_user_data(parts, book.user_data)

    if book.isbn:
        parts.append(f"📦 ISBN: {escape(book.isbn)}")
    if book.link:
        parts.append(f'🔗 <a href="{escape(book.link)}">ссылка</a>')
    if book.livelib_url:
        parts.append(f'📚 <a href="{escape(book.livelib_url)}">LiveLib</a>')
    if book.post_links:
        parts.append(f"📝 {escape(book.post_links)}")
    return "\n".join(parts)


def get_field_label(field: str, user_id: int | None = None) -> str:
    """Возвращает человекочитаемую подпись поля для интерфейса.

    Для полей книги — просто label из ``BookEditableField``.
    Для пользовательских полей — label + имя пользователя.

    Args:
        field: Имя поля (``"location"``, ``"status"`` и т.д.).
        user_id: Идентификатор пользователя (для пользовательских полей).

    Returns:
        Подпись вида ``"Где книга"`` или ``"Статус: Иван"``.

    Example::

        >>> get_field_label("location")
        'Где книга'
        >>> get_field_label("status", user_id=1)
        'Статус: Иван'
    """
    # Ищем поле книги.
    book_field = BookEditableField.from_field_name(field)
    if book_field is not None:
        return book_field.label

    # Ищем пользовательское поле.
    user_field = UserEditableField.from_field_name(field)
    if user_field is not None:
        if user_id is not None:
            user = get_user_by_id(user_id)
            if user:
                return f"{user_field.label}: {user.display_name}"
        return user_field.label

    return field


def format_scan_draft(draft: PendingScanDraft, *, from_verso: bool = False) -> str:
    """Форматирует черновик распознанных полей для проверки пользователем."""
    title = "Распознал данные с оборота титульного листа:" if from_verso else "Что удалось распознать:"
    isbn = escape(draft.isbn) if draft.isbn else "не найден"
    author = escape(draft.author) if draft.author else "не найден"
    book_title = escape(draft.title) if draft.title else "не найден"
    tail = (
        "Всё верно?"
        if from_verso
        else (
            "Проверь данные перед поиском.\n"
            "Если они неточные, можно исправить их вручную или прислать фото оборота титульного листа."
        )
    )
    return f"{title}\n\nISBN: {isbn}\nАвтор: {author}\nНазвание: {book_title}\n\n{tail}"
