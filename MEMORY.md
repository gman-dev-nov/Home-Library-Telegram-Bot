# MEMORY

## Current Shape

- Основной пакет проекта: `home_library`.
- Основной интерфейс: Telegram через `python -m home_library`.
- Старые `library/` и `bot.py` удалены, обратная совместимость сознательно не поддерживается.

## Structure

- `home_library/domain/` - модели предметной области.
- `home_library/services/` - точечные прикладные сервисы; сейчас там только `stats.py`.
- `home_library/storage/` - SQLite и Excel helpers.
- `home_library/providers/` - barcode и внешние книжные провайдеры.
- `home_library/interfaces/telegram/` - Telegram handlers, formatting, keyboards, entrypoint.
- DB record-модели в `home_library/domain/models.py` сейчас описаны через Pydantic и маппятся из `dict(row)`.

## Runtime Notes

- Рабочие БД: `library.db` для каталога и `users.db` для Telegram-доступа.
- Raw source/источник для bootstrap: `example_library.xlsx`.
- Бот сам создает `library.db` и `users.db`, если файлов нет.
- `python init_db.py` всегда пересоздает только `library.db` из текущего `example_library.xlsx`.
- `LIBRARY_BOT_TOKEN` можно задавать через переменную окружения или через `.env` в корне проекта.
- Поиск книги по ISBN идет по цепочке `RSL/RKP -> Labirint -> Piter -> Google Books -> Open Library -> Yandex (опц.) -> Playwright site search -> Flibusta OPDS (опц.) -> DuckDuckGo`. РГБ опрашивается первым: для префиксов `978-5-…` это даёт ~70% покрытия. Google Books и Open Library работают через `isbnlib.meta(isbn, "goob"/"openl")`; самописный клиент Google Books удалён. Если префикс ISBN принадлежит известному издательству с зарегистрированным провайдером в `home_library/providers/publisher_prefix.PUBLISHERS`, он встаёт в начало гонки. Flibusta включается флагом `FLIBUSTA_ENABLED=1` и используется как fallback для редких/самиздат-книг; парсит OPDS Atom feed через `defusedxml`.
- РГБ-провайдер включён по умолчанию; `RSL_RKP_ENABLED=0` мгновенно отключает его без сетевых вызовов. Для запроса нужен один bootstrap-`GET https://search.rsl.ru/` (отдаёт CSRF + cookies), затем `POST /site/ajax-search?language=ru` с `SearchFilterForm[search]=<isbn>`. Ответ — JSON с `TotalHits` и HTML-фрагментом карточек в `content`. Парсер вытаскивает `data-id` и описание ГОСТ 7.1, превращая его в `BookRecord` (title/author/publisher/topics/link).
- После основной гонки `lookup.fetch_book_by_isbn` собирает все непустые результаты и пропускает их через `_merge.merge_book_records` — в финальную карточку попадает первое непустое значение по приоритету для каждого поля. Каждой найденной карточке проставляется `confidence` через `_score.score_book_record`: верифицированные каталоги — высокий вес, SERP-fallback — средний. При `confidence < CONFIDENCE_THRESHOLD` (0.6) `_present_book_for_isbn` ставит `PendingScanDraft` вместо preview.
- Фото-кейс теперь двухшаговый: после первого фото бот не ищет сразу, а показывает `PendingScanDraft` с полями `isbn`, `author`, `title`; пользователь может поправить их вручную или прислать фото оборота титульного листа.
- OCR оборота титульного листа вынесен в `home_library/providers/title_page.py`: используется `Pillow` для препроцессинга и системный `tesseract` (`rus+eng`) для распознавания текста; дальше срабатывают простые эвристики для `ISBN`, автора и названия.
- Yandex-провайдер активируется только при `YANDEX_ENABLED=1` и установленных `playwright`+`playwright-stealth` (нужен `playwright install chromium`), иначе тихо возвращает `None`.
- Общие паттерны чистки SERP-заголовков и извлечения автора вынесены в `home_library/providers/_serp_parser.py` и переиспользуются DDG и Yandex.
- DDG-провайдер ходит через библиотеку `ddgs` (форк `duckduckgo-search`); ручной HTML-парсинг и регексы заменены на `DDGS().text(...)`. Сигнатура `fetch_from_ddg(isbn, client)` сохранена ради совместимости с `lookup` и `callbacks`, но `client` фактически игнорируется.
- Если ни один провайдер не нашёл книгу, бот сохраняет `PendingIsbnHint` в `user_data["pending_isbn_hint"]`, просит подсказку у пользователя и повторяет поиск через `fetch_from_ddg_with_context` (DDG с `q = "{isbn} {hint}"`). `/cancel` сбрасывает ожидание подсказки.
- Бот умеет экспортировать каталог через `/export` в `json`, `xlsx`, `csv`, `yaml` и `db`; без аргумента показывает inline-кнопки выбора формата, но сам экспорт доступен только админу и не включает `users.db`.
- `/addmanually` запускает пошаговый ручной ввод книги без OCR и lookup-провайдеров: title (обязателен) → author (обязателен) → publisher → topics → isbn (опц., `-` пропускает поле). Состояние живёт в `user_data["pending_manual_book"]` (`PendingManualBook`); `/cancel` сбрасывает его. Команда отказывается стартовать поверх активного scan-draft, чтобы не путать состояния.
- У бота есть access control через `/add_access_to_library`: бот всегда работает только по whitelist.
- Самый первый запуск требует `LIBRARY_BOT_ADMIN_USERNAME=<username>` или `LIBRARY_BOT_ADMIN_TELEGRAM_USER_ID=<числовой id>`; первым в бота должен написать именно этот Telegram-аккаунт, после чего его `telegram_user_id` фиксируется в `users.db` как админский.
- После фиксации admin `telegram_user_id` обычные перезапуски уже не зависят от этих переменных; они снова нужны только для recovery/bootstrap после потери `users.db`.
- Telegram whitelist живёт отдельно от пользователей библиотеки: `users.db` хранит только admin state, допущенные Telegram-аккаунты и pending-доступы.
- Выдача Telegram-доступа двухшаговая: админ вводит `@username`, затем бот ждёт первое сообщение от этого username и сохраняет `telegram_user_id` в `users.db`.
- При редактировании статуса, оценки или комментария бот сначала спрашивает, за какого пользователя библиотеки сохранить изменение.
- `/remove_access_to_library` удаляет выбранный Telegram-доступ и по желанию может сразу удалить выбранного пользователя библиотеки вместе со всеми его данными.
- Мягкая миграция для старых локальных `library.db` не поддерживается; актуальная схема ожидается сразу из `init_db.py` или из свежей тестовой БД.
- Конфигурация editable fields в `home_library/config.py` упрощена: enum members в lowercase, `field_name` берётся из `self.name`, метаданные сведены к `EditableFieldMeta`, SQL-шаблоны собираются из enum member name.

