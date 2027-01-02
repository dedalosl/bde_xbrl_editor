"""UI regression tests for workspace table chrome and instance table list."""

from __future__ import annotations

import os
from dataclasses import replace
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

pytest.importorskip("PySide6", reason="PySide6 not available - UI tests skipped")

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QComboBox, QStyledItemDelegate, QStyleOptionViewItem, QTableView

from bde_xbrl_editor.instance.constants import BDE_DIM_NS
from bde_xbrl_editor.instance.context_builder import build_dimensional_context
from bde_xbrl_editor.instance.models import (
    BdeEstadoReportado,
    BdePreambulo,
    Fact,
    ReportingEntity,
    ReportingPeriod,
    XbrlInstance,
)
from bde_xbrl_editor.table_renderer.models import (
    BodyCell,
    CellCoordinate,
    ComputedTableLayout,
    HeaderCell,
    HeaderGrid,
)
from bde_xbrl_editor.taxonomy.constants import ARCROLE_DOMAIN_MEMBER
from bde_xbrl_editor.taxonomy.models import (
    BreakdownNode,
    Concept,
    DefinitionArc,
    DimensionModel,
    DomainMember,
    HypercubeModel,
    QName,
    TableDefinitionPWD,
    TaxonomyMetadata,
    TaxonomyStructure,
)
from bde_xbrl_editor.ui.instance_editor_adapter import InstanceEditorAdapter
from bde_xbrl_editor.ui.widgets.activity_sidebar import _InstancePanel
from bde_xbrl_editor.ui.widgets.table_body_model import OPEN_KEY_ROLE
from bde_xbrl_editor.ui.widgets.xbrl_table_view import XbrlTableView


class _LabelResolverStub:
    def __init__(self, mapping: dict[QName, str] | None = None) -> None:
        self._mapping = mapping or {}

    def resolve(self, qname, **kwargs) -> str:
        return self._mapping.get(qname, getattr(qname, "local_name", str(qname)))

    def get_all_labels(self, qname) -> list:
        return []


def test_table_navigation_waits_asynchronously_and_discards_superseded_layout(qtbot, monkeypatch):
    from threading import Event

    from PySide6.QtCore import QThread, Signal

    workers = []

    class ControlledWorker(QThread):
        outcome_ready = Signal()

        def __init__(self, *, table, parent, **kwargs):
            super().__init__(parent)
            self.table_id = table.table_id
            self.release = Event()
            self.release_cleanup = Event()
            self.entered = Event()
            self.cancelled = False
            self.outcome = None
            workers.append(self)

        def cancel(self):
            self.cancelled = True

        def run(self):
            self.entered.set()
            assert self.release.wait(5)
            self.outcome = ("finished", self.table_id, "")
            self.outcome_ready.emit()
            assert self.release_cleanup.wait(5)

    module = "bde_xbrl_editor.ui.widgets.xbrl_table_view"
    monkeypatch.setattr(f"{module}.TableLayoutLoadWorker", ControlledWorker)
    table_a, table_b, table_c = (_table(i, i) for i in ("A", "B", "C"))
    taxonomy = _taxonomy_with_tables(table_a, table_b, table_c)
    view = XbrlTableView()
    qtbot.addWidget(view)
    installed = []
    monkeypatch.setattr(view, "_install_layout", installed.append)

    try:
        view.request_table(table_a, taxonomy)
        qtbot.waitUntil(lambda: bool(workers) and workers[0].entered.is_set())
        view.request_table(table_b, taxonomy)
        view.request_table(table_c, taxonomy)
        # The GUI runs another event turn while worker A is still alive and
        # only the newest queued request can replace it.
        qtbot.waitUntil(lambda: not view._table_request_timer.isActive())
        assert workers[0].cancelled and workers[0].isRunning()
        assert len(workers) == 1
        workers[0].release.set()
        workers[0].release_cleanup.set()
        qtbot.waitUntil(lambda: len(workers) == 2 and workers[1].entered.is_set())
        assert workers[1].table_id == "C"
        assert not installed
        workers[1].release.set()
        qtbot.waitUntil(lambda: installed == ["C"])
        assert workers[1].isRunning()
        workers[1].release_cleanup.set()

        view.request_table(table_b, taxonomy)
        qtbot.waitUntil(lambda: len(workers) == 3 and workers[2].entered.is_set())
        view.clear()
        workers[2].release.set()
        workers[2].release_cleanup.set()
        qtbot.waitUntil(lambda: view._table_load_worker is None)
        assert installed == ["C"]
    finally:
        for worker in workers:
            worker.release.set()
            worker.release_cleanup.set()
        view.shutdown_background_tasks()


def _leaf(label: str) -> BreakdownNode:
    return BreakdownNode(node_type="rule", label=label, is_abstract=False)


def _table(table_id: str, label: str, *, table_code: str | None = None) -> TableDefinitionPWD:
    return TableDefinitionPWD(
        table_id=table_id,
        label=label,
        extended_link_role=f"http://example.com/role/{table_id}",
        x_breakdown=BreakdownNode(node_type="rule", is_abstract=True, children=[_leaf("Column")]),
        y_breakdown=BreakdownNode(node_type="rule", is_abstract=True, children=[_leaf("Row")]),
        table_code=table_code,
    )


def _taxonomy_with_tables(*tables: TableDefinitionPWD) -> TaxonomyStructure:
    return TaxonomyStructure(
        metadata=TaxonomyMetadata(
            name="SmokeTax",
            version="1.0",
            publisher="Test",
            entry_point_path=Path("tax.xsd"),
            loaded_at=datetime(2024, 1, 1),
            declared_languages=("es", "en"),
        ),
        concepts={},
        labels=_LabelResolverStub(),
        presentation={},
        calculation={},
        definition={},
        hypercubes=[],
        dimensions={},
        tables=list(tables),
    )


def _taxonomy_with_single_view_z_axis(table: TableDefinitionPWD) -> TaxonomyStructure:
    dim_qname = QName(namespace="http://example.com/dim", local_name="DimZ", prefix="dim")
    root_member = QName(namespace="http://example.com/mem", local_name="RootMember", prefix="mem")
    member_a = QName(namespace="http://example.com/mem", local_name="MemberA", prefix="mem")
    member_b = QName(namespace="http://example.com/mem", local_name="MemberB", prefix="mem")
    other_member = QName(namespace="http://example.com/mem", local_name="OtherMember", prefix="mem")
    filter_linkrole = "http://example.com/role/filter"

    labels = _LabelResolverStub({
        dim_qname: "Dim Z",
        root_member: "Root Member",
        member_a: "Member A",
        member_b: "Member B",
        other_member: "Other Member",
    })

    return TaxonomyStructure(
        metadata=TaxonomyMetadata(
            name="SmokeTax",
            version="1.0",
            publisher="Test",
            entry_point_path=Path("tax.xsd"),
            loaded_at=datetime(2024, 1, 1),
            declared_languages=("es", "en"),
        ),
        concepts={},
        labels=labels,
        presentation={},
        calculation={},
        definition={
            filter_linkrole: [
                DefinitionArc(
                    arcrole=ARCROLE_DOMAIN_MEMBER,
                    source=root_member,
                    target=member_a,
                    order=1.0,
                    extended_link_role=filter_linkrole,
                    usable=True,
                ),
                DefinitionArc(
                    arcrole=ARCROLE_DOMAIN_MEMBER,
                    source=root_member,
                    target=member_b,
                    order=2.0,
                    extended_link_role=filter_linkrole,
                    usable=True,
                ),
            ]
        },
        hypercubes=[
            HypercubeModel(
                qname=QName(namespace="http://example.com/hc", local_name="hc", prefix="hc"),
                arcrole="all",
                closed=True,
                context_element="scenario",
                primary_items=(),
                dimensions=(dim_qname,),
                extended_link_role=table.extended_link_role,
            )
        ],
        dimensions={
            dim_qname: DimensionModel(
                qname=dim_qname,
                dimension_type="explicit",
                default_member=None,
                domain=None,
                members=(
                    DomainMember(qname=root_member, parent=None, order=1.0),
                    DomainMember(qname=member_a, parent=None, order=1.0),
                    DomainMember(qname=member_b, parent=None, order=2.0),
                    DomainMember(qname=other_member, parent=None, order=3.0),
                ),
            )
        },
        tables=[table],
    )


def _taxonomy_with_filter_only_z_axis(table: TableDefinitionPWD) -> TaxonomyStructure:
    labels = _LabelResolverStub()

    return TaxonomyStructure(
        metadata=TaxonomyMetadata(
            name="SmokeTax",
            version="1.0",
            publisher="Test",
            entry_point_path=Path("tax.xsd"),
            loaded_at=datetime(2024, 1, 1),
            declared_languages=("es", "en"),
        ),
        concepts={},
        labels=labels,
        presentation={},
        calculation={},
        definition={},
        hypercubes=[],
        dimensions={},
        tables=[table],
    )


