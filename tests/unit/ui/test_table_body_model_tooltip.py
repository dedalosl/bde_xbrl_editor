"""Table body metadata tooltip presentation."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pytest
from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QGuiApplication

from bde_xbrl_editor.table_renderer.models import (
    BodyCell,
    CellCoordinate,
    ComputedTableLayout,
    HeaderGrid,
)
from bde_xbrl_editor.taxonomy.label_resolver import LabelResolver
from bde_xbrl_editor.taxonomy.models import (
    Concept,
    Label,
    QName,
    TaxonomyMetadata,
    TaxonomyStructure,
)
from bde_xbrl_editor.ui.widgets.table_body_model import TableBodyModel, copy_cell_metadata

_XBRLI = "http://www.xbrl.org/2003/instance"


def _taxonomy() -> TaxonomyStructure:
    metric = QName("http://example.com/met", "Amount", prefix="met")
    dim = QName("http://example.com/dim", "PortfolioAxis", prefix="dim")
    member = QName("http://example.com/mem", "Trading", prefix="mem")
    enum_a = QName("http://example.com/mem", "MemberA", prefix="mem")
    enum_b = QName("http://example.com/mem", "MemberB", prefix="mem")
    concepts = {
        metric: Concept(
            qname=metric,
            data_type=QName(_XBRLI, "QNameItemType"),
            period_type="instant",
            enumeration_values=("mem:MemberA", "mem:MemberB"),
        ),
        dim: Concept(qname=dim, data_type=QName(_XBRLI, "stringItemType"), period_type="instant"),
        member: Concept(qname=member, data_type=QName(_XBRLI, "stringItemType"), period_type="instant"),
        enum_a: Concept(qname=enum_a, data_type=QName(_XBRLI, "stringItemType"), period_type="instant"),
        enum_b: Concept(qname=enum_b, data_type=QName(_XBRLI, "stringItemType"), period_type="instant"),
    }
    labels = {
        metric: [Label("Importe en libros", "es", "http://www.xbrl.org/2003/role/label")],
        dim: [Label("Cartera", "es", "http://www.xbrl.org/2003/role/label")],
        member: [Label("Negociación", "es", "http://www.xbrl.org/2003/role/label")],
        enum_b: [Label("Opción B", "es", "http://www.xbrl.org/2003/role/label")],
    }
    return TaxonomyStructure(
        metadata=TaxonomyMetadata("t", "1", "p", Path("/tmp/t.xsd"), datetime.now(), ("es", "en")),
        concepts=concepts,
        labels=LabelResolver(labels, default_language_preference=["es", "en"]),
        presentation={},
        calculation={},
        definition={},
        hypercubes=(),
        dimensions={},
        tables=(),
    )


@pytest.mark.qt
def test_fact_tooltip_groups_metric_dimensions_and_allowed_values() -> None:
    taxonomy = _taxonomy()
    metric = QName("http://example.com/met", "Amount", prefix="met")
    dim = QName("http://example.com/dim", "PortfolioAxis", prefix="dim")
    member = QName("http://example.com/mem", "Trading", prefix="mem")
    layout = ComputedTableLayout(
        table_id="t",
        table_label="Table",
        column_header=HeaderGrid(levels=[[]], leaf_count=1, depth=0),
        row_header=HeaderGrid(levels=[[]], leaf_count=1, depth=0),
        z_members=[],
        active_z_index=0,
        body=[
            [
                BodyCell(
                    row_index=0,
                    col_index=0,
                    coordinate=CellCoordinate(concept=metric, explicit_dimensions={dim: member}),
                    fact_options=("mem:MemberA", "mem:MemberB"),
                )
            ]
        ],
    )
    model = TableBodyModel(layout)
    model.set_formatter(None, taxonomy)

    tooltip = model.data(model.index(0, 0), Qt.ItemDataRole.ToolTipRole)

    assert tooltip.startswith("<qt>")
    assert "Detalle de casilla" in tooltip
    assert "Métrica" in tooltip
    assert "Importe en libros" in tooltip
    assert "{http://example.com/met}Amount" not in tooltip
    assert "Etiquetas" in tooltip and 'bde-mode:qname' in tooltip
    model.show_cell_qnames = True
    technical = model.data(model.index(0, 0), Qt.ItemDataRole.ToolTipRole)
    assert "{http://example.com/met}<b>Amount</b>" in technical
    assert "Importe en libros" not in technical
    assert "Cartera" not in technical and "Negociación" not in technical
    assert 'bde-mode:label' in technical
    assert "Dimensiones" in tooltip
    assert "Cartera" in tooltip
    assert "Negociación" in tooltip
    assert "Valores admitidos" in tooltip
    assert "MemberA" in tooltip
    assert "Opción B" in tooltip


@pytest.mark.qt
def test_placeholder_tooltip_shows_open_dimension_allowed_values() -> None:
    taxonomy = _taxonomy()
    metric = QName("http://example.com/met", "Amount", prefix="met")
    dim = QName("http://example.com/dim", "PortfolioAxis", prefix="dim")
    member = QName("http://example.com/mem", "Trading", prefix="mem")
    layout = ComputedTableLayout(
        table_id="t",
        table_label="Table",
        column_header=HeaderGrid(levels=[[]], leaf_count=1, depth=0),
        row_header=HeaderGrid(levels=[[]], leaf_count=1, depth=0),
        z_members=[],
        active_z_index=0,
        body=[
            [
                BodyCell(
                    row_index=0,
                    col_index=0,
                    coordinate=CellCoordinate(concept=metric),
                    is_applicable=False,
                    cell_kind="placeholder",
                    open_dimension_info=(
                        {"dimension": dim, "options": (member,), "typed": False},
                    ),
                )
            ]
        ],
    )
    model = TableBodyModel(layout)
    model.set_formatter(None, taxonomy)

    tooltip = model.data(model.index(0, 0), Qt.ItemDataRole.ToolTipRole)

    assert tooltip.startswith("<qt>")
    assert "Métrica" in tooltip
    assert "Importe en libros" in tooltip
    assert "Dimensiones" in tooltip
    assert "Cartera" in tooltip
    assert "Negociación" in tooltip
    model.show_cell_qnames = True
    technical = model.data(model.index(0, 0), Qt.ItemDataRole.ToolTipRole)
    assert "{http://example.com/dim}<b>PortfolioAxis</b>" in technical


@pytest.mark.qt
def test_copy_qname_and_details_from_rich_tooltip(qapp):
    from urllib.parse import quote

    clipboard = QGuiApplication.clipboard()
    previous = clipboard.text()
    expected = "{http://example.test/dim}CCA = 0008\n{http://example.test/met}Amount"
    try:
        copy_cell_metadata(QUrl("bde-copy:" + quote(expected, safe="")))
        assert clipboard.text() == expected
        copy_cell_metadata(QUrl("https://example.test/not-a-copy-link"))
        assert clipboard.text() == expected
    finally:
        clipboard.setText(previous)


@pytest.mark.qt
def test_instance_cell_details_requests_active_mode(qtbot):
    from bde_xbrl_editor.ui.widgets.activity_sidebar import ActivitySidebar

    sidebar = ActivitySidebar(_taxonomy(), visible_indexes=(3,), initial_index=3)
    qtbot.addWidget(sidebar)
    sidebar.set_cell_info_html("<qt>Casilla 0001</qt>")
    browser = sidebar._instance_panel._cell_info_browser
    assert browser.toPlainText() == "Casilla 0001"
    with qtbot.waitSignal(sidebar.cell_info_mode_changed, timeout=1000) as signal:
        browser.anchorClicked.emit(QUrl("bde-mode:qname"))
    assert signal.args == [True]
