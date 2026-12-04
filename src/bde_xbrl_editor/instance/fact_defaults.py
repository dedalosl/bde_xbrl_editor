"""Defaults shared by table editing and test-instance generation."""

from __future__ import annotations

from bde_xbrl_editor.instance.models import XbrlInstance, XbrlUnit
from bde_xbrl_editor.taxonomy.models import QName, TaxonomyStructure
from bde_xbrl_editor.taxonomy.type_traits import concept_is_pure, concept_is_shares
from bde_xbrl_editor.validation.structural import (
    _effective_simple_measure_count,
    _is_iso4217_currency_code,
    _resolved_unit_measure_qname,
)

NEW_FACT_DECIMALS = {
    "monetary": "-3",
    "decimal": "4",
    "integer": "0",
    "float": "4",
    "double": "4",
}


def ensure_numeric_unit(
    instance: XbrlInstance, taxonomy: TaxonomyStructure, concept: QName, category: str,
    *, prefer_pure: bool = False,
) -> str:
    """Reuse a family-compatible unit; create only the established standard fallback."""
    declaration = taxonomy.concepts.get(concept)
    xbrli = "http://www.xbrl.org/2003/instance"
    iso4217 = "http://www.xbrl.org/2003/iso4217"
    family = (
        "EUR"
        if category == "monetary"
        else "shares"
        if concept_is_shares(declaration)
        else "pure"
        if prefer_pure or concept_is_pure(declaration)
        else None
    )
    if family is None and instance.units:
        # Generic numeric concepts retain the existing unit-selection policy.
        return next(iter(instance.units))
    measure = QName(iso4217, "EUR") if family == "EUR" else QName(xbrli, family or "pure")
    for unit_id, unit in instance.units.items():
        if unit.unit_form != "simple" or _effective_simple_measure_count(unit) != 1:
            continue
        actual = (
            unit.simple_measure_qnames[0]
            if len(unit.simple_measure_qnames) == 1
            else _resolved_unit_measure_qname(unit)
        )
        compatible = (
            actual is not None
            and actual.namespace == iso4217
            and _is_iso4217_currency_code(actual.local_name)
            if family == "EUR"
            else actual == measure
        )
        if compatible:
            return unit_id
    unit_id = family or "pure"
    suffix = 1
    while unit_id in instance.units:
        unit_id = f"{family or 'pure'}_{suffix}"
        suffix += 1
    instance.units[unit_id] = XbrlUnit(
        unit_id,
        str(measure),
        measure_qname=measure,
        simple_measure_count=1,
        simple_measure_qnames=(measure,),
    )
    return unit_id
