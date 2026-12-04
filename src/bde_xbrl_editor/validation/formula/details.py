"""Helpers for presenting parsed formula assertions to users."""

from __future__ import annotations

from dataclasses import dataclass

from bde_xbrl_editor.taxonomy.label_resolver import LabelResolver
from bde_xbrl_editor.taxonomy.models import (
    BooleanFilterDefinition,
    ConsistencyAssertionDefinition,
    DimensionFilter,
    ExistenceAssertionDefinition,
    FactVariableDefinition,
    FormulaAssertion,
    QName,
    TypedDimensionFilter,
    ValueAssertionDefinition,
    XPathFilterDefinition,
)


@dataclass(frozen=True)
class FormulaDisplayDetails:
    """Preformatted formula assertion details for UI display."""

    assertion_type: str
    expression: str
    operands_text: str
    precondition: str


def format_qname(qname: QName | None) -> str:
    return str(qname) if qname is not None else "any"


def format_dimension_filter(filter_def: DimensionFilter) -> str:
    members = ", ".join(str(member) for member in filter_def.member_qnames) or "any member"
    operator = "!=" if filter_def.exclude else "="
    return f"{filter_def.dimension_qname} {operator} {members}"


def format_typed_dimension_filter(filter_def: TypedDimensionFilter) -> str:
    operator = "absent" if filter_def.exclude else "present"
    return f"{filter_def.dimension_qname} is {operator}"


def format_boolean_filter(filter_def: BooleanFilterDefinition) -> str:
    parts: list[str] = []
    for child in filter_def.children:
        if isinstance(child, DimensionFilter):
            parts.append(format_dimension_filter(child))
        elif isinstance(child, TypedDimensionFilter):
            parts.append(f"typed dimension: {format_typed_dimension_filter(child)}")
        elif isinstance(child, XPathFilterDefinition):
            parts.append(f"xpath: {child.xpath_expr}")
        elif isinstance(child, BooleanFilterDefinition):
            parts.append(format_boolean_filter(child))
        else:
            parts.append(str(child))

    separator = "; " if filter_def.filter_type == "and" else " | "
    text = separator.join(parts) if parts else "no child filters"
    wrapped = f"({text})"
    return f"NOT {wrapped}" if filter_def.complement else wrapped


def format_operand_details(variables: tuple[FactVariableDefinition, ...]) -> str:
    if not variables:
        return "—"

    blocks: list[str] = []
    for variable in variables:
        lines = [f"${variable.variable_name}"]
        details_added = False

        if variable.concept_filter is not None:
            lines.append(f"  concept: {format_qname(variable.concept_filter)}")
            details_added = True
        if variable.period_filter is not None:
            lines.append(f"  period: {variable.period_filter}")
            details_added = True
        if variable.unit_filter is not None:
            lines.append(f"  unit: {format_qname(variable.unit_filter)}")
            details_added = True
        for filter_def in variable.dimension_filters:
            lines.append(f"  dimension: {format_dimension_filter(filter_def)}")
            details_added = True
        for filter_def in variable.typed_dimension_filters:
            lines.append(f"  typed dimension: {format_typed_dimension_filter(filter_def)}")
            details_added = True
        for filter_def in variable.xpath_filters:
            lines.append(f"  xpath: {filter_def.xpath_expr}")
            details_added = True
        for filter_def in variable.boolean_filters:
            lines.append(f"  boolean: {format_boolean_filter(filter_def)}")
            details_added = True
        if variable.fallback_value is not None:
            lines.append(f"  fallback: {variable.fallback_value}")
            details_added = True

        if not details_added:
            lines.append("  matches: any fact")

        blocks.append("\n".join(lines))

    return "\n\n".join(blocks)


def format_assertion_expression(assertion: FormulaAssertion) -> str:
    expression = getattr(assertion, "test_xpath", None) or getattr(assertion, "formula_xpath", None)
    lines = [expression] if expression else ["—"]

    if isinstance(assertion, ConsistencyAssertionDefinition):
        if assertion.absolute_radius is not None:
            lines.append(f"absolute radius: {assertion.absolute_radius}")
        if assertion.relative_radius is not None:
            lines.append(f"relative radius: {assertion.relative_radius}")

    return "\n".join(lines)


def format_assertion_type(assertion: FormulaAssertion) -> str:
    if isinstance(assertion, ValueAssertionDefinition):
        return "Value Assertion"
    if isinstance(assertion, ExistenceAssertionDefinition):
        return "Existence Assertion"
    if isinstance(assertion, ConsistencyAssertionDefinition):
        return "Consistency Assertion"
    return type(assertion).__name__


def build_formula_display_details(assertion: FormulaAssertion) -> FormulaDisplayDetails:
    return FormulaDisplayDetails(
        assertion_type=format_assertion_type(assertion),
        expression=format_assertion_expression(assertion),
        operands_text=format_operand_details(assertion.variables),
        precondition=assertion.precondition_xpath or "—",
    )


@dataclass(frozen=True)
class OperandSummary:
    """One operand's readable filters and original identifiers, separate from evaluation."""

    name: str
    caption: str
    rows: tuple[tuple[str, str], ...] = ()
    technical: tuple[str, ...] = ()


