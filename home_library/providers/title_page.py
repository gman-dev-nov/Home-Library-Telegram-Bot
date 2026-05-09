"""OCR и эвристики для оборота титульного листа книги."""

import logging
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageFilter, ImageOps, UnidentifiedImageError

from home_library import config

logger = logging.getLogger(__name__)

ISBN_PATTERN = re.compile(
    r"(?i)\bisbn(?:-1[03])?[:\s]*([0-9xX\-\s]{10,20})",
)
LINE_SPACE_PATTERN = re.compile(r"\s+")
CONTROL_CODE_PATTERN = re.compile(r"^[A-ZА-ЯЁ0-9]\s*[-–—]?\s*\d+[\d\-.]*$", re.IGNORECASE)
CONTROL_CODE_PREFIX_PATTERN = re.compile(r"^(?:[A-ZА-ЯЁ0-9]\s*[-–—]?\s*\d+[\d\-.]*)\s+", re.IGNORECASE)
TRAILING_FRAGMENT_PENALTY = 3
TRAILING_FRAGMENT_MAX_LETTERS = 4
NOISE_PREFIXES = ("ббк", "bbk", "удк", "udk", "©", "copyright", "права", "информация", "интервью", "глава")
NOISE_MIN_LETTERS = 4
AUTHOR_MIN_WORDS = 2
AUTHOR_MAX_LENGTH = 60
OCR_FALLBACK_THRESHOLD = 170
OCR_BOTTOM_CROPS = (0.5, 0.66)
OCR_TARGET_MAX_EDGE = 2400
OCR_PSMS = ("3", "4", "6", "11")
OCR_TESSERACT_DPI = "300"
OCR_TESSERACT_OEM = "1"
AUTHOR_MIN_LETTER_RATIO = 0.55
TITLE_MIN_LETTER_RATIO = 0.45
SCORING_AUTHOR_MIN_WORDS = 2
SCORING_AUTHOR_MAX_WORDS = 5
SCORING_TITLE_MIN_LENGTH = 15
SCORING_TITLE_MAX_LENGTH = 160
SENTENCE_TERMINATORS = (".", ")", "!", "?", "”", "»")
JUNK_TOKEN_MAX_LETTERS = 2
MIN_TERMINATORS_FOR_SEGMENT_STRIP = 2
TAIL_SPLIT_PARTS = 2
HEAD_SPLIT_PARTS = 2
TRAILING_LAST_WORD_MAX_LETTERS = 1
OCR_SCALE_NOOP_LOWER = 0.95
OCR_SCALE_NOOP_UPPER = 1.05
HYPHEN_LINE_END_PATTERN = re.compile(r"(.*\S)[-‐‑‒–—]\s*$")
LOWER_LETTER_START_PATTERN = re.compile(r"^[\sа-яёa-z]")
NON_WORD_PATTERN = re.compile(r"[^\w]", re.UNICODE)
YEAR_PATTERN = re.compile(r"\b(?:19|20)\d{2}\b")
PUBLISHING_MARKERS = (
    "спб",
    "спб.",
    "м.",
    "москва",
    "санкт-петербург",
    "питер",
    "изд",
    "издательство",
    "эксмо",
    "ast",
    "act",
    "аст",
    "альпина",
    "манн",
)


@dataclass(slots=True)
class ParsedTitlePage:
    """Результат OCR-разбора оборота титульного листа."""

    isbn: str = ""
    author: str = ""
    title: str = ""
    raw_text: str = ""


def _normalize_line(line: str) -> str:
    """Очищает OCR-строку от лишних пробелов."""
    return LINE_SPACE_PATTERN.sub(" ", line.replace("\u00a0", " ")).strip()


def _is_junk_tail_token(token: str) -> bool:
    """Определяет, выглядит ли токен как короткий OCR-мусор после конца предложения."""
    stripped = NON_WORD_PATTERN.sub("", token)
    if not stripped:
        return True
    if any(char.isdigit() for char in stripped):
        return False
    return len(stripped) <= JUNK_TOKEN_MAX_LETTERS


