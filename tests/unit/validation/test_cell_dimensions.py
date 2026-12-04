"""One dimensional decision for manual input, silver output and reopening."""

from dataclasses import replace
from datetime import date
from types import SimpleNamespace
from unittest.mock import Mock

from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QImage, QPainter
from PySide6.QtWidgets import QLineEdit, QStyleOptionViewItem

from bde_xbrl_editor.instance.factory import InstanceFactory
from bde_xbrl_editor.instance.models import Fact, ReportingEntity, ReportingPeriod
from bde_xbrl_editor.instance.serializer import InstanceSerializer
from bde_xbrl_editor.instance.silver import populate_silver
from bde_xbrl_editor.table_renderer.layout_engine import TableLayoutEngine
from bde_xbrl_editor.taxonomy import LoaderSettings, TaxonomyCache
from bde_xbrl_editor.taxonomy.models import (
    BreakdownNode,
    DefinitionArc,
    DimensionModel,
    HypercubeModel,
    QName,
)
from bde_xbrl_editor.ui import loading
from bde_xbrl_editor.ui.instance_editor_adapter import InstanceEditorAdapter
from bde_xbrl_editor.ui.widgets.cell_edit_delegate import CellEditDelegate, _ensure_context_ref
from bde_xbrl_editor.ui.widgets.table_body_model import CELL_CODE_ROLE, TableBodyModel
from bde_xbrl_editor.validation.cell_dimensions import (
    CellDimensionChecker,
    count_dimensional_issues,
)
from tests.unit.instance.test_silver import make_case

NS = "urn:test:silver"
AMOUNT, CURRENCY, DOMAIN, DEFAULT, EUR, CUBE = [
    QName(NS, name) for name in ("Amount", "Currency", "Domain", "Total", "EUR", "Cube")
]
ROLE = "urn:one"
DRS = f"{ROLE}/dim"
MEMBERS = f"{ROLE}/members"


def arc(role, kind, source, target, **kwargs):
    return DefinitionArc(f"http://xbrl.org/int/dim/arcrole/{kind}", source, target, 1, role, **kwargs)


def taxonomy(*, alternative=False, container="scenario"):
    base = make_case()
    initial = base.tables[0]
    table = replace(
        initial,
        x_breakdown=BreakdownNode("rule", is_abstract=True, children=[
            BreakdownNode("rule", label="Total"),
            BreakdownNode("rule", label="EUR", fin_code="10", aspect_constraints={
                "explicitDimension": {str(CURRENCY): str(EUR)},
            }),
        ]),
        y_breakdown=BreakdownNode("rule", label="Amount", fin_code="1", aspect_constraints={
            "concept": str(AMOUNT),
        }),
    )
    cube = HypercubeModel(CUBE, "all", True, container, (AMOUNT,), (CURRENCY,), ROLE,
                         dimension_link_role=DRS)
    definition = {
        DRS: [arc(DRS, "hypercube-dimension", CUBE, CURRENCY, target_role=MEMBERS)],
        MEMBERS: [
            arc(MEMBERS, "dimension-domain", CURRENCY, DOMAIN, usable=False),
            arc(MEMBERS, "domain-member", DOMAIN, EUR),
        ],
    }
    cubes = [cube]
    if alternative:
        alternative_role = "urn:alternative"
        cubes.append(replace(cube, extended_link_role=alternative_role, dimension_link_role=None))
        definition[alternative_role] = [
            arc(alternative_role, "hypercube-dimension", CUBE, CURRENCY),
            arc(alternative_role, "dimension-domain", CURRENCY, DOMAIN, usable=False),
            arc(alternative_role, "domain-member", DOMAIN, DEFAULT),
        ]
    return replace(
        base, tables=[table], hypercubes=cubes, definition=definition,
        dimensions={CURRENCY: DimensionModel(CURRENCY, "explicit", DEFAULT)},
    )


def instance_for(tax):
    return InstanceFactory(tax).create(
        ReportingEntity("ES9999", "urn:entity"),
        ReportingPeriod("instant", instant_date=date(2026, 3, 31)), ["T1"], {},
    )


def test_default_must_be_valid_in_a_covering_role():
    checker = CellDimensionChecker(taxonomy())
    assert "por defecto" in checker.check(AMOUNT, {}, {})
    assert checker.check(AMOUNT, {}, {CURRENCY: EUR}) is None
    assert checker.check(AMOUNT, {CURRENCY: EUR}, {})
    assert CellDimensionChecker(taxonomy(alternative=True)).check(AMOUNT, {}, {}) is None


def test_not_all_and_incomplete_definition_network():
    tax = taxonomy()
    negate = replace(tax.hypercubes[0], arcrole="notAll")
    checker = CellDimensionChecker(replace(tax, hypercubes=[negate]))
    assert "notAll" in checker.check(AMOUNT, {}, {CURRENCY: EUR})
    assert checker.check(AMOUNT, {}, {}) is None
    checker = CellDimensionChecker(replace(tax, definition={}))
    assert checker.check(AMOUNT, {}, {CURRENCY: EUR}) == ""


def test_typed_dimension_is_checked_after_the_open_key_is_entered():
    tax = taxonomy()
    tax = replace(tax, dimensions={CURRENCY: DimensionModel(CURRENCY, "typed")})
    checker = CellDimensionChecker(tax)
    assert checker.check_cell(AMOUNT, {}, {}, ROLE, {})
    assert checker.check_cell(AMOUNT, {}, {CURRENCY: "external key"}, ROLE, {}) is None
    assert checker.check_cell(AMOUNT, {CURRENCY: EUR}, {}, ROLE, {})


