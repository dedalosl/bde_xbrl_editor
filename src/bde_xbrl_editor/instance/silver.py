"""Generate deterministic, traceable test data for the closed cells of a fresh instance."""

from __future__ import annotations

import csv
import os
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import astuple, dataclass
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal

from bde_xbrl_editor.instance.constants import BDE_DIM_NS
from bde_xbrl_editor.instance.context_builder import build_dimensional_context
from bde_xbrl_editor.instance.fact_defaults import NEW_FACT_DECIMALS, ensure_numeric_unit
from bde_xbrl_editor.instance.models import (
    Fact,
    InstanceCreationError,
    ReportingPeriod,
    XbrlInstance,
)
from bde_xbrl_editor.instance.serializer import InstanceSerializer
from bde_xbrl_editor.instance.validator import XbrlTypeValidator
from bde_xbrl_editor.table_renderer.errors import TableLayoutError
from bde_xbrl_editor.table_renderer.layout_engine import TableLayoutEngine
from bde_xbrl_editor.taxonomy.models import BreakdownNode, Concept, QName, TaxonomyStructure
from bde_xbrl_editor.taxonomy.type_traits import concept_type_category, concept_type_chain

_AGRUPACION = QName(BDE_DIM_NS, "Agrupacion")
_PERCENT = QName("http://www.xbrl.org/dtr/type/numeric", "percentItemType")
_INTEGER_BOUNDS = {
    "positiveInteger": (1, None), "nonNegativeInteger": (0, None),
    "negativeInteger": (None, -1), "nonPositiveInteger": (None, 0),
    **{name: (-(2 ** (bits - 1)), 2 ** (bits - 1) - 1)
       for name, bits in (("long", 64), ("int", 32), ("short", 16), ("byte", 8))},
    **{f"unsigned{name.capitalize()}": (0, 2 ** bits - 1)
       for name, bits in (("long", 64), ("int", 32), ("short", 16), ("byte", 8))},
}
CSV_HEADER = (
    "estado", "fila", "columna", "cell_id", "valor_asignado", "resultado", "motivo",
    "id_estado", "corte_z", "concepto", "context_ref", "unit_ref",
)


@dataclass(frozen=True)
class SilverRow:
    table: str
    row: int | str = ""
    column: int | str = ""
    cell_id: str = ""
    value: str = ""
    result: str = "omitido"
    reason: str = ""
    table_id: str = ""
    slice_label: str = ""
    concept: str = ""
    context_ref: str = ""
    unit_ref: str = ""


@dataclass
class SilverReport:
    rows: list[SilverRow]

    def count(self) -> Counter[str]:
        return Counter(row.result for row in self.rows)

    def write_csv(self, path: Path) -> None:
        # Keep IDs and values verbatim (including leading zeros). UTF-8 BOM helps Excel import.
        with path.open("w", newline="", encoding="utf-8-sig") as file:
            writer = csv.writer(file)
            writer.writerow(CSV_HEADER)
            writer.writerows(astuple(row) for row in self.rows)


def _nodes(root: BreakdownNode) -> Iterator[BreakdownNode]:
    yield root
    for child in root.children:
        yield from _nodes(child)


def _integer_allowed(value: str, concept: Concept) -> bool:
    number = int(value)
    for name in concept_type_chain(concept):
        if name.namespace not in {"http://www.w3.org/2001/XMLSchema", "http://www.xbrl.org/2003/instance"}:
            continue
        limits = _INTEGER_BOUNDS.get(name.local_name.removesuffix("ItemType"))
        if limits:
            lower, upper = limits
            if (lower is not None and number < lower) or (upper is not None and number > upper):
                return False
    return True