def _strip_after_last_terminator(line: str) -> str | None:
    """Если после последнего терминатора стоит мусор, обрезает его. Иначе возвращает ``None``."""
    positions = [index for index, char in enumerate(line) if char in SENTENCE_TERMINATORS]
    if not positions:
        return None
    last_pos = positions[-1]
    tail = line[last_pos + 1 :].strip()
    if tail:
        tokens = tail.split()
        if tokens and all(_is_junk_tail_token(token) for token in tokens):
            return line[: last_pos + 1].rstrip()
        return None
    if len(positions) >= MIN_TERMINATORS_FOR_SEGMENT_STRIP:
        prev_pos = positions[-2]
        segment_tokens = line[prev_pos + 1 : last_pos].split()
        if segment_tokens and all(_is_junk_tail_token(token) for token in segment_tokens):
            return line[: prev_pos + 1].rstrip()
    return None


def _strip_trailing_short_word(line: str) -> str | None:
    """Срезает однобуквенный или не-словесный хвостовой токен. Иначе возвращает ``None``."""
    tail_split = line.rsplit(maxsplit=1)
    if len(tail_split) != TAIL_SPLIT_PARTS:
        return None
    last_word = NON_WORD_PATTERN.sub("", tail_split[1])
    if any(char.isdigit() for char in last_word):
        return None
    if not last_word or len(last_word) <= TRAILING_LAST_WORD_MAX_LETTERS:
        return tail_split[0].rstrip()
    return None


def _strip_ocr_tail_noise(line: str) -> str:
    """Срезает короткий OCR-мусор с хвоста строки.

    Применяет в цикле две стратегии: срез после последнего терминатора и срез
    одиночных коротких хвостовых токенов.
    """
    line = line.rstrip()
    while True:
        stripped = _strip_after_last_terminator(line)
        if stripped is None:
            stripped = _strip_trailing_short_word(line)
        if stripped is None:
            return line
        line = stripped


def _strip_ocr_lead_noise(line: str) -> str:
    """Срезает однобуквенный OCR-мусор в начале строки."""
    while True:
        head_split = line.lstrip().split(maxsplit=1)
        if len(head_split) < HEAD_SPLIT_PARTS:
            return line.lstrip()
        first_word = NON_WORD_PATTERN.sub("", head_split[0])
        if not first_word:
            line = head_split[1]
            continue
        if any(char.isdigit() for char in first_word):
            return line.lstrip()
        if len(first_word) <= 1:
            line = head_split[1]
            continue
        return line.lstrip()


def _join_hyphenated_lines(lines: list[str]) -> list[str]:
    """Склеивает строки, где предыдущая оканчивается на дефис, а следующая — на строчную букву."""
    if not lines:
        return lines
    result: list[str] = []
    skip_next = False
    for index, current in enumerate(lines):
        if skip_next:
            skip_next = False
            continue
        match = HYPHEN_LINE_END_PATTERN.match(current)
        if match and index + 1 < len(lines) and LOWER_LETTER_START_PATTERN.match(lines[index + 1]):
            joined = match.group(1) + lines[index + 1].lstrip()
            result.append(joined)
            skip_next = True
            continue
        result.append(current)
    return result


def _strip_control_code_prefix(line: str) -> str:
    """Убирает библиотечный шифр из начала строки, если он есть."""
    return CONTROL_CODE_PREFIX_PATTERN.sub("", line).strip()


def _contains_letters(value: str) -> bool:
    """Проверяет, есть ли в строке буквы."""
    return any(char.isalpha() for char in value)


def _letter_ratio(value: str) -> float:
    """Возвращает долю букв среди значимых символов строки."""
    significant_chars = [char for char in value if not char.isspace()]
    if not significant_chars:
        return 0.0
    letters = sum(char.isalpha() for char in significant_chars)
    return letters / len(significant_chars)


def _contains_cyrillic(value: str) -> bool:
    """Проверяет, есть ли в строке кириллица."""
    return any("а" <= char.lower() <= "я" or char.lower() == "ё" for char in value)


