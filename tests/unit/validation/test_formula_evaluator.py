"""Unit tests for FormulaEvaluator (validation/formula/evaluator.py)."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

from bde_xbrl_editor.instance.models import (
    Fact,
    ReportingEntity,
    ReportingPeriod,
    XbrlContext,
    XbrlInstance,
)
from bde_xbrl_editor.taxonomy.linkbases.custom_functions import (
    parse_custom_function_linkbase,
)
from bde_xbrl_editor.taxonomy.models import (
    AssertionTextResource,
    Concept,
    ConsistencyAssertionDefinition,
    CustomFunctionDefinition,
    ExistenceAssertionDefinition,
    FactVariableDefinition,
    FormulaAssertionSet,
    GeneralVariableDefinition,
    QName,
    TaxonomyMetadata,
    TaxonomyStructure,
    ValueAssertionDefinition,
)
from bde_xbrl_editor.validation.formula.evaluator import FormulaEvaluator
from bde_xbrl_editor.validation.models import ValidationSeverity, ValidationStatus

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_TAX_NS = "http://example.com/tax"
_XBRLI_NS = "http://www.xbrl.org/2003/instance"


def _qn(local: str) -> QName:
    return QName(namespace=_TAX_NS, local_name=local)


def _concept(local: str, type_local: str) -> Concept:
    qname = _qn(local)
    return Concept(
        qname=qname,
        data_type=QName(namespace=_XBRLI_NS, local_name=type_local, prefix="xbrli"),
        period_type="instant",
    )


def _entity() -> ReportingEntity:
    return ReportingEntity(identifier="ENT001", scheme="http://www.example.com")


def _instant_period() -> ReportingPeriod:
    return ReportingPeriod(period_type="instant", instant_date=date(2024, 12, 31))


def _ctx(ctx_id: str) -> XbrlContext:
    return XbrlContext(
        context_id=ctx_id,
        entity=_entity(),
        period=_instant_period(),
    )


def _fact(
    local: str = "Amount",
    ctx_id: str = "ctx1",
    value: str = "100",
    decimals: str | None = None,
) -> Fact:
    return Fact(
        concept=_qn(local),
        context_ref=ctx_id,
        unit_ref=None,
        value=value,
        decimals=decimals,
    )


def _instance(facts: list[Fact], contexts: dict[str, XbrlContext] | None = None) -> XbrlInstance:
    inst = XbrlInstance(
        taxonomy_entry_point=Path("tax.xsd"),
        schema_ref_href="tax.xsd",
        entity=_entity(),
        period=_instant_period(),
    )
    inst.contexts.update(contexts or {"ctx1": _ctx("ctx1")})
    inst.facts.extend(facts)
    return inst


class _FakeLabels:
    def get(self, *a, **kw):
        return None


def _taxonomy(
    assertion_set: FormulaAssertionSet,
    custom_functions: tuple[CustomFunctionDefinition, ...] = (),
    concepts: dict[QName, Concept] | None = None,
) -> TaxonomyStructure:
    meta = TaxonomyMetadata(
        name="Test",
        version="1.0",
        publisher="Example",
        entry_point_path=Path("tax.xsd"),
        loaded_at=datetime(2024, 1, 1),
        declared_languages=("en",),
    )
    return TaxonomyStructure(
        metadata=meta,
        concepts=concepts or {},
        labels=_FakeLabels(),
        presentation={},
        calculation={},
        definition={},
        hypercubes=[],
        dimensions={},
        tables=[],
        formula_assertion_set=assertion_set,
        custom_functions=custom_functions,
    )


def _base_assertion_kwargs(
    assertion_id: str = "A001",
    abstract: bool = False,
    variables: tuple = (),
    severity: ValidationSeverity = ValidationSeverity.ERROR,
) -> dict:
    return {
        "assertion_id": assertion_id,
        "label": None,
        "severity": severity,
        "abstract": abstract,
        "variables": variables,
        "precondition_xpath": None,
    }


# ---------------------------------------------------------------------------
# Empty assertion set
# ---------------------------------------------------------------------------


class TestEmptyAssertionSet:
    def test_empty_set_returns_no_findings(self) -> None:
        """FormulaEvaluator returns [] when the assertion set is empty."""
        inst = _instance([])
        taxonomy = _taxonomy(FormulaAssertionSet(assertions=()))
        findings = FormulaEvaluator(taxonomy).evaluate(inst)
        assert findings == []


# ---------------------------------------------------------------------------
# Abstract assertions are skipped
# ---------------------------------------------------------------------------


class TestAbstractAssertionSkipped:
    def test_abstract_assertion_produces_no_finding(self) -> None:
        """Abstract assertions are silently skipped — no finding is produced."""
        assertion = ValueAssertionDefinition(
            **_base_assertion_kwargs(assertion_id="ABSTRACT_001", abstract=True),
            test_xpath="false()",
        )
        taxonomy = _taxonomy(FormulaAssertionSet(assertions=(assertion,)))
        inst = _instance([_fact(value="0")])
        findings = FormulaEvaluator(taxonomy).evaluate(inst)
        assert findings == []


# ---------------------------------------------------------------------------
# ValueAssertionDefinition
# ---------------------------------------------------------------------------


class TestValueAssertion:
    def test_true_expression_produces_pass_result(self) -> None:
        """A value assertion whose XPath test is 'true()' produces a PASS result row."""
        assertion = ValueAssertionDefinition(
            **_base_assertion_kwargs(assertion_id="VA_PASS"),
            table_id="es_tFI_40-1",
            table_label="0010  |  es_tFI_40-1",
            test_xpath="true()",
        )
        taxonomy = _taxonomy(FormulaAssertionSet(assertions=(assertion,)))
        inst = _instance([_fact()])
        findings = FormulaEvaluator(taxonomy).evaluate(inst)
        assert len(findings) == 1
        assert findings[0].table_id == "es_tFI_40-1"
        assert findings[0].table_label == "0010  |  es_tFI_40-1"
        assert findings[0].status == ValidationStatus.PASS
        assert findings[0].severity is None

    def test_false_expression_produces_finding(self) -> None:
        """A value assertion whose XPath test is 'false()' produces one finding."""
        assertion = ValueAssertionDefinition(
            **_base_assertion_kwargs(assertion_id="VA_FAIL"),
            test_xpath="false()",
        )
        taxonomy = _taxonomy(FormulaAssertionSet(assertions=(assertion,)))
        inst = _instance([_fact()])
        findings = FormulaEvaluator(taxonomy).evaluate(inst)
        assert len(findings) == 1
        assert findings[0].rule_id == "VA_FAIL"
        assert findings[0].source == "formula"

    def test_qname_effective_boolean_value_reports_forg0006(self) -> None:
        assertion = ValueAssertionDefinition(
            **_base_assertion_kwargs(assertion_id="VA_QNAME_EBV"),
            test_xpath="QName('http://example.com/tax', 'eg:Amount')",
        )
        taxonomy = _taxonomy(FormulaAssertionSet(assertions=(assertion,)))
        inst = _instance([_fact()])

        findings = FormulaEvaluator(taxonomy).evaluate(inst)

        assert [finding.rule_id for finding in findings] == ["err:FORG0006"]

    def test_false_assertion_severity_from_definition(self) -> None:
        """The finding severity matches the assertion's declared severity."""
        assertion = ValueAssertionDefinition(
            **_base_assertion_kwargs(assertion_id="VA_WARN", severity=ValidationSeverity.WARNING),
            test_xpath="false()",
        )
        taxonomy = _taxonomy(FormulaAssertionSet(assertions=(assertion,)))
        inst = _instance([_fact()])
        findings = FormulaEvaluator(taxonomy).evaluate(inst)
        assert findings[0].severity == ValidationSeverity.WARNING

    def test_empty_test_xpath_skips_assertion(self) -> None:
        """A value assertion with empty test_xpath produces no findings."""
        assertion = ValueAssertionDefinition(
            **_base_assertion_kwargs(assertion_id="VA_EMPTY"),
            test_xpath="",
        )
        taxonomy = _taxonomy(FormulaAssertionSet(assertions=(assertion,)))
        inst = _instance([_fact()])
        findings = FormulaEvaluator(taxonomy).evaluate(inst)
        assert findings == []

    def test_simple_fact_comparison_reports_xpath_type_error_for_mismatched_item_type(self) -> None:
        assertion = ValueAssertionDefinition(
            **_base_assertion_kwargs(
                assertion_id="VA_TYPE_MISMATCH",
                variables=(FactVariableDefinition(variable_name="fact"),),
            ),
            test_xpath="$fact != true()",
        )
        concept = _concept("Amount", "decimalItemType")
        taxonomy = _taxonomy(
            FormulaAssertionSet(assertions=(assertion,)),
            concepts={concept.qname: concept},
        )
        findings = FormulaEvaluator(taxonomy).evaluate(_instance([_fact(value="1")]))
        assert [finding.rule_id for finding in findings] == ["err:XPTY0004"]

    def test_simple_fact_comparison_keeps_matching_item_type_result(self) -> None:
        assertion = ValueAssertionDefinition(
            **_base_assertion_kwargs(
                assertion_id="VA_TYPE_MATCH",
                variables=(FactVariableDefinition(variable_name="fact"),),
            ),
            test_xpath="$fact != true()",
        )
        concept = _concept("Amount", "booleanItemType")
        taxonomy = _taxonomy(
            FormulaAssertionSet(assertions=(assertion,)),
            concepts={concept.qname: concept},
        )
        findings = FormulaEvaluator(taxonomy).evaluate(_instance([_fact(value="true")]))
        assert len(findings) == 1
        assert findings[0].rule_id == "VA_TYPE_MATCH"

    def test_uses_provided_general_variable_value(self) -> None:
        assertion = ValueAssertionDefinition(
            **_base_assertion_kwargs(assertion_id="VA_GENERAL"),
            general_variables=(GeneralVariableDefinition(variable_name="threshold"),),
            test_xpath="$threshold = 10",
        )
        taxonomy = _taxonomy(FormulaAssertionSet(assertions=(assertion,)))
        inst = _instance([])

        findings = FormulaEvaluator(
            taxonomy,
            general_variable_values={"threshold": "10"},
        ).evaluate(inst)

        assert findings[0].status == ValidationStatus.PASS

    def test_uses_general_variable_fallback_when_value_not_provided(self) -> None:
        assertion = ValueAssertionDefinition(
            **_base_assertion_kwargs(assertion_id="VA_GENERAL_FALLBACK"),
            general_variables=(
                GeneralVariableDefinition(variable_name="threshold", fallback_value="10"),
            ),
            test_xpath="$threshold = 10",
        )
        taxonomy = _taxonomy(FormulaAssertionSet(assertions=(assertion,)))
        inst = _instance([])

        findings = FormulaEvaluator(taxonomy).evaluate(inst)

        assert findings[0].status == ValidationStatus.PASS

    def test_uses_provided_external_variable_value(self) -> None:
        assertion = ValueAssertionDefinition(
            **_base_assertion_kwargs(assertion_id="VA_EXTERNAL"),
            test_xpath="$SucComunitaria = 'S'",
        )
        taxonomy = _taxonomy(FormulaAssertionSet(assertions=(assertion,)))
        inst = _instance([])

        findings = FormulaEvaluator(
            taxonomy,
            general_variable_values={"SucComunitaria": "S"},
        ).evaluate(inst)

        assert findings[0].status == ValidationStatus.PASS

    def test_value_assertion_with_variable_binding(self) -> None:
        """A value assertion with a bound variable produces a finding when test fails."""
        var_def = FactVariableDefinition(
            variable_name="v",
            concept_filter=_qn("Amount"),
        )
        assertion = ValueAssertionDefinition(
            **_base_assertion_kwargs(assertion_id="VA_VAR", variables=(var_def,)),
            test_xpath="false()",
        )
        taxonomy = _taxonomy(FormulaAssertionSet(assertions=(assertion,)))
        inst = _instance([_fact("Amount", value="42")])
        findings = FormulaEvaluator(taxonomy).evaluate(inst)
        assert any(f.rule_id == "VA_VAR" for f in findings)

    def test_value_assertion_with_only_empty_sequence_fallback_is_not_evaluated(self) -> None:
        var_def = FactVariableDefinition(
            variable_name="a",
            concept_filter=_qn("Missing"),
            fallback_value="()",
        )
        assertion = ValueAssertionDefinition(
            **_base_assertion_kwargs(assertion_id="VA_EMPTY_FALLBACK", variables=(var_def,)),
            test_xpath="empty($a)",
        )
        taxonomy = _taxonomy(FormulaAssertionSet(assertions=(assertion,)))
        inst = _instance([_fact("Amount", value="42")])

        findings = FormulaEvaluator(taxonomy).evaluate(inst)

        assert len(findings) == 1
        assert findings[0].status == ValidationStatus.NOT_EVALUATED
        assert findings[0].severity is None

    def test_value_assertion_with_all_operands_on_fallback_is_not_evaluated(self) -> None:
        var_a = FactVariableDefinition(
            variable_name="a",
            concept_filter=_qn("MissingA"),
            fallback_value="()",
        )
        var_b = FactVariableDefinition(
            variable_name="b",
            concept_filter=_qn("MissingB"),
            fallback_value="0",
        )
        assertion = ValueAssertionDefinition(
            **_base_assertion_kwargs(
                assertion_id="VA_ALL_FALLBACK",
                variables=(var_a, var_b),
            ),
            test_xpath="$b = 0",
        )
        taxonomy = _taxonomy(FormulaAssertionSet(assertions=(assertion,)))
        inst = _instance([_fact("Amount", value="42")])

        findings = FormulaEvaluator(taxonomy).evaluate(inst)

        assert len(findings) == 1
        assert findings[0].status == ValidationStatus.NOT_EVALUATED
        assert findings[0].severity is None

    def test_value_assertion_evaluates_present_operand_with_missing_fallback_operand(self) -> None:
        var_a = FactVariableDefinition(
            variable_name="a",
            concept_filter=_qn("Amount"),
        )
        var_b = FactVariableDefinition(
            variable_name="b",
            concept_filter=_qn("MissingB"),
            fallback_value="0",
        )
        assertion = ValueAssertionDefinition(
            **_base_assertion_kwargs(
                assertion_id="VA_PARTIAL_FALLBACK",
                variables=(var_a, var_b),
            ),
            test_xpath="$a + $b = 42",
        )
        taxonomy = _taxonomy(FormulaAssertionSet(assertions=(assertion,)))
        inst = _instance([_fact("Amount", value="42")])

        findings = FormulaEvaluator(taxonomy).evaluate(inst)

        assert len(findings) == 1
        assert findings[0].status == ValidationStatus.PASS
        assert findings[0].severity is None

    def test_value_assertion_xpath_error_uses_xpath_error_code(self) -> None:
        var_def = FactVariableDefinition(
            variable_name="fact",
            concept_filter=_qn("Amount"),
        )
        assertion = ValueAssertionDefinition(
            **_base_assertion_kwargs(assertion_id="VA_XPATH_ERROR", variables=(var_def,)),
            test_xpath="$fact != true()",
        )
        taxonomy = _taxonomy(FormulaAssertionSet(assertions=(assertion,)))
        inst = _instance([_fact("Amount", value="0")])

        findings = FormulaEvaluator(taxonomy).evaluate(inst)

        assert len(findings) == 1
        assert findings[0].rule_id == "err:XPTY0004"
        assert findings[0].status == ValidationStatus.FAIL
        assert findings[0].severity == ValidationSeverity.ERROR

    def test_value_assertion_with_missing_operand_without_fallback_is_not_evaluated(self) -> None:
        var_a = FactVariableDefinition(
            variable_name="a",
            concept_filter=_qn("Amount"),
        )
        var_b = FactVariableDefinition(
            variable_name="b",
            concept_filter=_qn("Missing"),
        )
        assertion = ValueAssertionDefinition(
            **_base_assertion_kwargs(
                assertion_id="VA_MISSING_REQUIRED",
                variables=(var_a, var_b),
            ),
            test_xpath="$a > $b",
        )
        taxonomy = _taxonomy(FormulaAssertionSet(assertions=(assertion,)))
        inst = _instance([_fact("Amount", value="42")])

        findings = FormulaEvaluator(taxonomy).evaluate(inst)

        assert len(findings) == 1
        assert findings[0].status == ValidationStatus.NOT_EVALUATED
        assert findings[0].severity is None

    def test_value_assertion_compares_prefixed_qname_fact_value(self) -> None:
        concept = QName(
            namespace="http://example.com/met",
            local_name="Treatment",
            prefix="met",
        )
        var_def = FactVariableDefinition(variable_name="a", concept_filter=concept)
        assertion = ValueAssertionDefinition(
            **_base_assertion_kwargs(assertion_id="VA_QNAME", variables=(var_def,)),
            test_xpath="$a != xs:QName('dom:bad')",
            namespaces={
                "xs": "http://www.w3.org/2001/XMLSchema",
                "dom": "http://example.com/dom",
            },
        )
        taxonomy = _taxonomy(FormulaAssertionSet(assertions=(assertion,)))
        inst = _instance([
            Fact(
                concept=concept,
                context_ref="ctx1",
                unit_ref=None,
                value="dom:good",
            )
        ])

        findings = FormulaEvaluator(taxonomy).evaluate(inst)

        assert len(findings) == 1
        assert findings[0].status == ValidationStatus.PASS

    def test_bind_as_sequence_uses_full_fact_sequence(self) -> None:
        var_def = FactVariableDefinition(
            variable_name="a",
            concept_filter=_qn("Amount"),
            bind_as_sequence=True,
        )
        assertion = ValueAssertionDefinition(
            **_base_assertion_kwargs(assertion_id="VA_SEQ_FACTS", variables=(var_def,)),
            test_xpath="count($a) = 2 and sum($a) = 3",
        )
        taxonomy = _taxonomy(FormulaAssertionSet(assertions=(assertion,)))
        inst = _instance(
            [_fact("Amount", "ctx1", "1"), _fact("Amount", "ctx2", "2")],
            contexts={"ctx1": _ctx("ctx1"), "ctx2": _ctx("ctx2")},
        )

        findings = FormulaEvaluator(taxonomy).evaluate(inst)

        assert len(findings) == 1
        assert findings[0].status == ValidationStatus.PASS

    def test_general_variable_select_uses_bound_fact_variable(self) -> None:
        fact_var = FactVariableDefinition(
            variable_name="a",
            concept_filter=_qn("Amount"),
        )
        general_var = GeneralVariableDefinition(
            variable_name="threshold",
            select_xpath="$a + 1",
        )
        assertion = ValueAssertionDefinition(
            **_base_assertion_kwargs(
                assertion_id="VA_GENERAL_SELECT",
                variables=(fact_var,),
            ),
            general_variables=(general_var,),
            test_xpath="$threshold = 43",
        )
        taxonomy = _taxonomy(FormulaAssertionSet(assertions=(assertion,)))
        inst = _instance([_fact("Amount", value="42")])

        findings = FormulaEvaluator(taxonomy).evaluate(inst)

        assert len(findings) == 1
        assert findings[0].status == ValidationStatus.PASS

    def test_general_variable_non_sequence_expands_bindings(self) -> None:
        fact_var = FactVariableDefinition(
            variable_name="a",
            concept_filter=_qn("Amount"),
        )
        general_var = GeneralVariableDefinition(
            variable_name="g",
            select_xpath="(10, 20)",
            bind_as_sequence=False,
        )
        assertion = ValueAssertionDefinition(
            **_base_assertion_kwargs(
                assertion_id="VA_GENERAL_EXPAND",
                variables=(fact_var,),
            ),
            general_variables=(general_var,),
            test_xpath="$a + $g > 0",
        )
        taxonomy = _taxonomy(FormulaAssertionSet(assertions=(assertion,)))
        inst = _instance([_fact("Amount", value="1")])

        findings = FormulaEvaluator(taxonomy).evaluate(inst)

        assert len(findings) == 2
        assert all(finding.status == ValidationStatus.PASS for finding in findings)

    def test_general_variable_bind_as_sequence_keeps_single_binding(self) -> None:
        fact_var = FactVariableDefinition(
            variable_name="a",
            concept_filter=_qn("Amount"),
        )
        general_var = GeneralVariableDefinition(
            variable_name="g",
            select_xpath="(10, 20)",
            bind_as_sequence=True,
        )
        assertion = ValueAssertionDefinition(
            **_base_assertion_kwargs(
                assertion_id="VA_GENERAL_SEQ",
                variables=(fact_var,),
            ),
            general_variables=(general_var,),
            test_xpath="count($g) = 2",
        )
        taxonomy = _taxonomy(FormulaAssertionSet(assertions=(assertion,)))
        inst = _instance([_fact("Amount", value="1")])

        findings = FormulaEvaluator(taxonomy).evaluate(inst)

        assert len(findings) == 1
        assert findings[0].status == ValidationStatus.PASS

    def test_general_variable_duplicate_expansion_values_are_deduplicated(self) -> None:
        fact_var = FactVariableDefinition(
            variable_name="a",
            concept_filter=_qn("Amount"),
        )
        general_var = GeneralVariableDefinition(
            variable_name="g",
            select_xpath="(10, 10)",
            bind_as_sequence=False,
        )
        assertion = ValueAssertionDefinition(
            **_base_assertion_kwargs(
                assertion_id="VA_GENERAL_DEDUP",
                variables=(fact_var,),
            ),
            general_variables=(general_var,),
            test_xpath="$a + $g > 0",
        )
        taxonomy = _taxonomy(FormulaAssertionSet(assertions=(assertion,)))
        inst = _instance([_fact("Amount", value="1")])

        findings = FormulaEvaluator(taxonomy).evaluate(inst)

        assert len(findings) == 1
        assert findings[0].status == ValidationStatus.PASS

    def test_formula_finding_carries_rule_details(self) -> None:
        """Failed formula findings include formatted assertion details for the UI."""
        var_def = FactVariableDefinition(
            variable_name="v",
            concept_filter=_qn("Amount"),
            fallback_value="0",
        )
        assertion = ValueAssertionDefinition(
            **_base_assertion_kwargs(assertion_id="VA_DETAIL", variables=(var_def,)),
            test_xpath="$v < 0",
        )
        assertion = ValueAssertionDefinition(
            assertion_id=assertion.assertion_id,
            label="Amount must pass",
            severity=assertion.severity,
            abstract=assertion.abstract,
            variables=assertion.variables,
            precondition_xpath="$v",
            test_xpath=assertion.test_xpath,
        )
        taxonomy = _taxonomy(FormulaAssertionSet(assertions=(assertion,)))
        inst = _instance([_fact("Amount", value="42")])

        findings = FormulaEvaluator(taxonomy).evaluate(inst)

        assert len(findings) == 1
        finding = findings[0]
        assert finding.formula_assertion_type == "Value Assertion"
        assert finding.formula_expression == "$v < 0"
        assert finding.formula_precondition == "$v"
        assert finding.formula_operands_text is not None
        assert "$v" in finding.formula_operands_text
        assert "concept: {http://example.com/tax}Amount" in finding.formula_operands_text
        assert "fallback: 0" in finding.formula_operands_text

    def test_value_assertion_passes_for_each_binding(self) -> None:
        """A passing assertion produces a PASS result row for each evaluated binding."""
        _var_def = FactVariableDefinition(variable_name="v", concept_filter=_qn("Amount"))
        assertion = ValueAssertionDefinition(
            **_base_assertion_kwargs(assertion_id="VA_MULTI"),
            test_xpath="true()",
        )
        taxonomy = _taxonomy(FormulaAssertionSet(assertions=(assertion,)))
        ctx2 = _ctx("ctx2")
        inst = _instance(
            [_fact("Amount", "ctx1"), _fact("Amount", "ctx2")],
            contexts={"ctx1": _ctx("ctx1"), "ctx2": ctx2},
        )
        findings = FormulaEvaluator(taxonomy).evaluate(inst)
        assert len(findings) == 1
        assert all(f.status == ValidationStatus.PASS for f in findings)

    def test_reuses_compiled_xpath_for_multiple_bindings(self, monkeypatch) -> None:
        """Repeated evaluation of the same XPath should reuse the compiled token."""
        var_def = FactVariableDefinition(variable_name="v", concept_filter=_qn("Amount"))
        assertion = ValueAssertionDefinition(
            **_base_assertion_kwargs(assertion_id="VA_CACHE", variables=(var_def,)),
            test_xpath="$v > 0",
        )
        taxonomy = _taxonomy(FormulaAssertionSet(assertions=(assertion,)))
        inst = _instance(
            [_fact("Amount", "ctx1", "1"), _fact("Amount", "ctx2", "2")],
            contexts={"ctx1": _ctx("ctx1"), "ctx2": _ctx("ctx2")},
        )

        build_calls: list[str] = []
        original_build = __import__(
            "bde_xbrl_editor.validation.formula.evaluator",
            fromlist=["build_formula_parser"],
        ).build_formula_parser

        def _tracked_build(*args, **kwargs):
            build_calls.append("build")
            return original_build(*args, **kwargs)

        monkeypatch.setattr(
            "bde_xbrl_editor.validation.formula.evaluator.build_formula_parser",
            _tracked_build,
        )

        findings = FormulaEvaluator(taxonomy).evaluate(inst)

        assert len(findings) == 2
        assert build_calls == ["build"]

    def test_reuses_variable_filter_matches_across_assertions(self, monkeypatch) -> None:
        """Equivalent filters should share fact matches even with different variable names."""
        var_def = FactVariableDefinition(variable_name="v", concept_filter=_qn("Amount"))
        same_filter_different_name = FactVariableDefinition(
            variable_name="amount",
            concept_filter=_qn("Amount"),
        )
        assertion_a = ValueAssertionDefinition(
            **_base_assertion_kwargs(assertion_id="VA_CACHE_A", variables=(var_def,)),
            test_xpath="$v > 0",
        )
        assertion_b = ValueAssertionDefinition(
            **_base_assertion_kwargs(
                assertion_id="VA_CACHE_B",
                variables=(same_filter_different_name,),
            ),
            test_xpath="$amount < 10",
        )
        taxonomy = _taxonomy(FormulaAssertionSet(assertions=(assertion_a, assertion_b)))
        inst = _instance(
            [_fact("Amount", "ctx1", "1"), _fact("Amount", "ctx2", "2")],
            contexts={"ctx1": _ctx("ctx1"), "ctx2": _ctx("ctx2")},
        )

        calls = []
        original_apply_filters = __import__(
            "bde_xbrl_editor.validation.formula.evaluator",
            fromlist=["apply_filters"],
        ).apply_filters

        def _tracked_apply_filters(*args, **kwargs):
            calls.append("filter")
            return original_apply_filters(*args, **kwargs)

        monkeypatch.setattr(
            "bde_xbrl_editor.validation.formula.evaluator.apply_filters",
            _tracked_apply_filters,
        )

        findings = FormulaEvaluator(taxonomy).evaluate(inst)

        assert len(findings) == 4
        assert calls == ["filter"]

    def test_unsatisfied_message_template_is_rendered_with_binding_values(self) -> None:
        """Validation messages render embedded XPath expressions against bound facts."""
        var_def = FactVariableDefinition(variable_name="v", concept_filter=_qn("Amount"))
        assertion = ValueAssertionDefinition(
            **_base_assertion_kwargs(assertion_id="VA_MSG", variables=(var_def,)),
            test_xpath="false()",
            message_resources=(
                AssertionTextResource(
                    text=(
                        "Not satisfied error: Fact { string(node-name($v)) } "
                        "in context { string($v/@contextRef) }, reported value { string($v) }, "
                        "period starts { string(xfi:period-start(xfi:period($v))) }"
                    ),
                    language="en",
                    role="http://www.xbrl.org/2010/role/message",
                    arcrole="http://xbrl.org/arcrole/2010/assertion-unsatisfied-message",
                    namespaces={"xfi": "http://www.xbrl.org/2008/function/instance"},
                ),
            ),
            namespaces={"xfi": "http://www.xbrl.org/2008/function/instance"},
        )
        taxonomy = _taxonomy(FormulaAssertionSet(assertions=(assertion,)))
        ctx = XbrlContext(
            context_id="ctx1",
            entity=_entity(),
            period=ReportingPeriod(
                period_type="duration",
                start_date=date(2024, 1, 1),
                end_date=date(2024, 12, 31),
            ),
        )
        inst = _instance([_fact("Amount", value="42")], contexts={"ctx1": ctx})

        findings = FormulaEvaluator(taxonomy).evaluate(inst)

        assert len(findings) == 1
        assert findings[0].rule_message is not None
        assert findings[0].evaluated_rule_message is not None
        assert findings[0].message.startswith("Not satisfied error: Fact ")
        assert "{ string(node-name($v)) }" in findings[0].rule_message
        assert "context ctx1" in findings[0].message
        assert "reported value 42" in findings[0].message
        assert "period starts 2024-01-01" in findings[0].message
        assert findings[0].evaluated_rule_message == findings[0].message

    def test_fmt_message_falls_back_to_operand_values_and_result(self) -> None:
        """fmt messages use cached custom functions and still yield a readable final result."""
        var_def = FactVariableDefinition(variable_name="a", concept_filter=_qn("Amount"))
        assertion = ValueAssertionDefinition(
            **_base_assertion_kwargs(assertion_id="VA_FMT", variables=(var_def,)),
            test_xpath="$a <= 0",
            message_resources=(
                AssertionTextResource(
                    text="{fmt:common(($a))} {fmt:fact($a, ($a))} <= 0 {fmt:threshold(0)}",
                    language="en",
                    role="http://www.xbrl.org/2010/role/message",
                    arcrole="http://xbrl.org/arcrole/2010/assertion-unsatisfied-message",
                    namespaces={"fmt": "http://www.bde.es/xbrl/func/error-formatting"},
                ),
            ),
            namespaces={"fmt": "http://www.bde.es/xbrl/func/error-formatting"},
        )
        custom_functions: tuple[CustomFunctionDefinition, ...] = ()
        func_dir = Path("cache/www.bde.es/es/xbrl/func")
        for linkbase in sorted(func_dir.glob("*.xml")):
            custom_functions += parse_custom_function_linkbase(linkbase)
        taxonomy = _taxonomy(
            FormulaAssertionSet(assertions=(assertion,)),
            custom_functions=custom_functions,
        )
        inst = _instance([_fact("Amount", value="1234.43")])

        findings = FormulaEvaluator(taxonomy).evaluate(inst)

        assert len(findings) == 1
        assert (
            findings[0].rule_message
            == "{fmt:common(($a))} {fmt:fact($a, ($a))} <= 0 {fmt:threshold(0)}"
        )
        assert findings[0].evaluated_rule_message == "1234.43 <= 0\nFALSE"
        assert findings[0].message == "1234.43 <= 0\nFALSE"