def _taxonomy_with_open_row_dimension(table: TableDefinitionPWD) -> tuple[TaxonomyStructure, QName, QName]:
    dim_qname = QName(namespace="http://example.com/dim", local_name="OpenDim", prefix="dim")
    member_a = QName(namespace="http://example.com/mem", local_name="MemberA", prefix="mem")
    member_b = QName(namespace="http://example.com/mem", local_name="MemberB", prefix="mem")
    member_c = QName(namespace="http://example.com/mem", local_name="MemberC", prefix="mem")
    concept_qname = QName(namespace="http://example.com/met", local_name="OpenConcept", prefix="met")
    labels = _LabelResolverStub({
        member_a: "Member A",
        member_b: "Member B",
        member_c: "Member C",
        dim_qname: "Open dimension",
        concept_qname: "Open concept",
    })
    taxonomy = TaxonomyStructure(
        metadata=TaxonomyMetadata(
            name="OpenRowsTax",
            version="1.0",
            publisher="Test",
            entry_point_path=Path("tax.xsd"),
            loaded_at=datetime(2024, 1, 1),
            declared_languages=("es", "en"),
        ),
        concepts={},
        labels=labels,
        presentation={},
        calculation={},
        definition={},
        hypercubes=[],
        dimensions={
            dim_qname: DimensionModel(
                qname=dim_qname,
                dimension_type="explicit",
                default_member=None,
                domain=None,
                members=(
                    DomainMember(qname=member_a, parent=None, order=1.0),
                    DomainMember(qname=member_b, parent=None, order=2.0),
                    DomainMember(qname=member_c, parent=None, order=3.0),
                ),
            )
        },
        tables=[table],
    )
    return taxonomy, dim_qname, member_c


def _instance_with_tables(*table_ids: str) -> SimpleNamespace:
    return SimpleNamespace(
        schema_ref_href="http://www.bde.es/example.xsd",
        entity=SimpleNamespace(identifier="ES0001", scheme="http://example.com/entity"),
        period=SimpleNamespace(period_type="instant", instant_date=date(2024, 12, 31)),
        filing_indicators=[SimpleNamespace(template_id=table_id, filed=True) for table_id in table_ids],
        included_table_ids=list(table_ids),
        facts=[],
        contexts={},
        bde_preambulo=BdePreambulo(
            context_ref="cBasico",
            estados_reportados=[
                BdeEstadoReportado(codigo=table_id, blanco=False, context_ref="cBasico")
                for table_id in table_ids
            ],
        ),
        dimensional_configs={},
    )


def _instance_with_filing_indicators(*template_ids: str) -> SimpleNamespace:
    return SimpleNamespace(
        schema_ref_href="http://www.bde.es/example.xsd",
        entity=SimpleNamespace(identifier="ES0001", scheme="http://example.com/entity"),
        period=SimpleNamespace(period_type="instant", instant_date=date(2024, 12, 31)),
        filing_indicators=[SimpleNamespace(template_id=template_id, filed=True) for template_id in template_ids],
        included_table_ids=list(template_ids),
        facts=[],
        contexts={},
        bde_preambulo=BdePreambulo(
            context_ref="cBasico",
            estados_reportados=[
                BdeEstadoReportado(codigo=template_id, blanco=False, context_ref="cBasico")
                for template_id in template_ids
            ],
        ),
        dimensional_configs={},
    )


def _instance_with_z_usage(
    table_id: str,
    dimension_qname: QName,
    selected_member: QName,
) -> SimpleNamespace:
    return SimpleNamespace(
        schema_ref_href="http://www.bde.es/example.xsd",
        entity=SimpleNamespace(identifier="ES0001", scheme="http://example.com/entity"),
        period=SimpleNamespace(period_type="instant", instant_date=date(2024, 12, 31)),
        filing_indicators=[],
        included_table_ids=[table_id],
        facts=[],
        contexts={
            "ctxZ": SimpleNamespace(dimensions={dimension_qname: selected_member}),
        },
        dimensional_configs={
            table_id: SimpleNamespace(
                table_id=table_id,
                dimension_assignments={dimension_qname: selected_member},
            )
        },
        bde_preambulo=None,
    )


def _instance_for_open_rows() -> SimpleNamespace:
    return SimpleNamespace(
        schema_ref_href="http://www.bde.es/example.xsd",
        entity=SimpleNamespace(identifier="ES0001", scheme="http://example.com/entity"),
        period=SimpleNamespace(period_type="instant", instant_date=date(2024, 12, 31)),
        filing_indicators=[],
        included_table_ids=[],
        facts=[],
        contexts={},
        dimensional_configs={},
        bde_preambulo=None,
    )


def _instance_with_open_row_fact(member_qname: QName) -> SimpleNamespace:
    concept_qname = QName(namespace="http://example.com/met", local_name="OpenConcept", prefix="met")
    row_dim_qname = QName(namespace="http://example.com/dim", local_name="OpenDim", prefix="dim")
    agrupacion_dim_qname = QName(namespace=BDE_DIM_NS, local_name="Agrupacion", prefix="bde")
    agrupacion_member = QName(namespace="http://example.com/bde", local_name="AgrupacionIndividual", prefix="bde")
    return SimpleNamespace(
        schema_ref_href="http://www.bde.es/example.xsd",
        entity=SimpleNamespace(identifier="ES0001", scheme="http://example.com/entity"),
        period=SimpleNamespace(period_type="instant", instant_date=date(2024, 12, 31)),
        filing_indicators=[],
        included_table_ids=[],
        facts=[
            SimpleNamespace(
                concept=concept_qname,
                context_ref="ctx_open_dynamic",
                value="10",
                decimals=None,
            )
        ],
        contexts={
            "ctx_open_dynamic": SimpleNamespace(
                dimensions={
                    row_dim_qname: member_qname,
                    agrupacion_dim_qname: agrupacion_member,
                }
            )
        },
        dimensional_configs={},
        bde_preambulo=None,
    )


def _editable_instance_with_open_row_fact(member_qname: QName) -> XbrlInstance:
    concept_qname = QName(namespace="http://example.com/met", local_name="OpenConcept", prefix="met")
    row_dim_qname = QName(namespace="http://example.com/dim", local_name="OpenDim", prefix="dim")
    entity = ReportingEntity(identifier="ES0001", scheme="http://example.com/entity")
    period = ReportingPeriod(period_type="instant", instant_date=date(2024, 12, 31))
    context = build_dimensional_context(entity, period, {row_dim_qname: member_qname})
    return XbrlInstance(
        taxonomy_entry_point=Path("tax.xsd"),
        schema_ref_href="http://www.bde.es/example.xsd",
        entity=entity,
        period=period,
        contexts={context.context_id: context},
        facts=[
            Fact(
                concept=concept_qname,
                context_ref=context.context_id,
                unit_ref=None,
                value="10",
            )
        ],
    )


def _open_row_table() -> TableDefinitionPWD:
    concept_clark = "{http://example.com/met}OpenConcept"
    dim_clark = "{http://example.com/dim}OpenDim"
    member_a = "{http://example.com/mem}MemberA"
    member_b = "{http://example.com/mem}MemberB"
    return TableDefinitionPWD(
        table_id="es_tOPEN_1",
        label="Open rows table",
        extended_link_role="http://example.com/role/es_tOPEN_1",
        x_breakdown=BreakdownNode(node_type="rule", is_abstract=True, children=[_leaf("Column")]),
        y_breakdown=BreakdownNode(
            node_type="rule",
            is_abstract=True,
            children=[
                BreakdownNode(
                    node_type="rule",
                    label="Dynamic section",
                    is_abstract=True,
                    aspect_constraints={"concept": concept_clark},
                    children=[
                        BreakdownNode(
                            node_type="rule",
                            label="Member A row",
                            is_abstract=False,
                            aspect_constraints={
                                "concept": concept_clark,
                                "explicitDimension": {dim_clark: member_a},
                            },
                        ),
                        BreakdownNode(
                            node_type="rule",
                            label="Member B row",
                            is_abstract=False,
                            aspect_constraints={
                                "concept": concept_clark,
                                "explicitDimension": {dim_clark: member_b},
                            },
                        ),
                    ],
                ),
            ],
        ),
    )


def _open_aspect_table() -> TableDefinitionPWD:
    dim_clark = "{http://example.com/dim}OpenDim"
    return TableDefinitionPWD(
        table_id="es_tOPEN_ASPECT",
        label="Open aspect rows table",
        extended_link_role="http://example.com/role/es_tOPEN_ASPECT",
        x_breakdown=BreakdownNode(node_type="rule", is_abstract=True, children=[_leaf("Column")]),
        y_breakdown=BreakdownNode(
            node_type="rule",
            is_abstract=True,
            children=[
                BreakdownNode(
                    node_type="aspect",
                    label="",
                    is_abstract=False,
                    aspect_constraints={"dimensionAspect": dim_clark},
                )
            ],
        ),
    )


def _mixed_open_aspect_table() -> TableDefinitionPWD:
    typed_dim_clark = "{http://example.com/dim}LineName"
    explicit_dim_clark = "{http://example.com/dim}LineCode"
    return TableDefinitionPWD(
        table_id="es_tOPEN_ASPECT_MIXED",
        label="Mixed open aspect rows table",
        extended_link_role="http://example.com/role/es_tOPEN_ASPECT_MIXED",
        x_breakdown=BreakdownNode(node_type="rule", is_abstract=True, children=[_leaf("Column")]),
        y_breakdown=BreakdownNode(
            node_type="rule",
            is_abstract=True,
            children=[
                BreakdownNode(
                    node_type="aspect",
                    label="",
                    is_abstract=False,
                    aspect_constraints={"dimensionAspect": typed_dim_clark},
                ),
                BreakdownNode(
                    node_type="aspect",
                    label="",
                    is_abstract=False,
                    aspect_constraints={"dimensionAspect": explicit_dim_clark},
                ),
            ],
        ),
    )


