"""Regression tests for the catalog loader update indicators."""

from __future__ import annotations

import json
import os
from dataclasses import replace
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

pytest.importorskip("PySide6", reason="PySide6 not available - UI tests skipped")

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QLabel, QPushButton, QScrollArea

from bde_xbrl_editor.taxonomy_catalog.loader import load_catalog
from bde_xbrl_editor.taxonomy_catalog.models import (
    CatalogChangeReport,
    CatalogFileRef,
)
from bde_xbrl_editor.taxonomy_catalog.scraper import bundled_catalog_path
from bde_xbrl_editor.ui.widgets.taxonomy_catalog_loader_widget import (
    TaxonomyCatalogLoaderWidget,
    _TaxonomyCard,
)


def _write_empty_catalog(path: Path) -> None:
    path.write_text(
        json.dumps({
            "metadata": {
                "lastRun": "2026-06-12T00:00:00.000Z",
                "totalCount": 0,
            },
            "taxonomies": [],
            "generalDocuments": [],
            "taxonomyRelatedLinks": [],
        }),
        encoding="utf-8",
    )


def _global_resources() -> list[dict[str, str]]:
    return [
        {
            "label": "Guía",
            "url": "https://www.bde.es/guia.pdf",
            "fileType": "pdf",
        }
    ]


def _write_catalog_with_taxonomies(path: Path) -> None:
    path.write_text(
        json.dumps({
            "metadata": {
                "lastRun": "2026-06-12T00:00:00.000Z",
                "totalCount": 2,
            },
            "taxonomies": [
                {
                    "id": "alpha",
                    "name": "Alpha",
                    "category": "A",
                    "subcategory": "",
                    "status": "vigente",
                    "owner": "BDE",
                    "date": "2026-01-01",
                    "specVersion": "XBRL 2.1",
                    "comments": "",
                    "urlBase": "",
                    "entryPoints": [],
                    "sourceUrl": "",
                    "scrapedAt": "2026-06-12T00:00:00.000Z",
                },
                {
                    "id": "beta",
                    "name": "Beta",
                    "category": "B",
                    "subcategory": "",
                    "status": "vigente",
                    "owner": "BDE",
                    "date": "2025-01-01",
                    "specVersion": "XBRL 2.1",
                    "comments": "",
                    "urlBase": "",
                    "entryPoints": [],
                    "sourceUrl": "",
                    "scrapedAt": "2026-06-12T00:00:00.000Z",
                },
            ],
            "generalDocuments": _global_resources(),
            "taxonomyRelatedLinks": [
                {
                    "label": "Taxonomías BDE",
                    "url": "https://www.bde.es/taxonomias.pdf",
                    "fileType": "pdf",
                }
            ],
        }),
        encoding="utf-8",
    )


@pytest.fixture
def bsi_taxonomy():
    catalog = load_catalog(bundled_catalog_path())
    return next(
        item for item in catalog.taxonomies
        if any(ep.url.endswith("/2026-03-01/mod/ind_umem.xsd") for ep in item.entry_points)
    )


@pytest.mark.qt
def test_corep_documentation_links_open_the_correct_entry_point_pages(qtbot, monkeypatch) -> None:
    catalog = load_catalog(bundled_catalog_path())
    corep = next(t for t in catalog.taxonomies if t.reporting_scope == "eba_corep_4.2")
    opened = []
    monkeypatch.setattr("webbrowser.open", opened.append)
    card = _TaxonomyCard(corep)
    qtbot.addWidget(card)
    buttons = {button.text(): button for button in card.findChildren(QPushButton)}
    for ep in corep.entry_points:
        buttons[ep.url.rsplit("/", 1)[-1]].click()
    assert len(set(opened)) == 7
    assert "informacion-ratio-apalancamiento" in opened[1]
    assert "informacion-parametros-control-adicionales" in opened[2]
    assert "Documentación de reporting" not in buttons


@pytest.mark.qt
def test_taxonomy_links_open_the_bde_fact_sheet_and_associated_documents(
    qtbot, monkeypatch, bsi_taxonomy,
) -> None:
    opened = []
    monkeypatch.setattr("webbrowser.open", opened.append)
    card = _TaxonomyCard(bsi_taxonomy)
    qtbot.addWidget(card)
    buttons = {button.text(): button for button in card.findChildren(QPushButton)}

    buttons["Abrir página BDE"].click()
    buttons["Documentación de reporting"].click()

    assert opened == [
        bsi_taxonomy.source_url,
        "https://www.bde.es/wbe/es/punto-informacion/contenidos/"
        "informacion-financiera-a-remitir-entidades-supervisadas/"
        "entidades-credito/informacion-para-bce/informacion-balance-ifm/"
        "impresos-y-documentos/",
    ]
    assert len(bsi_taxonomy.reporting_files) > 0