# ---------------------------------------------------------------------------
# ExistenceAssertionDefinition
# ---------------------------------------------------------------------------


class TestExistenceAssertion:
    def test_matching_facts_found_produces_pass_result(self) -> None:
        """Existence assertion passes when at least one matching fact exists."""
        var_def = FactVariableDefinition(variable_name="v", concept_filter=_qn("Amount"))
        assertion = ExistenceAssertionDefinition(
            **_base_assertion_kwargs(assertion_id="EA_PASS", variables=(var_def,)),
        )
        taxonomy = _taxonomy(FormulaAssertionSet(assertions=(assertion,)))
        inst = _instance([_fact("Amount", value="10")])
        findings = FormulaEvaluator(taxonomy).evaluate(inst)
        assert len(findings) == 1
        assert findings[0].status == ValidationStatus.PASS

    def test_no_matching_facts_produces_finding(self) -> None:
        """Existence assertion fails when no facts match the variable filter."""
        var_def = FactVariableDefinition(variable_name="v", concept_filter=_qn("MissingConcept"))
        assertion = ExistenceAssertionDefinition(
            **_base_assertion_kwargs(assertion_id="EA_FAIL", variables=(var_def,)),
        )
        taxonomy = _taxonomy(FormulaAssertionSet(assertions=(assertion,)))
        inst = _instance([_fact("Amount", value="10")])
        findings = FormulaEvaluator(taxonomy).evaluate(inst)
        assert len(findings) == 1
        assert findings[0].rule_id == "EA_FAIL"

    def test_qname_test_effective_boolean_value_reports_forg0006(self) -> None:
        var_def = FactVariableDefinition(variable_name="v", concept_filter=_qn("Amount"))
        assertion = ExistenceAssertionDefinition(
            **_base_assertion_kwargs(assertion_id="EA_QNAME_EBV", variables=(var_def,)),
            test_xpath="QName('http://example.com/tax', 'eg:Amount')",
        )
        taxonomy = _taxonomy(FormulaAssertionSet(assertions=(assertion,)))
        inst = _instance([_fact("Amount", value="10")])

        findings = FormulaEvaluator(taxonomy).evaluate(inst)

        assert [finding.rule_id for finding in findings] == ["err:FORG0006"]

    def test_existence_assertion_finding_source_is_formula(self) -> None:
        """Existence assertion findings have source='formula'."""
        var_def = FactVariableDefinition(variable_name="v", concept_filter=_qn("Ghost"))
        assertion = ExistenceAssertionDefinition(
            **_base_assertion_kwargs(assertion_id="EA_SOURCE", variables=(var_def,)),
        )
        taxonomy = _taxonomy(FormulaAssertionSet(assertions=(assertion,)))
        inst = _instance([])
        findings = FormulaEvaluator(taxonomy).evaluate(inst)
        assert findings[0].source == "formula"

    def test_existence_assertion_no_variables_passes(self) -> None:
        """An existence assertion with no variables and an empty instance passes."""
        assertion = ExistenceAssertionDefinition(
            **_base_assertion_kwargs(assertion_id="EA_NOVARS"),
        )
        taxonomy = _taxonomy(FormulaAssertionSet(assertions=(assertion,)))
        inst = _instance([])
        # With no variables, bindings = [{}]. All values are empty — fails.
        # This matches the evaluator logic: every binding has empty fact sets → fails.
        findings = FormulaEvaluator(taxonomy).evaluate(inst)
        assert findings[0].rule_id == "EA_NOVARS"


