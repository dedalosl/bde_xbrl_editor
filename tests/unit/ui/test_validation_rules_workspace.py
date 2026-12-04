"""Regression tests for the central taxonomy rules catalogue."""

from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QApplication,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QTabBar,
    QToolButton,
    QWidget,
)
from test_workspace_table_ui import _table, _taxonomy_with_tables

from bde_xbrl_editor.taxonomy.constants import LABEL_ROLE
from bde_xbrl_editor.taxonomy.label_resolver import LabelResolver
from bde_xbrl_editor.taxonomy.models import (
    BooleanFilterDefinition,
    DeferredFormulaPlan,
    DimensionFilter,
    FactVariableDefinition,
    FormulaAssertionSet,
    GeneralVariableDefinition,
    Label,
    ParameterDefinition,
    QName,
    ValueAssertionDefinition,
    XPathFilterDefinition,
)
from bde_xbrl_editor.ui.main_window import MainWindow
from bde_xbrl_editor.ui.widgets import loader_settings_dialog
from bde_xbrl_editor.ui.widgets.validation_rules_workspace import ValidationRulesWorkspace


def _rule(code, description, table_id=None):
    return ValueAssertionDefinition(
        assertion_id=code, label=description, severity="error", abstract=False,
        variables=(), test_xpath="$a > 0", table_id=table_id,
    )


def test_rules_catalogue_filters_and_retains_selection_when_more_rules_arrive(qtbot):
    table_a = _table("T_A", "Primera", table_code="A.01")
    table_b = _table("T_B", "Segunda", table_code="B.01")
    loading = replace(
        _taxonomy_with_tables(table_a, table_b),
        deferred_formula_plan=DeferredFormulaPlan((Path("rules.xml"),), (), {}, ("es",)),
    )
    missing = ("https://example.test/val/missing.xml",)
    view = ValidationRulesWorkspace(loading, missing=missing)
    qtbot.addWidget(view)
    view.resize(940, 620)
    view.show()
    assert "Cargando" in view._status.text()
    assert "0 reglas" not in view._count.text()
    view.set_progress("25/100")
    assert view._status.text() == "25/100"

    rules = (_rule("R-01", "Suma requerida", "A.01"), _rule("R-02", "Límite", "T_B"),
             _rule("R-03", "Regla general"), _rule("R-04", "Referencia desconocida", "XXX"))
    view.set_taxonomy(replace(loading, formula_assertion_set=FormulaAssertionSet(assertions=rules)))
    assert view._filter.rowCount() == 4
    view.set_current_table("T_A")
    view._scope.setCurrentIndex(view._scope.findData("current"))
    assert view._filter.rowCount() == 1
    assert view._selected().table_id == "T_A"
    view._scope.setCurrentIndex(view._scope.findData("unmapped"))
    assert view._filter.rowCount() == 2

    view._scope.setCurrentIndex(view._scope.findData("all"))
    view._query.setText("LÍMITE")
    assert view._filter.rowCount() == 1
    assert view._selected().assertion.assertion_id == "R-02"
    view._query.clear()
    view._table.setCurrentIndex(view._filter.index(1, 0))

    hydrated = replace(
        loading, deferred_formula_plan=None,
        formula_assertion_set=FormulaAssertionSet(assertions=(*rules, _rule("R-05", "Nueva"))),
    )
    view.set_taxonomy(hydrated)
    assert view._selected().assertion.assertion_id == "R-02"
    assert view._expression.toPlainText() == "$a > 0"
    view._copy.click()
    assert QApplication.clipboard().text() == "$a > 0"
    with qtbot.waitSignal(view.table_requested, timeout=1000) as signal:
        view._go.click()
    assert signal.args == ["T_B"]
    toggle = next(b for b in view.findChildren(QPushButton) if b.text() == "Ver referencias")
    toggle.click()
    assert any(box.isVisible() and box.toPlainText() == missing[0] for box in view.findChildren(QPlainTextEdit))