def _taxonomy_with_mixed_open_row_dimensions(table: TableDefinitionPWD) -> tuple[TaxonomyStructure, QName, QName, QName]:
    typed_dim = QName(namespace="http://example.com/dim", local_name="LineName", prefix="dim")
    explicit_dim = QName(namespace="http://example.com/dim", local_name="LineCode", prefix="dim")
    member_c = QName(namespace="http://example.com/mem", local_name="MemberC", prefix="mem")
    concept_qname = QName(namespace="http://example.com/met", local_name="OpenConcept", prefix="met")
    labels = _LabelResolverStub({
        typed_dim: "Nombre",
        explicit_dim: "Codigo",
        member_c: "Member C",
        concept_qname: "Open concept",
    })
    taxonomy = TaxonomyStructure(
        metadata=TaxonomyMetadata(
            name="OpenRowsTax",
            version="1.0",
            publisher="Test",
            entry_point_path=Path("tax.xsd"),
            loaded_at=datetime(2024, 1, 1),
            declared_languages=("es", "en"),
        ),
        concepts={},
        labels=labels,
        presentation={},
        calculation={},
        definition={},
        hypercubes=[],
        dimensions={
            typed_dim: DimensionModel(
                qname=typed_dim,
                dimension_type="typed",
                default_member=None,
                domain=None,
                members=(),
            ),
            explicit_dim: DimensionModel(
                qname=explicit_dim,
                dimension_type="explicit",
                default_member=None,
                domain=None,
                members=(DomainMember(qname=member_c, parent=None, order=1.0),),
            ),
        },
        tables=[table],
    )
    return taxonomy, typed_dim, explicit_dim, member_c


@pytest.mark.qt
def test_instance_panel_data_presence_checks_only_active_z_slice(qtbot, monkeypatch) -> None:
    table = _table("es_tFI_20-4", "Geo assets", table_code="4530")
    taxonomy = _taxonomy_with_tables(table)
    dim_qname = QName(namespace="http://example.com/dim", local_name="qOOR", prefix="dim")
    member_qname = QName(namespace="http://example.com/mem", local_name="ES", prefix="mem")
    instance = _instance_with_z_usage(table.table_id, dim_qname, member_qname)

    calls: list[tuple[int, dict[QName, QName] | None]] = []

    class _FakeEngine:
        def __init__(self, _taxonomy) -> None:
            pass

        def compute(self, _table, instance=None, z_index=0, z_constraints=None):
            calls.append((z_index, z_constraints))
            return SimpleNamespace(
                body=[[SimpleNamespace(fact_value="1")]],
                z_members=[object(), object(), object()],
            )

    monkeypatch.setattr(
        "bde_xbrl_editor.table_renderer.layout_engine.TableLayoutEngine",
        _FakeEngine,
    )
    monkeypatch.setattr(
        "bde_xbrl_editor.ui.widgets.xbrl_table_view._derive_initial_z_constraints",
        lambda _table, _taxonomy, _instance, layout=None: {dim_qname: member_qname},
    )

    panel = _InstancePanel()
    qtbot.addWidget(panel)
    presence = panel._compute_table_data_presence(instance, taxonomy, [table])

    assert presence == {table.table_id: True}
    assert calls == [(0, {dim_qname: member_qname})]


def test_xbrl_table_view_navigates_to_fact_cell_ignoring_report_level_agrupacion(qtbot) -> None:
    concept_qname = QName(namespace="http://example.com/met", local_name="Amount", prefix="met")
    row_dim_qname = QName(namespace="http://example.com/dim", local_name="RowDim", prefix="dim")
    row_member = QName(namespace="http://example.com/mem", local_name="MemberA", prefix="mem")
    agrupacion_dim = QName(namespace=BDE_DIM_NS, local_name="Agrupacion", prefix="bde")
    agrupacion_member = QName(namespace="http://example.com/bde", local_name="Solo", prefix="bde")
    instance = SimpleNamespace(
        facts=[
            SimpleNamespace(
                concept=concept_qname,
                context_ref="ctx_target",
                value="123",
                decimals=None,
            )
        ],
        contexts={
            "ctx_target": SimpleNamespace(
                dimensions={
                    row_dim_qname: row_member,
                    agrupacion_dim: agrupacion_member,
                },
                typed_dimensions={},
            )
        },
    )
    leaf_node = _leaf("Cell")
    column = HeaderCell("Column", None, 1, 0, True, False, leaf_node)
    row = HeaderCell("Row", None, 1, 0, True, False, leaf_node)
    layout = ComputedTableLayout(
        table_id="T01",
        table_label="Table 01",
        column_header=HeaderGrid([[column]], 1, 1, [column]),
        row_header=HeaderGrid([[row]], 1, 1, [row]),
        z_members=[],
        active_z_index=0,
        body=[
            [
                BodyCell(
                    row_index=0,
                    col_index=0,
                    coordinate=CellCoordinate(
                        concept=concept_qname,
                        explicit_dimensions={row_dim_qname: row_member},
                    ),
                    fact_value="123",
                )
            ]
        ],
    )
    view = XbrlTableView()
    qtbot.addWidget(view)
    view._instance = instance
    view._taxonomy = _taxonomy_with_tables(_table("T01", "Table 01"))
    view._install_layout(layout)

    assert view.navigate_to_fact_cell(
        concept_qname=concept_qname,
        context_ref="ctx_target",
    )
    assert view._body_view.currentIndex().row() == 0
    assert view._body_view.currentIndex().column() == 0


@pytest.mark.qt
def test_instance_panel_data_presence_uses_filing_indicators_before_layout_compute(qtbot, monkeypatch) -> None:
    table_with_data = _table("es_tF1_10", "Derivados", table_code="0010")
    empty_table = _table("es_tF1_11", "Coberturas", table_code="0011")
    taxonomy = _taxonomy_with_tables(table_with_data, empty_table)
    instance = _instance_with_filing_indicators("0010")

    class _ExplodingEngine:
        def __init__(self, _taxonomy) -> None:
            raise AssertionError("layout engine should not be used when filing indicators are available")

    monkeypatch.setattr(
        "bde_xbrl_editor.table_renderer.layout_engine.TableLayoutEngine",
        _ExplodingEngine,
    )

    panel = _InstancePanel()
    qtbot.addWidget(panel)
    presence = panel._compute_table_data_presence(instance, taxonomy, [table_with_data, empty_table])

    assert presence == {
        table_with_data.table_id: True,
        empty_table.table_id: False,
    }


@pytest.mark.qt
def test_instance_panel_shows_table_codes_status_and_search(qtbot, monkeypatch) -> None:
    table_with_data = _table("es_tF1_10", "Derivados", table_code="0010")
    empty_table = _table("es_tF1_11", "Coberturas", table_code="0011")
    taxonomy = _taxonomy_with_tables(table_with_data, empty_table)
    instance = _instance_with_tables("0010", "0011")

    monkeypatch.setattr(
        _InstancePanel,
        "_compute_table_data_presence",
        staticmethod(lambda _instance, _taxonomy, _tables: {
            "es_tF1_10": True,
            "es_tF1_11": False,
        }),
    )

    panel = _InstancePanel()
    qtbot.addWidget(panel)
    panel.show()
    panel.populate(instance, taxonomy)

    assert panel._table_list.count() == 2
    assert "0010  |  es_tF1_10  |  Contains data" in panel._table_list.item(0).text()
    assert panel._table_list.item(0).font().bold()
    assert "0011  |  es_tF1_11  |  Empty" in panel._table_list.item(1).text()

    panel._table_search.setText("0011")
    qtbot.waitUntil(lambda: panel._table_list.count() == 1, timeout=1000)
    assert "Coberturas" in panel._table_list.item(0).text()


@pytest.mark.qt
def test_instance_panel_matches_b_table_indicator_to_t_table(qtbot, monkeypatch) -> None:
    table = _table("es_tFI_20-4", "Geo assets", table_code="4530")
    taxonomy = _taxonomy_with_tables(table)
    instance = _instance_with_filing_indicators("es_bFI_20-4")

    monkeypatch.setattr(
        _InstancePanel,
        "_compute_table_data_presence",
        staticmethod(lambda _instance, _taxonomy, _tables: {table.table_id: False}),
    )

    panel = _InstancePanel()
    qtbot.addWidget(panel)
    panel.show()
    panel.populate(instance, taxonomy)

    assert panel._table_list.count() == 1
    assert "es_tFI_20-4" in panel._table_list.item(0).text()
    assert "Geo assets" in panel._table_list.item(0).text()


@pytest.mark.qt
def test_instance_panel_shows_non_filed_taxonomy_tables(qtbot, monkeypatch) -> None:
    filed_table = _table("es_tF1_10", "Derivados", table_code="0010")
    non_filed_table = _table("es_tF1_11", "Coberturas", table_code="0011")
    taxonomy = _taxonomy_with_tables(filed_table, non_filed_table)
    instance = _instance_with_filing_indicators("0010")

    monkeypatch.setattr(
        _InstancePanel,
        "_compute_table_data_presence",
        staticmethod(lambda _instance, _taxonomy, _tables: {
            filed_table.table_id: True,
            non_filed_table.table_id: False,
        }),
    )

    panel = _InstancePanel()
    qtbot.addWidget(panel)
    panel.show()
    panel.populate(instance, taxonomy)

    assert panel._table_list.count() == 2
    table_texts = [panel._table_list.item(i).text() for i in range(panel._table_list.count())]
    assert any("es_tF1_10" in text for text in table_texts)
    assert any("es_tF1_11" in text for text in table_texts)


