"""Telegram handlers package for Home Library."""

# Sub-modules (exposed for targeted monkeypatching in tests)
# Re-export commonly patched dependencies for test monkeypatching compatibility
from home_library import config
from home_library.interfaces.telegram.handlers import _helpers, access, callbacks, commands, main

# Re-export constants and types from _helpers
from home_library.interfaces.telegram.handlers._helpers import (
    BOT_COMMANDS,
    CommandRegistrar,
    PostInitApplication,
    ReplyDocumentTarget,
)

# Re-export access control helpers used in tests
from home_library.interfaces.telegram.handlers.access import (
    _build_access_keyboard,
    _ensure_access,
    _ensure_admin,
    _is_configured_admin_user,
    _render_access_summary,
)

# Re-export public callback handlers
from home_library.interfaces.telegram.handlers.callbacks import (
    handle_access_callback,
    handle_add_book_callback,
    handle_edit_callback,
    handle_export_callback,
    handle_photo,
    handle_remove_access_callback,
    handle_scan_draft_callback,
    handle_set_callback,
)

# Re-export public command handlers
from home_library.interfaces.telegram.handlers.commands import (
    add_access_to_library_command,
    add_library_member_command,
    add_manually_command,
    cancel_command,
    do_search,
    export_command,
    handle_edit_text,
    remove_access_to_library_command,
    search_command,
    start,
    stats,
    text_search,
    users_command,
)

# Re-export public entry point helpers
from home_library.interfaces.telegram.handlers.main import (
    log_unhandled_error,
    post_init,
)
from home_library.storage.sqlite import ensure_working_db, search_books
from home_library.storage.users_sqlite import ensure_users_db

__all__ = [
    "BOT_COMMANDS",
    "CommandRegistrar",
    "PostInitApplication",
    "ReplyDocumentTarget",
    "_build_access_keyboard",
    "_ensure_access",
    "_ensure_admin",
    "_helpers",
    "_is_configured_admin_user",
    "_render_access_summary",
    "access",
    "add_access_to_library_command",
    "add_library_member_command",
    "add_manually_command",
    "callbacks",
    "cancel_command",
    "commands",
    "config",
    "do_search",
    "ensure_users_db",
    "ensure_working_db",
    "export_command",
    "handle_access_callback",
    "handle_add_book_callback",
    "handle_edit_callback",
    "handle_edit_text",
    "handle_export_callback",
    "handle_photo",
    "handle_remove_access_callback",
    "handle_scan_draft_callback",
    "handle_set_callback",
    "log_unhandled_error",
    "main",
    "post_init",
    "remove_access_to_library_command",
    "search_books",
    "search_command",
    "start",
    "stats",
    "text_search",
    "users_command",
]