def _normalize_isbn(candidate: str) -> str:
    """Нормализует ISBN-кандидат до строки без дефисов и пробелов."""
    value = re.sub(r"[^0-9Xx]", "", candidate)
    if len(value) == config.ISBN13_LENGTH and value.startswith(("978", "979")):
        return value
    if len(value) == config.ISBN10_LENGTH and (value.isdigit() or (value[:-1].isdigit() and value[-1] in "Xx")):
        return value.upper()
    return ""


def extract_isbn_from_text(text: str) -> str:
    """Извлекает первый валидный ISBN из OCR-текста."""
    for match in ISBN_PATTERN.finditer(text):
        normalized = _normalize_isbn(match.group(1))
        if normalized:
            return normalized

    generic_candidates = re.findall(r"(?:97[89][\-\s]*)?(?:\d[\-\s]*){9,12}[\dXx]", text)
    for candidate in generic_candidates:
        normalized = _normalize_isbn(candidate)
        if normalized:
            return normalized
    return ""


def _looks_like_noise(line: str) -> bool:
    """Определяет, относится ли строка к шуму, а не к библиографическим данным."""
    lower = line.lower()
    if not lower:
        return True
    if lower.startswith(NOISE_PREFIXES):
        return True
    if CONTROL_CODE_PATTERN.match(line):
        return True
    if lower in {"isbn", "автор", "название"}:
        return True
    letters = sum(1 for char in line if char.isalpha())
    has_digit = any(char.isdigit() for char in line)
    return letters < NOISE_MIN_LETTERS and not has_digit


def _strip_publishing_tail(line: str) -> str:
    """Отрезает хвост с издательскими данными от строки заглавия."""
    chunks = re.split(r"\s+[—-]\s+", line)
    kept: list[str] = []
    for chunk in chunks:
        lower = chunk.lower()
        if any(marker in lower for marker in PUBLISHING_MARKERS) or YEAR_PATTERN.search(lower):
            break
        kept.append(chunk)
    if kept:
        return " — ".join(kept).strip(" .")
    return line.strip(" .")


def _looks_like_author_line(line: str) -> bool:
    """Проверяет, похожа ли строка на имя автора."""
    stripped = _strip_control_code_prefix(line)
    return (
        not any(char.isdigit() for char in stripped) and AUTHOR_MIN_WORDS <= len(stripped.split()) <= AUTHOR_MAX_LENGTH
    )


def _extract_title_candidate(line: str) -> str:
    """Очищает строку заглавия от шифра, автора и издательского хвоста."""
    cleaned = _strip_control_code_prefix(line)
    title_part = cleaned.split("/", 1)[0]
    return re.sub(r"\s+", " ", _strip_publishing_tail(title_part)).strip(" .")


def _looks_like_bibliographic_line(line: str) -> bool:
    """Определяет, похожа ли строка на библиографическое описание рядом с ISBN."""
    stripped = _strip_control_code_prefix(line)
    lower = stripped.lower()
    return "/" in stripped and (
        any(marker in lower for marker in PUBLISHING_MARKERS) or YEAR_PATTERN.search(stripped) is not None
    )


def _extract_from_bibliographic_lines(section: list[str]) -> tuple[str, str]:
    """Ищет автора и название в библиографической строке рядом с ISBN."""
    for index in range(len(section) - 1, -1, -1):
        line = section[index]
        if "/" not in line:
            continue

        bibliographic_line = next(
            (
                candidate
                for candidate in _bibliographic_candidates(section, index)
                if _looks_like_bibliographic_line(candidate)
            ),
            None,
        )
        if bibliographic_line is None:
            continue

        title = _extract_title_candidate(bibliographic_line)
        if not title:
            continue

        for candidate in reversed(section[max(0, index - 3) : index]):
            normalized_candidate = _strip_control_code_prefix(candidate).strip(" .")
            if _looks_like_author_line(normalized_candidate):
                return normalized_candidate, title
        return "", title
    return "", ""


