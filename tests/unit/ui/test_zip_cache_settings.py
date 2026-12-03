from __future__ import annotations

from pathlib import Path

from bde_xbrl_editor.taxonomy import LoaderSettings
from bde_xbrl_editor.ui.widgets import loader_settings_dialog as settings_ui


def test_cache_mode_switch_preserves_both_mapping_types(qtbot, tmp_path, monkeypatch):
    monkeypatch.setattr(settings_ui, "_SETTINGS_FILE", tmp_path / "settings.json")
    assert settings_ui.load_saved_settings().cache_mode == "folders"
    mappings = {"http://a.example/": Path("/mirror"), "https://b.example/": Path("/taxonomy.zip")}
    dialog = settings_ui.LoaderSettingsDialog(LoaderSettings(local_catalog=mappings))
    qtbot.addWidget(dialog)
    dialog._cache_mode.setCurrentIndex(dialog._cache_mode.findData("zip"))
    settings_ui.save_settings(dialog.get_settings())
    assert settings_ui.load_saved_settings() == LoaderSettings(local_catalog=mappings, cache_mode="zip")
    dialog._cache_mode.setCurrentIndex(dialog._cache_mode.findData("folders"))
    settings_ui.save_settings(dialog.get_settings())
    assert settings_ui.load_saved_settings() == LoaderSettings(local_catalog=mappings)
