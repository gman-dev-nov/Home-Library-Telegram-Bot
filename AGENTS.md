# AGENTS.md
## Project Summary
This repository contains a Home Library application with a Telegram interface.

- `home_library/interfaces/telegram/handlers/` contains the Telegram handlers split into `main.py`, `commands.py`, `callbacks.py`, and `access.py`.
- `home_library/storage/sqlite.py` contains SQLite access helpers.
- `home_library/providers/` contains ISBN/provider lookups.
- `home_library/services/stats.py` contains the current application-level service.
- `init_db.py` creates `library.db` from `example_library.xlsx`.
- `tests/` contains the pytest suite split by module.
- `MEMORY.md` keeps a short project memory with current architectural decisions.
- `example_library.xlsx` is committed demo raw source data.
- `library.db` is local generated state and must not be committed.

The bot uses `python-telegram-bot`, SQLite, barcode decoding, and async HTTP lookups.

## External Agent Rules
Checked for extra agent rule files:

- `.cursor/rules/` - not present
- `.cursorrules` - not present
- `.github/copilot-instructions.md` - not present

There are no additional Cursor or Copilot instructions to merge.

## Setup And Run
Preferred setup:

```bash
python3 -m venv venv
source venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements-dev.txt
```

Initialize the local DB:
```bash
python init_db.py
```
Run the bot:
```bash
export LIBRARY_BOT_TOKEN="<token>"
export LIBRARY_BOT_ADMIN_USERNAME="<admin username>"
python -m home_library
```

Optional Yandex provider via Playwright (для ISBN, не находящихся в основных каталогах):
```bash
python -m pip install -r requirements-dev.txt   # включает playwright, playwright-stealth
playwright install chromium
export YANDEX_ENABLED=1
```
Без `YANDEX_ENABLED` провайдер Yandex мгновенно возвращает `None` и не замедляет гонку.

Каталог РГБ (search.rsl.ru) опрашивается первым в основной гонке и
включён по умолчанию. Чтобы выключить (например, на нестабильной сети):

```bash
export RSL_RKP_ENABLED=0
```

С `RSL_RKP_ENABLED=0` провайдер не делает ни одного сетевого вызова.

Notes:

- If `venv/` is absent, create it instead of assuming it exists.
- `python -m home_library` will also create `library.db` from `example_library.xlsx` when needed.
- `LIBRARY_BOT_TOKEN` is required for startup and can be provided via environment variable or `.env` in the project root.
- On the very first startup, `LIBRARY_BOT_ADMIN_USERNAME` or `LIBRARY_BOT_ADMIN_TELEGRAM_USER_ID` (numeric Telegram user ID) is required. The first Telegram message to the bot must come from that account so the bot can persist the admin `telegram_user_id` into `users.db`.

## Build / Lint / Test
There is no build system in this repo.
Treat it as a small interpreted Python app.
Syntax / smoke checks:
```bash
python -m py_compile init_db.py home_library/*.py home_library/**/*.py tests/*.py
python -m compileall init_db.py home_library tests
```
Configured static checks:
```bash
python -m ruff check .
python -m ruff format --check .
python -m mypy
```
Run the full test suite:
```bash
python -m pytest tests -v
python -m pytest tests -q
```
Run a single test class:
```bash
python -m pytest tests/test_home_library_db.py::TestUsers -v
```
Run a single test function:
```bash
python -m pytest tests/test_home_library_db.py::TestUsers::test_add_user_creates_new_user -v
```
Run a single async test:
```bash
python -m pytest tests/test_home_library_providers.py::TestFetchFromGoogleBooks::test_success -v
```
Run by keyword:
```bash
python -m pytest tests -k add_user -v
```
Recommended targeting:

- DB helper changes: `TestUsers`, `TestBooks`, `TestExistingBook`, `TestUpdateBookField`
- Search changes: `TestSearchBooks`
- Formatting changes: `test_format_book_minimal`, `test_format_book_full`, `test_edit_keyboard_returns_markup`
- Provider lookup changes: async fetch tests
- Broad handler changes: full suite

## Runtime And Data Rules
- Activate `venv` before Python commands when it exists.
- Main data files are `example_library.xlsx`, `library.db`, and `users.db`.
- `init_db.py` overwrites only `library.db` from the current `example_library.xlsx`.
- Main tables are `books`, `users`, and `user_book_data`.
- Do not commit `.env`, `library.db`, `users.db`, `venv/`, `*.log`, `stdout.txt`, or `stderr.txt`.