@pytest.mark.qt
@pytest.mark.parametrize("module_url", [
    None,
    "same-source",
    "https://www.bde.es/",
    "https://example.test/impresos/",
    "javascript:alert(0)",
])
def test_taxonomy_does_not_invent_or_duplicate_documentation_link(
    qtbot, bsi_taxonomy, module_url,
) -> None:
    if module_url == "same-source":
        module_url = bsi_taxonomy.source_url.rstrip("/") + "/#documentos"
    card = _TaxonomyCard(replace(bsi_taxonomy, reporting_module_url=module_url))
    qtbot.addWidget(card)
    buttons = {button.text() for button in card.findChildren(QPushButton)}

    assert "Abrir página BDE" in buttons
    assert "Documentación de reporting" not in buttons


def test_change_report_counts_general_document_without_taxonomy() -> None:
    report = CatalogChangeReport(
        catalog_last_run="2026-06-12T00:00:00.000Z",
        previous_last_run="2026-06-11T00:00:00.000Z",
        updated_files=(
            CatalogFileRef(
                label="Guía",
                url="https://www.bde.es/guia.pdf",
                taxonomy_name="Documentos generales",
                resource_kind="general_document",
            ),
        ),
        scrape_is_newer=True,
    )

    assert TaxonomyCatalogLoaderWidget._change_report_counts(report) == (0, 0, 1)


@pytest.mark.qt
def test_global_resources_render_in_own_panel_outside_taxonomy_list(
    qtbot,
    qapp,
    tmp_path: Path,
) -> None:
    catalog_path = tmp_path / "taxonomies.json"
    _write_catalog_with_taxonomies(catalog_path)
    widget = TaxonomyCatalogLoaderWidget(catalog_path=catalog_path)
    qtbot.addWidget(widget)

    widget._sort_combo.setCurrentIndex(widget._sort_combo.findData("name-desc"))
    widget._refresh_cards()
    object_names = [
        widget._cards_layout.itemAt(index).widget().objectName()
        for index in range(widget._cards_layout.count() - 1)
    ]
    assert object_names == ["TaxonomyCatalogCard", "TaxonomyCatalogCard"]
    assert not widget._global_resources_panel.isHidden()
    assert any(
        label.text() == "Global resources"
        for label in widget._global_resources_panel.findChildren(QLabel)
    )
    assert any(
        label.text() == "General document · Guía"
        for label in widget._global_resources_panel.findChildren(QLabel)
    )
    global_scroll = widget._global_resources_panel.findChildren(
        QScrollArea,
        "GlobalResourcesScroll",
    )
    assert len(global_scroll) == 1
    assert "background: #FFFFFF" in global_scroll[0].viewport().styleSheet()
    assert widget._global_resources_panel.parent().objectName() == "CatalogSidePanel"
    assert widget._side_panel_layout.itemAt(0).widget().objectName() == "OpenInstanceButton"
    assert widget._side_panel_layout.stretch(0) == 0
    assert widget._side_panel_layout.stretch(1) == 1

    widget._status_combo.setCurrentIndex(widget._status_combo.findData("no-vigente"))
    widget._refresh_cards()
    object_names = [
        widget._cards_layout.itemAt(index).widget().objectName()
        for index in range(widget._cards_layout.count() - 1)
    ]
    assert object_names == []
    assert not widget._global_resources_panel.isHidden()


@pytest.mark.qt
def test_instance_panel_has_no_reload_catalog_button(qtbot, qapp, tmp_path: Path) -> None:
    catalog_path = tmp_path / "taxonomies.json"
    _write_empty_catalog(catalog_path)
    widget = TaxonomyCatalogLoaderWidget(catalog_path=catalog_path)
    qtbot.addWidget(widget)

    assert not widget.findChildren(QFrame, "InstanceOpenPanel")
    assert widget._open_instance_btn.text() == "Abrir instancia…"
    assert "Recargar catálogo" not in [
        button.text() for button in widget.findChildren(QPushButton)
    ]


