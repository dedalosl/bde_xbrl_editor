"""Unit tests for the new-instance entity page behavior."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pytest

pytest.importorskip("PySide6", reason="PySide6 not available - UI tests skipped")

from bde_xbrl_editor.instance.constants import BDE_DIM_NS
from bde_xbrl_editor.taxonomy.models import (
    BreakdownNode,
    DimensionModel,
    DomainMember,
    QName,
    TableDefinitionPWD,
    TaxonomyMetadata,
    TaxonomyStructure,
)
from bde_xbrl_editor.ui.widgets.instance_creation_wizard.page_entity_period import EntityPeriodPage


class _LabelResolverStub:
    def resolve(self, qname, **kwargs) -> str:
        return getattr(qname, "local_name", str(qname))


def _taxonomy_with_agrupacion() -> TaxonomyStructure:
    agrupacion_dim = QName(BDE_DIM_NS, "Agrupacion", prefix="es-be-cm-dim")
    agrupacion_member = QName(BDE_DIM_NS, "AgrupacionIndividual", prefix="es-be-cm-dim")
    breakdown = BreakdownNode(node_type="rule")
    return TaxonomyStructure(
        metadata=TaxonomyMetadata(
            name="Test",
            version="1.0",
            publisher="Test",
            entry_point_path=Path("tax.xsd"),
            loaded_at=datetime(2024, 1, 1),
            declared_languages=("es",),
        ),
        concepts={},
        labels=_LabelResolverStub(),
        presentation={},
        calculation={},
        definition={},
        hypercubes=[],
        dimensions={
            agrupacion_dim: DimensionModel(
                qname=agrupacion_dim,
                dimension_type="explicit",
                members=(
                    DomainMember(
                        qname=agrupacion_member,
                        parent=None,
                        order=1.0,
                        usable=True,
                    ),
                ),
            )
        },
        tables=[
            TableDefinitionPWD(
                table_id="T1",
                label="T1",
                extended_link_role="elr",
                x_breakdown=breakdown,
                y_breakdown=breakdown,
            )
        ],
    )


def test_prefilled_scheme_counts_towards_page_completion(qtbot) -> None:
    page = EntityPeriodPage(_taxonomy_with_agrupacion())
    qtbot.addWidget(page)

    assert page.isComplete() is False

    page._identifier_edit.setText("ES123")  # noqa: SLF001

    assert page._scheme_edit.text() == "http://www.ecb.int/stats/money/mfi"  # noqa: SLF001
    assert page.isComplete() is True


def test_silver_and_presenter_are_on_the_first_wizard_page(qtbot):
    from dataclasses import replace

    from bde_xbrl_editor.ui.widgets.instance_creation_wizard.wizard import InstanceCreationWizard

    taxonomy = _taxonomy_with_agrupacion()
    taxonomy = replace(taxonomy, tables=[replace(taxonomy.tables[0], table_code="2250")])
    wizard = InstanceCreationWizard(taxonomy)
    qtbot.addWidget(wizard)
    wizard.show()
    page = wizard.currentPage()
    assert isinstance(page, EntityPeriodPage)
    assert page._presenter_edit.isVisible()
    assert page._silver_check.isVisible()
    assert not page.wants_silver()
    page._identifier_edit.setText("ES9999")
    page._presenter_edit.setText("ES0001")
    assert not page.validatePage()
    page._presenter_edit.setText("0001")
    page._silver_check.setChecked(True)
    assert page.validatePage()
    assert page.get_presenter_code() == "0001"
    assert page.get_entity().identifier == "ES9999"
    assert page.wants_silver()
    assert not page._form.isRowVisible(page._start_date_edit)
    page._period_type_combo.setCurrentText("duration")
    assert page._form.isRowVisible(page._start_date_edit)
    assert not page._form.isRowVisible(page._instant_date_edit)


def test_silver_wizard_saves_xbrl_and_review_csv(tmp_path, qtbot):
    from dataclasses import replace

    from bde_xbrl_editor.instance.constants import BDE_PBLO_NS, XBRLI_NS
    from bde_xbrl_editor.taxonomy.models import Concept
    from bde_xbrl_editor.ui.widgets.instance_creation_wizard.wizard import InstanceCreationWizard

    taxonomy = _taxonomy_with_agrupacion()
    concept = QName("urn:silver-ui", "Amount")
    row = BreakdownNode("rule", fin_code="81", aspect_constraints={"concept": str(concept)})
    taxonomy = replace(
        taxonomy,
        tables=[replace(taxonomy.tables[0], table_code="2250", y_breakdown=row)],
        concepts={concept: Concept(concept, QName(XBRLI_NS, "monetaryItemType"), "instant")},
    )
    wizard = InstanceCreationWizard(taxonomy)
    qtbot.addWidget(wizard)
    wizard.show()
    wizard._page_entity._identifier_edit.setText("ES9999")
    wizard._page_entity._presenter_edit.setText("0001")
    wizard._page_entity._silver_check.setChecked(True)
    wizard.next()
    wizard._page_tables._select_all()
    wizard.next()
    wizard.next()
    path = tmp_path / "test_silver.xbrl"
    wizard._page_save._path_edit.setText(str(path))
    qtbot.waitUntil(wizard._page_save.isComplete, timeout=3000)
    assert wizard._page_save.validatePage()
    contents = path.read_text()
    assert f'xmlns:es-be-cm-pblo="{BDE_PBLO_NS}"' in contents
    assert ">0001</es-be-cm-pblo:EntidadPresentadora>" in contents
    assert ",0081,81,codigo," in path.with_name("test_silver_cells.csv").read_text(encoding="utf-8-sig")
