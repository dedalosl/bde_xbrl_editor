from dataclasses import replace

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QDockWidget, QPushButton

from bde_xbrl_editor.instance.models import Fact, OrphanedFact
from bde_xbrl_editor.instance.silver import populate_silver
from bde_xbrl_editor.table_renderer.layout_engine import TableLayoutEngine
from bde_xbrl_editor.taxonomy.label_resolver import LabelResolver
from bde_xbrl_editor.taxonomy.models import QName
from bde_xbrl_editor.ui.instance_audit import audit_fact_placement, audit_snapshot
from bde_xbrl_editor.ui.main_window import MainWindow
from bde_xbrl_editor.ui.widgets.loader_settings_dialog import save_loader_page_mode
from tests.unit.validation.test_cell_dimensions import (
    AMOUNT,
    _ensure_context_ref,
    instance_for,
    taxonomy,
)


def test_audit_distinguishes_unplaced_unknown_and_invalid(qtbot):
    tax = taxonomy()
    tax = replace(tax, labels=LabelResolver({}), tables=[replace(tax.tables[0], extended_link_role="urn:render")])
    instance = instance_for(tax)
    populate_silver(instance, tax)
    valid = instance.facts[0]
    table = tax.tables[0]
    invalid_cell = TableLayoutEngine(tax).compute(table, instance).body[0][0]
    invalid_context = _ensure_context_ref(instance, invalid_cell.coordinate)
    instance.add_fact(Fact(AMOUNT, invalid_context, None, "99"))
    instance.add_fact(replace(valid, value="42"))
    missing = QName("urn:test", "Missing")
    instance.orphaned_facts.append(OrphanedFact(str(missing), valid.context_ref, None, "12", None, b"<Missing>12</Missing>"))
    result = audit_fact_placement(audit_snapshot(instance), tax, lambda: False, lambda *_: None)
    assert result.summary.startswith("1 hechos en casillas válidas")
    assert [row.status for row in result.rows] == ["Casilla inválida", "Sin casilla", "Concepto no reconocido"]
    assert result.rows[0].target.row == 0 and result.rows[0].target.column == 0
    assert result.rows[1].target.row is None
    assert result.rows[2].xml == "<Missing>12</Missing>"
    assert len(instance.facts) == 3


def test_audit_panel_navigates_to_the_exact_invalid_cell(qtbot, monkeypatch, tmp_path):
    monkeypatch.setattr("bde_xbrl_editor.ui.widgets.loader_settings_dialog._SETTINGS_FILE", tmp_path / "settings.json")
    save_loader_page_mode("classic")
    tax = taxonomy()
    tax = replace(tax, labels=LabelResolver({}), tables=[replace(tax.tables[0], extended_link_role="urn:render")])
    instance = instance_for(tax)
    target = TableLayoutEngine(tax).compute(tax.tables[0], instance).body[0][0]
    ctx = _ensure_context_ref(instance, target.coordinate)
    instance.add_fact(Fact(AMOUNT, ctx, None, "100"))
    instance._dirty = False
    window = MainWindow()
    qtbot.addWidget(window)
    window.show()
    assert not window._placement_action.isEnabled()
    window._current_taxonomy = tax
    window._load_instance(instance)
    button = window.findChild(QPushButton, "InstanceValidationMenuButton")
    qtbot.waitUntil(button.isVisible)
    assert window._validate_action in button.menu().actions()
    assert window._placement_action in button.menu().actions()
    assert window._placement_action.isEnabled()
    with qtbot.waitSignal(button.menu().aboutToShow):
        # A QPushButton may enter a nested event loop while its menu is open.
        QTimer.singleShot(100, button.menu().hide)
        qtbot.mouseClick(button, Qt.MouseButton.LeftButton)
    window._show_validation_panel()
    tabs = window._validation_tabs
    tabs.setCurrentIndex(1)
    placement = tabs.currentWidget()
    assert placement.validate_button.isVisible() and placement.validate_button.isEnabled()
    qtbot.mouseClick(placement.validate_button, Qt.MouseButton.LeftButton)
    assert not placement.validate_button.isEnabled()
    qtbot.waitUntil(lambda: window._instance_audit.panel.model.rowCount() == 1, timeout=6000)
    assert placement.validate_button.isEnabled()
    dock = window.findChild(QDockWidget, "ValidationDock")
    assert len(window.findChildren(QDockWidget)) == 1
    assert window._validation_tabs.currentWidget() is window._instance_audit.panel
    assert window._instance_audit.panel.isVisible()
    assert not window._validation_panel.isVisible()
    assert 220 <= dock.height() <= 420
    shared_height = dock.height()
    window._validation_tabs.setCurrentWidget(window._validation_panel)
    assert window._validation_panel.isVisible()
    assert dock.height() == shared_height
    assert not window._instance_audit.panel.isVisible()
    window._validation_tabs.setCurrentWidget(window._instance_audit.panel)
    panel = window._instance_audit.panel
    panel.go.click()
    qtbot.waitUntil(lambda: window._table_view._layout is not None, timeout=6000)
    qtbot.waitUntil(lambda: window._table_view._body_view.currentIndex().isValid(), timeout=5000)
    assert window._table_view._body_view.currentIndex().column() == 0
    assert window._table_view._layout.body[0][0].is_excluded
    assert not instance.has_unsaved_changes
    assert len(instance.facts) == 1
