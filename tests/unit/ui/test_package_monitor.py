from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import pytest
from PySide6.QtWidgets import QLabel, QMessageBox, QPushButton, QWidget

from bde_xbrl_editor.taxonomy import LoaderSettings
from bde_xbrl_editor.taxonomy_catalog.package_sync import PackageSyncResult
from bde_xbrl_editor.ui import loading, main_window, package_monitor, theme
from bde_xbrl_editor.ui.widgets import loader_settings_dialog as settings_ui

LAST_MODIFIED = "Wed, 25 Nov 2026 11:47:41 GMT"


def test_check_package_headers_without_get_and_preserve_pending_update(qtbot, tmp_path, monkeypatch):
    monkeypatch.setattr(settings_ui, "_SETTINGS_FILE", tmp_path / "settings.json")
    monkeypatch.setenv("BDE_XBRL_ZIP_CACHE_DIR", str(tmp_path))
    (tmp_path / "es-bde.zip").write_bytes(b"old")
    calls = []
    etag = ['"first"']

    class Server(BaseHTTPRequestHandler):
        def do_HEAD(self):
            calls.append(("HEAD", self.path))
            self.send_response(200)
            self.send_header("Content-Length", "3")
            self.send_header("ETag", etag[0])
            self.send_header("Last-Modified", LAST_MODIFIED)
            self.end_headers()

        def do_GET(self):
            calls.append(("GET", self.path))
            self.send_error(500)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Server)
    url = f"http://127.0.0.1:{server.server_port}/es-bde.zip"
    monkeypatch.setattr(package_monitor, "OFFICIAL_PACKAGE_URLS", {"es-bde.zip": url})
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    window = main_window.MainWindow()
    qtbot.addWidget(window)
    monitor = window._package_monitor
    try:
        # Opted out: constructing and showing the application does not issue package requests.
        window.show()
        qtbot.wait(30)
        assert not calls
        for revision in ('"first"', '"second"', '"second"'):
            etag[0] = revision
            with qtbot.waitSignal(monitor.changed, timeout=3000):
                monitor.start()
            assert monitor.observations["es-bde.zip"].etag == revision
            assert bool(monitor.available()) == (revision == '"second"')
        restarted = package_monitor.PackageMonitor(window)
        assert restarted.observations["es-bde.zip"].last_modified == LAST_MODIFIED
        assert restarted.available()[0].label == "es-bde.zip"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)
    monitor.start()
    qtbot.waitUntil(lambda: not monitor._replies)
    assert monitor.observations == restarted.observations
    assert calls == [("HEAD", "/es-bde.zip")] * 3
    assert (tmp_path / "es-bde.zip").read_bytes() == b"old"