def _bibliographic_candidates(section: list[str], index: int) -> list[str]:
    """Возвращает варианты строк для проверки на библиографическое описание."""
    candidates = [section[index]]
    if index + 1 < len(section):
        candidates.append(" ".join(section[index : index + 2]))
        if index + 2 < len(section):
            candidates.append(" ".join(section[index : index + 3]))
    return candidates


def _collect_meaningful_lines(raw_text: str) -> tuple[list[str], list[str]]:
    """Возвращает значимые строки и их подмножество до строки с ISBN."""
    normalized = [_normalize_line(line) for line in raw_text.splitlines()]
    non_noise = [line for line in normalized if line and not _looks_like_noise(line)]
    cleaned = [_strip_ocr_tail_noise(_strip_ocr_lead_noise(line)) for line in non_noise]
    joined = _join_hyphenated_lines([line for line in cleaned if line])
    meaningful_lines = [line for line in joined if not _looks_like_noise(line)]
    lines_before_isbn: list[str] = []
    for line in meaningful_lines:
        if "isbn" in line.lower():
            break
        lines_before_isbn.append(line)
    return meaningful_lines, lines_before_isbn


def _extract_author_and_title(section: list[str]) -> tuple[str, str]:
    """Пытается извлечь автора и название из верхнего блока OCR-строк."""
    bibliographic_author, bibliographic_title = _extract_from_bibliographic_lines(section)
    if bibliographic_title:
        return bibliographic_author, bibliographic_title

    author = ""
    title = ""

    for index, line in enumerate(section):
        if not _looks_like_author_line(line):
            continue
        author = _strip_control_code_prefix(line).strip(" .")
        tail_lines = [_strip_control_code_prefix(item) for item in section[index + 1 : index + 4]]
        if tail_lines:
            title = _extract_title_candidate(" ".join(tail_lines))
        break

    if not title:
        title_candidates = [
            _extract_title_candidate(line) for line in section if _strip_control_code_prefix(line).strip(" .") != author
        ]
        title_candidates = [line for line in title_candidates if line]
        if title_candidates:
            title = title_candidates[0]
    return author, re.sub(r"\s+", " ", title).strip(" .")


def _is_low_quality_author(author: str) -> bool:
    """Отбрасывает явный OCR-мусор в поле автора."""
    lower = author.lower()
    if not author or not _contains_letters(author):
        return True
    if "_" in author or " or " in lower:
        return True
    return _letter_ratio(author) < AUTHOR_MIN_LETTER_RATIO


def _is_low_quality_title(title: str) -> bool:
    """Отбрасывает явный OCR-мусор в поле названия."""
    lower = title.lower()
    if not title or not _contains_letters(title):
        return True
    if "_" in title or any(marker in lower for marker in ("isbn", "удк", "ббк")):
        return True
    return _letter_ratio(title) < TITLE_MIN_LETTER_RATIO


def _sanitize_parsed_title_page(parsed: ParsedTitlePage) -> ParsedTitlePage:
    """Очищает распознанные поля от низкокачественного OCR-мусора."""
    author = "" if _is_low_quality_author(parsed.author) else parsed.author
    title = "" if _is_low_quality_title(parsed.title) else parsed.title
    if author == parsed.author and title == parsed.title:
        return parsed
    return ParsedTitlePage(isbn=parsed.isbn, author=author, title=title, raw_text=parsed.raw_text)


def _trailing_fragment_penalty(text: str) -> int:
    """Штраф за хвостовой OCR-фрагмент: короткое последнее слово, начинающееся со строчной буквы."""
    parts = text.rsplit(maxsplit=1)
    if len(parts) < TAIL_SPLIT_PARTS:
        return 0
    last_word = NON_WORD_PATTERN.sub("", parts[1])
    if not last_word:
        return 0
    if any(char.isdigit() for char in last_word):
        return 0
    if len(last_word) <= TRAILING_FRAGMENT_MAX_LETTERS and last_word[0].islower():
        return TRAILING_FRAGMENT_PENALTY
    return 0


