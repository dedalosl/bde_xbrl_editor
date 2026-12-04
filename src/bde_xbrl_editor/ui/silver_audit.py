"""Read-only comparison of reportable silver cells with their expected values."""

from __future__ import annotations

import csv
from collections import defaultdict
from decimal import Decimal, InvalidOperation

from bde_xbrl_editor.instance.fact_defaults import NEW_FACT_DECIMALS
from bde_xbrl_editor.instance.silver import CSV_HEADER, _nodes, _value, silver_csv_path
from bde_xbrl_editor.instance.validator import XbrlTypeValidator
from bde_xbrl_editor.taxonomy.type_traits import concept_type_category
from bde_xbrl_editor.ui.instance_audit import AuditReport, AuditRow, CellTarget, scan_layouts
from bde_xbrl_editor.validation.cell_dimensions import CellDimensionChecker

_MAX_CSV_BYTES = 64 * 1024**2
_MAX_REPORTABLE_CELLS = 250_000
_EXPECTED_ROW_TYPES = {"codigo", "alternativo", "compartido"}


def _reference_values(instance):
    if instance.source_path is None:
        return {}, None
    path = silver_csv_path(instance.source_path)
    try:
        if path.stat().st_size > _MAX_CSV_BYTES:
            return {}, "El CSV supera el tamaño admitido."
        with path.open(encoding="utf-8-sig", newline="") as stream:
            reader = csv.DictReader(stream)
            if not set(CSV_HEADER).issubset(reader.fieldnames or []):
                return {}, "El CSV adjunto no tiene el formato silver del editor."
            values = {}
            for row in reader:
                if row["resultado"] not in _EXPECTED_ROW_TYPES:
                    continue
                key = tuple(row[name] for name in ("id_estado", "corte_z", "fila", "columna", "cell_id", "concepto"))
                value = row["valor_asignado"]
                if value:
                    values[key] = value if key not in values or values[key] == value else None
            return values, None
    except FileNotFoundError:
        return {}, None
    except (OSError, UnicodeError, csv.Error):
        return {}, "No se pudo leer el CSV silver adjunto."


def _declared_tables(instance, taxonomy, incomplete):
    declared = [item.template_id for item in instance.filing_indicators if item.filed]
    if not instance.filing_indicators:
        declared = instance.included_table_ids
    selected = {}
    for code in dict.fromkeys(declared):
        direct = taxonomy.get_table(code)
        # A BdE CodigoEstado intentionally covers several render tables
        # (e.g. 2250 contains several UEM sections in ind_umem).
        candidates = [direct] if direct else [table for table in taxonomy.tables if code == table.table_code]
        if not candidates:
            aliases = [table for table in taxonomy.tables if code == table.display_code]
            candidates = aliases if len(aliases) == 1 else []
        if not candidates:
            incomplete.append(f"Estado declarado sin correspondencia inequívoca: {code}.")
        for table in candidates:
            if any(node.node_type == "aspect"
                   for root in (table.x_breakdown, table.y_breakdown, *table.z_breakdowns) for node in _nodes(root)):
                incomplete.append(f"{table.table_id}: eje abierto; el generador no asigna claves.")
                continue
            selected[table.table_id] = table
    return list(selected.values())


def _numeric_equal(actual, expected, category):
    if category == "boolean":
        equivalents = {"true": True, "1": True, "false": False, "0": False}
        return actual in equivalents and expected in equivalents and equivalents[actual] == equivalents[expected]
    if category not in NEW_FACT_DECIMALS:
        return actual == expected
    try:
        return Decimal(actual) == Decimal(expected)
    except (InvalidOperation, ValueError):
        return False