def _value(
    concept: Concept, code: str, date_text: str, validator: XbrlTypeValidator,
) -> tuple[str | None, str, str]:
    category = concept_type_category(concept)
    chain = concept_type_chain(concept)
    options = concept.enumeration_values
    if category in {"qname", "fraction"} or concept.enumeration_domain is not None:
        return None, "omitido", "Tipo QName, fracción o dominio extensible sin valor automático seguro"
    if category == "string" and any(
        q.namespace in {"http://www.w3.org/2001/XMLSchema", "http://www.xbrl.org/2003/instance"}
        and q.local_name.removesuffix("ItemType") not in {"string", "normalizedString", "token", "anyType"}
        for q in chain
    ) and not options:
        return None, "omitido", "Tipo textual restringido sin valores enumerados"
    if category == "string" and not options and not any(
        q.namespace in {"http://www.w3.org/2001/XMLSchema", "http://www.xbrl.org/2003/instance"}
        for q in chain
    ):
        return None, "omitido", "No se reconoce el tipo base"
    numeric = category in NEW_FACT_DECIMALS
    candidate = str(int(code)) if code and numeric and code.isascii() and code.isdigit() else code
    if options:
        for option in (candidate, *options):
            if option and option in options and validator.validate(option, concept.qname)[0]:
                if category == "integer" and not _integer_allowed(option, concept):
                    continue
                value = validator.normalise(option, concept.qname)
                return value, "codigo" if option == candidate else "alternativo", "" if option == candidate else "Valor de la enumeración"
        return None, "omitido", "No se encontró un valor de enumeración compatible"
    if _PERCENT in chain and candidate and candidate.isascii() and candidate.isdigit():
        # A ratio in XBRL is a fraction of 1, not a percent multiplied by 100.
        value = format(Decimal(candidate) / (Decimal(10) ** max(4, len(code))), "f")
        return value, "alternativo", "Código escalado para representar un porcentaje"
    if (
        candidate and validator.validate(candidate, concept.qname)[0] and category != "dateTime"
        and (category != "integer" or _integer_allowed(candidate, concept))
    ):
        return validator.normalise(candidate, concept.qname), "codigo", ""
    fallback = {
        "string": "SILVER", "boolean": "false", "date": date_text, "dateTime": f"{date_text}T00:00:00",
        "monetary": "1", "decimal": "1", "integer": "1", "float": "1", "double": "1",
    }.get(category)
    if category == "integer" and fallback and not _integer_allowed(fallback, concept):
        fallback = next((v for v in ("0", "-1") if _integer_allowed(v, concept)), None)
    if fallback and validator.validate(fallback, concept.qname)[0]:
        return fallback, "alternativo", "Código no disponible o incompatible con el tipo"
    return None, "omitido", "No se encontró un valor seguro compatible"