def test_rule_workspace_navigation_keeps_the_current_grid_and_scroll(qtbot, monkeypatch, tmp_path):
    monkeypatch.setattr(loader_settings_dialog, "_SETTINGS_FILE", tmp_path / "settings.json")
    table_a = _table("T_A", "Primera", table_code="A.01")
    table_b = _table("T_B", "Segunda", table_code="B.01")
    tax = replace(
        _taxonomy_with_tables(table_a, table_b),
        formula_assertion_set=FormulaAssertionSet(assertions=(
            _rule("R-01", "Suma requerida", "T_A"),
            _rule("R-02", "Límite", "T_B"),
        )),
    )
    window = MainWindow()
    qtbot.addWidget(window)
    window.show()
    window._on_taxonomy_loaded(tax)
    assert window._taxonomy_pages.currentIndex() == 0
    assert not window.centralWidget().findChildren(QTabBar)
    table_view = window._table_view
    qtbot.waitUntil(lambda: table_view._layout is not None, timeout=7000)
    assert table_view._layout.table_id == "T_A"
    body = table_view._body_view
    body.setColumnWidth(0, 1300)
    body.setRowHeight(0, 1000)
    hbar, vbar = body.horizontalScrollBar(), body.verticalScrollBar()
    qtbot.waitUntil(lambda: hbar.maximum() > 0 and vbar.maximum() > 0)
    body.setCurrentIndex(body.model().index(0, 0))
    hbar.setValue(110)
    vbar.setValue(120)
    original_model = body.model()
    offsets = hbar.value(), vbar.value()
    assert all(offsets)
    qtbot.mouseClick(window._sidebar._buttons[2], Qt.MouseButton.LeftButton)
    assert window._taxonomy_pages.currentIndex() == 1
    assert window._taxonomy_pages.currentWidget() is window._rules_workspace
    assert window._rules_workspace.width() > 400
    assert not table_view.isVisible()
    assert window._sidebar._buttons[1].isVisible()
    assert window._sidebar._buttons[2].isVisible() and window._sidebar._buttons[2].isChecked()
    assert window._sidebar._panel_root.isHidden()
    qtbot.mouseClick(window._sidebar._buttons[1], Qt.MouseButton.LeftButton)
    assert window._taxonomy_pages.currentIndex() == 0
    assert window._sidebar._buttons[1].isChecked()
    assert window._table_view is table_view and body.model() is original_model
    assert body.currentIndex().isValid()
    assert (hbar.value(), vbar.value()) == offsets

    qtbot.mouseClick(window._sidebar._buttons[2], Qt.MouseButton.LeftButton)
    window._rules_workspace._go.click()
    assert window._taxonomy_pages.currentIndex() == 0
    assert window._table_view is table_view and body.model() is original_model

    qtbot.mouseClick(window._sidebar._buttons[2], Qt.MouseButton.LeftButton)
    window._rules_workspace._query.setText("R-02")
    window._rules_workspace._go.click()
    qtbot.waitUntil(lambda: table_view._layout is not None and table_view._layout.table_id == "T_B", timeout=7000)
    assert window._taxonomy_pages.currentIndex() == 0


def test_operands_fill_remaining_height_and_grow_with_window(qtbot):
    table = _table("T_A", "Primera")
    with_condition = replace(_rule("R-02", "Condicional", "T_A"), precondition_xpath="$a != 0")
    taxonomy = replace(
        _taxonomy_with_tables(table),
        formula_assertion_set=FormulaAssertionSet(assertions=(
            _rule("R-01", "Límite", "T_A"), with_condition,
        )),
    )
    view = ValidationRulesWorkspace(taxonomy)
    qtbot.addWidget(view)
    view.resize(950, 620)
    view.show()
    qtbot.waitUntil(lambda: view._operands.height() > 200)
    initial_height = view._operands.height()
    view.resize(950, 820)
    qtbot.waitUntil(lambda: view._operands.height() >= initial_height + 190)
    expanded_height = view._operands.height()
    view._query.setText("R-02")
    qtbot.waitUntil(lambda: view._precondition.isVisible())
    qtbot.waitUntil(lambda: view._operands.height() < expanded_height)
    assert view._operands.height() > initial_height
    assert view._precondition.toPlainText() == "$a != 0"