# ---------------------------------------------------------------------------
# ConsistencyAssertionDefinition
# ---------------------------------------------------------------------------


class TestConsistencyAssertion:
    def test_exact_match_produces_pass_result(self) -> None:
        """Consistency assertion passes when computed value exactly equals actual value."""
        var_def = FactVariableDefinition(variable_name="v", concept_filter=_qn("Amount"))
        assertion = ConsistencyAssertionDefinition(
            **_base_assertion_kwargs(assertion_id="CA_PASS", variables=(var_def,)),
            formula_xpath="100",  # XPath literal that evaluates to 100
        )
        taxonomy = _taxonomy(FormulaAssertionSet(assertions=(assertion,)))
        inst = _instance([_fact("Amount", value="100")])
        findings = FormulaEvaluator(taxonomy).evaluate(inst)
        assert len(findings) == 1
        assert findings[0].status == ValidationStatus.PASS

    def test_value_outside_radius_produces_finding(self) -> None:
        """Consistency assertion fails when the difference exceeds absolute_radius."""
        var_def = FactVariableDefinition(variable_name="v", concept_filter=_qn("Amount"))
        assertion = ConsistencyAssertionDefinition(
            **_base_assertion_kwargs(assertion_id="CA_FAIL", variables=(var_def,)),
            formula_xpath="200",  # computed=200, actual=100, diff=100
            absolute_radius=Decimal("10"),
        )
        taxonomy = _taxonomy(FormulaAssertionSet(assertions=(assertion,)))
        inst = _instance([_fact("Amount", value="100")])
        findings = FormulaEvaluator(taxonomy).evaluate(inst)
        assert any(f.rule_id == "CA_FAIL" for f in findings)

    def test_value_within_absolute_radius_passes(self) -> None:
        """Consistency assertion within tolerance produces a PASS result row."""
        var_def = FactVariableDefinition(variable_name="v", concept_filter=_qn("Amount"))
        assertion = ConsistencyAssertionDefinition(
            **_base_assertion_kwargs(assertion_id="CA_WITHIN", variables=(var_def,)),
            formula_xpath="105",  # computed=105, actual=100, diff=5
            absolute_radius=Decimal("10"),
        )
        taxonomy = _taxonomy(FormulaAssertionSet(assertions=(assertion,)))
        inst = _instance([_fact("Amount", value="100")])
        findings = FormulaEvaluator(taxonomy).evaluate(inst)
        assert len(findings) == 1
        assert findings[0].status == ValidationStatus.PASS

    def test_empty_formula_xpath_skips_assertion(self) -> None:
        """A consistency assertion with empty formula_xpath produces no findings."""
        var_def = FactVariableDefinition(variable_name="v", concept_filter=_qn("Amount"))
        assertion = ConsistencyAssertionDefinition(
            **_base_assertion_kwargs(assertion_id="CA_EMPTY", variables=(var_def,)),
            formula_xpath="",
        )
        taxonomy = _taxonomy(FormulaAssertionSet(assertions=(assertion,)))
        inst = _instance([_fact("Amount", value="100")])
        findings = FormulaEvaluator(taxonomy).evaluate(inst)
        assert findings == []

    def test_consistency_finding_carries_concept_and_context(self) -> None:
        """Consistency finding includes concept_qname and context_ref."""
        var_def = FactVariableDefinition(variable_name="v", concept_filter=_qn("Amount"))
        assertion = ConsistencyAssertionDefinition(
            **_base_assertion_kwargs(assertion_id="CA_META", variables=(var_def,)),
            formula_xpath="999",  # large discrepancy
            absolute_radius=Decimal("0"),
        )
        taxonomy = _taxonomy(FormulaAssertionSet(assertions=(assertion,)))
        inst = _instance([_fact("Amount", ctx_id="ctx1", value="100")])
        findings = FormulaEvaluator(taxonomy).evaluate(inst)
        assert findings[0].concept_qname == _qn("Amount")
        assert findings[0].context_ref == "ctx1"

    def test_non_numeric_fact_value_skipped_gracefully(self) -> None:
        """A consistency assertion on a non-numeric fact value does not raise."""
        var_def = FactVariableDefinition(variable_name="v", concept_filter=_qn("Label"))
        assertion = ConsistencyAssertionDefinition(
            **_base_assertion_kwargs(assertion_id="CA_TEXT", variables=(var_def,)),
            formula_xpath="0",
        )
        taxonomy = _taxonomy(FormulaAssertionSet(assertions=(assertion,)))
        inst = _instance([_fact("Label", value="not_a_number")])
        # Should not raise; fact is silently skipped
        findings = FormulaEvaluator(taxonomy).evaluate(inst)
        assert isinstance(findings, list)


