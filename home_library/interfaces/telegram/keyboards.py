"""Telegram inline keyboards for Home Library.

Генерирует разметку inline-кнопок для редактирования данных книг.
"""

from telegram import InlineKeyboardButton, InlineKeyboardMarkup


def edit_keyboard(book_id: int) -> InlineKeyboardMarkup:
    """Строит inline-клавиатуру для редактирования книги.

    Генерирует верхнеуровневые действия редактирования. Для
    пользовательских полей выбор конкретного члена библиотеки
    происходит отдельным шагом.

    Args:
        book_id: Идентификатор книги.

    Returns:
        ``InlineKeyboardMarkup`` с кнопками редактирования.

    Example::

        >>> kb = edit_keyboard(42)
        >>> # Получим кнопки действий:
        >>> # [Статус]
        >>> # [Оценка]
        >>> # [Комментарий]
        >>> # [Где книга] [Темы]
        >>> # [✅ Готово]
    """
    buttons = [
        [InlineKeyboardButton("Статус", callback_data=f"edit:{book_id}:status")],
        [InlineKeyboardButton("Оценка", callback_data=f"edit:{book_id}:rating")],
        [InlineKeyboardButton("Комментарий", callback_data=f"edit:{book_id}:comment")],
        [
            InlineKeyboardButton(
                "Где книга",
                callback_data=f"edit:{book_id}:location",
            ),
            InlineKeyboardButton("Темы", callback_data=f"edit:{book_id}:topics"),
        ],
        [InlineKeyboardButton("✅ Готово", callback_data=f"edit:{book_id}:done")],
    ]
    return InlineKeyboardMarkup(buttons)


def scan_draft_keyboard(token: str, *, from_verso: bool = False) -> InlineKeyboardMarkup:
    """Строит inline-клавиатуру для проверки распознанных полей книги."""
    verso_label = "📖 Прислать другое фото оборота" if from_verso else "📖 Пришлю оборот титульного листа"
    buttons = [
        [
            InlineKeyboardButton("✏️ ISBN", callback_data=f"scan:edit:isbn:{token}"),
            InlineKeyboardButton("✏️ Автор", callback_data=f"scan:edit:author:{token}"),
        ],
        [InlineKeyboardButton("✏️ Название", callback_data=f"scan:edit:title:{token}")],
        [InlineKeyboardButton(verso_label, callback_data=f"scan:verso:{token}")],
        [InlineKeyboardButton("✅ Всё верно, добавить в библиотеку", callback_data=f"scan:confirm:{token}")],
        [InlineKeyboardButton("🔎 Искать информацию", callback_data=f"scan:lookup:{token}")],
        [InlineKeyboardButton("❌ Отмена", callback_data=f"scan:cancel:{token}")],
    ]
    return InlineKeyboardMarkup(buttons)


def pending_book_keyboard(token: str) -> InlineKeyboardMarkup:
    """Строит inline-клавиатуру для правки preview книги перед добавлением."""
    buttons = [
        [
            InlineKeyboardButton("✏️ ISBN", callback_data=f"add_book_edit:isbn:{token}"),
            InlineKeyboardButton("✏️ Автор", callback_data=f"add_book_edit:author:{token}"),
        ],
        [InlineKeyboardButton("✏️ Название", callback_data=f"add_book_edit:title:{token}")],
        [InlineKeyboardButton("🔎 Искать информацию", callback_data=f"add_book_lookup:{token}")],
        [InlineKeyboardButton("✅ Добавить", callback_data=f"add_book_yes:{token}")],
        [InlineKeyboardButton("❌ Отмена", callback_data=f"add_book_no:{token}")],
    ]
    return InlineKeyboardMarkup(buttons)