def test_only_the_visible_workspace_sets_the_stack_minimum(qtbot):
    from PySide6.QtCore import QSize
    from PySide6.QtWidgets import QWidget

    from bde_xbrl_editor.ui.main_window import _TaxonomyPages

    pages = _TaxonomyPages()
    qtbot.addWidget(pages)
    tables, rules = QWidget(), QWidget()
    tables.setMinimumSize(120, 100)
    rules.setMinimumSize(600, 400)
    pages.addWidget(tables)
    pages.addWidget(rules)
    assert pages.minimumSizeHint() == QSize(120, 100)
    pages.setCurrentWidget(rules)
    assert pages.minimumSizeHint() == QSize(600, 400)
    pages.setCurrentWidget(tables)
    assert pages.minimumSizeHint() == QSize(120, 100)


def test_operand_disclosures_show_labels_and_keep_exact_formula(qtbot):
    concept = QName("urn:test:concepts", "Assets", "bde")
    dim = QName("urn:test:dimensions", "Currency", "dim")
    member = QName("urn:test:members", "EUR", "mem")
    labels = LabelResolver({
        concept: [Label("Activo total", "es", LABEL_ROLE)],
        dim: [Label("Moneda", "es", LABEL_ROLE)],
        member: [Label("Euro", "es", LABEL_ROLE)],
    })
    rule = replace(
        _rule("R-01", "Límite", "T_A"),
        test_xpath="$a > $threshold and $input != 0",
        variables=(FactVariableDefinition(
            "a", concept_filter=concept, period_filter="instant", fallback_value="0",
            dimension_filters=(DimensionFilter(dim, (member,)),),
            boolean_filters=(BooleanFilterDefinition("or", (
                DimensionFilter(dim, (member,), exclude=True),
                XPathFilterDefinition("string(.) = '<sin valor>'", complement=True),
            ), complement=True),),
        ),),
        general_variables=(GeneralVariableDefinition("threshold", "sum($a)"),),
        parameters=(ParameterDefinition("input", required=True),),
    )
    tax = replace(
        _taxonomy_with_tables(_table("T_A", "Primera")), labels=labels,
        formula_assertion_set=FormulaAssertionSet(assertions=(rule,)),
    )
    view = ValidationRulesWorkspace(tax)
    qtbot.addWidget(view)
    view.resize(860, 560)
    view.show()
    buttons = view._operands.findChildren(QToolButton, "OperandToggle")
    assert [b.text() for b in buttons] == ["$a", "$threshold", "$input"]
    labels = view._operands.findChildren(QLabel)
    assert any(label.isVisible() and label.text() == "Activo total" for label in labels)
    details = view._operands.findChildren(QWidget, "OperandDetail")
    assert all(detail.isHidden() for detail in details)

    buttons[0].setFocus()
    qtbot.keyClick(buttons[0], Qt.Key.Key_Space)
    assert details[0].isVisible() and details[1].isHidden()
    visible = "\n".join(label.text() for label in labels if label.isVisible())
    assert "Moneda = Euro" in visible and "Si no hay coincidencias · 0" in visible
    assert "No (alguna condición)" in visible and "Moneda ≠ Euro" in visible
    assert "No se cumple: string(.) = '<sin valor>'" in visible
    technical = view._operands.findChild(QLabel, "OperandTechnicalDetails")
    assert technical.isHidden()
    details[0].findChild(QToolButton).click()
    assert technical.isVisible() and "{urn:test:concepts}Assets" in technical.text()

    # Progressive rule loading should not collapse the displayed operand.
    view.set_taxonomy(replace(tax, formula_assertion_set=FormulaAssertionSet(
        assertions=(rule, _rule("R-02", "Otra regla")),
    )))
    assert buttons[0].isChecked() and technical.isVisible()
    view._copy.click()
    assert QApplication.clipboard().text() == rule.test_xpath
    with qtbot.waitSignal(view.table_requested, timeout=1000) as signal:
        view._go.click()
    assert signal.args == ["T_A"]
    view._query.setText("R-02")
    assert not view._operands.findChildren(QToolButton, "OperandToggle")
