"""Silver output should remain reviewable from cell coordinates to XBRL facts."""

from __future__ import annotations

import csv
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from lxml import etree

from bde_xbrl_editor.instance.constants import BDE_PBLO_NS, XBRLI_NS
from bde_xbrl_editor.instance.factory import InstanceFactory
from bde_xbrl_editor.instance.models import InstanceCreationError, ReportingEntity, ReportingPeriod
from bde_xbrl_editor.instance.silver import populate_silver, save_silver_pair, silver_csv_path
from bde_xbrl_editor.taxonomy.models import (
    BreakdownNode,
    Concept,
    QName,
    TableDefinitionPWD,
    TaxonomyMetadata,
    TaxonomyStructure,
)

_NS = "urn:test:silver"


def make_case() -> TaxonomyStructure:
    def concept(name, kind, period="instant"):
        return Concept(QName(_NS, name), QName(XBRLI_NS, kind), period_type=period)

    amount = concept("Amount", "monetaryItemType")
    text = concept("Description", "stringItemType")
    date_concept = concept("ReferenceDate", "dateItemType")
    duration = concept("Flows", "decimalItemType", "duration")
    nodes = [
        BreakdownNode("rule", label=label, fin_code=code, aspect_constraints={"concept": str(item.qname)})
        for label, code, item in (
            ("First amount", "1", amount), ("Text", "5", text), ("Date", "6", date_concept),
            ("Shared amount", "8", amount), ("Flow", "9", duration),
        )
    ]
    tables = [
        TableDefinitionPWD(
            table_id="T1", label="Balance de prueba", extended_link_role="urn:one",
            x_breakdown=BreakdownNode("rule", label="Total"),
            y_breakdown=BreakdownNode("rule", is_abstract=True, children=nodes),
            table_code="2250",
        ),
        TableDefinitionPWD(
            table_id="Open", label="Abierto", extended_link_role="urn:open",
            x_breakdown=BreakdownNode("rule"),
            y_breakdown=BreakdownNode("aspect"),
        ),
    ]
    return TaxonomyStructure(
        metadata=TaxonomyMetadata("Silver", "1", "Test", Path("test.xsd"), datetime(2026, 3, 31), ("es",)),
        concepts={c.qname: c for c in (amount, text, date_concept, duration)},
        labels=SimpleNamespace(resolve=lambda *_a, **_kw: ""),
        presentation={}, calculation={}, definition={}, hypercubes=[], dimensions={}, tables=tables,
    )


def test_review_csv_matches_xbrl_and_documents_different_values(tmp_path):
    taxonomy = make_case()
    period = ReportingPeriod(period_type="instant", instant_date=date(2026, 3, 31))
    instance = InstanceFactory(taxonomy).create(
        ReportingEntity("ES9999", "http://www.ecb.int/stats/money/mfi"),
        period, ["T1", "Open"], {}, presenter_code="0001",
    )
    report = populate_silver(instance, taxonomy)
    assigned = {row.cell_id: (row.value, row.result) for row in report.rows if row.cell_id}
    assert assigned == {
        "0001": ("1", "codigo"),
        "0005": ("0005", "codigo"),
        "0006": ("2026-03-31", "alternativo"),
        "0008": ("1", "compartido"),
        "0009": ("", "omitido"),
    }
    assert len(instance.facts) == 3
    assert {row.table_id for row in report.rows} == {"T1", "Open"}
    assert any("Eje abierto" in row.reason for row in report.rows)
    dest = tmp_path / "test_silver.xbrl"
    save_silver_pair(instance, report, dest)
    assert not instance.has_unsaved_changes and instance.source_path == dest
    assert silver_csv_path(dest).name == "test_silver_cells.csv"
    with silver_csv_path(dest).open(encoding="utf-8-sig", newline="") as stream:
        readback = list(csv.DictReader(stream))
    root = etree.parse(str(dest))
    presenter = root.find(f"{{{BDE_PBLO_NS}}}EntidadPresentadora")
    assert presenter.text == "0001"
    assert root.xpath("string(//xbrli:identifier)", namespaces={"xbrli": XBRLI_NS}) == "ES9999"
    for row in readback:
        if row["valor_asignado"]:
            assert row["estado"] == "Balance de prueba"
            assert int(row["fila"]) >= 1 and int(row["columna"]) >= 1
            assert root.xpath(
                "string(//*[local-name()=$concept and @contextRef=$context])",
                concept=row["concepto"].split("}")[-1], context=row["context_ref"],
            ) == row["valor_asignado"]
    assert root.find(f"{{{_NS}}}Amount").get("decimals") == "-3"


def test_presenter_preamble_has_instant_end_of_report_and_preserves_entity():
    taxonomy = make_case()
    entity = ReportingEntity("ES9999", "http://www.ecb.int/stats/money/mfi")
    period = ReportingPeriod(period_type="duration", start_date=date(2026, 3, 1), end_date=date(2026, 3, 31))
    factory = InstanceFactory(taxonomy)
    with pytest.raises(InstanceCreationError, match="four digits"):
        factory.create(entity, period, ["T1"], {}, presenter_code="ES0001")
    instance = factory.create(entity, period, ["T1"], {}, presenter_code="0001")
    assert instance.period == period
    context = instance.contexts[instance.bde_preambulo.context_ref]
    assert context.entity == entity
    assert context.period.instant_date == date(2026, 3, 31)
    assert context.period.instant_date_only
    assert factory.create(entity, period, ["T1"], {}).bde_preambulo.entidad_presentadora == ""


def test_silver_generation_can_be_cancelled():
    taxonomy = make_case()
    instance = InstanceFactory(taxonomy).create(
        ReportingEntity("ES9999", "http://www.ecb.int/stats/money/mfi"),
        ReportingPeriod(period_type="instant", instant_date=date(2026, 3, 31)), ["T1"], {},
    )
    with pytest.raises(InterruptedError):
        populate_silver(instance, taxonomy, cancel=lambda: True)
    assert not instance.facts


def test_if_xbrl_cannot_be_replaced_keep_previous_csv(tmp_path):
    taxonomy = make_case()
    instance = InstanceFactory(taxonomy).create(
        ReportingEntity("ES9999", "http://www.ecb.int/stats/money/mfi"),
        ReportingPeriod(period_type="instant", instant_date=date(2026, 3, 31)), ["T1"], {},
    )
    report = populate_silver(instance, taxonomy)
    destination = tmp_path / "instance_silver.xbrl"
    destination.mkdir()
    prior = silver_csv_path(destination)
    prior.write_text("previous CSV")
    with pytest.raises(OSError):
        save_silver_pair(instance, report, destination)
    assert prior.read_text() == "previous CSV"
    assert instance.source_path is None