def _score_parsed_title_page(parsed: ParsedTitlePage) -> int:
    """Оценивает качество распознанного кандидата для выбора лучшего OCR-прохода."""
    score = 0
    if parsed.isbn:
        score += 10
    if parsed.author:
        score += 8
        if _contains_cyrillic(parsed.author):
            score += 2
        if SCORING_AUTHOR_MIN_WORDS <= len(parsed.author.split()) <= SCORING_AUTHOR_MAX_WORDS:
            score += 1
        score -= _trailing_fragment_penalty(parsed.author)
    if parsed.title:
        score += 8
        if _contains_cyrillic(parsed.title):
            score += 2
        if SCORING_TITLE_MIN_LENGTH <= len(parsed.title) <= SCORING_TITLE_MAX_LENGTH:
            score += 2
        score -= _trailing_fragment_penalty(parsed.title)
    return score


def _select_best_parsed_title_page(text_candidates: list[str]) -> ParsedTitlePage | None:
    """Выбирает лучший распознанный результат из нескольких OCR-кандидатов."""
    best_parsed: ParsedTitlePage | None = None
    best_score = -1
    for candidate in text_candidates:
        parsed = parse_title_page_text(candidate)
        if parsed is None:
            continue
        sanitized = _sanitize_parsed_title_page(parsed)
        score = _score_parsed_title_page(sanitized)
        if score > best_score:
            best_parsed = sanitized
            best_score = score
    return best_parsed


def parse_title_page_text(text: str) -> ParsedTitlePage | None:
    """Пытается извлечь ISBN, автора и название из OCR-текста."""
    raw_text = text.strip()
    if not raw_text:
        return None

    isbn = extract_isbn_from_text(raw_text)
    meaningful_lines, lines_before_isbn = _collect_meaningful_lines(raw_text)
    if not meaningful_lines and not isbn:
        return None

    section = lines_before_isbn or meaningful_lines[:6]
    author, title = _extract_author_and_title(section)
    author = re.sub(r"\s+", " ", author).strip(" .")

    if not any((isbn, author, title)):
        return None
    return _sanitize_parsed_title_page(ParsedTitlePage(isbn=isbn, author=author, title=title, raw_text=raw_text))


def _open_image(image_bytes: bytes) -> Image.Image | None:
    """Открывает изображение для OCR."""
    try:
        return Image.open(BytesIO(image_bytes))
    except (OSError, UnidentifiedImageError):
        logger.warning("Не удалось открыть изображение для OCR титульного листа (%d байт)", len(image_bytes))
        return None


def _image_to_png_bytes(image: Image.Image) -> bytes:
    """Сохраняет PIL-изображение в PNG-байты."""
    buffer = BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def _otsu_threshold(image: Image.Image) -> int:
    """Считает оптимальный бинарный порог по гистограмме (метод Оцу)."""
    histogram = image.histogram()[:256]
    total = sum(histogram)
    if total == 0:
        return OCR_FALLBACK_THRESHOLD
    sum_total = sum(intensity * histogram[intensity] for intensity in range(256))
    sum_b = 0.0
    weight_b = 0
    max_variance = -1.0
    threshold = OCR_FALLBACK_THRESHOLD
    for intensity in range(256):
        weight_b += histogram[intensity]
        if weight_b == 0:
            continue
        weight_f = total - weight_b
        if weight_f == 0:
            break
        sum_b += intensity * histogram[intensity]
        mean_b = sum_b / weight_b
        mean_f = (sum_total - sum_b) / weight_f
        between = weight_b * weight_f * (mean_b - mean_f) ** 2
        if between > max_variance:
            max_variance = between
            threshold = intensity
    return threshold


def _scaled_to_target(image: Image.Image) -> Image.Image:
    """Приводит изображение к целевому максимальному ребру для OCR."""
    width, height = image.size
    longest_edge = max(width, height)
    if longest_edge == 0:
        return image
    scale = OCR_TARGET_MAX_EDGE / longest_edge
    if OCR_SCALE_NOOP_LOWER < scale < OCR_SCALE_NOOP_UPPER:
        return image
    new_size = (max(1, round(width * scale)), max(1, round(height * scale)))
    return image.resize(new_size, Image.Resampling.LANCZOS)


