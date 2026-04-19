"""Barcode helpers for Home Library.

Декодирует штрих-коды ISBN из изображений с помощью библиотеки zxing-cpp.
"""

import logging
from io import BytesIO

import zxingcpp
from PIL import Image, UnidentifiedImageError

from home_library import config

logger = logging.getLogger(__name__)


def decode_barcode(image_bytes: bytes) -> str | None:
    """Декодирует штрих-код ISBN из изображения.

    Принимает байты изображения (JPEG/PNG), ищет все штрих-коды
    и возвращает первый валидный ISBN-13 (начинается с 978)
    или ISBN-10 (10 цифр).

    Args:
        image_bytes: Байтовое содержимое изображения.

    Returns:
        Строка ISBN без дефисов или ``None``, если штрих-код
        не распознан или не содержит валидного ISBN.

    Example::

        >>> with open("barcode.jpg", "rb") as f:
        ...     isbn = decode_barcode(f.read())
        >>> isbn
        '9785389073814'
    """
    try:
        img = Image.open(BytesIO(image_bytes))
    except (OSError, UnidentifiedImageError):
        logger.warning(
            "Не удалось открыть изображение для декодирования штрих-кода "
            "(%d байт). Возможно, файл повреждён или формат не поддерживается.",
            len(image_bytes),
        )
        return None

    results = zxingcpp.read_barcodes(img)

    if not results:
        logger.info("Штрих-коды не найдены в изображении (%d байт)", len(image_bytes))
        return None

    for result in results:
        text = str(result.text).strip().replace("-", "")
        # ISBN-13: 13 цифр, начинается на 978.
        if len(text) == config.ISBN13_LENGTH and text.startswith("978"):
            logger.info("Распознан ISBN-13: %s", text)
            return text
        # ISBN-10: 10 символов (9 цифр + контрольный символ, который может быть X).
        if len(text) == config.ISBN10_LENGTH and (text.isdigit() or (text[:-1].isdigit() and text[-1] in "xX")):
            logger.info("Распознан ISBN-10: %s", text)
            return text

    logger.info(
        "Штрих-коды найдены (%d шт.), но ни один не является валидным ISBN. Значения: %s",
        len(results),
        [str(r.text) for r in results],
    )
    return None