# ---------------------------------------------------------------------------
# Multiple assertions in one set
# ---------------------------------------------------------------------------


class TestMultipleAssertions:
    def test_multiple_assertions_all_evaluated(self) -> None:
        """All non-abstract assertions in a set are evaluated."""
        a1 = ValueAssertionDefinition(
            **_base_assertion_kwargs(assertion_id="A1"),
            test_xpath="false()",
        )
        a2 = ValueAssertionDefinition(
            **_base_assertion_kwargs(assertion_id="A2"),
            test_xpath="false()",
        )
        taxonomy = _taxonomy(FormulaAssertionSet(assertions=(a1, a2)))
        inst = _instance([_fact()])
        findings = FormulaEvaluator(taxonomy).evaluate(inst)
        rule_ids = {f.rule_id for f in findings}
        assert "A1" in rule_ids
        assert "A2" in rule_ids

    def test_mixed_pass_fail_rows_are_both_reported(self) -> None:
        """Mixed evaluations include PASS and FAIL rows so the UI can show both."""
        a_pass = ValueAssertionDefinition(
            **_base_assertion_kwargs(assertion_id="PASS"),
            test_xpath="true()",
        )
        a_fail = ValueAssertionDefinition(
            **_base_assertion_kwargs(assertion_id="FAIL"),
            test_xpath="false()",
        )
        taxonomy = _taxonomy(FormulaAssertionSet(assertions=(a_pass, a_fail)))
        inst = _instance([_fact()])
        findings = FormulaEvaluator(taxonomy).evaluate(inst)
        statuses = {f.rule_id: f.status for f in findings}
        assert statuses["PASS"] == ValidationStatus.PASS
        assert statuses["FAIL"] == ValidationStatus.FAIL