@pytest.mark.qt
def test_instance_panel_keeps_taxonomy_order_within_filled_and_empty_groups(
    qtbot, monkeypatch
) -> None:
    first_table = _table("es_tF1_11", "Coberturas", table_code="0011")
    second_table = _table("es_tF1_10", "Derivados", table_code="0010")
    taxonomy = _taxonomy_with_tables(first_table, second_table)
    instance = _instance_with_filing_indicators("0010")

    monkeypatch.setattr(
        _InstancePanel,
        "_compute_table_data_presence",
        staticmethod(lambda _instance, _taxonomy, _tables: {
            first_table.table_id: False,
            second_table.table_id: True,
        }),
    )

    panel = _InstancePanel()
    qtbot.addWidget(panel)
    panel.show()
    panel.populate(instance, taxonomy)

    assert panel._table_list.count() == 2
    assert "es_tF1_10" in panel._table_list.item(0).text()
    assert "Contains data" in panel._table_list.item(0).text()
    assert "es_tF1_11" in panel._table_list.item(1).text()
    assert "Empty" in panel._table_list.item(1).text()


@pytest.mark.qt
def test_instance_panel_groups_filled_tables_first_without_reordering_within_group(
    qtbot, monkeypatch
) -> None:
    first_filled = _table("es_tF1_20", "First filled", table_code="0020")
    second_filled = _table("es_tF1_10", "Second filled", table_code="0010")
    first_empty = _table("es_tF1_30", "First empty", table_code="0030")
    second_empty = _table("es_tF1_11", "Second empty", table_code="0011")
    taxonomy = _taxonomy_with_tables(first_filled, second_filled, first_empty, second_empty)
    instance = _instance_with_filing_indicators("0020", "0010")

    monkeypatch.setattr(
        _InstancePanel,
        "_compute_table_data_presence",
        staticmethod(lambda _instance, _taxonomy, _tables: {
            first_filled.table_id: True,
            second_filled.table_id: True,
            first_empty.table_id: False,
            second_empty.table_id: False,
        }),
    )

    panel = _InstancePanel()
    qtbot.addWidget(panel)
    panel.show()
    panel.populate(instance, taxonomy)

    assert panel._table_list.count() == 4
    texts = [panel._table_list.item(i).text() for i in range(panel._table_list.count())]
    assert "es_tF1_20" in texts[0]
    assert "es_tF1_10" in texts[1]
    assert "es_tF1_30" in texts[2]
    assert "es_tF1_11" in texts[3]


@pytest.mark.qt
def test_instance_panel_edits_bde_filing_indicators_with_checkboxes(qtbot, monkeypatch) -> None:
    table_with_data = _table("es_tF1_10", "Derivados", table_code="0010")
    empty_table = _table("es_tF1_11", "Coberturas", table_code="0011")
    taxonomy = _taxonomy_with_tables(table_with_data, empty_table)
    instance = _instance_with_tables("0010", "0011")
    editor = InstanceEditorAdapter(instance)

    monkeypatch.setattr(
        _InstancePanel,
        "_compute_table_data_presence",
        staticmethod(lambda _instance, _taxonomy, _tables: {
            "es_tF1_10": True,
            "es_tF1_11": False,
        }),
    )

    panel = _InstancePanel()
    qtbot.addWidget(panel)
    panel.show()
    panel.populate(instance, taxonomy)
    panel.set_editor(editor)
    panel.set_editing_enabled(False)

    assert panel._fi_list.count() == 2
    assert not panel._fi_list.isHidden()
    assert panel._fi_list.isEnabled()
    first_item = panel._fi_list.item(0)
    assert first_item.checkState() == Qt.CheckState.Checked
    assert not bool(first_item.flags() & Qt.ItemFlag.ItemIsUserCheckable)

    first_item.setCheckState(Qt.CheckState.Unchecked)

    assert instance.filing_indicators[0].filed is True
    panel.set_editing_enabled(True)
    assert panel._fi_list.isEnabled()
    assert bool(first_item.flags() & Qt.ItemFlag.ItemIsUserCheckable)

    first_item.setCheckState(Qt.CheckState.Checked)
    first_item.setCheckState(Qt.CheckState.Unchecked)

    assert instance.filing_indicators[0].filed is False
    assert instance.bde_preambulo is not None
    assert instance.bde_preambulo.estados_reportados[0].blanco is True


@pytest.mark.qt
def test_xbrl_table_view_uses_editing_switch_instead_of_passive_mode_pills(qtbot) -> None:
    table = _table("es_tF1_10", "Derivados", table_code="0010")
    taxonomy = _taxonomy_with_tables(table)
    instance = MagicMock()
    instance.facts = []
    instance.contexts = {}

    view = XbrlTableView()
    qtbot.addWidget(view)
    view.resize(960, 640)
    view.show()
    view.set_table(table, taxonomy, instance)

    qtbot.waitUntil(lambda: not view._editing_switch.isHidden(), timeout=1000)
    assert view._editing_switch.text() == "Editing mode off"
    assert view._body_view.editTriggers() == QTableView.EditTrigger.NoEditTriggers
    assert "0010  |  es_tF1_10" in view._subtitle_label.text()

    qtbot.mouseClick(view._editing_switch, Qt.MouseButton.LeftButton)
    assert view._editing_switch.text() == "Editing mode on"
    assert view._body_view.editTriggers() != QTableView.EditTrigger.NoEditTriggers


@pytest.mark.qt
@pytest.mark.parametrize("numbered", [True, False])
def test_z_selector_groups_only_numbered_compound_slices(qtbot, numbered) -> None:
    dim_a = "{http://example.com/dim}CPS"
    dim_b = "{http://example.com/dim}CPZ"
    first = "{http://example.com/mem}First"
    second = "{http://example.com/mem}Second"
    detail = "{http://example.com/mem}Detail"
    table = replace(
        _table("grouped", "Grouped views"),
        z_breakdowns=(BreakdownNode(node_type="rule", is_abstract=True, children=[
            BreakdownNode(
                node_type="rule",
                rc_code="001" if numbered else None,
                label="First cut",
                aspect_constraints={"explicitDimension": {dim_a: first, dim_b: detail}},
            ),
            BreakdownNode(
                node_type="rule",
                rc_code="002" if numbered else None,
                label="Second cut",
                aspect_constraints={"explicitDimension": {dim_a: second, dim_b: first}},
            ),
        ]),),
    )
    view = XbrlTableView()
    qtbot.addWidget(view)
    view.set_table(table, _taxonomy_with_tables(table))
    combos = view._z_selector.findChildren(QComboBox)
    if not numbered:
        assert len(combos) == 2
        return

    assert len(combos) == 1
    combo = combos[0]
    assert [combo.itemText(i) for i in range(combo.count())] == [
        "001 · First cut", "002 · Second cut",
    ]
    assert combo.itemData(1, Qt.ItemDataRole.ToolTipRole) == (
        f"{dim_a} → {second}\n{dim_b} → {first}"
    )
    combo.setCurrentIndex(1)
    qtbot.waitUntil(lambda: view._layout is not None and view._layout.active_z_index == 1)
    assert view._layout.active_z_constraints == {
        QName.from_clark(dim_a): QName.from_clark(second),
        QName.from_clark(dim_b): QName.from_clark(first),
    }
    assert f"{dim_a} → {second}" in view._z_selector.findChild(QComboBox).toolTip()


@pytest.mark.qt
@pytest.mark.parametrize("background", [False, True])
def test_xbrl_table_view_shows_allowed_z_axis_members_in_selector_for_single_view_table(
    qtbot, background,
) -> None:
    table = TableDefinitionPWD(
        table_id="es_tF1_20",
        label="Configured Z table",
        extended_link_role="http://example.com/role/es_tF1_20",
        x_breakdown=BreakdownNode(node_type="rule", is_abstract=True, children=[_leaf("Column")]),
        y_breakdown=BreakdownNode(node_type="rule", is_abstract=True, children=[_leaf("Row")]),
        z_breakdowns=(
            BreakdownNode(
                node_type="aspect",
                label="Configured view",
                is_abstract=False,
                aspect_constraints={
                    "dimensionAspect": "{http://example.com/dim}DimZ",
                    "explicitDimensionFilters": [
                        {
                            "dimension": "{http://example.com/dim}DimZ",
                            "members": [
                                {
                                    "member": "{http://example.com/mem}RootMember",
                                    "linkrole": "http://example.com/role/filter",
                                    "arcrole": ARCROLE_DOMAIN_MEMBER,
                                    "axis": "descendant",
                                }
                            ],
                            "complement": False,
                        }
                    ],
                },
            ),
        ),
    )
    taxonomy = _taxonomy_with_single_view_z_axis(table)

    view = XbrlTableView()
    qtbot.addWidget(view)
    view.resize(960, 640)
    view.show()
    if background:
        with qtbot.waitSignal(view.layout_ready, timeout=10000):
            view.request_table(table, taxonomy)
    else:
        view.set_table(table, taxonomy)

    dim_qname = QName(namespace="http://example.com/dim", local_name="DimZ", prefix="dim")
    assert view._z_selector is not None
    combo = view._z_selector._combo_by_dimension[dim_qname]
    assert combo.count() == 2
    assert combo.itemText(0) == "Member A"
    assert combo.itemText(1) == "Member B"
    assert view._z_axis_summary_label.isHidden()