def populate_silver(
    instance: XbrlInstance,
    taxonomy: TaxonomyStructure,
    *,
    cancel: Callable[[], bool] = lambda: False,
    progress: Callable[[int, int], None] = lambda *_: None,
) -> SilverReport:
    """Fill the newly created instance; the caller discards it if cancelled."""
    if instance.facts or instance.source_path is not None:
        raise InstanceCreationError("Silver values are only available for a new empty instance.")
    engine = TableLayoutEngine(taxonomy, instance_for_dimensions=instance)
    validator = XbrlTypeValidator(taxonomy)
    rows: list[SilverRow] = []
    seen: dict[tuple[QName, str, str | None], tuple[str, str]] = {}
    report_dims = next(({
        _AGRUPACION: ctx.dimensions[_AGRUPACION],
    } for ctx in instance.contexts.values() if _AGRUPACION in ctx.dimensions), {})
    instances_by_coordinate = {}
    unit_by_concept = {}
    total = len(instance.included_table_ids)
    report_end = instance.period.instant_date or instance.period.end_date
    report_date = report_end.isoformat() if report_end else ""

    def check_cancel() -> None:
        if cancel():
            raise InterruptedError("Silver generation cancelled.")

    for index, table_id in enumerate(instance.included_table_ids, 1):
        check_cancel()
        progress(index, total)
        table = taxonomy.get_table(table_id)
        if table is None:
            rows.append(SilverRow(table_id, reason="Estado no encontrado", table_id=table_id))
            continue
        title = table.label or table_id
        if any(node.node_type == "aspect" for root in
               (table.x_breakdown, table.y_breakdown, *table.z_breakdowns) for node in _nodes(root)):
            rows.append(SilverRow(title, reason="Eje abierto: requiere claves explícitas", table_id=table_id))
            continue
        cfg = instance.dimensional_configs.get(table_id)
        selected = dict(cfg.dimension_assignments) if cfg else {}
        table_context: Literal["segment", "scenario"] = "scenario"
        if engine.dimension_checker.table_container(table.extended_link_role) == "segment":
            table_context = "segment"
        try:
            first = engine.compute(table)
        except TableLayoutError as exc:
            rows.append(SilverRow(title, reason=f"Error de tabla: {exc.reason}", table_id=table_id))
            continue
        slices = {}
        for z in first.z_members:
            if any(dim in selected and selected[dim] != value for dim, value in z.dimension_constraints.items()):
                continue
            dims = {**z.dimension_constraints, **selected}
            slices.setdefault(tuple(sorted(dims.items(), key=lambda item: str(item[0]))), z.label)
        if not slices:
            rows.append(SilverRow(title, reason="Sin cortes Z compatibles", table_id=table_id))
        for dim_items, slice_label in slices.items():
            check_cancel()
            dims = dict(dim_items)
            try:
                layout = first if dims == first.active_z_constraints else engine.compute(table, z_constraints=dims)
            except TableLayoutError:
                rows.append(SilverRow(title, reason="Corte Z no renderizable", table_id=table_id, slice_label=slice_label))
                continue
            for line in layout.body:
                check_cancel()
                for cell in line:
                    coord = cell.coordinate
                    code = cell.cell_code or ""
                    qname = coord.concept
                    detail = dict(table=title, row=cell.row_index + 1, column=cell.col_index + 1, cell_id=code,
                                  table_id=table_id, slice_label=slice_label, concept=str(qname) if qname else "")
                    definition = taxonomy.concepts.get(qname) if qname else None
                    if not cell.is_applicable or cell.is_excluded or cell.cell_kind != "fact":
                        rows.append(SilverRow(**detail, reason=(
                            cell.dimensional_issue or "Casilla no aplicable o excluida"
                        )))
                        continue
                    if definition is None or definition.abstract or qname is None:
                        rows.append(SilverRow(**detail, reason="Sin concepto informable"))
                        continue
                    value, kind, reason = _value(definition, code, report_date, validator)
                    period = coord.period_override or instance.period
                    if definition.period_type == "instant" and period.period_type == "duration":
                        period = ReportingPeriod(period_type="instant", instant_date=period.end_date, instant_date_only=True)
                    if period.period_type != definition.period_type:
                        rows.append(SilverRow(**detail, reason="Periodo incompatible con el concepto"))
                        continue
                    entity = coord.entity_override or instance.entity
                    explicit = {**report_dims, **coord.explicit_dimensions}
                    containers = {dim: "segment" if dim == _AGRUPACION else table_context for dim in explicit}
                    key = (entity.scheme, entity.identifier, repr(period), table_context,
                           tuple(sorted(explicit.items(), key=lambda item: str(item[0]))),
                           tuple(sorted(coord.typed_dimensions.items(), key=lambda item: str(item[0]))))
                    ctx = instances_by_coordinate.get(key)
                    if ctx is None:
                        ctx = build_dimensional_context(
                            entity, period, explicit, table_context,
                            typed_dimensions=coord.typed_dimensions, typed_dimension_elements=coord.typed_dimension_elements,
                            dim_containers=containers,
                        )
                        instances_by_coordinate[key] = ctx
                    category = concept_type_category(definition)
                    decimals = NEW_FACT_DECIMALS.get(category)
                    unit_ref = None
                    if decimals is not None:
                        if qname not in unit_by_concept:
                            unit_by_concept[qname] = ensure_numeric_unit(instance, taxonomy, qname, category, prefer_pure=True)
                        unit_ref = unit_by_concept[qname]
                        decimals = None if definition.default_precision is not None else definition.default_decimals or decimals
                    fact_key = (qname, ctx.context_id, unit_ref)
                    previous = seen.get(fact_key)
                    if previous is not None:
                        value = previous[0]
                        kind, reason = "compartido", f"Mismo dato que {previous[1]}"
                    elif value is not None:
                        instance.contexts.setdefault(ctx.context_id, ctx)
                        instance.add_fact(Fact(qname, ctx.context_id, unit_ref, value, decimals=decimals))
                        seen[fact_key] = (value, f"{table_id} [{slice_label}] {code or (cell.row_index + 1, cell.col_index + 1)}")
                    rows.append(SilverRow(
                        **detail, value=value or "", result=kind, reason=reason,
                        context_ref=ctx.context_id if value is not None else "",
                        unit_ref=(unit_ref or "") if value is not None else "",
                    ))
    check_cancel()
    return SilverReport(rows)

def silver_csv_path(destination: Path) -> Path:
    return destination.with_name(destination.stem + "_cells.csv")


def save_silver_pair(instance: XbrlInstance, report: SilverReport, destination: Path) -> None:
    """Stage both outputs first; restore the CSV if publication of the XML fails."""
    csv_path = silver_csv_path(destination)
    with TemporaryDirectory(prefix=".silver-", dir=destination.parent) as temp:
        staging = Path(temp)
        xml_temp = staging / "instance.xbrl"
        csv_temp = staging / "cells.csv"
        csv_previous = staging / "cells.previous"
        xml_temp.write_bytes(InstanceSerializer().to_xml(instance))
        report.write_csv(csv_temp)
        had_csv = csv_path.exists()
        if had_csv:
            os.replace(csv_path, csv_previous)
        csv_installed = False
        try:
            os.replace(csv_temp, csv_path)
            csv_installed = True
            os.replace(xml_temp, destination)
        except OSError:
            if had_csv:
                os.replace(csv_previous, csv_path)
            elif csv_installed:
                csv_path.unlink()
            raise
    instance.mark_saved(destination)