def test_implicit_context_keys_cache_xml_only_within_one_assertion(monkeypatch):
    from bde_xbrl_editor.validation.formula import evaluator

    context = _ctx("ctx1")
    context.dimensions[_qn("Axis")] = _qn("Member")
    context.scenario_xml = (
        b'<xbrli:scenario xmlns:xbrli="http://www.xbrl.org/2003/instance">'
        b"<marker>first</marker></xbrli:scenario>"
    )
    instance = _instance([], {"ctx1": context})
    taxonomy = _taxonomy(FormulaAssertionSet(assertions=()))
    real_key = evaluator.context_s_equal_key
    calls = []

    def record_key(ctx, defaults):
        calls.append(ctx.context_id)
        return real_key(ctx, defaults)

    monkeypatch.setattr(evaluator, "context_s_equal_key", record_key)
    keys = evaluator._ImplicitAspectKeys(instance, taxonomy)
    _, scenario, _, non_xdt_scenario = keys.containers("ctx1")
    assert len(scenario) == 2  # The marker and explicit dimension member.
    assert len(non_xdt_scenario) == 1
    assert non_xdt_scenario[0][0] == "marker"
    assert keys.containers("ctx1")[1] == scenario
    assert calls == ["ctx1"]

    context.scenario_xml = context.scenario_xml.replace(b"first", b"edited")
    fresh = evaluator._ImplicitAspectKeys(instance, taxonomy)
    assert fresh.containers("ctx1")[3] != non_xdt_scenario
    assert calls == ["ctx1", "ctx1"]
