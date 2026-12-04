from dataclasses import replace
from datetime import date

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDockWidget, QPushButton

from bde_xbrl_editor.instance.factory import InstanceFactory
from bde_xbrl_editor.instance.models import FilingIndicator, ReportingEntity, ReportingPeriod
from bde_xbrl_editor.instance.silver import populate_silver, save_silver_pair, silver_csv_path
from bde_xbrl_editor.taxonomy.label_resolver import LabelResolver
from bde_xbrl_editor.ui.main_window import MainWindow
from bde_xbrl_editor.ui.silver_audit import audit_silver_values
from bde_xbrl_editor.ui.widgets.loader_settings_dialog import save_loader_page_mode
from tests.unit.instance.test_silver import make_case


def _silver():
    tax = replace(make_case(), labels=LabelResolver({}))
    inst = InstanceFactory(tax).create(
        ReportingEntity("ES9999", "urn:entity"),
        ReportingPeriod("instant", instant_date=date(2026, 3, 31)), ["T1"], {},
    )
    return tax, inst, populate_silver(inst, tax)


def _check(inst, tax):
    return audit_silver_values(inst, tax, lambda: False, lambda *_: None)


def test_checks_missing_different_shared_and_typed_values(tmp_path):
    tax, instance, report = _silver()
    dest = tmp_path / "silver.xbrl"
    save_silver_pair(instance, report, dest)
    instance.source_path = dest
    saved = dest.read_bytes()
    assert _check(instance, tax).rows == ()
    for fact in instance.facts:
        if fact.concept.local_name == "Amount":
            fact.value = "1.000"
        if fact.concept.local_name == "Description":
            fact.value = "5"
        if fact.concept.local_name == "ReferenceDate":
            fact.is_nil = True
    result = _check(instance, tax)
    assert [(row.item, row.status, row.expected) for row in result.rows] == [
        ("0005", "Valor distinto", "0005"), ("0006", "Sin valor", "2026-03-31"),
    ]
    assert [row.target.row for row in result.rows] == [1, 2]
    assert dest.read_bytes() == saved

    silver_csv_path(dest).unlink()
    instance.facts[-1].is_nil = False
    result = _check(instance, tax)
    statuses = {row.item: row.status for row in result.rows}
    assert statuses["0006"] == "No verificable"  # alternate date
    assert statuses["0008"] == "No verificable"  # shares the first amount
    assert statuses["0005"] == "Valor distinto"


def test_silver_viewer_uses_shared_panel_and_links_to_a_missing_cell(qtbot, monkeypatch, tmp_path):
    monkeypatch.setattr("bde_xbrl_editor.ui.widgets.loader_settings_dialog._SETTINGS_FILE", tmp_path / "settings.json")
    save_loader_page_mode("classic")
    tax, instance, _ = _silver()
    instance.facts = [f for f in instance.facts if f.concept.local_name != "Description"]
    instance._dirty = False
    window = MainWindow()
    qtbot.addWidget(window)
    window.show()
    window._current_taxonomy = tax
    window._load_instance(instance)
    button = window.findChild(QPushButton, "InstanceValidationMenuButton")
    qtbot.waitUntil(button.isVisible)
    assert [action.text() for action in button.menu().actions()] == [
        window._validate_action.text(), window._placement_action.text(), window._silver_audit_action.text(),
    ]
    assert window._instance_audit.panel is None  # not run automatically
    button.menu().actions()[1].trigger()
    placement = window._instance_audit.panel
    qtbot.waitUntil(lambda: "incidencias de ubicación" in placement.header.text(), timeout=6000)
    placement_summary = placement.header.text()

    button.menu().actions()[2].trigger()
    qtbot.waitUntil(lambda: window._instance_audit.panel.model.rowCount() >= 1, timeout=6000)
    tabs = window._validation_tabs
    assert tabs.tabText(tabs.currentIndex()) == "Silver values"
    assert len(window.findChildren(QDockWidget)) == 1
    assert not placement.isVisible()
    active = tabs.currentWidget()
    tabs.setCurrentWidget(placement)
    assert placement.header.text() == placement_summary
    assert placement.isVisible() and not active.isVisible()
    tabs.setCurrentWidget(active)
    panel = window._instance_audit.panel
    assert panel.validate_button.isVisible() and panel.validate_button.isEnabled()
    qtbot.mouseClick(panel.validate_button, Qt.MouseButton.LeftButton)
    assert not panel.validate_button.isEnabled()
    qtbot.waitUntil(lambda: panel.model.rowCount() >= 1, timeout=6000)
    assert panel.validate_button.isEnabled()
    assert placement.header.text() == placement_summary
    missing_row = next(i for i, row in enumerate(panel.model.rows) if row.status == "Sin valor")
    panel.table.setCurrentIndex(panel.model.index(missing_row, 0))
    assert panel.go.text() == "Ir a la casilla"
    panel.go.click()
    qtbot.waitUntil(lambda: window._table_view._layout is not None, timeout=6000)
    qtbot.waitUntil(lambda: window._table_view._body_view.currentIndex().row() == 1, timeout=5000)
    assert not instance.has_unsaved_changes
    assert window._silver_audit_action in window.menuBar().findChildren(type(window._silver_audit_action))
    window._on_close_instance()
    assert not window._silver_audit_action.isEnabled()
    assert not window._placement_action.isEnabled()


def test_one_bde_filing_code_covers_multiple_subtables():
    tax, instance, _ = _silver()
    second = replace(tax.tables[0], table_id="T1.b", label="Segundo subestado")
    tax = replace(tax, tables=[tax.tables[0], second, tax.tables[1]])
    instance.filing_indicators = [FilingIndicator("2250")]
    result = _check(instance, tax)
    assert result.summary.startswith("8 casillas revisadas")
    assert not result.incomplete
    assert {row.target.table_id for row in result.rows} == {"T1", "T1.b"}
