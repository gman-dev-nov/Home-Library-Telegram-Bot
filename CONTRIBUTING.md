# Как внести вклад

Спасибо за интерес к проекту! Здесь описано, как начать разработку и отправить изменения.

## Подготовка окружения

```bash
git clone https://github.com/gmanru/home-library-telegram-bot.git
cd home-library-telegram-bot
python3 -m venv venv
source venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements-dev.txt
```

Подробнее о запуске бота и настройке `.env` — в [README](README.md).

## Стиль кода

- 4 пробела для отступов, двойные кавычки.
- `snake_case` для функций и переменных, `UPPER_CASE` для констант.
- Типовые аннотации для новых функций.
- Docstring'и в Google-style, текст на русском.
- Пользовательский текст бота — на русском, с эмодзи в стиле существующих сообщений.

Детальные правила описаны в [AGENTS.md](AGENTS.md) (раздел Code Style).

## Проверки

Перед отправкой PR убедитесь, что все проверки проходят:

```bash
python -m ruff check .
python -m ruff format --check .
python -m mypy
python -m pytest tests -q
```

Те же проверки автоматически запускаются в CI.

## Тесты

- Придерживайтесь test-first подхода: сначала тесты, потом реализация.
- Новые тесты размещайте в соответствующем файле в `tests/`.
- Используйте `monkeypatch` для подмены зависимостей и `httpx.MockTransport` для HTTP.
- Запуск конкретного теста: `python -m pytest tests/test_file.py::TestClass::test_method -v`.

## Процесс PR

1. Создайте ветку от `developer` с понятным названием.
2. Делайте минимальные, сфокусированные изменения — один PR на одну задачу.
3. Опишите в PR, что и зачем меняется.
4. Убедитесь, что CI проходит.

## Чего не стоит делать

- Не коммитьте `.env`, `*.db`, `users.db`, `venv/` и прочие файлы из `.gitignore`.
- Не ломайте обратную совместимость бота без обсуждения в issue.
- Не добавляйте зависимости без необходимости — обсудите в issue заранее.
- Не рефакторьте код, не связанный с вашим изменением.