def audit_silver_values(instance, taxonomy, cancel, progress, language=None):
    incomplete = []
    reference, reference_error = _reference_values(instance)
    if reference_error:
        incomplete.append(reference_error)
    tables = _declared_tables(instance, taxonomy, incomplete)
    if not tables:
        return AuditReport("No hay estados declarados comprobables en esta instancia.", (), tuple(incomplete))
    validator = XbrlTypeValidator(taxonomy)
    checker = CellDimensionChecker(taxonomy)
    reference_slices = defaultdict(set)
    for table_id, slice_name, *_ in reference:
        reference_slices[table_id].add(slice_name)
    records = []
    codes_by_binding = defaultdict(set)
    closing = instance.period.instant_date or instance.period.end_date
    date_text = closing.isoformat() if closing else ""

    # Silver CSV uses the generator's fixed table-label preference, not the current UI language.
    for table, grid in scan_layouts(instance, taxonomy, tables, incomplete, cancel, progress, declared_slices=True):
        constraints = grid.active_z_constraints
        slice_matches = [option for option in grid.z_members if option.dimension_constraints.items() <= constraints.items()]
        slice_matches.sort(key=lambda option: len(option.dimension_constraints), reverse=True)
        slice_name = slice_matches[0].label if slice_matches else ""
        known_slices = reference_slices.get(table.table_id)
        if (
            known_slices and slice_name not in known_slices
            and known_slices <= {option.label for option in grid.z_members}
            and not any(cell.displayed_fact_index is not None for line in grid.body for cell in line)
        ):
            # A reopened XBRL can lose the wizard's selection for an empty
            # slice. The paired CSV records the originally generated scope.
            continue
        if len(records) >= _MAX_REPORTABLE_CELLS:
            incomplete.append(f"Revisión detenida tras {_MAX_REPORTABLE_CELLS} casillas.")
            break
        for row_idx, line in enumerate(grid.body):
            if cancel():
                return None
            for col_idx, cell in enumerate(line):
                concept = cell.coordinate.concept
                definition = taxonomy.concepts.get(concept) if concept is not None else None
                if (not cell.is_applicable or cell.is_excluded or cell.cell_kind != "fact"
                        or definition is None or definition.abstract):
                    continue
                period = cell.coordinate.period_override or instance.period
                if period.period_type != definition.period_type and not (
                    period.period_type == "duration" and definition.period_type == "instant"
                ):
                    continue
                code = cell.cell_code or ""
                suggestion, kind, reason = _value(definition, code, date_text, validator)
                key = (table.table_id, slice_name, str(row_idx + 1), str(col_idx + 1), code, str(concept))
                reference_value = reference.get(key)
                if suggestion is None and reference_value is None:
                    # Not populated by the generator: unsupported type, no safe value, etc.
                    continue
                coord = cell.coordinate
                binding = (
                    concept, repr(period), repr(coord.entity_override or instance.entity),
                    checker.table_container(table.extended_link_role) or "scenario",
                    frozenset(coord.explicit_dimensions.items()), frozenset(coord.typed_dimensions.items()),
                )
                codes_by_binding[binding].add(suggestion)
                fact = instance.facts[cell.displayed_fact_index] if cell.displayed_fact_index is not None else None
                if len(records) >= _MAX_REPORTABLE_CELLS:
                    break
                records.append((
                    CellTarget.from_cell(grid, row_idx, col_idx, cell), slice_name,
                    concept_type_category(definition), binding, suggestion, kind, reason,
                    reference_value, None if fact is None or fact.is_nil else fact.value, cell.is_duplicate,
                ))

    if len(records) >= _MAX_REPORTABLE_CELLS and not any(
        item.startswith("Revisión detenida") for item in incomplete
    ):
        incomplete.append(f"Límite de revisión alcanzado: {_MAX_REPORTABLE_CELLS} casillas.")
    rows = []
    correct = 0
    for target, slice_name, category, binding, suggestion, kind, reason, reference_value, actual, ambiguous in records:
        if cancel():
            return None
        shared = len(codes_by_binding[binding]) > 1
        expected = reference_value if reference_value is not None else (
            suggestion if kind == "codigo" and not shared else None
        )
        if actual in (None, "") and not ambiguous:
            status = "Sin valor"
        elif expected is None or ambiguous:
            status = "No verificable"
        elif _numeric_equal(actual, expected, category):
            correct += 1
            continue
        else:
            status = "Valor distinto"
        note = reason
        if reference_value is not None:
            note = "Valor esperado del CSV silver."
        elif shared:
            note = "El hecho se comparte entre casillas con códigos distintos. Hace falta el CSV silver."
        elif expected is None:
            note = "Hace falta el CSV silver para confirmar este valor alternativo."
        if ambiguous:
            note = "Hay varios hechos candidatos; no se puede atribuir un valor con certeza."
        rows.append(AuditRow(
            status, target.code or f"Fila {target.row + 1}, columna {target.column + 1}",
            f"{target.table_id} · {slice_name}".rstrip(" ·"), actual if actual is not None else "—",
            note, target, expected if expected is not None else "—",
        ))
    return AuditReport(
        f"{len(records)} casillas revisadas · {correct} correctas · {len(rows)} incidencias.",
        tuple(rows), tuple(incomplete),
    )