def build_operand_summaries(
    assertion: FormulaAssertion, labels: LabelResolver | None,
) -> tuple[OperandSummary, ...]:
    def name(qname: QName) -> str:
        label = labels.resolve(qname) if labels is not None else str(qname)
        return label if label != str(qname) else qname.local_name

    def qname_text(qname: QName) -> str:
        return f"{{{qname.namespace}}}{qname.local_name}" if qname.namespace else qname.local_name

    def readable(condition, depth: int = 0) -> str:
        if isinstance(condition, DimensionFilter):
            dimension = name(condition.dimension_qname)
            keys = tuple(map(name, condition.member_qnames))
            values = ", ".join(keys)
            if not values:
                return f"{dimension}: {'ausente' if condition.exclude else 'presente'}"
            if condition.member_axis:
                operator = "excluye" if condition.exclude else "selecciona"
                return f"{dimension}: {operator} {values} (eje: {condition.member_axis})"
            if len(keys) > 1:
                return f"{dimension}: {'ninguno de' if condition.exclude else 'uno de'} {values}"
            return f"{dimension} {'≠' if condition.exclude else '='} {values}"
        if isinstance(condition, TypedDimensionFilter):
            return f"{name(condition.dimension_qname)}: {'ausente' if condition.exclude else 'presente'}"
        if isinstance(condition, XPathFilterDefinition):
            prefix = "No se cumple" if condition.complement else "Se cumple"
            return f"{prefix}: {condition.xpath_expr}"
        if isinstance(condition, BooleanFilterDefinition):
            group = "Todas las condiciones" if condition.filter_type == "and" else "Alguna condición"
            if condition.complement:
                group = f"No ({group.lower()})"
            children = [
                "  " * depth + "• " + readable(child, depth + 1)
                for child in condition.children
            ]
            return "\n".join((group + ":", *children)) if children else group + ": sin filtros definidos"
        return str(condition)

    def identifiers(condition) -> list[str]:
        if isinstance(condition, DimensionFilter):
            result = [qname_text(condition.dimension_qname), *map(qname_text, condition.member_qnames)]
            result.extend(v for v in (condition.member_linkrole, condition.member_arcrole) if v)
            return result
        if isinstance(condition, TypedDimensionFilter):
            return [qname_text(condition.dimension_qname)]
        if isinstance(condition, BooleanFilterDefinition):
            return [item for child in condition.children for item in identifiers(child)]
        return []

    summaries: list[OperandSummary] = []
    for variable in assertion.variables:
        concept = variable.concept_filter
        caption = name(concept) if concept is not None else "Hecho sin concepto fijo"
        if variable.bind_as_sequence:
            caption += " · Secuencia"
        rows: list[tuple[str, str]] = []
        technical = [qname_text(concept)] if concept is not None else []
        if variable.period_filter:
            rows.append(("Periodo", "Instante" if variable.period_filter == "instant" else "Duración"))
        if variable.unit_filter is not None:
            rows.append(("Unidad", ("Distinta de " if variable.unit_filter_exclude else "")
                         + name(variable.unit_filter)))
            technical.append(qname_text(variable.unit_filter))
        for title, conditions in (
            ("Dimensión", variable.dimension_filters), ("Dimensión tipada", variable.typed_dimension_filters),
            ("Filtro XPath", variable.xpath_filters), ("Grupo lógico", variable.boolean_filters),
        ):
            rows.extend((title, readable(condition)) for condition in conditions)
            technical.extend(value for condition in conditions for value in identifiers(condition))
        if variable.fallback_value is not None:
            rows.append(("Si no hay coincidencias", variable.fallback_value))
        if variable.nils:
            rows.append(("Valores nulos", "Admitidos"))
        if variable.matches:
            technical.append("matches=true")
        for resource in variable.filter_resources:
            reference = f" · ${resource.variable.lstrip('$')}" if resource.variable else ""
            xpath = f": {resource.test_xpath}" if resource.test_xpath else ""
            technical.append(f"{'NOT ' if resource.complement else ''}{resource.local_name}{reference}{xpath}")
        summaries.append(OperandSummary(
            variable.variable_name, caption, tuple(rows), tuple(dict.fromkeys(technical)),
        ))

    for variable in assertion.general_variables:
        rows = [("Selección XPath", variable.select_xpath)]
        if variable.fallback_value is not None:
            rows.append(("Alternativa", variable.fallback_value))
        caption = "Variable calculada · Secuencia" if variable.bind_as_sequence else "Variable calculada"
        summaries.append(OperandSummary(variable.variable_name, caption, tuple(rows)))

    for parameter in assertion.parameters:
        rows = [("Obligatorio", "Sí" if parameter.required else "No")]
        if parameter.select_xpath is not None:
            rows.append(("Selección XPath", parameter.select_xpath))
        if parameter.as_type is not None:
            rows.append(("Tipo", parameter.as_type))
        summaries.append(OperandSummary(
            parameter.arc_name or parameter.parameter_name, "Parámetro", tuple(rows),
        ))

    return tuple(summaries)