def test_startup_setting_and_explicit_download_confirmation(qtbot, tmp_path, monkeypatch):
    monkeypatch.setattr(settings_ui, "_SETTINGS_FILE", tmp_path / "settings.json")
    monkeypatch.setenv("BDE_XBRL_ZIP_CACHE_DIR", str(tmp_path))
    dialog = settings_ui.LoaderSettingsDialog(LoaderSettings(cache_mode="zip"))
    qtbot.addWidget(dialog)
    assert not dialog._check_bde_packages.isChecked()
    dialog._check_bde_packages.setChecked(True)
    settings_ui.save_settings(dialog.get_settings())
    assert settings_ui.load_saved_settings().check_bde_packages_on_startup
    settings_ui.save_loader_page_mode("catalog")
    monkeypatch.setattr(loading, "sync_missing_packages", lambda **_: pytest.fail("unconfirmed download"))
    started = []

    def observe(monitor):
        started.append(True)
        monitor.observations["es-bde.zip"] = package_monitor.PackageObservation(
            "2026-12-04T10:00:00+00:00", '"new"', LAST_MODIFIED, 7,
        )
        monitor.observations["es-bde-aux.zip"] = package_monitor.PackageObservation(
            "2026-12-04T10:00:00+00:00",
        )
        monitor.changed.emit()

    monkeypatch.setattr(package_monitor.PackageMonitor, "start", observe)
    (tmp_path / "es-bde.zip").write_bytes(b"old")
    (tmp_path / "es-bde-aux.zip").write_bytes(b"aux")
    window = main_window.MainWindow()
    qtbot.addWidget(window)
    window.show()
    qtbot.waitUntil(lambda: bool(started))
    assert started == [True]
    assert not window._loader_widget._catalog_check_running
    host = window._loader_widget._global_resources_host
    qtbot.waitUntil(lambda: any(
        label.isVisible() and "Actualizado por el BdE: 25/11/2026" in label.text()
        for label in host.findChildren(QLabel, "GlobalPackageDate")
    ))
    names = [label for label in host.findChildren(QLabel, "GlobalPackageName") if label.isVisible()]
    assert {label.text() for label in names} == {"es-bde.zip", "es-bde-aux.zip", "eu-eurofiling.zip"}
    assert all(label.font().bold() for label in names)
    section = window._loader_widget._global_resources_layout.itemAt(0).widget()
    assert section.objectName() == "GlobalPackagesSection"
    packages_heading = section.findChild(QLabel, "GlobalPackagesHeading")
    assert packages_heading.text() == "Paquetes del BdE"
    documents = window._loader_widget._global_resources_layout.itemAt(1).widget()
    assert documents.objectName() == "GlobalDocumentsSection"
    documents_heading = documents.findChild(QLabel, "GlobalDocumentsHeading")
    assert documents_heading.text() == "Other documents"
    assert documents_heading.styleSheet() == packages_heading.styleSheet()
    assert documents.findChildren(QWidget, "GlobalResourceRow")
    assert not documents.findChildren(QLabel, "GlobalPackageName")
    assert [row.text() for row in section.findChildren(QLabel, "GlobalPackageName")] == [
        "es-bde.zip", "es-bde-aux.zip", "eu-eurofiling.zip",
    ]
    assert [desc.text() for desc in section.findChildren(QLabel, "GlobalPackageDescription")] == [
        "Taxonomías del Banco de España", "Archivos auxiliares del Banco de España", "Taxonomías del Eurofiling",
    ]
    assert [button.text() for button in section.findChildren(QPushButton)] == ["Abrir"] * 3
    assert not any(
        item.isVisible() and item is not section
        for item in host.findChildren(QWidget, "GlobalPackagesSection")
    )
    dates = [label for label in host.findChildren(QLabel, "GlobalPackageDate") if label.isVisible()]
    assert all(theme.TEXT_MUTED in label.styleSheet() for label in dates)
    assert any("Actualizado por el BdE: 25/11/2026" in label.text() for label in dates)
    assert any("Última comprobación:" in label.text() for label in dates)
    status = host.findChildren(QLabel, "GlobalPackageStatus")
    assert any(label.isVisible() and label.text() == "Actualización disponible" for label in status)
    assert window._package_updates_button.isVisible()
    monkeypatch.setattr(QMessageBox, "question", lambda *_: QMessageBox.StandardButton.No)
    window._package_updates_button.click()
    assert window._package_install_thread is None
    assert (tmp_path / "es-bde.zip").read_bytes() == b"old"

    def install(packages, **_):
        package, = packages
        assert package.label == "es-bde.zip"
        (tmp_path / package.label).write_bytes(b"updated")
        (tmp_path / f"{package.label}.revision").write_text(json.dumps(
            [package.url, package.etag, package.last_modified, package.content_length]
        ), encoding="utf-8")
        return PackageSyncResult(installed=(package.label,))

    monkeypatch.setattr(loading, "sync_selected_packages", install)
    monkeypatch.setattr(QMessageBox, "question", lambda *_: QMessageBox.StandardButton.Yes)
    window._package_updates_button.click()
    qtbot.waitUntil(lambda: window._package_install_thread is None)
    assert (tmp_path / "es-bde.zip").read_bytes() == b"updated"
    assert window._package_updates_button.isHidden()


def test_open_history_from_settings(qtbot, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QDialog, QPlainTextEdit

    from bde_xbrl_editor.taxonomy_catalog.package_history import prepare_history

    monkeypatch.setattr(settings_ui, "_SETTINGS_FILE", tmp_path / "settings.json")
    monkeypatch.setenv("BDE_XBRL_ZIP_CACHE_DIR", str(tmp_path))
    name = "www.bde.es/es/fr/xbrl/fws/mod/tax.xsd"
    temporary, final = prepare_history(
        tmp_path, "es-bde.zip", {name: (1, 100)}, {name: (1, 101)},
        baseline_status="available", url="https://www.bde.es/", etag=None, last_modified=None,
    )
    temporary.replace(final)
    rendered = []

    def inspect(dialog):
        rendered.append(dialog.findChild(QPlainTextEdit).toPlainText())
        return int(QDialog.DialogCode.Rejected)

    monkeypatch.setattr(QDialog, "exec", inspect)
    window = main_window.MainWindow()
    qtbot.addWidget(window)
    [settings] = [a.menu() for a in window.menuBar().actions() if a.text() == "&Settings"]
    [history] = [a for a in settings.actions() if a.text().startswith("Historial")]
    history.trigger()
    assert len(rendered) == 1
    assert "1 modificados" in rendered[0]
    assert "~ tax.xsd" in rendered[0]