## Testing Notes

- Запускать Python-команды через `venv/bin/python`, если `venv/` существует.
- Для локальной разработки ставить зависимости через `requirements-dev.txt`.
- Основной прогон: `venv/bin/python -m pytest tests -q`.
- В GitHub Actions настроен базовый `CI`: `ruff check`, `mypy`, `pytest` с coverage upload в Codecov; `push` ограничен ветками `main` и `develop`.
- Для тестов SQLite путь к БД подменяется через `monkeypatch` в `tests/conftest.py`.
- Для новых фич придерживаться test-first подхода: сначала тесты, потом реализация.

## Git Workflow Notes

- Большие наборы изменений сначала раскладывать по отдельным тематическим веткам, а не копить в одной длинной feature-ветке.
- По возможности держать одну пользовательскую или техническую задачу в одной ветке и в одном PR.
- Коммиты делать атомарными: один логический шаг, в идеале одно изменение в одном файле или в тесно связанном наборе файлов.
- Формат commit message: `feature(<area>): <короткое описание>`, `fix(<area>): <короткое описание>`, `refactor(<area>): <короткое описание>`.
- В body коммита и описании PR писать понятное человеку объяснение: что изменилось, какую проблему это решает и зачем выбран именно такой вариант.
- Если новая ветка зависит от другой тематической ветки, явно сохранять эту зависимость в базе ветки, а не прятать ее в конфликтах при переносе.

## Pending Architectural Work

- Хэндлеры разбиты на `commands.py`, `callbacks.py`, `access.py`, `_helpers.py` и `main.py`.
- Если снова выносить use cases, делать это только когда появится реальная логика, а не re-export слои.