@pytest.mark.qt
def test_xbrl_table_view_shows_filter_only_z_axis_members_in_selector_without_hypercube_models(qtbot) -> None:
    table = TableDefinitionPWD(
        table_id="es_tF1_21",
        label="Filter-only Z table",
        extended_link_role="http://example.com/role/es_tF1_21",
        x_breakdown=BreakdownNode(node_type="rule", is_abstract=True, children=[_leaf("Column")]),
        y_breakdown=BreakdownNode(node_type="rule", is_abstract=True, children=[_leaf("Row")]),
        z_breakdowns=(
            BreakdownNode(
                node_type="aspect",
                label="Configured view",
                is_abstract=False,
                aspect_constraints={
                    "dimensionAspect": "{http://example.com/dim}DimZ",
                    "explicitDimensionFilters": [
                        {
                            "dimension": "{http://example.com/dim}DimZ",
                            "members": [
                                {
                                    "member": "{http://example.com/mem}RootMember",
                                    "linkrole": "http://example.com/role/filter",
                                    "arcrole": ARCROLE_DOMAIN_MEMBER,
                                    "axis": "descendant",
                                    "resolved_members": [
                                        "{http://example.com/mem}ChildA",
                                        "{http://example.com/mem}ChildB",
                                    ],
                                }
                            ],
                            "complement": False,
                        }
                    ],
                },
            ),
        ),
    )
    taxonomy = _taxonomy_with_filter_only_z_axis(table)

    view = XbrlTableView()
    qtbot.addWidget(view)
    view.resize(960, 640)
    view.show()
    view.set_table(table, taxonomy, None)

    dim_qname = QName(namespace="http://example.com/dim", local_name="DimZ", prefix="dim")
    assert view._z_selector is not None
    combo = view._z_selector._combo_by_dimension[dim_qname]
    assert combo.count() == 2
    assert combo.itemText(0) == "ChildA"
    assert combo.itemText(1) == "ChildB"
    assert view._z_axis_summary_label.isHidden()


@pytest.mark.qt
def test_xbrl_table_view_prioritises_instance_z_values_and_rerenders_on_change(qtbot) -> None:
    dim_qname = QName(namespace="http://example.com/dim", local_name="DimZ", prefix="dim")
    member_a = QName(namespace="http://example.com/mem", local_name="MemberA", prefix="mem")
    member_b = QName(namespace="http://example.com/mem", local_name="MemberB", prefix="mem")
    table = TableDefinitionPWD(
        table_id="es_tF1_22",
        label="Editable Z table",
        extended_link_role="http://example.com/role/es_tF1_22",
        x_breakdown=BreakdownNode(node_type="rule", is_abstract=True, children=[_leaf("Column")]),
        y_breakdown=BreakdownNode(node_type="rule", is_abstract=True, children=[_leaf("Row")]),
        z_breakdowns=(
            BreakdownNode(
                node_type="aspect",
                label="Configured view",
                is_abstract=False,
                aspect_constraints={
                    "dimensionAspect": "{http://example.com/dim}DimZ",
                    "explicitDimensionFilters": [
                        {
                            "dimension": "{http://example.com/dim}DimZ",
                            "members": [
                                {
                                    "member": "{http://example.com/mem}RootMember",
                                    "linkrole": "http://example.com/role/filter",
                                    "arcrole": ARCROLE_DOMAIN_MEMBER,
                                    "axis": "descendant",
                                }
                            ],
                            "complement": False,
                        }
                    ],
                },
            ),
        ),
    )
    taxonomy = _taxonomy_with_single_view_z_axis(table)
    instance = _instance_with_z_usage(table.table_id, dim_qname, member_b)

    view = XbrlTableView()
    qtbot.addWidget(view)
    view.resize(960, 640)
    view.show()
    view.set_table(table, taxonomy, instance)

    assert view._z_selector is not None
    combo = view._z_selector._combo_by_dimension[dim_qname]
    assert combo.itemText(0) == "Member B"
    assert combo.itemText(1) == "Member A"
    assert view._layout is not None
    assert view._layout.body[0][0].coordinate.explicit_dimensions == {dim_qname: member_b}

    combo.setCurrentIndex(1)
    qtbot.waitUntil(
        lambda: view._layout is not None
        and view._layout.body[0][0].coordinate.explicit_dimensions == {dim_qname: member_a},
        timeout=5000,
    )
    assert (
        instance.dimensional_configs[table.table_id].dimension_assignments[dim_qname]
        == member_a
    )


@pytest.mark.qt
@pytest.mark.parametrize("with_instance", [False, True])
def test_numbered_rows_with_repeated_dimensions_are_not_open(qtbot, with_instance) -> None:
    base = _open_row_table()
    group = base.y_breakdown.children[0]
    # Covers both row-code conventions and repeated groups using the same dimension.
    numbered = replace(group, children=[
        replace(group.children[0], rc_code="270"),
        replace(group.children[1], fin_code="28"),
    ])
    table = replace(base, y_breakdown=replace(base.y_breakdown, children=[
        numbered,
        replace(numbered, children=[
            replace(numbered.children[0], rc_code="350"),
            replace(numbered.children[1], fin_code="36"),
        ]),
    ]))
    taxonomy, _, member_c = _taxonomy_with_open_row_dimension(table)
    instance = _instance_with_open_row_fact(member_c) if with_instance else None
    view = XbrlTableView()
    qtbot.addWidget(view)
    view.set_table(table, taxonomy, instance)

    assert view._layout is not None
    assert view._layout.column_header.leaf_count == 1
    assert len(view._layout.body) == 6
    assert not view._open_row_candidates
    assert all(row[0].rc_code != "999" for row in view._layout.row_header.levels)
    if instance is not None:
        assert len(instance.facts) == 1


@pytest.mark.qt
def test_taxonomy_view_shows_dummy_open_row_for_open_breakdown_table(qtbot) -> None:
    table = _open_row_table()
    taxonomy, _, _ = _taxonomy_with_open_row_dimension(table)

    view = XbrlTableView()
    qtbot.addWidget(view)
    view.resize(960, 640)
    view.show()
    view.set_table(table, taxonomy, None)

    assert view._layout is not None
    labels = [row[0].label for row in view._layout.row_header.levels]
    rendered_labels = [view._row_header._section_cells[i].label for i in range(len(view._row_header._section_cells))]
    rendered_texts = [view._row_header._section_cells[i].label if view._row_header._section_cells[i].rc_code is None else f"{view._row_header._section_cells[i].label} ({view._row_header._section_cells[i].rc_code})" for i in range(len(view._row_header._section_cells))]
    assert labels == ["Dynamic section", "Member A row", "Member B row", "Open row"]
    assert rendered_labels[-1] == "Open row"
    assert rendered_texts[-1] == "Open row (999)"


@pytest.mark.qt
def test_instance_view_can_add_dynamic_open_row(qtbot, monkeypatch) -> None:
    table = _open_row_table()
    taxonomy, _, member_c = _taxonomy_with_open_row_dimension(table)
    instance = _instance_for_open_rows()

    selections = iter([("Member C", True)])
    monkeypatch.setattr(
        "bde_xbrl_editor.ui.widgets.xbrl_table_view.QInputDialog.getItem",
        lambda *args, **kwargs: next(selections),
    )

    view = XbrlTableView()
    qtbot.addWidget(view)
    view.resize(960, 640)
    view.show()
    view.set_table(table, taxonomy, instance)

    qtbot.mouseClick(view._editing_switch, Qt.MouseButton.LeftButton)
    assert view._add_open_row_button.isHidden()

    model = view._body_view.model()
    assert model.setData(
        model.index(3, 0),
        "{http://example.com/mem}MemberC",
        Qt.ItemDataRole.EditRole,
    )

    assert view._layout is not None
    labels = [row[0].label for row in view._layout.row_header.levels]
    assert labels[:3] == ["Dynamic section", "Member A row", "Member B row"]
    assert labels[3] == "Open row"
    assert view._row_header._section_cells[3].rc_code == "999"
    assert view._layout.body[3][0].open_key_member == member_c
    assert (
        "{http://example.com/mem}MemberC"
        in view._open_row_members_by_table[table.table_id][view._open_row_candidates[0]["signature"]]
    )


@pytest.mark.qt
def test_instance_view_shows_open_rows_already_present_in_file(qtbot) -> None:
    table = _open_row_table()
    taxonomy, _, member_c = _taxonomy_with_open_row_dimension(table)
    instance = _instance_with_open_row_fact(member_c)

    view = XbrlTableView()
    qtbot.addWidget(view)
    view.resize(960, 640)
    view.show()
    view.set_table(table, taxonomy, instance)

    assert view._layout is not None
    labels = [row[0].label for row in view._layout.row_header.levels]
    assert labels[:3] == ["Dynamic section", "Member A row", "Member B row"]
    assert labels[3] == "Open row"
    assert view._row_header._section_cells[3].rc_code == "999"
    assert view._layout.body[3][0].open_key_member == member_c