## Architecture Notes
- Startup happens in `main()` in `home_library/interfaces/telegram/handlers/main.py`.
- `home_library/interfaces/telegram/app.py` was removed; import `main` from `handlers.py` directly.
- The bot uses `run_polling()` rather than webhooks.
- User-visible rich text uses `parse_mode="HTML"`.
- New Telegram commands must be registered in `main()`.
- Access is always whitelist-only; there is no public/open mode.
- `library.db` stores only catalog data; Telegram admin state, whitelist entries, and pending access links live in `users.db`.
- The first startup is blocked unless `LIBRARY_BOT_ADMIN_USERNAME` or `LIBRARY_BOT_ADMIN_TELEGRAM_USER_ID` is configured, or an admin `telegram_user_id` is already stored in `users.db`.
- Any whitelisted Telegram member may edit status/rating/comment fields for other library members by design; the bot now asks explicitly which library member to update.
- Search uses SQLite `LIKE` over `LOWER(title)` and `LOWER(author)`.
- Search results are capped at 15 rows.
- Shared book fields and per-user book fields are stored separately.

## Code Style
Follow the existing style in `home_library/` and `tests/`. Prefer the smallest correct change.
### Imports
- Group imports as standard library, third-party, then local modules.
- Keep imports at module top level unless a local import is justified.
- Do not use wildcard imports.
### Formatting
- Use 4-space indentation.
- Prefer double quotes.
- Keep code Black-compatible even though Black is not configured.
- Keep multi-line SQL in triple-quoted strings.
- Avoid reformatting unrelated code.
- Пиши docstring'и в Google-style, но текст описания держи на русском.
### Types
- Add type hints for new functions.
- For internal structured data, prefer `dataclass` models over `TypedDict` unless the module already standardizes on Pydantic.
- For structured data from external sources such as APIs or files, prefer `pydantic.BaseModel`.
- Existing DB record models in `home_library/domain/models.py` use Pydantic; keep new mapping in that area consistent with `model_validate(...)`.
- Use `Self` in class constructors/helpers when it improves clarity.
- Use existing Telegram types like `Update` and `ContextTypes.DEFAULT_TYPE` when relevant.
- Avoid adding heavy typing abstractions.
### Naming
- Use `snake_case` for functions and variables.
- Use `UPPER_CASE` for constants.
- Keep handler names descriptive, e.g. `handle_photo`, `search_command`.
- Keep pytest naming as `Test...` classes and `test_...` methods.
### Database Access
- Reuse `get_conn()` for SQLite access.
- Let `get_conn()` own `row_factory` setup.
- Close connections explicitly when the helper owns the connection.
- Commit after writes.
- Only update fields that are whitelisted as editable.
### Error Handling
- Validate input early and return fast.
- Raise `ValueError` for invalid internal API usage.
- For network/provider failures, catch exceptions, log a warning, and return `None`.
- In Telegram handlers, prefer user-friendly replies over uncaught failures.
### HTML And Output
- Escape user- or provider-controlled text before inserting it into HTML replies.
- Reuse `escape()` for HTML output.
- Keep user-facing text in Russian unless the surrounding feature already uses another language.
- Preserve the current emoji-heavy output style unless asked to change it.
### Async And Tests
- Keep Telegram handlers async.
- Await Telegram API methods and async HTTP calls directly.
- Put new tests in the matching file under `tests/` unless the user asks for reorganization.
- Use `monkeypatch` for path/dependency overrides and `httpx.MockTransport` for HTTP tests.
- Prefer targeted tests for changed behavior over speculative broad coverage.
- For new features, follow test-first: write or update tests before implementing the code.

## Change Guidance For Agents
- Make the smallest correct change; avoid unnecessary refactors.
- Preserve public bot behavior unless the task explicitly changes it.
- If you add a command, register it in `main()`.
- If you change search, formatting, user data, or ISBN lookup logic, run the relevant tests.
- Before each push, актуализируй `tests/`, `README.md`, `AGENTS.md` и `MEMORY.md` под текущее состояние проекта.
- Before each push, запускай тесты и все настроенные проверки: `pytest`, `ruff check`, `ruff format`, `mypy`; если в репозитории появится formatter, прогоняй и его тоже.
