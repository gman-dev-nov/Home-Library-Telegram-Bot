"""Tests for project config."""

import importlib

import dotenv

from home_library import config
from home_library.config import BookEditableField, UserEditableField


def test_config_paths_and_limits() -> None:
    """Checks basic config invariants."""
    assert config.DB_PATH.name == "library.db"
    assert config.USERS_DB_PATH.name == "users.db"
    assert config.EXAMPLE_XLSX_PATH.name == "example_library.xlsx"
    assert config.SEARCH_LIMIT > 0


def test_admin_username_is_normalized(monkeypatch) -> None:
    """Checks admin username is normalized from env."""
    monkeypatch.setenv("LIBRARY_BOT_ADMIN_USERNAME", " @Owner ")

    reloaded_config = importlib.reload(config)

    assert reloaded_config.ADMIN_USERNAME == "owner"


def test_editable_field_enums_present() -> None:
    """Checks key editable fields remain configured as Enum members."""
    assert BookEditableField.from_field_name("location") is not None
    assert UserEditableField.from_field_name("status") is not None


def test_book_editable_field_has_label_and_sql() -> None:
    """Checks BookEditableField members have required attributes."""
    field = BookEditableField.location
    assert field.field_name == "location"
    assert field.label == "Где книга"
    assert "UPDATE" in field.update_sql


def test_user_editable_field_has_label_and_sql() -> None:
    """Checks UserEditableField members have required attributes."""
    field = UserEditableField.status
    assert field.field_name == "status"
    assert field.label == "Статус"
    assert "INSERT" in field.upsert_sql


def test_admin_telegram_user_id_parsed(monkeypatch) -> None:
    """Checks ADMIN_TELEGRAM_USER_ID is parsed from env as int."""
    expected_id = 123456789
    monkeypatch.setenv("LIBRARY_BOT_ADMIN_TELEGRAM_USER_ID", str(expected_id))
    reloaded_config = importlib.reload(config)
    assert reloaded_config.ADMIN_TELEGRAM_USER_ID == expected_id


def test_admin_telegram_user_id_empty(monkeypatch) -> None:
    """Checks ADMIN_TELEGRAM_USER_ID is None when not set."""
    monkeypatch.setenv("LIBRARY_BOT_ADMIN_TELEGRAM_USER_ID", "")
    reloaded_config = importlib.reload(config)
    assert reloaded_config.ADMIN_TELEGRAM_USER_ID is None


def test_config_loads_dotenv_from_project_root(monkeypatch) -> None:
    """Checks .env is loaded from project root during config import."""
    loaded: dict[str, object] = {}

    def fake_load_dotenv(path: object, *args: object, **kwargs: object) -> bool:
        loaded["path"] = path
        return True

    monkeypatch.setattr(dotenv, "load_dotenv", fake_load_dotenv)

    reloaded_config = importlib.reload(config)

    assert loaded["path"] == reloaded_config.ENV_PATH