@pytest.mark.qt
def test_instance_view_keeps_single_placeholder_open_row_when_no_dynamic_rows_exist(qtbot) -> None:
    table = _open_row_table()
    taxonomy, _, _ = _taxonomy_with_open_row_dimension(table)
    instance = _instance_for_open_rows()

    view = XbrlTableView()
    qtbot.addWidget(view)
    view.resize(960, 640)
    view.show()
    view.set_table(table, taxonomy, instance)

    assert view._layout is not None
    labels = [row[0].label for row in view._layout.row_header.levels]
    assert labels == ["Dynamic section", "Member A row", "Member B row", "Open row"]
    placeholder_rows = [row[0] for row in view._layout.row_header.levels if row[0].label == "Open row"]
    assert len(placeholder_rows) == 1
    assert placeholder_rows[0].rc_code == "999"


@pytest.mark.qt
def test_open_row_placeholder_includes_key_column_with_available_members(qtbot) -> None:
    table = _open_row_table()
    taxonomy, dim_qname, member_c = _taxonomy_with_open_row_dimension(table)
    instance = _instance_for_open_rows()

    view = XbrlTableView()
    qtbot.addWidget(view)
    view.resize(960, 640)
    view.show()
    view.set_table(table, taxonomy, instance)

    assert view._layout is not None
    assert view._layout.column_header.leaf_count == 2
    assert view._layout.column_header.levels[0][0].label == "Open dimension"

    placeholder_key_cell = view._layout.body[3][0]
    assert placeholder_key_cell.cell_kind == "open-key"
    assert placeholder_key_cell.open_key_dimension == dim_qname
    assert placeholder_key_cell.open_key_member is None
    assert placeholder_key_cell.open_key_options == (member_c,)

    model = view._body_view.model()
    index = model.index(3, 0)
    role_data = index.data(OPEN_KEY_ROLE)
    assert role_data is not None
    assert role_data["dimension"] == dim_qname
    assert role_data["options"] == (member_c,)


@pytest.mark.qt
def test_taxonomy_view_shows_placeholder_for_aspect_open_table(qtbot) -> None:
    table = _open_aspect_table()
    taxonomy, dim_qname, member_c = _taxonomy_with_open_row_dimension(table)

    view = XbrlTableView()
    qtbot.addWidget(view)
    view.resize(960, 640)
    view.show()
    view.set_table(table, taxonomy, None)

    assert view._layout is not None
    assert [row[0].label for row in view._layout.row_header.levels] == ["Open row"]
    assert view._layout.row_header.levels[0][0].rc_code == "999"
    assert view._layout.column_header.levels[0][0].label == "Open dimension"
    assert view._layout.body[0][0].cell_kind == "open-key"
    assert view._layout.body[0][0].open_key_dimension == dim_qname
    assert member_c in view._layout.body[0][0].open_key_options


@pytest.mark.qt
def test_single_root_aspect_adds_typed_key_before_first_fact_column(qtbot) -> None:
    dimension = QName.from_clark("{http://example.com/dim}LEC")
    concept = QName.from_clark("{http://example.com/met}si288")
    table = TableDefinitionPWD(
        table_id="es_tFI_151-1",
        label="FI 151-1",
        extended_link_role="http://example.com/role/es_tFI_151-1",
        x_breakdown=BreakdownNode(
            node_type="rule",
            is_abstract=True,
            children=[
                BreakdownNode(
                    node_type="rule",
                    label="Código LEI",
                    rc_code="010",
                    fin_code="100",
                    aspect_constraints={"concept": str(concept)},
                )
            ],
        ),
        y_breakdown=BreakdownNode(
            node_type="aspect",
            aspect_constraints={"dimensionAspect": str(dimension)},
        ),
    )
    taxonomy = _taxonomy_with_tables(table)
    view = XbrlTableView()
    qtbot.addWidget(view)
    view.set_table(table, taxonomy, _instance_for_open_rows())

    layout = view._layout
    assert [(row[0].label, row[0].rc_code) for row in layout.row_header.levels] == [("Open row", "999")]
    assert [cell.rc_code for cell in layout.column_header.ordered_leaves] == [None, "010"]
    key, placeholder = layout.body[0]
    assert key.cell_kind == "open-key"
    assert view._body_view.model().index(0, 0).data(OPEN_KEY_ROLE)["dimension"] == dimension
    assert placeholder.cell_kind == "placeholder"
    assert placeholder.cell_code == "0100"
    assert key.cell_code is None
    assert not placeholder.is_applicable

    assert view._handle_open_key_edit(0, 0, "Entidad A")
    key, fact = view._layout.body[0]
    assert key.open_key_text == "Entidad A"
    assert fact.cell_kind == "fact"
    assert fact.cell_code is None
    assert fact.coordinate.concept == concept
    assert fact.coordinate.typed_dimensions == {dimension: "Entidad A"}
    assert [
        (cell.label, cell.rc_code) for cell in view._row_header._section_cells
    ] == [("Open row", "999"), ("Open row", "999")]


@pytest.mark.qt
def test_aspect_open_rows_preserve_free_text_keys_from_stored_rows(qtbot) -> None:
    table = _mixed_open_aspect_table()
    taxonomy, typed_dim, explicit_dim, member_c = _taxonomy_with_mixed_open_row_dimensions(table)

    view = XbrlTableView()
    view._open_aspect_rows_by_table[table.table_id] = [  # noqa: SLF001
        {
            f"{{{typed_dim.namespace}}}{typed_dim.local_name}": "Entidad A",
            f"{{{explicit_dim.namespace}}}{explicit_dim.local_name}": (
                f"{{{member_c.namespace}}}{member_c.local_name}"
            ),
        }
    ]
    qtbot.addWidget(view)
    view.resize(960, 640)
    view.show()
    view.set_table(table, taxonomy, None)

    assert view._layout is not None
    assert view._layout.body[0][0].cell_kind == "open-key"
    assert view._layout.body[0][0].open_key_text == "Entidad A"
    assert view._layout.body[0][0].open_key_options == ()
    assert view._layout.body[0][1].open_key_member == member_c
    header = view._row_header._section_cells[0]
    assert (header.label, header.rc_code) == ("Open row", "999")


@pytest.mark.qt
def test_refresh_instance_does_not_duplicate_open_key_columns(qtbot) -> None:
    table = _mixed_open_aspect_table()
    taxonomy, typed_dim, explicit_dim, member_c = _taxonomy_with_mixed_open_row_dimensions(table)

    view = XbrlTableView()
    view._open_aspect_rows_by_table[table.table_id] = [  # noqa: SLF001
        {
            f"{{{typed_dim.namespace}}}{typed_dim.local_name}": "Entidad A",
            f"{{{explicit_dim.namespace}}}{explicit_dim.local_name}": (
                f"{{{member_c.namespace}}}{member_c.local_name}"
            ),
        }
    ]
    qtbot.addWidget(view)
    view.resize(960, 640)
    view.show()
    view.set_table(table, taxonomy, _instance_for_open_rows())

    assert view._layout is not None
    initial_col_count = view._layout.column_header.leaf_count
    initial_headers = [cell.label for cell in view._layout.column_header.levels[0][:2]]

    view.refresh_instance(_instance_for_open_rows())

    assert view._layout is not None
    assert view._layout.column_header.leaf_count == initial_col_count
    assert [cell.label for cell in view._layout.column_header.levels[0][:2]] == initial_headers
    assert [cell.cell_kind for cell in view._layout.body[0][:2]] == ["open-key", "open-key"]


@pytest.mark.qt
def test_known_enum_fact_cells_publish_dropdown_options() -> None:
    from bde_xbrl_editor.taxonomy.models import Concept
    from bde_xbrl_editor.ui.widgets.xbrl_table_view import _apply_taxonomy_fact_options

    table = _table("es_tFI_40-1", "Table 40-1")
    concept = QName(namespace="http://example.com/met", local_name="qBVQ", prefix="met")
    concept_def = Concept(
        qname=concept,
        data_type=QName(namespace="http://www.xbrl.org/2003/instance", local_name="QNameItemType"),
        period_type="instant",
        enumeration_values=("eba_qSC:qx3", "eba_qSC:qx4"),
    )
    meta = TaxonomyMetadata(
        name="t",
        version="1",
        publisher="p",
        entry_point_path=Path("/tmp/x.xsd"),
        loaded_at=datetime.now(),
        declared_languages=("en",),
    )
    taxonomy = TaxonomyStructure(
        metadata=meta,
        concepts={concept: concept_def},
        labels=MagicMock(),
        presentation={},
        calculation={},
        definition={},
        hypercubes=(),
        dimensions={},
        tables=(),
    )
    body_cell = SimpleNamespace(
        row_index=0,
        col_index=0,
        coordinate=SimpleNamespace(concept=concept, explicit_dimensions={}),
        cell_kind="fact",
        fact_options=(),
    )
    layout = SimpleNamespace(table_id=table.table_id, body=[[body_cell]])

    updated = _apply_taxonomy_fact_options(layout, taxonomy=taxonomy)

    assert updated.body[0][0].fact_options == ("eba_qSC:qx3", "eba_qSC:qx4")


