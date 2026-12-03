"""Application factory — creates and returns the main window."""

from __future__ import annotations

from bde_xbrl_editor.ui.main_window import MainWindow
from bde_xbrl_editor.ui.widgets.loader_settings_dialog import initialize_cache_directories


def create_app() -> MainWindow:
    """Create and return the application main window."""
    initialize_cache_directories()
    return MainWindow()
