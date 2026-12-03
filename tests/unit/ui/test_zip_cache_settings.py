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
    import threading

    from bde_xbrl_editor.taxonomy_catalog.package_sync import PackageSyncResult
    from bde_xbrl_editor.ui import loading, main_window

    monkeypatch.setattr(settings_ui, "_SETTINGS_FILE", tmp_path / "settings.json")
    monkeypatch.setenv("BDE_XBRL_ZIP_CACHE_DIR", str(tmp_path))
    monkeypatch.setattr(main_window, "load_loader_page_mode", lambda: "classic")
    called = []
    start_preparation = threading.Event()
    finish_preparation = threading.Event()

    def sync(*, should_cancel, report):
        assert not should_cancel()
        if (tmp_path / "es-bde.zip").is_file():
            return PackageSyncResult()
        called.append(True)
        report("Descargando del BdE: es-bde.zip…")
        assert start_preparation.wait(timeout=3)
        report("Preparando índice de caché: es-bde.zip…")
        assert finish_preparation.wait(timeout=3)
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
    try:
        qtbot.waitUntil(lambda: "Descargando" in window._package_install_status.text())
        start_preparation.set()
        qtbot.waitUntil(lambda: "Preparando índice" in window._package_install_status.text())
    finally:
        start_preparation.set()
        finish_preparation.set()
    qtbot.waitUntil(lambda: window._package_install_thread is None)
    assert called == [True]
    assert window._package_install_status.text() == "Caché comprimida lista"
    assert settings_ui.load_saved_settings().cache_mode == "zip"
    save_mode("zip")
    qtbot.waitUntil(lambda: window._package_install_thread is None)
    assert called == [True]


def test_cache_folders_are_browsable_and_used_after_restart(qtbot, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QFileDialog, QPushButton

    from bde_xbrl_editor.taxonomy.persistent_cache import PersistentTaxonomyCache
    from bde_xbrl_editor.taxonomy.zip_cache import managed_zip_dir
    from bde_xbrl_editor.taxonomy_catalog.package_sync import missing_managed_packages
    from bde_xbrl_editor.ui import app as desktop

    monkeypatch.setattr(settings_ui, "_SETTINGS_FILE", tmp_path / "settings.json")
    monkeypatch.setattr(settings_ui, "_cache_dirs_initialized", False)
    monkeypatch.setattr(settings_ui, "_cache_dirs_from_settings", set())
    # Record both prior values so monkeypatch can undo bootstrap mutations.
    monkeypatch.setenv("BDE_XBRL_ZIP_CACHE_DIR", "")
    monkeypatch.setenv("BDE_XBRL_PARSED_CACHE_DIR", "")
    archive_dir = tmp_path / "taxonomy archives"
    archive_dir.mkdir()
    (archive_dir / "es-bde.zip").touch()
    persistent_dir = tmp_path / "parsed models"
    dialog = settings_ui.LoaderSettingsDialog(LoaderSettings())
    qtbot.addWidget(dialog)

    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *_args: str(archive_dir))
    browse = next(btn for btn in dialog.findChildren(QPushButton)
                  if btn.accessibleName() == "Browse for zip / 7z folder")
    browse.click()
    assert dialog._cache_path_edits["zip_cache_dir"].text() == str(archive_dir)
    dialog._cache_path_edits["parsed_cache_dir"].setText(str(persistent_dir))
    dialog._on_accept()
    assert settings_ui.load_cache_directories() == {
        "zip_cache_dir": str(archive_dir), "parsed_cache_dir": str(persistent_dir),
    }
    assert managed_zip_dir() != archive_dir
    assert not persistent_dir.exists()

    received = object()
    monkeypatch.setattr(desktop, "MainWindow", lambda: received)
    assert desktop.create_app() is received
    assert managed_zip_dir() == archive_dir
    assert "es-bde.zip" not in missing_managed_packages()
    assert PersistentTaxonomyCache.configured(
        LoaderSettings(defer_formula_assertions=True)
    ).directory == persistent_dir
    assert not persistent_dir.exists()

    dialog = settings_ui.LoaderSettingsDialog(LoaderSettings())
    qtbot.addWidget(dialog)
    for field in dialog._cache_path_edits.values():
        field.clear()
    dialog._on_accept()
    assert settings_ui.load_cache_directories() == {}
    # Do not redirect workers in this session. A fresh launch uses defaults.
    settings_ui.initialize_cache_directories()
    assert managed_zip_dir() == archive_dir