@pytest.mark.qt
def test_editing_open_row_key_creates_dynamic_row_coordinates(qtbot) -> None:
    table = _open_row_table()
    taxonomy, dim_qname, member_c = _taxonomy_with_open_row_dimension(table)
    instance = _instance_for_open_rows()

    view = XbrlTableView()
    qtbot.addWidget(view)
    view.resize(960, 640)
    view.show()
    view.set_table(table, taxonomy, instance)

    model = view._body_view.model()
    assert model.setData(
        model.index(3, 0),
        "{http://example.com/mem}MemberC",
        Qt.ItemDataRole.EditRole,
    )

    assert view._layout is not None
    labels = [row[0].label for row in view._layout.row_header.levels]
    assert labels[:3] == ["Dynamic section", "Member A row", "Member B row"]
    assert labels[3] == "Open row"
    assert view._row_header._section_cells[3].rc_code == "999"

    dynamic_key_cell = view._layout.body[3][0]
    dynamic_fact_cell = view._layout.body[3][1]
    assert dynamic_key_cell.cell_kind == "open-key"
    assert dynamic_key_cell.open_key_member == member_c
    assert dynamic_fact_cell.cell_kind == "fact"
    assert dynamic_fact_cell.coordinate.explicit_dimensions == {dim_qname: member_c}


@pytest.mark.qt
def test_editing_existing_open_row_key_migrates_fact_context(qtbot) -> None:
    table = _open_row_table()
    taxonomy, dim_qname, member_c = _taxonomy_with_open_row_dimension(table)
    member_d = QName(namespace="http://example.com/mem", local_name="MemberD", prefix="mem")
    dim_model = taxonomy.dimensions[dim_qname]
    taxonomy.dimensions[dim_qname] = DimensionModel(
        qname=dim_model.qname,
        dimension_type=dim_model.dimension_type,
        default_member=dim_model.default_member,
        domain=dim_model.domain,
        members=dim_model.members + (DomainMember(qname=member_d, parent=None, order=4.0),),
    )
    taxonomy.labels._mapping[member_d] = "Member D"  # type: ignore[attr-defined]  # noqa: SLF001
    instance = _editable_instance_with_open_row_fact(member_c)
    editor = InstanceEditorAdapter(instance)

    view = XbrlTableView()
    view.set_editor(editor)
    qtbot.addWidget(view)
    view.resize(960, 640)
    view.show()
    view.set_table(table, taxonomy, instance)

    model = view._body_view.model()
    assert model.setData(
        model.index(3, 0),
        "{http://example.com/mem}MemberD",
        Qt.ItemDataRole.EditRole,
    )

    assert len(instance.facts) == 1
    moved_fact = instance.facts[0]
    moved_context = instance.contexts[moved_fact.context_ref]
    assert moved_context.dimensions == {dim_qname: member_d}
    assert moved_fact.value == "10"
    assert instance.has_unsaved_changes


@pytest.mark.qt
def test_collapsible_section_arrow_matches_open_state(qtbot) -> None:
    section = _InstancePanel()
    qtbot.addWidget(section)
    section.show()

    assert section._tables_section._btn.text().startswith("▾")
    section._tables_section._btn.click()
    assert section._tables_section._btn.text().startswith("▸")
    section._tables_section._btn.click()
    assert section._tables_section._btn.text().startswith("▾")


@pytest.mark.qt
def test_large_table_scrolls_without_growing_its_window(qtbot, monkeypatch, tmp_path) -> None:
    from bde_xbrl_editor.ui.main_window import MainWindow
    from bde_xbrl_editor.ui.widgets import loader_settings_dialog
    from bde_xbrl_editor.ui.widgets.z_axis_selector import (
        ZAxisDimension,
        ZAxisOption,
        ZAxisSelector,
    )

    monkeypatch.setattr(loader_settings_dialog, "_SETTINGS_FILE", tmp_path / "settings.json")
    monkeypatch.setattr(MainWindow, "_select_first_taxonomy_table", lambda self: None)
    title = "Información financiera de gran tamaño " * 70
    table = _table("T-large", title)
    window = MainWindow()
    qtbot.addWidget(window)
    window._current_taxonomy = _taxonomy_with_tables(table)
    window._setup_browser_layout()
    window.resize(750, 540)
    window.show()
    screen = window.screen().availableGeometry()
    qtbot.waitUntil(lambda: screen.contains(window.frameGeometry()))
    original_size = window.size()

    rows, columns = 200, 48
    node = _leaf("Cell")
    row_leaves = [HeaderCell(f"Row {r}", None, 1, 0, True, False, node) for r in range(rows)]
    col_leaves = [HeaderCell(f"Column {c}", None, 1, 0, True, False, node) for c in range(columns)]
    coordinate = CellCoordinate(concept=QName("urn:test", "Amount"))
    layout = ComputedTableLayout(
        table_id=table.table_id,
        table_label=title,
        column_header=HeaderGrid([col_leaves], columns, 1, col_leaves),
        row_header=HeaderGrid([[row] for row in row_leaves], rows, 1, row_leaves),
        z_members=[],
        active_z_index=0,
        body=[
            [BodyCell(row_index=r, col_index=c, coordinate=coordinate) for c in range(columns)]
            for r in range(rows)
        ],
    )
    view = window._table_view
    assert view is not None
    window._context_title_label.setText(title)
    window._context_meta_label.setText(title)
    view._install_layout(layout)
    member = QName("urn:test", "Member")
    selector = ZAxisSelector(
        [ZAxisDimension(member, title, (ZAxisOption(member, title),))], parent=view,
    )
    view._outer_layout.insertWidget(1, selector)

    body = view._body_view
    qtbot.waitUntil(
        lambda: body.horizontalScrollBar().maximum() > 0 and body.verticalScrollBar().maximum() > 0,
    )
    assert window.size() == original_size
    assert screen.contains(window.frameGeometry())
    assert view._title_label.toolTip() == title

    last = body.model().index(rows - 1, columns - 1)
    horizontal, vertical = body.horizontalScrollBar(), body.verticalScrollBar()

    def scroll_to_end():
        # Qt can update the ranges again after the custom headers settle.
        horizontal.setValue(horizontal.maximum())
        vertical.setValue(vertical.maximum())
        return body.viewport().rect().intersects(body.visualRect(last))

    qtbot.waitUntil(scroll_to_end)
    assert horizontal.value() > 0 and vertical.value() > 0

    window.resize(screen.width() * 2, screen.height() * 2)
    qtbot.waitUntil(lambda: screen.contains(window.frameGeometry()))


def test_prefetch_follows_visible_order_and_reuses_layout_after_rule_hydration(qtbot):
    from dataclasses import replace

    a, b, c = (_table(i, i) for i in "ABC")
    taxonomy = _taxonomy_with_tables(a, b, c)
    instance = _instance_with_tables("A", "C")
    view = XbrlTableView()
    qtbot.addWidget(view)
    displayed = []
    view.layout_ready.connect(lambda layout: displayed.append(layout.table_id))
    try:
        view.request_table(a, taxonomy, instance, navigation_order=(a, c))
        qtbot.waitUntil(lambda: id(c) in view._prefetched)
        assert set(view._prefetched) == {id(c)}
        assert displayed == ["A"]
        prepared = view._prefetched[id(c)][1]
        with qtbot.waitSignal(view.layout_ready):
            view.request_table(c, replace(taxonomy), instance)
        assert view._layout is prepared
        assert id(c) not in view._prefetched
        assert displayed == ["A", "C"]
    finally:
        view.shutdown_background_tasks()


def test_prefetch_drops_edits_language_and_document_changes(qtbot):
    from dataclasses import replace

    a, b = (_table(i, i) for i in "AB")
    taxonomy = _taxonomy_with_tables(a, b)
    instance = _instance_with_tables("A", "B")
    view = XbrlTableView()
    qtbot.addWidget(view)
    try:
        view.request_table(a, taxonomy, instance)
        qtbot.waitUntil(lambda: id(b) in view._prefetched)
        view.refresh_instance(instance)
        assert not view._prefetched
        view.request_table(a, taxonomy, instance)
        qtbot.waitUntil(lambda: id(b) in view._prefetched)
        view.set_language_preference(["en"])
        assert not view._prefetched
        qtbot.waitUntil(lambda: id(b) in view._prefetched)
        stale = view._prefetched[id(b)][1]
        with qtbot.waitSignal(view.layout_ready):
            view.request_table(b, replace(taxonomy, dimensions={}), instance)
        assert view._layout is not stale
        qtbot.waitUntil(lambda: id(a) in view._prefetched)
        view.clear()
        assert not view._prefetched
        assert not view._prefetch_timer.isActive()
    finally:
        view.shutdown_background_tasks()


def test_prefetch_respects_cell_budget_without_limiting_selected_tables(qtbot, monkeypatch):
    from dataclasses import replace

    from bde_xbrl_editor.ui.widgets import xbrl_table_view

    monkeypatch.setattr(xbrl_table_view, "_PREFETCH_MAX_CELLS", 1)
    a, b, c, d = (_table(i, i) for i in "ABCD")
    b = replace(b, y_breakdown=replace(b.y_breakdown, children=[_leaf("1"), _leaf("2")]))
    taxonomy = _taxonomy_with_tables(a, b, c, d)
    view = XbrlTableView()
    qtbot.addWidget(view)
    try:
        view.request_table(a, taxonomy)
        qtbot.waitUntil(lambda: id(c) in view._prefetched)
        assert set(view._prefetched) == {id(c)}
        assert view._error_banner.isHidden()
        with qtbot.waitSignal(view.layout_ready):
            view.request_table(b, taxonomy)
        assert len(view._layout.body) == 2
    finally:
        view.shutdown_background_tasks()


