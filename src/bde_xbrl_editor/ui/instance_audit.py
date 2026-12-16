"""Read-only instance checks using the same view layouts and match provenance as the grid."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from bde_xbrl_editor.table_renderer.errors import TableLayoutError, ZIndexOutOfRangeError
from bde_xbrl_editor.table_renderer.layout_engine import TableLayoutEngine
from bde_xbrl_editor.ui.widgets.xbrl_table_view import (
    _build_z_axis_selector_state,
    _derive_initial_z_constraints,
    _instance_z_assignments_for_table,
    materialize_open_rows,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from bde_xbrl_editor.instance.models import XbrlInstance
    from bde_xbrl_editor.table_renderer.models import CellCoordinate, ComputedTableLayout
    from bde_xbrl_editor.taxonomy.models import QName, TableDefinitionPWD, TaxonomyStructure

_MAX_VIEWS = 512


@dataclass(frozen=True)
class CellTarget:
    table_id: str
    z_index: int = 0
    z_constraints: dict[QName, QName] | None = None
    row: int | None = None
    column: int | None = None
    code: str | None = None
    coordinate: CellCoordinate | None = None

    @classmethod
    def from_cell(cls, layout, row, column, cell):
        return cls(layout.table_id, layout.active_z_index, layout.active_z_constraints or None,
                   row, column, cell.cell_code, cell.coordinate)


@dataclass(frozen=True)
class AuditRow:
    status: str
    item: str
    location: str
    actual: str
    detail: str = ""
    target: CellTarget | None = None
    expected: str = ""
    xml: str = ""


@dataclass(frozen=True)
class AuditReport:
    summary: str
    rows: tuple[AuditRow, ...]
    incomplete: tuple[str, ...] = ()


def audit_snapshot(instance: XbrlInstance) -> XbrlInstance:
    # Editing mutates fact values in place; detach them before handing work
    # to the pool. Existing context dictionaries are replaced, not edited.
    return replace(instance, facts=[replace(fact) for fact in instance.facts],
                   contexts=dict(instance.contexts), units=dict(instance.units),
                   included_table_ids=list(instance.included_table_ids),
                   dimensional_configs=dict(instance.dimensional_configs),
                   filing_indicators=[replace(indicator) for indicator in instance.filing_indicators],
                   orphaned_facts=list(instance.orphaned_facts))


def _candidate_views(first, instance, choices, defaults, legacy):
    yield first.active_z_index, first.active_z_constraints or None
    for option in first.z_members:
        # Legacy unnamed slices are reachable by their index.
        if option.dimension_constraints or legacy:
            yield option.index, option.dimension_constraints or None
    if choices:
        for context in instance.contexts.values():
            selected = {dim: context.dimensions.get(dim, defaults.get(dim)) for dim in choices}
            if all(member in choices[dim] for dim, member in selected.items()):
                yield 0, selected


def _declared_views(first, selected):
    for option in first.z_members:
        if all(dim not in selected or selected[dim] == member
               for dim, member in option.dimension_constraints.items()):
            yield option.index, {**option.dimension_constraints, **selected}


def scan_layouts(
    instance: XbrlInstance, taxonomy: TaxonomyStructure, tables: list[TableDefinitionPWD],
    incomplete: list[str], cancel: Callable[[], bool], progress: Callable[[str], None],
    language: list[str] | None = None, *, declared_slices: bool = False,
) -> Iterator[tuple[TableDefinitionPWD, ComputedTableLayout]]:
    engine = TableLayoutEngine(taxonomy)
    for count, table in enumerate(tables, 1):
        if cancel():
            return
        progress(f"Revisando estado {count}/{len(tables)}: {table.label or table.table_id}")
        try:
            initial = {} if declared_slices else _derive_initial_z_constraints(table, taxonomy, instance)
            first = engine.compute(table, instance, z_constraints=initial or None, language_preference=language)
            if first.typed_z_dimensions:
                views = ((option.index, None) for option in first.z_members)
            elif declared_slices:
                views = _declared_views(first, _instance_z_assignments_for_table(table, instance))
            else:
                dimensions, _, legacy = _build_z_axis_selector_state(table, taxonomy, first, instance, language)
                choices = {
                    dim.dimension_qname: {opt.member_qname for opt in dim.options}
                    for dim in dimensions
                } if not legacy else {}
                defaults = {
                    dim: selected for dim in choices
                    if (selected := first.active_z_constraints.get(dim) or next(
                        (item.selected_member for item in dimensions if item.dimension_qname == dim), None,
                    )) is not None
                }

                views = _candidate_views(first, instance, choices, defaults, legacy)
            seen = set()
            for index, constraints in views:
                if cancel():
                    return
                key = (
                    index if first.typed_z_dimensions or not (constraints or declared_slices)
                    else frozenset((constraints or {}).items())
                )
                if key in seen:
                    continue
                if len(seen) == _MAX_VIEWS:
                    incomplete.append(f"{table.table_id}: más de {_MAX_VIEWS} cortes.")
                    break
                seen.add(key)
                grid = first if index == first.active_z_index and (constraints or {}) == first.active_z_constraints else engine.compute(
                    table, instance, z_index=index, z_constraints=constraints, language_preference=language,
                )
                grid, _ = materialize_open_rows(grid, table=table, taxonomy=taxonomy, instance=instance)
                yield table, grid
            if declared_slices and not seen:
                incomplete.append(f"{table.table_id}: no hay cortes compatibles con la configuración.")
        except (TableLayoutError, ZIndexOutOfRangeError) as exc:
            incomplete.append(f"{table.table_id}: {exc}")


def audit_fact_placement(instance, taxonomy, cancel, progress, language=None):
    """Distinguish no location from only-invalid locations in the actual rendering."""
    displayed: set[int] = set()
    invalid: dict[int, tuple[CellTarget, str]] = {}
    candidate_tables = {}
    incomplete: list[str] = []
    for table, grid in scan_layouts(instance, taxonomy, list(taxonomy.tables), incomplete, cancel, progress, language):
        for row, body in enumerate(grid.body):
            if cancel():
                return None
            for column, cell in enumerate(body):
                if cell.cell_kind != "fact" or not cell.is_applicable or cell.coordinate.concept is None:
                    continue
                candidate_tables.setdefault(cell.coordinate.concept, table.table_id)
                index = cell.displayed_fact_index
                if index is None:
                    continue
                if cell.is_excluded:
                    if index not in invalid:
                        invalid[index] = (CellTarget.from_cell(grid, row, column, cell), cell.dimensional_issue)
                else:
                    displayed.add(index)
    if cancel():
        return None

    rows: list[AuditRow] = []
    for index, fact in enumerate(instance.facts):
        if index in displayed:
            continue
        if index in invalid:
            status = "Casilla inválida"
            target, reason = invalid[index]
        else:
            status = "No confirmado" if incomplete else "Sin casilla"
            table_id = candidate_tables.get(fact.concept)
            target = CellTarget(table_id) if table_id else None
            reason = "Hay cortes sin revisar." if incomplete else "El renderizado no muestra este hecho."
        ctx = instance.contexts.get(fact.context_ref)
        context_detail = ""
        if ctx is not None:
            period = ctx.period
            period_text = period.instant_date or (
                f"{period.start_date} → {period.end_date}" if period.start_date else period.period_type
            )
            pairs = [*ctx.dimensions.items(), *ctx.typed_dimensions.items()]
            context_detail = "\n".join(
                [f"Entidad: {ctx.entity.identifier}", f"Periodo: {period_text}"]
                + [f"{dim}: {value}" for dim, value in pairs]
            )
        rows.append(AuditRow(
            status, str(fact.concept), fact.context_ref, "nil" if fact.is_nil else fact.value,
            f"{reason}\n{context_detail}".strip(), target,
            xml=(fact.source_element_xml or b"").decode("utf-8", errors="replace"),
        ))
    rows.extend(AuditRow("Concepto no reconocido", fact.concept_qname_str, fact.context_ref, fact.value,
                         xml=fact.raw_element_xml.decode("utf-8", errors="replace"))
                for fact in instance.orphaned_facts)
    return AuditReport(
        f"{len(displayed)} hechos en casillas válidas · {len(rows)} incidencias de ubicación.",
        tuple(rows), tuple(incomplete),
    )
