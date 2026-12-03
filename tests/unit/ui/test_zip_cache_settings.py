from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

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


def test_saving_zip_mode_triggers_background_bootstrap(qtbot, tmp_path, monkeypatch):
    from bde_xbrl_editor.taxonomy_catalog.package_sync import PackageSyncResult
    from bde_xbrl_editor.ui import loading, main_window

    monkeypatch.setattr(settings_ui, "_SETTINGS_FILE", tmp_path / "settings.json")
    monkeypatch.setenv("BDE_XBRL_ZIP_CACHE_DIR", str(tmp_path))
    monkeypatch.setattr(main_window, "load_loader_page_mode", lambda: "classic")
    called = []

    def sync(*, should_cancel):
        assert not should_cancel()
        called.append(True)
        (tmp_path / "es-bde.zip").touch()
        (tmp_path / "es-bde-aux.zip").touch()
        (tmp_path / "eu-eurofiling.zip").touch()
        return PackageSyncResult(installed=("es-bde.zip", "es-bde-aux.zip", "eu-eurofiling.zip"))

    monkeypatch.setattr(loading, "sync_missing_packages", sync)
    window = main_window.MainWindow()
    qtbot.addWidget(window)

    def save_mode(mode):
        def choose_mode():
            dialog = QApplication.activeModalWidget()
            dialog._cache_mode.setCurrentIndex(dialog._cache_mode.findData(mode))
            dialog._on_accept()

        QTimer.singleShot(0, choose_mode)
        window._on_display_settings()

    save_mode("folders")
    assert not called
    save_mode("zip")
    qtbot.waitUntil(lambda: window._package_install_thread is None)
    assert called == [True]
    assert "Paquetes del BdE descargados" == window._package_install_status.text()
    assert settings_ui.load_saved_settings().cache_mode == "zip"
    save_mode("zip")
    assert window._package_install_thread is None
    assert called == [True]
