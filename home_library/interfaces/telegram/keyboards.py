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