def test_silver_omits_invalid_coordinate_and_explains_it():
    tax = taxonomy()
    instance = instance_for(tax)
    report = populate_silver(instance, tax)
    assert len(instance.facts) == 1
    assert list(instance.contexts[instance.facts[0].context_ref].dimensions.items()) == [(CURRENCY, EUR)]
    total, valid = report.rows
    assert total.result == "omitido" and not total.context_ref and "por defecto" in total.reason
    assert total.cell_id == "0001" and not total.value
    assert valid.result == "codigo" and valid.cell_id == "0011"
    assert count_dimensional_issues(instance, tax) == 0


def test_new_manual_instance_only_accepts_valid_cell(qtbot):
    tax = taxonomy(container="segment")
    instance = instance_for(tax)
    layout = TableLayoutEngine(tax).compute(tax.tables[0], instance)
    model = TableBodyModel(layout)
    bad, good = model.index(0, 0), model.index(0, 1)
    assert not model.flags(bad) & Qt.ItemFlag.ItemIsEditable
    assert model.flags(good) & Qt.ItemFlag.ItemIsEditable
    delegate = CellEditDelegate(tax, InstanceEditorAdapter(instance), layout)
    edit = QLineEdit("42")
    qtbot.addWidget(edit)

    # Even a stale editor committing to the disabled index cannot create a fact.
    delegate.setModelData(edit, model, bad)
    assert not instance.facts
    valid_edit = QLineEdit("42")
    qtbot.addWidget(valid_edit)
    delegate.setModelData(valid_edit, model, good)
    fact, = instance.facts
    assert fact.value == "42"
    assert instance.contexts[fact.context_ref].dim_containers[CURRENCY] == "segment"
    assert not count_dimensional_issues(instance, tax)


def test_cell_code_badge_is_only_painted_for_reportable_cells(qtbot):
    tax = taxonomy()
    instance = instance_for(tax)
    layout = TableLayoutEngine(tax).compute(tax.tables[0], instance)
    model = TableBodyModel(layout)
    delegate = CellEditDelegate(tax, InstanceEditorAdapter(instance), layout)
    option = QStyleOptionViewItem()
    option.rect = QRect(0, 0, 80, 24)

    def paint(index):
        image = QImage(option.rect.size(), QImage.Format.Format_ARGB32)
        image.fill(Qt.GlobalColor.transparent)
        painter = QPainter(image)
        try:
            delegate.paint(painter, option, index)
        finally:
            painter.end()
        return image

    invalid, valid = layout.body[0]
    bad, good = model.index(0, 0), model.index(0, 1)
    assert invalid.cell_code == "0001" and bad.data(CELL_CODE_ROLE) is None
    assert good.data(CELL_CODE_ROLE) == valid.cell_code == "0011"
    bad_with_code, good_with_code = paint(bad), paint(good)
    invalid.cell_code = valid.cell_code = None
    assert paint(bad) == bad_with_code
    assert paint(good) != good_with_code


def test_opening_legacy_instance_warns_without_altering_facts(qtbot, monkeypatch, tmp_path):
    tax = taxonomy()
    schema = tmp_path / "test.xsd"
    schema.write_text('<xs:schema xmlns:xs="http://www.w3.org/2001/XMLSchema"/>')
    tax = replace(tax, metadata=replace(tax.metadata, entry_point_path=schema))
    instance = instance_for(tax)
    engine = TableLayoutEngine(tax)
    table = tax.tables[0]
    cell = engine.compute(table, instance).body[0][0]
    context_ref = _ensure_context_ref(instance, cell.coordinate)
    instance.add_fact(Fact(AMOUNT, context_ref, None, "99"))
    dest = tmp_path / "legacy.xbrl"
    original = InstanceSerializer().to_xml(instance)
    dest.write_bytes(original)

    # Both UI paths dispatch the same warning, independent of the orphaned signal.
    from bde_xbrl_editor.instance.parser import InstanceParser

    class StubParser:
        def __init__(self, **kwargs):
            pass

        def load(self, *args, **kwargs):
            return InstanceParser(SimpleNamespace()).load(
                dest, preloaded_taxonomy=tax,
                taxonomy_resolved_callback=kwargs["taxonomy_resolved_callback"],
            )

    monkeypatch.setattr("bde_xbrl_editor.instance.parser.InstanceParser", StubParser)
    messages = []
    loading._instance_load_process_entry(
        str(dest), LoaderSettings(), None, SimpleNamespace(put=messages.append)
    )
    assert ("dimensional_issues", 1) in messages
    opened = next(m[1] for m in messages if m[0] == "finished")
    worker = loading.InstanceLoadWorker(TaxonomyCache(), LoaderSettings(), dest)
    worker.set_preloaded_taxonomy(tax)
    warn = Mock()
    worker.dimensional_issues.connect(warn)
    worker.run()
    warn.assert_called_once_with(1)
    assert opened.facts[0].value == "99"
    assert not opened.has_unsaved_changes and dest.read_bytes() == original
    layout = engine.compute(table, opened)
    display = layout.body[0][0]
    assert display.is_excluded and display.fact_value == "99"
    model = TableBodyModel(layout)
    index = model.index(0, 0)
    assert index.data() == "99" and index.data(CELL_CODE_ROLE) is None
    assert "Not reportable" in index.data(Qt.ItemDataRole.ToolTipRole)