def test_cache_folder_environment_overrides_are_visible_and_win(qtbot, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QTextEdit

    from bde_xbrl_editor.taxonomy.persistent_cache import PersistentTaxonomyCache
    from bde_xbrl_editor.taxonomy.zip_cache import managed_zip_dir

    monkeypatch.setattr(settings_ui, "_SETTINGS_FILE", tmp_path / "settings.json")
    monkeypatch.setattr(settings_ui, "_cache_dirs_initialized", False)
    monkeypatch.setattr(settings_ui, "_cache_dirs_from_settings", set())
    monkeypatch.setenv("BDE_XBRL_ZIP_CACHE_DIR", str(tmp_path / "env-zip"))
    monkeypatch.setenv("BDE_XBRL_PARSED_CACHE_DIR", str(tmp_path / "env-parsed"))
    settings_ui.save_cache_directories({
        "zip_cache_dir": str(tmp_path / "saved-zip"),
        "parsed_cache_dir": str(tmp_path / "saved-parsed"),
    })
    settings_ui.initialize_cache_directories()
    dialog = settings_ui.LoaderSettingsDialog(LoaderSettings())
    qtbot.addWidget(dialog)
    assert dialog._cache_path_edits["zip_cache_dir"].text() == str(tmp_path / "saved-zip")
    assert managed_zip_dir() == tmp_path / "env-zip"
    assert PersistentTaxonomyCache.configured(
        LoaderSettings(defer_formula_assertions=True)
    ).directory == tmp_path / "env-parsed"
    texts = [label.toPlainText() for label in dialog.findChildren(QTextEdit)]
    assert any("env-zip" in text and "BDE_XBRL_ZIP_CACHE_DIR override" in text for text in texts)
    assert any("env-parsed" in text and "BDE_XBRL_PARSED_CACHE_DIR override" in text for text in texts)


def test_invalid_cache_folder_does_not_save_other_choices(qtbot, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    monkeypatch.setattr(settings_ui, "_SETTINGS_FILE", tmp_path / "settings.json")
    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", lambda _parent, _title, text: warnings.append(text))
    zipped = tmp_path / "archive.zip"
    zipped.touch()
    dialog = settings_ui.LoaderSettingsDialog(LoaderSettings())
    qtbot.addWidget(dialog)
    dialog._cache_path_edits["zip_cache_dir"].setText(str(zipped))
    dialog._on_accept()
    assert warnings == ["The path points to a file, not a folder."]
    assert not settings_ui._SETTINGS_FILE.exists()


def test_settings_layout_fits_screen_and_wraps_long_paths(qtbot, tmp_path, monkeypatch):
    from PySide6.QtCore import QSize
    from PySide6.QtWidgets import QDialogButtonBox, QScrollArea, QTextEdit

    monkeypatch.setattr(settings_ui, "_SETTINGS_FILE", tmp_path / "settings.json")
    path = tmp_path / ("directory-with-a-very-long-name-" * 7)
    backslash_path = ("C:\\taxonomies\\" + "subfolder\\" * 20 + "z" * 140)
    monkeypatch.setenv("BDE_XBRL_ZIP_CACHE_DIR", str(path))
    monkeypatch.setenv("BDE_XBRL_PARSED_CACHE_DIR", backslash_path)
    dialog = settings_ui.LoaderSettingsDialog(LoaderSettings())
    qtbot.addWidget(dialog)

    dialog._set_initial_size(QSize(1440, 1100))
    assert dialog.size() == QSize(1000, 940)
    dialog.show()
    QApplication.processEvents()
    field = dialog._cache_path_edits["zip_cache_dir"]
    roomy_width = field.width()
    assert roomy_width >= 430

    dialog._set_initial_size(QSize(640, 480))
    QApplication.processEvents()
    assert dialog.width() <= 608
    assert dialog.height() <= 416
    scroll = dialog.findChild(QScrollArea, "settingsScroll")
    assert scroll.verticalScrollBar().maximum() > 0
    from PySide6.QtWidgets import QWidget
    def measure(widget):
        return (type(widget).__name__, widget.objectName(),
                getattr(widget, "text", lambda: "")()[:80],
                widget.width(), widget.minimumWidth(),
                widget.minimumSizeHint().width(), widget.sizeHint().width(),
                widget.layout().minimumSize().width() if widget.layout() else -1)
    assert scroll.horizontalScrollBar().maximum() == 0, [
        measure(w) for w in [dialog, scroll, scroll.viewport(), scroll.widget(),
                             *scroll.widget().findChildren(QWidget)]
        if w.width() > 350 or w.minimumSizeHint().width() > 300
    ]
    assert dialog.findChild(QDialogButtonBox).isVisible()

    for name, value in (("zip_cache_dir", str(path)), ("parsed_cache_dir", backslash_path)):
        label = dialog.findChild(QTextEdit, f"{name}ActivePath")
        assert label.heightForWidth(label.width()) > label.fontMetrics().height()
        assert label.height() >= label.heightForWidth(label.width())
        assert value in label.toPlainText()
