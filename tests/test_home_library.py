"""Tests for the Home Library package structure."""

import importlib

import home_library.__main__ as home_library_main
from home_library.interfaces.telegram import handlers as telegram_handlers


def test_package_entrypoint_uses_telegram_app() -> None:
    """Ensures package entrypoint targets the Telegram app."""
    assert home_library_main.main is telegram_handlers.main


def test_all_modules_importable() -> None:
    """Smoke test: all application modules import without error."""
    modules = [
        "home_library.config",
        "home_library.domain.models",
        "home_library.domain.access_models",
        "home_library.providers.barcode",
        "home_library.providers.google_books",
        "home_library.providers.labirint",
        "home_library.providers.piter",
        "home_library.providers.ddg",
        "home_library.providers.lookup",
        "home_library.services.stats",
        "home_library.services.export",
        "home_library.storage.sqlite",
        "home_library.storage.users_sqlite",
        "home_library.storage.schema",
        "home_library.storage.users_schema",
        "home_library.interfaces.telegram.formatters",
        "home_library.interfaces.telegram.keyboards",
        "home_library.interfaces.telegram.handlers.main",
        "home_library.interfaces.telegram.handlers.commands",
        "home_library.interfaces.telegram.handlers.callbacks",
        "home_library.interfaces.telegram.handlers.access",
    ]
    for module_name in modules:
        importlib.import_module(module_name)