@pytest.mark.qt
def test_recent_instances_scroll_inside_instance_dialog(
    qtbot,
    qapp,
    monkeypatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr(
        "bde_xbrl_editor.ui.widgets.loader_settings_dialog.load_recent_instances",
        lambda: [f"/tmp/sample-{index}.xbrl" for index in range(8)],
    )
    catalog_path = tmp_path / "taxonomies.json"
    _write_catalog_with_taxonomies(catalog_path)
    widget = TaxonomyCatalogLoaderWidget(catalog_path=catalog_path)
    qtbot.addWidget(widget)
    dialog = widget._build_instance_dialog()
    qtbot.addWidget(dialog)

    assert dialog.isModal()
    assert any(
        label.text() == "Abrir instancia existente"
        for label in dialog.findChildren(QLabel)
    )
    scroll_areas = dialog.findChildren(QScrollArea)
    assert len(scroll_areas) == 1
    assert "background: #FFFFFF" in scroll_areas[0].viewport().styleSheet()
    assert widget._side_panel_layout.stretch(0) == 0
    assert widget._side_panel_layout.stretch(1) == 1


@pytest.mark.qt
def test_instance_progress_updates_are_queued_to_ui_thread(
    qtbot,
    qapp,
    monkeypatch,
    tmp_path: Path,
) -> None:
    catalog_path = tmp_path / "taxonomies.json"
    instance_path = tmp_path / "sample.xbrl"
    _write_empty_catalog(catalog_path)
    instance_path.write_text("<xbrl/>", encoding="utf-8")
    widget = TaxonomyCatalogLoaderWidget(catalog_path=catalog_path)
    qtbot.addWidget(widget)
    dialog = widget._build_instance_dialog()
    qtbot.addWidget(dialog)
    widget._instance_open_dialog = dialog
    widget._inst_path_edit.setText(str(instance_path))

    class SignalProbe:
        def __init__(self) -> None:
            self.connections = []

        def connect(self, slot, connection_type=None) -> None:
            self.connections.append((slot, connection_type))

    class WorkerProbe:
        last = None

        def __init__(self, cache, settings, path) -> None:
            self.finished = SignalProbe()
            self.error = SignalProbe()
            self.progress = SignalProbe()
            WorkerProbe.last = self

        def moveToThread(self, thread) -> None:
            self.thread = thread

        def run(self) -> None:
            pass

        def deleteLater(self) -> None:
            pass

    monkeypatch.setattr(
        "bde_xbrl_editor.ui.widgets.taxonomy_catalog_loader_widget.InstanceLoadWorker",
        WorkerProbe,
    )
    monkeypatch.setattr(
        "bde_xbrl_editor.ui.widgets.taxonomy_catalog_loader_widget.QThread.start",
        lambda self: None,
    )

    widget._on_load_instance()

    assert WorkerProbe.last is not None
    assert WorkerProbe.last.progress.connections
    assert WorkerProbe.last.progress.connections[0][1] == Qt.ConnectionType.QueuedConnection


@pytest.mark.qt
def test_update_tooltips_list_global_documents(qtbot, qapp, tmp_path: Path) -> None:
    catalog_path = tmp_path / "taxonomies.json"
    _write_catalog_with_taxonomies(catalog_path)
    widget = TaxonomyCatalogLoaderWidget(catalog_path=catalog_path)
    qtbot.addWidget(widget)

    widget._visible_catalog_update_refs = (
        CatalogFileRef(
            label="Guía",
            url="https://www.bde.es/guia.pdf",
            taxonomy_name="Documentos generales",
            resource_kind="general_document",
        ),
    )
    widget._catalog_header_update_counts = (0, 0, 1)
    widget._refresh_global_resources()
    widget._update_catalog_meta_label()
    widget._update_catalog_check_ui()

    assert "Archivos actualizados:" in widget._meta_label.toolTip()
    assert "Documentos generales: Guía" in widget._meta_label.toolTip()
    assert "Documentos generales: Guía" in widget._catalog_check_label.toolTip()
    assert any(
        "#FFFBEB" in row.styleSheet() and "#F59E0B" in row.styleSheet()
        for row in widget._global_resources_panel.findChildren(QFrame, "GlobalResourceRow")
    )
    assert any(
        label.text() == "Actualizado"
        for label in widget._global_resources_panel.findChildren(QLabel)
    )


def test_shutdown_disconnects_catalog_check_callbacks(
    qtbot, qapp, tmp_path: Path
) -> None:
    catalog_path = tmp_path / "taxonomies.json"
    _write_empty_catalog(catalog_path)
    widget = TaxonomyCatalogLoaderWidget(catalog_path=catalog_path)
    qtbot.addWidget(widget)
    events: list[str] = []

    class Signal:
        def disconnect(self, callback) -> None:
            events.append(f"disconnect:{callback.__name__}")

    class Worker:
        finished = Signal()
        error = Signal()
        package_progress = Signal()

        def cancel(self) -> None:
            events.append("cancel")

    class Thread:
        class Finished:
            def connect(self, callback) -> None:
                events.append("cleanup_when_finished")

        finished = Finished()

        def setParent(self, _parent):
            events.append("detach")

        def quit(self) -> None:
            events.append("quit")

        def wait(self) -> None:
            events.append("wait")

    widget._catalog_check_worker = Worker()
    widget._catalog_check_thread = Thread()

    widget.shutdown_background_tasks()

    assert events == [
        "cancel",
        "disconnect:_on_catalog_check_finished",
        "disconnect:_on_catalog_check_error",
        "disconnect:_on_catalog_package_progress",
        "detach",
        "cleanup_when_finished",
        "quit",
    ]


def test_catalog_entry_resolution_leaves_gui_available(qtbot, monkeypatch, tmp_path):
    import threading

    from PySide6.QtCore import QThread

    from bde_xbrl_editor.ui import loading

    started = threading.Event()
    release = threading.Event()
    gui_thread = QThread.currentThread()

    def resolve(*args, **kwargs):
        assert QThread.currentThread() != gui_thread
        started.set()
        release.wait(timeout=3)
        return None

    monkeypatch.setattr(loading, "resolve_entry_point_path", resolve)
    messages = []
    monkeypatch.setattr(
        "bde_xbrl_editor.ui.widgets.taxonomy_catalog_loader_widget.QMessageBox.warning",
        lambda *_args: messages.append("missing"),
    )
    catalog = tmp_path / "taxonomies.json"
    _write_empty_catalog(catalog)
    widget = TaxonomyCatalogLoaderWidget(catalog_path=catalog)
    qtbot.addWidget(widget)
    try:
        widget._on_entry_point_requested("https://www.bde.es/taxonomy.xsd")
        qtbot.waitUntil(started.is_set)
        assert not widget._progress_dialog.isModal()
        assert widget._loading
        assert not messages
    finally:
        release.set()
        qtbot.waitUntil(lambda: not widget._loading)
    assert messages == ["missing"]


@pytest.mark.qt
def test_ecm_desktop_card_links_to_distinct_official_taxonomy_and_reporting_pages(
    qtbot, monkeypatch,
) -> None:
    taxonomy = next(
        item for item in load_catalog(bundled_catalog_path()).taxonomies
        if "(es-be-ecm)" in item.name
    )
    opened = []
    monkeypatch.setattr("webbrowser.open", opened.append)
    card = _TaxonomyCard(taxonomy)
    qtbot.addWidget(card)
    buttons = {button.text(): button for button in card.findChildren(QPushButton)}
    buttons["Abrir página BDE"].click()
    buttons["Documentación de reporting"].click()
    assert opened[0].endswith("/informacion_fin_61789daaff71281.html")
    assert opened[1].endswith("/establecimientos-cambio-moneda/informacion-financiera-contable/")
    assert len(taxonomy.reporting_files) == 8


@pytest.mark.qt
def test_corep_content_evidence_survives_loading_and_shows_both_sources(qtbot):
    catalog = load_catalog(bundled_catalog_path())
    old = next(t for t in catalog.taxonomies if "(EBA_COREP_4.0)" in t.name)
    assert len(old.reporting_files) == 2
    assert all(f.matched_state_codes == ("C_15.00",) for f in old.reporting_files)
    current = next(t for t in catalog.taxonomies if "(EBA_COREP_4.2)" in t.name)
    card = _TaxonomyCard(current)
    qtbot.addWidget(card)
    buttons = {button.text() for button in card.findChildren(QPushButton)}
    assert {"solv_iii.xsd", "solv_iii.xsd (2)"} <= buttons
    assert any("C_15.00" in label.toolTip() for label in card.findChildren(QLabel))


def test_catalog_failure_has_copyable_visible_details(qtbot, monkeypatch, tmp_path):
    from PySide6.QtWidgets import QApplication, QDialog, QPlainTextEdit

    from bde_xbrl_editor.ui.widgets import taxonomy_catalog_loader_widget as catalog_widget

    monkeypatch.setattr(catalog_widget, "save_catalog_web_check", lambda *_args: None)
    catalog_path = tmp_path / "taxonomies.json"
    _write_empty_catalog(catalog_path)
    widget = TaxonomyCatalogLoaderWidget(catalog_path=catalog_path)
    qtbot.addWidget(widget)
    assert widget._catalog_error_btn.isHidden()

    message = "Instalación de dependencias: npm.cmd no encontrado"
    widget._on_catalog_check_error(message, "2026-12-18T16:00:00+00:00")
    assert not widget._catalog_error_btn.isHidden()
    assert not widget._catalog_check_now_btn.isHidden()
    assert "No se pudo comprobar" in widget._catalog_check_label.text()

    def inspect_dialog(dialog):
        details = dialog.findChild(QPlainTextEdit)
        assert details.isReadOnly()
        assert details.toPlainText() == message
        next(button for button in dialog.findChildren(QPushButton)
             if button.text() == "Copiar detalles").click()
        assert QApplication.clipboard().text() == message

    monkeypatch.setattr(QDialog, "exec", inspect_dialog)
    widget._catalog_error_btn.click()
