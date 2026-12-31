"""Formula node expressions must see the same facts as the next saved instance."""

import shutil
from dataclasses import replace
from pathlib import Path

from bde_xbrl_editor.instance import (
    Fact,
    InstanceEditor,
    InstanceParser,
    InstanceSerializer,
    XbrlUnit,
)
from bde_xbrl_editor.taxonomy import LoaderSettings, TaxonomyCache, TaxonomyLoader
from bde_xbrl_editor.taxonomy.models import (
    FactVariableDefinition,
    FormulaAssertionSet,
    GeneralVariableDefinition,
    QName,
    ValueAssertionDefinition,
    XPathFilterDefinition,
)
from bde_xbrl_editor.validation.formula import fact_view
from bde_xbrl_editor.validation.formula.evaluator import FormulaEvaluator, _instance_xpath_root
from bde_xbrl_editor.validation.formula.filters import apply_filters
from bde_xbrl_editor.validation.models import ValidationSeverity, ValidationStatus
from tests.unit.instance.test_fact_roundtrip import tuple_document

SAMPLE = Path(__file__).resolve().parents[3] / "test_data/taxonomies/basicTaxonomy"
TX = "http://www.reportingstandard.com/sampleTaxonomy"


def _filter(instance, expression, namespaces=None, *, tuples=False):
    variable = FactVariableDefinition(
        variable_name="v",
        nils=True,
        xpath_filters=(XPathFilterDefinition(expression, namespaces or {}),),
    )
    facts = instance.tuple_facts if tuples else instance.facts
    return apply_filters(facts, variable, instance)


def test_edited_fact_matches_before_save_after_save_and_after_reopen(tmp_path):
    folder = shutil.copytree(SAMPLE, tmp_path / "sample")
    loader = TaxonomyLoader(TaxonomyCache(), LoaderSettings(allow_network=False))
    parser = InstanceParser(loader)
    instance, _ = parser.load(folder / "instance.xbrl")
    taxonomy = loader.load(folder / "sampleTaxonomy.xsd")
    assertion = ValueAssertionDefinition(
        assertion_id="current-value",
        label=None,
        severity=ValidationSeverity.ERROR,
        abstract=False,
        variables=(FactVariableDefinition(variable_name="a", concept_filter=QName(TX, "A")),),
        general_variables=(
            GeneralVariableDefinition("g", "string(./tx:A)", namespaces={"tx": TX}),
        ),
        test_xpath="$g = 'Edited Text'",
    )
    evaluator = FormulaEvaluator(
        replace(taxonomy, formula_assertion_set=FormulaAssertionSet(assertions=(assertion,)))
    )
    assert [f.status for f in evaluator.evaluate(instance)] == [ValidationStatus.FAIL]
    original = instance.facts[0].source_element_xml
    InstanceEditor(instance).update_fact(0, "Edited Text")
    before = InstanceSerializer().to_xml(instance)

    def check(document):
        assert [f.status for f in evaluator.evaluate(document)] == [ValidationStatus.PASS]
        assert _filter(document, "text() = 'Edited Text' and @id = 'id1'") == document.facts
        assert not _filter(document, "text() = 'Sample Text'")

    check(instance)
    assert instance.has_unsaved_changes
    assert instance.facts[0].source_element_xml == original
    dest = folder / "edited.xbrl"
    InstanceSerializer().save(instance, dest)
    assert dest.read_bytes() == before
    check(instance)
    check(parser.load(dest)[0])


def test_new_items_share_one_tree_for_filters_and_general_variables(monkeypatch):
    loader = TaxonomyLoader(TaxonomyCache(), LoaderSettings(allow_network=False))
    instance, _ = InstanceParser(loader).load(SAMPLE / "instance.xbrl")
    taxonomy = loader.load(SAMPLE / "sampleTaxonomy.xsd")
    instance.units["EUR"] = XbrlUnit("EUR", "iso4217:EUR")
    instance.add_fact(Fact(QName(TX, "B"), "id0", "EUR", "25", decimals="-3"))
    instance.add_fact(Fact(QName(TX, "C"), "id0", "EUR", "38", decimals="-3"))
    assertion = ValueAssertionDefinition(
        assertion_id="new-items",
        label=None,
        severity=ValidationSeverity.ERROR,
        abstract=False,
        variables=(
            FactVariableDefinition(
                variable_name="item",
                xpath_filters=(XPathFilterDefinition("@unitRef = 'EUR' and @decimals = '-3'"),),
            ),
        ),
        general_variables=(GeneralVariableDefinition("total", "sum(./*[@unitRef = 'EUR'])"),),
        test_xpath="$total = 63",
    )
    evaluator = FormulaEvaluator(
        replace(taxonomy, formula_assertion_set=FormulaAssertionSet(assertions=(assertion,)))
    )
    builds = []
    build_fact_tree = fact_view.build_fact_tree

    def tracked_build(document):
        builds.append(document)
        return build_fact_tree(document)

    monkeypatch.setattr(fact_view, "build_fact_tree", tracked_build)
    findings = evaluator.evaluate(instance)
    assert [f.status for f in findings] == [ValidationStatus.PASS, ValidationStatus.PASS]
    assert len(builds) == 1
    instance.remove_fact(1)
    assert [f.status for f in evaluator.evaluate(instance)] == [ValidationStatus.FAIL]
    assert len(builds) == 2


def test_tuple_filters_follow_edits_deletes_additions_and_context_changes(tmp_path):
    parser, path, ns = tuple_document(tmp_path)
    instance, _ = parser.load(path)
    owner = instance.facts[0].tuple_path
    editor = InstanceEditor(instance)
    editor.update_fact(0, "42")
    editor.remove_fact(1)
    instance.contexts["new"] = replace(instance.contexts["C1"], context_id="new")
    editor.reassign_facts_context([0], "new")
    instance.add_fact(Fact(QName(ns, "Liabilities"), "C1", "EUR", "99", tuple_path=owner))

    def check(document):
        root = _instance_xpath_root(document)
        assert root.xpath("count(./tx:Group/tx:Group/tx:Assets)", namespaces={"tx": ns}) == 3
        assert not root.xpath("./tx:Assets", namespaces={"tx": ns})
        matches = _filter(
            document,
            "@id = 'group-0' and tx:Group/tx:Assets[@contextRef='new']/text() = '42' "
            "and not(tx:Group/tx:Assets[@id='f-0-1']) "
            "and tx:Group/tx:Liabilities/text() = '99'",
            {"tx": ns},
            tuples=True,
        )
        assert matches == [document.tuple_facts[0]]
        assert _filter(document, "@id = 'f-0-0' and @contextRef = 'new' and @xml:lang = 'es'") == [
            document.facts[0]
        ]
        assert not _filter(document, "@xml:lang = 'en'")
        assert [f.value for f in _filter(document, "@unitRef = 'EUR' and text() = '99'")] == ["99"]
        assert not _filter(document, "@id = 'f-0-1'")

    check(instance)
    dest = tmp_path / "edited.xbrl"
    InstanceSerializer().save(instance, dest)
    check(parser.load(dest)[0])