def test_navigation_cancels_running_prefetch_without_displaying_it(qtbot, monkeypatch):
    from threading import Event

    from bde_xbrl_editor.table_renderer.layout_engine import TableLayoutEngine

    a, b, c = (_table(i, i) for i in "ABC")
    taxonomy = _taxonomy_with_tables(a, b, c)
    view = XbrlTableView()
    qtbot.addWidget(view)
    started, release = Event(), Event()
    compute = TableLayoutEngine.compute
    displayed = []
    view.layout_ready.connect(lambda layout: displayed.append(layout.table_id))

    def pause_background(engine, table, **kwargs):
        if table is b and kwargs.get("max_cells") is not None:
            started.set()
            release.wait(5)
        return compute(engine, table, **kwargs)

    monkeypatch.setattr(TableLayoutEngine, "compute", pause_background)
    try:
        view.request_table(a, taxonomy)
        qtbot.waitUntil(started.is_set)
        view.request_table(c, taxonomy)
        release.set()
        qtbot.waitUntil(lambda: displayed == ["A", "C"])
        assert view.active_table_id == "C"
    finally:
        release.set()
        view.shutdown_background_tasks()


def _popup_bold(combo: QComboBox, row: int) -> bool:
    """Exercise styles where popup items inherit the selected combo font."""
    popup = combo.view()
    option = QStyleOptionViewItem()
    option.initFrom(popup)
    option.font = combo.font()
    index = popup.model().index(row, combo.modelColumn())
    QStyledItemDelegate().initStyleOption(option, index)
    return option.font.bold()


@pytest.mark.qt
def test_typed_z_axis_keeps_entity_facts_in_their_own_views(qtbot):
    from bde_xbrl_editor.ui.instance_audit import audit_fact_placement

    cca = QName("http://www.bde.es/xbrl/dict/dim", "CCA")
    domain = QName("http://www.bde.es/xbrl/dict/typ", "CC")
    concept = QName("urn:test:metrics", "Balance")
    other_concept = QName("urn:test:metrics", "Other")
    table = replace(
        _table("es_tuem10", "UEM 10"),
        x_breakdown=BreakdownNode(node_type="rule", label="Importe",
                                 aspect_constraints={"concept": str(concept)}),
        z_breakdowns=(BreakdownNode(node_type="aspect",
                                   aspect_constraints={"dimensionAspect": str(cca)}),),
    )
    tax = replace(
        _taxonomy_with_tables(table),
        concepts={cca: Concept(cca, QName("urn:test", "string"), "instant",
                               typed_domain_ref="typ.xsd#CC", typed_domain_element=domain)},
        labels=_LabelResolverStub({cca: "Código de entidad intermediada"}),
    )
    entity = ReportingEntity(identifier="Test", scheme="urn:test")
    period = ReportingPeriod(period_type="instant", instant_date=date(2026, 3, 31))
    contexts = [
        build_dimensional_context(entity, period, {}, typed_dimensions={cca: code},
                                  typed_dimension_elements={cca: domain})
        for code in ("0001", "0082", "9999")
    ]
    instance = XbrlInstance(
        Path("tax.xsd"), "tax.xsd", entity, period,
        contexts={ctx.context_id: ctx for ctx in contexts},
        facts=[Fact(metric, ctx.context_id, None, value) for metric, ctx, value in zip(
            (concept, concept, other_concept), contexts, ("111", "222", "333"), strict=True,
        )],
    )
    instance.mark_saved(Path("test.xbrl"))
    view = XbrlTableView()
    qtbot.addWidget(view)
    view.set_table(table, tax, instance)
    assert view._layout.body[0][0].fact_value == "111"
    combo = view.findChild(QComboBox, "typedZAxisSelector")
    assert [combo.itemText(i) for i in range(combo.count())] == ["0001", "0082"]
    assert combo.accessibleName() == "Código de entidad intermediada"
    assert "{http://www.bde.es/xbrl/dict/dim}CCA" in combo.toolTip()
    combo.setCurrentIndex(1)
    qtbot.waitUntil(lambda: view._layout is not None and view._layout.active_z_index == 1, timeout=5000)
    cell = view._layout.body[0][0]
    assert cell.fact_value == "222"
    assert cell.coordinate.typed_dimensions == {cca: "0082"}
    assert cell.coordinate.typed_dimension_elements == {cca: domain}
    assert cell.coordinate.explicit_dimensions == {}
    assert not instance.has_unsaved_changes
    audit = audit_fact_placement(instance, tax, lambda: False, lambda _: None)
    assert [row.actual for row in audit.rows] == ["333"]
    # A nil fact supplies a selectable typed value, but no displayed data.
    nil = replace(instance.facts[1], value="", is_nil=True)
    view.set_table(table, tax, replace(instance, facts=[instance.facts[0], nil]))
    combo = view._z_selector.findChild(QComboBox, "typedZAxisSelector")
    assert combo.currentText() == "0001" and combo.font().bold()
    assert [_popup_bold(combo, i) for i in range(combo.count())] == [True, False]

    view.set_table(table, tax, replace(instance, facts=[instance.facts[-1]]))
    assert view._layout.body[0][0].is_excluded
    assert view._layout.body[0][0].fact_value is None
    empty_selector = view._z_selector.findChild(QComboBox, "typedZAxisSelector")
    assert not empty_selector.isEnabled()
    view.shutdown_background_tasks()


@pytest.mark.qt
@pytest.mark.parametrize("coded", [False, True])
def test_z_selects_first_populated_cut_and_only_bolds_table_matches(qtbot, coded):
    market, currency, scope = (QName("urn:dim", n) for n in ("Market", "Currency", "Scope"))
    a, b, usd, eur, local, other_scope = (
        QName("urn:mem", n) for n in ("A", "B", "USD", "EUR", "Local", "Other")
    )
    concept, elsewhere = (QName("urn:metric", n) for n in ("Balance", "OtherTable"))
    choices = [(a, eur), (a, usd), (b, eur), (b, usd)]
    branches = [
        BreakdownNode(
            node_type="rule", label=f"View {i}", rc_code=f"{i:03d}" if coded else None,
            aspect_constraints={"explicitDimension": {
                str(market): str(m), str(currency): str(c),
            }},
        ) for i, (m, c) in enumerate(choices, start=1)
    ]
    table = replace(
        _table("financial", "Balances"),
        x_breakdown=BreakdownNode(node_type="rule", label="Balance",
                                  aspect_constraints={"concept": str(concept)}),
        y_breakdown=BreakdownNode(node_type="rule", label="Local", aspect_constraints={
            "explicitDimension": {str(scope): str(local)},
        }),
        z_breakdowns=(BreakdownNode(node_type="rule", is_abstract=True, children=branches),),
    )
    tax = _taxonomy_with_tables(table)
    entity = ReportingEntity(identifier="Test", scheme="urn:test")
    period = ReportingPeriod(period_type="instant", instant_date=date(2026, 3, 31))
    records = [
        # First two choices share a context or concept with the instance, but
        # neither can display a fact on this report.
        (elsewhere, a, eur, local, "99"),
        (concept, a, usd, other_scope, "70"),
        # Zero is data. The nil in another allowed cut is not.
        (concept, b, eur, local, "0"),
        (concept, b, usd, local, ""),
    ]
    contexts = [
        build_dimensional_context(entity, period, {market: m, currency: c, scope: s})
        for _, m, c, s, _ in records
    ]
    instance = XbrlInstance(
        Path("tax.xsd"), "tax.xsd", entity, period,
        contexts={ctx.context_id: ctx for ctx in contexts},
        facts=[
            Fact(metric, ctx.context_id, None, v, is_nil=not v)
            for (metric, _, _, _, v), ctx in zip(records, contexts, strict=True)
        ],
    )
    view = XbrlTableView()
    qtbot.addWidget(view)
    with qtbot.waitSignal(view.layout_ready):
        view.request_table(table, tax, instance)
    assert view.active_z_constraints == {market: b, currency: eur}
    assert view._layout.body[0][0].fact_value == "0"
    assert not instance.dimensional_configs  # Selecting automatically never modifies the document.

    def item_index(combo, member):
        return next(i for i in range(combo.count()) if combo.itemData(i) == member)

    if coded:
        [combo] = view._z_selector.findChildren(QComboBox)
        assert combo.font().bold()
        assert [_popup_bold(combo, i) for i in range(combo.count())] == [False, False, True, False]
        with qtbot.waitSignal(view.layout_ready):
            combo.setCurrentIndex(0)
    else:
        market_combo = view._z_selector._combo_by_dimension[market]
        money_combo = view._z_selector._combo_by_dimension[currency]
        assert market_combo.font().bold() and money_combo.font().bold()
        assert _popup_bold(market_combo, item_index(market_combo, b))
        assert not _popup_bold(market_combo, item_index(market_combo, a))
        assert _popup_bold(money_combo, item_index(money_combo, eur))
        assert not _popup_bold(money_combo, item_index(money_combo, usd))
        with qtbot.waitSignal(view.layout_ready):
            market_combo.setCurrentIndex(item_index(market_combo, a))
        money_combo = view._z_selector._combo_by_dimension[currency]
        assert not any(_popup_bold(money_combo, i) for i in range(money_combo.count()))
    assert not any(c.font().bold() for c in view._z_selector.findChildren(QComboBox))
    assert view.active_z_constraints[market] == a  # Manual empty selections remain available.
    assert view._layout.body[0][0].fact_value is None