def _binarize(image: Image.Image, threshold: int) -> Image.Image:
    """Бинаризует grayscale-изображение по порогу."""
    return image.point(lambda pixel: 255 if pixel > threshold else 0)


def _preprocess_image_variants(image_bytes: bytes) -> list[bytes]:
    """Готовит несколько вариантов изображения для OCR."""
    image = _open_image(image_bytes)
    if image is None:
        return []

    grayscale = ImageOps.grayscale(image)
    contrasted = ImageOps.autocontrast(grayscale, cutoff=1)
    base = _scaled_to_target(contrasted)
    sharpened = base.filter(ImageFilter.UnsharpMask(radius=1.5, percent=150, threshold=3))
    denoised = base.filter(ImageFilter.MedianFilter(size=3))

    otsu_threshold_value = _otsu_threshold(base)
    otsu = _binarize(sharpened, otsu_threshold_value)
    fallback = _binarize(base, OCR_FALLBACK_THRESHOLD)
    denoised_otsu = _binarize(denoised, _otsu_threshold(denoised))

    variants_with_full_page: list[Image.Image] = [base, sharpened, otsu, fallback, denoised_otsu]
    crop_variants: list[Image.Image] = []
    for crop_top_ratio in OCR_BOTTOM_CROPS:
        crop_top = int(base.height * crop_top_ratio)
        cropped = sharpened.crop((0, crop_top, sharpened.width, sharpened.height))
        crop_variants.append(_binarize(cropped, _otsu_threshold(cropped)))

    variants = [_image_to_png_bytes(image_variant) for image_variant in [*variants_with_full_page, *crop_variants]]
    unique_variants: list[bytes] = []
    for variant in variants:
        if variant not in unique_variants:
            unique_variants.append(variant)
    return unique_variants


def _run_tesseract(image_bytes: bytes, *, tesseract_path: str, psm: str) -> str | None:
    """Запускает Tesseract для одного подготовленного варианта изображения."""
    with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as temp_file:
        temp_file.write(image_bytes)
        temp_path = Path(temp_file.name)

    try:
        completed = subprocess.run(  # noqa: S603
            [
                tesseract_path,
                str(temp_path),
                "stdout",
                "-l",
                "rus+eng",
                "--oem",
                OCR_TESSERACT_OEM,
                "--dpi",
                OCR_TESSERACT_DPI,
                "--psm",
                psm,
            ],
            check=False,
            capture_output=True,
            text=True,
        )
    except FileNotFoundError:
        logger.warning("tesseract не установлен, OCR оборота титульного листа недоступен")
        return None
    finally:
        temp_path.unlink(missing_ok=True)

    if completed.returncode != 0:
        return None

    text = completed.stdout.strip()
    return text or None


def _extract_text_candidates_from_title_page(image_bytes: bytes) -> list[str]:
    """Запускает OCR в нескольких режимах и возвращает уникальные текстовые кандидаты."""
    prepared_variants = _preprocess_image_variants(image_bytes)
    if not prepared_variants:
        return []

    tesseract_path = shutil.which("tesseract")
    if tesseract_path is None:
        logger.warning("tesseract не установлен, OCR оборота титульного листа недоступен")
        return []

    candidates: list[str] = []
    for prepared in prepared_variants:
        for psm in OCR_PSMS:
            text = _run_tesseract(prepared, tesseract_path=tesseract_path, psm=psm)
            if text and text not in candidates:
                candidates.append(text)
    return candidates


def extract_text_from_title_page(image_bytes: bytes) -> str | None:
    """Запускает системный Tesseract и возвращает OCR-текст страницы."""
    text_candidates = _extract_text_candidates_from_title_page(image_bytes)
    if not text_candidates:
        return None

    best_parsed = _select_best_parsed_title_page(text_candidates)
    if best_parsed is not None:
        return best_parsed.raw_text
    return text_candidates[0]


def parse_title_page_image(image_bytes: bytes) -> ParsedTitlePage | None:
    """Выполняет OCR изображения и разбирает распознанный текст."""
    return _select_best_parsed_title_page(_extract_text_candidates_from_title_page(image_bytes))
