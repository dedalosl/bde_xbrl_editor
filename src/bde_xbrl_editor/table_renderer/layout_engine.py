"""TableLayoutEngine — pure-Python layout computation (no Qt dependency)."""

from __future__ import annotations

import contextlib
from collections.abc import Callable
from concurrent.futures import CancelledError
from typing import TYPE_CHECKING

from bde_xbrl_editor.table_renderer.errors import TableLayoutError, ZIndexOutOfRangeError
from bde_xbrl_editor.table_renderer.models import (
    BodyCell,
    CellCoordinate,
    ComputedTableLayout,
    FactMatchResult,
    HeaderCell,
    HeaderGrid,
    ZMemberOption,
)
from bde_xbrl_editor.table_renderer.z_relationships import ZRelationshipResolver
from bde_xbrl_editor.taxonomy.constants import (
    ARCROLE_DIMENSION_DOMAIN,
    ARCROLE_DOMAIN_MEMBER,
    ARCROLE_HYPERCUBE_DIMENSION,
    RC_CODE_ROLE,
)
from bde_xbrl_editor.taxonomy.models import QName
from bde_xbrl_editor.validation.cell_dimensions import CellDimensionChecker, report_dimensions

if TYPE_CHECKING:
    from bde_xbrl_editor.instance.models import XbrlInstance
    from bde_xbrl_editor.taxonomy.models import (
        BreakdownNode,
        TableDefinitionPWD,
        TaxonomyStructure,
    )

# Aspect constraint key constants
_CONCEPT_KEY = "concept"
_EXPLICIT_DIM_KEY = "explicitDimension"


def _preferred_variant(
    variants: tuple[tuple[str, str], ...],
    language_preference: list[str],
) -> str | None:
    if not variants:
        return None
    by_language = {lang: text for lang, text in variants if text}
    for language in language_preference:
        if language in by_language:
            return by_language[language]
    return next((text for _lang, text in variants if text), None)


def _strip_default_member_dimensions(
    explicit_dims: dict[QName, QName],
    taxonomy: TaxonomyStructure,
) -> dict[QName, QName]:
    """Drop dimensions whose member is the taxonomy default member.

    In XBRL Dimensions, an omitted explicit dimension is semantically
    equivalent to the default member for that dimension. Table coordinates must
    therefore not require facts to carry explicit ``qx0``-style defaults.
    """
    normalized: dict[QName, QName] = {}
    for dim_qname, member_qname in explicit_dims.items():
        dim_model = taxonomy.dimensions.get(dim_qname)
        if dim_model is not None and dim_model.default_member == member_qname:
            continue
        normalized[dim_qname] = member_qname
    return normalized


def _accumulate_constraints(
    parent: dict,
    node: dict,
) -> dict:
    """Merge parent aspect_constraints into a child node's constraints.

    Child wins on conflicts.  explicitDimension sub-dicts are merged so that
    parent-declared dimensions survive unless the child overrides them.
    """
    result: dict = dict(parent)
    if _CONCEPT_KEY in node:
        result[_CONCEPT_KEY] = node[_CONCEPT_KEY]
    parent_dims: dict = result.get(_EXPLICIT_DIM_KEY) or {}
    child_dims: dict = node.get(_EXPLICIT_DIM_KEY) or {}
    if parent_dims or child_dims:
        result[_EXPLICIT_DIM_KEY] = {**parent_dims, **child_dims}
    for k, v in node.items():
        if k not in (_CONCEPT_KEY, _EXPLICIT_DIM_KEY):
            result[k] = v
    return result


def _get_label(
    node: BreakdownNode, taxonomy: TaxonomyStructure, language_preference: list[str]
) -> str:
    """Resolve a display label for a breakdown node."""
    variant = _preferred_variant(getattr(node, "label_variants", ()), language_preference)
    if variant:
        return variant
    if node.label:
        return node.label
    # Try to resolve from concept aspect constraint
    concept_str = node.aspect_constraints.get(_CONCEPT_KEY)
    if concept_str:
        try:
            qname = QName.from_clark(concept_str)
            return taxonomy.labels.resolve(qname, language_preference=language_preference)
        except Exception:  # noqa: BLE001
            pass
    return ""


def _get_fin_code(
    node: BreakdownNode, taxonomy: TaxonomyStructure, language_preference: list[str]  # noqa: ARG001
) -> str | None:
    """Return the fin-code for a breakdown node.

    Fin-codes are parsed directly from the table node label linkbase
    (http://www.bde.es/xbrl/role/fin-code) into BreakdownNode.fin_code during
    taxonomy loading, so we just return that field.
    """
    return node.fin_code


def _get_rc_code(
    node: BreakdownNode, taxonomy: TaxonomyStructure, language_preference: list[str]
) -> str | None:
    """Resolve the RC-code for a breakdown node.

    Uses node.rc_code (from the table-level label linkbase) first.
    Falls back to the ``http://www.eurofiling.info/xbrl/role/rc-code`` label
    of the concept this node constrains, if available.
    """
    if node.rc_code:
        return node.rc_code
    concept_str = node.aspect_constraints.get(_CONCEPT_KEY)
    if not concept_str:
        return None
    with contextlib.suppress(Exception):
        qname = QName.from_clark(concept_str)
        rc_labels = [
            lb for lb in taxonomy.labels.get_all_labels(qname) if lb.role == RC_CODE_ROLE
        ]
        if not rc_labels:
            return None
        for lang in language_preference:
            for lb in rc_labels:
                if lb.language == lang:
                    return lb.text
        return rc_labels[0].text
    return None


def _build_row_axis_grid(
    root: BreakdownNode,
    taxonomy: TaxonomyStructure,
    language_preference: list[str],
) -> HeaderGrid:
    """DFS traversal to build a flat HeaderGrid for the Y-axis (rows).

    Every node — abstract and non-abstract — becomes exactly one row in DFS order.
    ``HeaderCell.level`` records the tree depth for indentation.
    Abstract rows get is_leaf=False; non-abstract rows get is_leaf=True (they carry data).
    ``levels[i]`` is always a single-element list so ``levels[i][0]`` is the i-th row cell.
    """
    dfs_cells: list[HeaderCell] = []
    max_depth = 0

    def _dfs(node: BreakdownNode, depth: int, parent_constraints: dict) -> None:
        nonlocal max_depth
        if depth > max_depth:
            max_depth = depth
        accumulated = _accumulate_constraints(parent_constraints, node.aspect_constraints)
        label = _get_label(node, taxonomy, language_preference)
        cell = HeaderCell(
            label=label,
            rc_code=_get_rc_code(node, taxonomy, language_preference),
            fin_code=_get_fin_code(node, taxonomy, language_preference),
            span=1,
            level=depth,
            is_leaf=not node.is_abstract,
            is_abstract=node.is_abstract,
            source_node=node,
            accumulated_aspect_constraints=accumulated,
        )
        dfs_cells.append(cell)
        for child in node.children:
            _dfs(child, depth + 1, accumulated)

    for child in root.children:
        _dfs(child, 0, root.aspect_constraints)

    if not dfs_cells:
        dfs_cells = [
            HeaderCell(
                label=_get_label(root, taxonomy, language_preference),
                rc_code=_get_rc_code(root, taxonomy, language_preference),
                fin_code=_get_fin_code(root, taxonomy, language_preference),
                span=1,
                level=0,
                is_leaf=not root.is_abstract,
                is_abstract=root.is_abstract,
                source_node=root,
                accumulated_aspect_constraints=dict(root.aspect_constraints),
            )
        ]

    levels = [[cell] for cell in dfs_cells]
    return HeaderGrid(levels=levels, leaf_count=len(dfs_cells), depth=max_depth + 1)


def _build_axis_grid(
    root: BreakdownNode,
    taxonomy: TaxonomyStructure,
    language_preference: list[str],
) -> HeaderGrid:
    """DFS traversal to build a HeaderGrid for one axis (X or Y).

    Leaf index assignment: left-to-right DFS order.
    Span = number of descendant leaf nodes (including the roll-up node's own virtual leaf).
    Level = depth from root.

    Roll-up nodes (non-abstract nodes that also have children) generate two structures:
      1. A spanning header cell at their natural level (is_leaf=False, span=N).
      2. A virtual leaf cell at the next level, positioned per parentChildOrder.
    Placeholder cells (is_leaf=False, span=1, is_abstract=True) are inserted at all levels
    deeper than the virtual leaf to keep the cursor aligned for the painter.

    ``ordered_leaves`` in the returned HeaderGrid contains all leaf cells in strict
    left-to-right DFS order — use this (not level scanning) for body column mapping.
    """
    levels: list[list[tuple[int, HeaderCell]]] = []
    ordered_leaves: list[HeaderCell] = []

    def _subtree_leaf_width(node: BreakdownNode) -> int:
        child_total = sum(_subtree_leaf_width(child) for child in node.children)
        own_width = 1 if not node.is_abstract else 0
        return max(own_width + child_total, 1)

    def _dfs(node: BreakdownNode, level: int, start: int, parent_constraints: dict) -> int:
        while len(levels) <= level:
            levels.append([])

        accumulated = _accumulate_constraints(parent_constraints, node.aspect_constraints)
        # A roll-up node is non-abstract AND has children.  It contributes both a
        # spanning header cell (at this level) and a virtual leaf cell (at the next
        # level, whose position follows parentChildOrder).
        is_rollup = not node.is_abstract and bool(node.children)
        is_leaf = not node.is_abstract and not node.children
        span = _subtree_leaf_width(node)

        label = _get_label(node, taxonomy, language_preference)
        cell = HeaderCell(
            label=label,
            rc_code=_get_rc_code(node, taxonomy, language_preference),
            fin_code=_get_fin_code(node, taxonomy, language_preference),
            span=span,
            level=level,
            is_leaf=is_leaf,
            is_abstract=node.is_abstract,
            source_node=node,
            accumulated_aspect_constraints=accumulated,
        )
        levels[level].append((start, cell))

        if is_leaf:
            ordered_leaves.append(cell)
            return span

        if is_rollup:
            pco = node.parent_child_order
            while len(levels) <= level + 1:
                levels.append([])

            # Virtual leaf: represents this roll-up node's own data column.
            # Label is empty — the spanning header above already shows the label.
            virtual_leaf = HeaderCell(
                label="",
                rc_code=_get_rc_code(node, taxonomy, language_preference),
                fin_code=_get_fin_code(node, taxonomy, language_preference),
                span=1,
                level=level + 1,
                is_leaf=True,
                is_abstract=False,
                is_rollup_virtual=True,
                source_node=node,
                accumulated_aspect_constraints=accumulated,
            )

            if pco == "children-first":
                cursor = start
                for child in node.children:
                    child_width = _subtree_leaf_width(child)
                    _dfs(child, level + 1, cursor, accumulated)
                    cursor += child_width
                ordered_leaves.append(virtual_leaf)
                levels[level + 1].append((cursor, virtual_leaf))
            else:
                # parent-first (default)
                ordered_leaves.append(virtual_leaf)
                levels[level + 1].append((start, virtual_leaf))
                cursor = start + 1
                for child in node.children:
                    child_width = _subtree_leaf_width(child)
                    _dfs(child, level + 1, cursor, accumulated)
                    cursor += child_width
        else:
            cursor = start
            for child in node.children:
                child_width = _subtree_leaf_width(child)
                _dfs(child, level + 1, cursor, accumulated)
                cursor += child_width

        return span

    total_leaf_count = 0
    cursor = 0

    for child in root.children:
        child_width = _subtree_leaf_width(child)
        _dfs(child, 0, cursor, root.aspect_constraints)
        cursor += child_width
        total_leaf_count += child_width

    if not levels:
        # Degenerate case: root has no children — treat root itself as a leaf
        root_cell = HeaderCell(
            label=_get_label(root, taxonomy, language_preference),
            rc_code=_get_rc_code(root, taxonomy, language_preference),
            fin_code=_get_fin_code(root, taxonomy, language_preference),
            span=1,
            level=0,
            is_leaf=True,
            is_abstract=root.is_abstract,
            source_node=root,
            accumulated_aspect_constraints=dict(root.aspect_constraints),
        )
        levels = [[(0, root_cell)]]
        ordered_leaves = [root_cell]
        total_leaf_count = 1

    normalised_levels: list[list[HeaderCell]] = []
    for level_idx, entries in enumerate(levels):
        ordered_entries = sorted(entries, key=lambda item: item[0])
        cursor = 0
        cells: list[HeaderCell] = []
        for start, cell in ordered_entries:
            while cursor < start:
                cells.append(
                    HeaderCell(
                        label="",
                        rc_code=None,
                        fin_code=None,
                        span=1,
                        level=level_idx,
                        is_leaf=False,
                        is_abstract=True,
                        source_node=root,
                        accumulated_aspect_constraints={},
                    )
                )
                cursor += 1
            cells.append(cell)
            cursor += 1 if cell.is_leaf else cell.span
        while cursor < total_leaf_count:
            cells.append(
                HeaderCell(
                    label="",
                    rc_code=None,
                    fin_code=None,
                    span=1,
                    level=level_idx,
                    is_leaf=False,
                    is_abstract=True,
                    source_node=root,
                    accumulated_aspect_constraints={},
                )
            )
            cursor += 1
        normalised_levels.append(cells)

    return HeaderGrid(
        levels=normalised_levels,
        leaf_count=total_leaf_count,
        depth=len(normalised_levels),
        ordered_leaves=ordered_leaves,
    )


def _extract_z_members(
    z_breakdowns: tuple[BreakdownNode, ...],
    taxonomy: TaxonomyStructure,
    language_preference: list[str],
    cancelled: Callable[[], bool] | None = None,
) -> list[ZMemberOption]:
    """Resolve member choices; separate relationship breakdowns coexist on Z."""
    if not z_breakdowns:
        return [ZMemberOption(index=0, label="Default", dimension_constraints={})]

    resolver = ZRelationshipResolver(taxonomy, cancelled)
    axes: list[list[tuple[str, dict[QName, QName]]]] = []
    has_relationship = False

    def collect(node: BreakdownNode, parent: dict, choices: list) -> None:
        nonlocal has_relationship
        accumulated = _accumulate_constraints(parent, node.aspect_constraints)
        relationship = (
            node.aspect_constraints.get("dimensionRelationship")
            if node.node_type == "dimensionRelationship" else None
        )
        if relationship:
            has_relationship = True
            for member in resolver.members(relationship):
                member_name = f"{{{member.namespace}}}{member.local_name}"
                updated = _accumulate_constraints(accumulated, {
                    _EXPLICIT_DIM_KEY: {relationship["dimension"]: member_name},
                })
                if node.children:
                    for child in node.children:
                        collect(child, updated, choices)
                else:
                    label = taxonomy.labels.resolve(member, language_preference=language_preference)
                    append_choice(label or member.local_name, updated, choices)
        elif node.children:
            for child in node.children:
                collect(child, accumulated, choices)
        else:
            append_choice(_get_label(node, taxonomy, language_preference), accumulated, choices)

    def append_choice(label: str, aspects: dict, choices: list) -> None:
        dims: dict[QName, QName] = {}
        for dim_clark, member_clark in (aspects.get(_EXPLICIT_DIM_KEY) or {}).items():
            with contextlib.suppress(ValueError):
                dims[QName.from_clark(str(dim_clark))] = QName.from_clark(str(member_clark))
        choices.append((label, dims))

    for root in z_breakdowns:
        axis: list[tuple[str, dict[QName, QName]]] = []
        collect(root, {}, axis)
        axes.append(axis)

    if not has_relationship:
        choices = [choice for axis in axes for choice in axis]
    else:
        choices = [("", {})]
        for axis in axes:
            combined = []
            seen: set[frozenset[tuple[QName, QName]]] = set()
            for left_label, left in choices:
                if cancelled is not None and cancelled():
                    raise CancelledError
                for right_label, right in axis:
                    if any(dim in left and left[dim] != value for dim, value in right.items()):
                        continue
                    dimensions = left | right
                    key = frozenset(dimensions.items())
                    if key in seen:
                        continue
                    seen.add(key)
                    if len(seen) > 50_000:
                        raise ValueError("Too many combinations on the relationship-based Z-axis.")
                    label = " · ".join(filter(None, (left_label, right_label)))
                    combined.append((label, dimensions))
            choices = combined
        if not choices:
            raise ValueError("No matching members found for the Z-axis dimension relationships.")

    return [
        ZMemberOption(index=i, label=label or f"Z-member {i}", dimension_constraints=dims)
        for i, (label, dims) in enumerate(choices)
    ] or [ZMemberOption(index=0, label="Default", dimension_constraints={})]


def _axis_nodes(roots: tuple[BreakdownNode, ...]):
    for node in roots:
        if node is None:
            continue
        yield node
        yield from _axis_nodes(tuple(node.children))


def _typed_z_aspects(
    table: TableDefinitionPWD, taxonomy: TaxonomyStructure,
) -> dict[QName, QName | None]:
    """Only aspect nodes explicitly assigned to Z can introduce typed slices."""
    domains: dict[QName, QName | None] = {}
    for node in _axis_nodes(table.z_breakdowns):
        raw = node.aspect_constraints.get("dimensionAspect")
        if node.node_type != "aspect" or not isinstance(raw, str):
            continue
        dimension = QName.from_clark(raw)
        concept = taxonomy.concepts.get(dimension)
        if concept is not None and concept.typed_domain_ref:
            domains[dimension] = concept.typed_domain_element
    return domains


def _typed_z_members(
    static: list[ZMemberOption], domains: dict[QName, QName | None],
    table: TableDefinitionPWD, instance: XbrlInstance | None,
    taxonomy: TaxonomyStructure, cancelled: Callable[[], bool] | None,
) -> list[ZMemberOption]:
    if not domains or instance is None:
        return static

    concepts = {
        QName.from_clark(raw)
        for node in _axis_nodes((table.x_breakdown, table.y_breakdown))
        if isinstance(raw := node.aspect_constraints.get(_CONCEPT_KEY), str)
    }
    options: list[ZMemberOption] = []
    seen: set[tuple[int, tuple[str, ...]]] = set()
    context_ids = dict.fromkeys(f.context_ref for f in instance.facts if f.concept in concepts)
    for context_id in context_ids:
        if cancelled is not None and cancelled():
            raise CancelledError
        context = instance.contexts.get(context_id)
        if context is None:
            continue
        values = {dim: context.typed_dimensions.get(dim, "").strip() for dim in domains}
        if not all(values.values()):
            continue
        elements = {
            dim: element for dim, declared in domains.items()
            if (element := declared or context.typed_dimension_elements.get(dim)) is not None
        }
        for option in static:
            dims = _strip_default_member_dimensions(option.dimension_constraints, taxonomy)
            if any(context.dimensions.get(dim) != member for dim, member in dims.items()):
                continue
            key = (option.index, tuple(values.values()))
            if key in seen:
                continue
            seen.add(key)
            label = " / ".join(values.values())
            if option.dimension_constraints:
                label = f"{label} · {option.label}"
            options.append(ZMemberOption(len(options), label, option.dimension_constraints, values, elements))
    # Keep a browsable, empty template when there are no reported values.
    return options or static


def _get_leaf_constraints(header_grid: HeaderGrid) -> list[dict[str, str]]:
    """Return a list of aspect_constraints dicts for each leaf node (in order)."""
    if not header_grid.levels:
        return [{}]
    all_leaves = []
    for level in header_grid.levels:
        for cell in level:
            if cell.is_leaf:
                all_leaves.append(cell.source_node.aspect_constraints)
    return all_leaves if all_leaves else [{}]


def _get_leaf_cells(header_grid: HeaderGrid) -> list[HeaderCell]:
    """Return leaf HeaderCell objects in strict left-to-right (DFS) column order.

    Uses ``header_grid.ordered_leaves`` when available (populated by ``_build_axis_grid``
    for correct ordering with nested roll-up nodes).  Falls back to level-scanning for
    grids built without roll-up tracking (e.g. row axis).
    """
    if header_grid.ordered_leaves:
        return header_grid.ordered_leaves
    if not header_grid.levels:
        return []
    leaves = []
    for level in header_grid.levels:
        for cell in level:
            if cell.is_leaf:
                leaves.append(cell)
    return leaves


def _build_coordinate(
    row_constraints: dict[str, str],
    col_constraints: dict[str, str],
    z_constraints: dict[QName, QName],
    taxonomy: TaxonomyStructure,
    *,
    typed_z_member: ZMemberOption | None = None,
) -> CellCoordinate:
    """Merge aspect constraints from X-leaf + Y-leaf + Z-member into a CellCoordinate."""
    concept: QName | None = None
    explicit_dims: dict[QName, QName] = {}

    # Extract concept from row constraints (column wins for concept)
    if _CONCEPT_KEY in col_constraints:
        val = col_constraints[_CONCEPT_KEY]
        with contextlib.suppress(Exception):
            concept = QName.from_clark(str(val))
    elif _CONCEPT_KEY in row_constraints:
        val = row_constraints[_CONCEPT_KEY]
        with contextlib.suppress(Exception):
            concept = QName.from_clark(str(val))

    # Extract explicit dimensions from row constraints
    if _EXPLICIT_DIM_KEY in row_constraints:
        val = row_constraints[_EXPLICIT_DIM_KEY]
        if isinstance(val, dict):
            for dim_clark, mem_clark in val.items():
                with contextlib.suppress(Exception):
                    explicit_dims[QName.from_clark(str(dim_clark))] = QName.from_clark(
                        str(mem_clark)
                    )

    # Extract explicit dimensions from column constraints (column wins for conflicts)
    if _EXPLICIT_DIM_KEY in col_constraints:
        val = col_constraints[_EXPLICIT_DIM_KEY]
        if isinstance(val, dict):
            for dim_clark, mem_clark in val.items():
                with contextlib.suppress(Exception):
                    explicit_dims[QName.from_clark(str(dim_clark))] = QName.from_clark(
                        str(mem_clark)
                    )

    # Add Z-axis dimension constraints
    explicit_dims.update(z_constraints)

    return CellCoordinate(
        concept=concept,
        explicit_dimensions=_strip_default_member_dimensions(explicit_dims, taxonomy),
        typed_dimensions=dict(typed_z_member.typed_values) if typed_z_member else {},
        typed_dimension_elements=dict(typed_z_member.typed_elements) if typed_z_member else {},
    )


def _get_dimension_members_in_elr(
    dim_qname: QName,
    elr: str,
    definition: dict,
) -> frozenset | None:
    """Return the set of QNames allowed for dim_qname in the given ELR, or None if unconstrained."""
    arcs = definition.get(elr, [])
    domain: QName | None = None
    for arc in arcs:
        if arc.arcrole == ARCROLE_DIMENSION_DOMAIN and arc.source == dim_qname:
            domain = arc.target
            break
    if domain is None:
        return None
    # Collect all members transitively from the domain
    allowed: set = {domain}
    changed = True
    while changed:
        changed = False
        for arc in arcs:
            if arc.arcrole == ARCROLE_DOMAIN_MEMBER and arc.source in allowed and arc.target not in allowed:
                allowed.add(arc.target)
                changed = True
    return frozenset(allowed)


def _is_cell_excluded(
    coordinate: CellCoordinate,
    taxonomy: TaxonomyStructure,
    table_elr: str = "",
) -> bool:
    """Return True if no closed all-hypercube for the concept allows this cell's dimensions.

    A cell is excluded when its concept belongs to at least one closed hypercube (scoped to
    this table's ELR) but the cell's dimension values fall outside every such hypercube's
    allowed member sets.

    ``table_elr`` is the table's extended_link_role; hypercubes from other tables are ignored.
    """
    if coordinate.concept is None or not coordinate.explicit_dimensions:
        return False

    concept = coordinate.concept
    cell_dims = coordinate.explicit_dimensions

    # Relevant: closed "all" hypercubes where concept is a primary item,
    # scoped to this table's ELR prefix to avoid cross-table contamination.
    elr_prefix = (table_elr + "/") if table_elr else ""
    relevant_hcs = [
        hc for hc in taxonomy.hypercubes
        if hc.arcrole == "all"
        and hc.closed
        and concept in hc.primary_items
        and (not elr_prefix or hc.extended_link_role.startswith(elr_prefix))
    ]

    if not relevant_hcs:
        return False  # No closed constraint → applicable

    for hc in relevant_hcs:
        fits = True
        for dim_qname, member in cell_dims.items():
            if dim_qname not in hc.dimensions:
                continue  # Dimension not constrained in this hypercube

            # Find targetRole for (hc.qname, dim) in this hypercube's ELR
            target_elr = hc.extended_link_role
            for arc in taxonomy.definition.get(hc.extended_link_role, []):
                if (
                    arc.arcrole == ARCROLE_HYPERCUBE_DIMENSION
                    and arc.source == hc.qname
                    and arc.target == dim_qname
                    and arc.target_role
                ):
                    target_elr = arc.target_role
                    break

            allowed = _get_dimension_members_in_elr(dim_qname, target_elr, taxonomy.definition)
            if allowed is not None and member not in allowed:
                fits = False
                break

        if fits:
            return False  # At least one hypercube accepts this cell

    return True  # No hypercube accepts this cell — excluded


def _compute_cell_code(row_fin: str | None, col_fin: str | None) -> str | None:
    """Compute cell code as zero-padded 4-digit sum of row and column fin-codes.

    Per BDE convention: cell_code = int(row_fin) + int(col_fin), formatted as 4 digits.
    Returns None if row_fin is absent or non-integer.
    """
    if not row_fin:
        return None
    try:
        row_num = int(row_fin)
        col_num = int(col_fin) if col_fin else 0
        return f"{row_num + col_num:04d}"
    except ValueError:
        return None


def assess_cell_dimensions(
    cell: BodyCell,
    checker: CellDimensionChecker,
    table_role: str,
    report: dict[QName, QName],
) -> str | None:
    """Set editability independently of the fact-to-cell mapping."""
    coord = cell.coordinate
    if coord.concept is None or not cell.is_applicable or cell.cell_kind != "fact":
        return ""
    decision = checker.check_cell(
        coord.concept, coord.explicit_dimensions, coord.typed_dimensions, table_role, report,
    )
    cell.dimensional_issue = decision or ""
    cell.is_excluded = bool(decision)
    return decision


def _build_body(
    row_grid: HeaderGrid,
    col_grid: HeaderGrid,
    z_constraints: dict[QName, QName],
    taxonomy: TaxonomyStructure,
    table_elr: str = "",
    *,
    typed_z_member: ZMemberOption | None = None,
    missing_typed_z: bool = False,
    checker: CellDimensionChecker | None = None,
    report: dict[QName, QName] | None = None,
    cancelled: Callable[[], bool] | None = None,
    max_cells: int | None = None,
) -> list[list[BodyCell]]:
    """Build the body cell grid from row/col constraints + Z member constraints.

    ``row_grid`` must be a DFS-ordered row grid (levels[i] = [cell_i]).
    Abstract row cells get is_applicable=False and an empty coordinate.
    cell_code = row fin_code + col fin_code (both from fin-code role labels).
    """
    col_leaf_cells = _get_leaf_cells(col_grid)

    if max_cells is not None and len(row_grid.levels) * len(col_leaf_cells) > max_cells:
        raise CancelledError
    body: list[list[BodyCell]] = []
    for row_idx, level_cells in enumerate(row_grid.levels):
        if cancelled is not None and cancelled():
            raise CancelledError
        row_cell = level_cells[0]
        row_cells: list[BodyCell] = []
        for col_idx, col_cell in enumerate(col_leaf_cells):
            if row_cell.is_abstract:
                cell = BodyCell(
                    row_index=row_idx,
                    col_index=col_idx,
                    coordinate=CellCoordinate(),
                    is_applicable=False,
                )
            else:
                coord = _build_coordinate(
                    row_cell.accumulated_aspect_constraints,
                    col_cell.accumulated_aspect_constraints,
                    z_constraints,
                    taxonomy,
                    typed_z_member=typed_z_member,
                )
                cell_code = _compute_cell_code(row_cell.fin_code, col_cell.fin_code)
                cell = BodyCell(
                    row_index=row_idx,
                    col_index=col_idx,
                    coordinate=coord,
                    cell_code=cell_code,
                )
                if missing_typed_z:
                    cell.is_excluded = True
                    cell.dimensional_issue = "No typed Z-axis value is selected."
                    row_cells.append(cell)
                    continue
                decision = (
                    assess_cell_dimensions(cell, checker, table_elr, report or {})
                    if checker is not None else ""
                )
                if decision == "":
                    cell.is_excluded = _is_cell_excluded(coord, taxonomy, table_elr)
            row_cells.append(cell)
        body.append(row_cells)

    return body


class TableLayoutEngine:
    """Converts a TableDefinitionPWD into a ComputedTableLayout. Pure Python, no Qt."""

    def __init__(
        self, taxonomy: TaxonomyStructure, *, instance_for_dimensions: XbrlInstance | None = None,
    ) -> None:
        self._taxonomy = taxonomy
        self._fact_mapper = None
        self._z_cache: tuple[TableDefinitionPWD, tuple[str, ...], tuple[ZMemberOption, ...]] | None = None
        self.dimension_checker = CellDimensionChecker(taxonomy)
        self._report_dimensions = report_dimensions(instance_for_dimensions)

    def compute(
        self,
        table: TableDefinitionPWD,
        instance: XbrlInstance | None = None,
        z_index: int = 0,
        z_constraints: dict[QName, QName] | None = None,
        language_preference: list[str] | None = None,
        *,
        cancelled: Callable[[], bool] | None = None,
        max_cells: int | None = None,
    ) -> ComputedTableLayout:
        """Compute the full grid layout for the given table and Z-axis selection.

        Raises:
            CancelledError: request superseded or speculative cell budget exceeded.
            TableLayoutError: table definition is structurally invalid.
            ZIndexOutOfRangeError: z_index >= number of available Z members.
        """
        lang_pref = language_preference or ["es", "en"]

        try:
            # Build Z-axis members
            cached = self._z_cache
            languages = tuple(lang_pref)
            if cached is not None and cached[0] is table and cached[1] == languages:
                z_members = list(cached[2])
            else:
                z_members = _extract_z_members(table.z_breakdowns, self._taxonomy, lang_pref, cancelled)
                self._z_cache = (table, languages, tuple(z_members))

            typed_aspects = _typed_z_aspects(table, self._taxonomy)
            if typed_aspects:
                z_members = _typed_z_members(
                    z_members, typed_aspects, table, instance, self._taxonomy, cancelled,
                )

            # Typed choices already represent a complete view, including its
            # explicit slice. Explicit-only tables keep their original API.
            if z_constraints is None or typed_aspects:
                if z_index < 0 or z_index >= len(z_members):
                    raise ZIndexOutOfRangeError(
                        table_id=table.table_id,
                        requested_z=z_index,
                        max_z=len(z_members) - 1,
                    )
                active_z = z_members[z_index]
                active_constraints = dict(active_z.dimension_constraints)
                active_index = z_index
            else:
                active_constraints = dict(z_constraints)
                if any(node.aspect_constraints.get("dimensionRelationship")
                       for node in _axis_nodes(table.z_breakdowns)):
                    # A programmatic choice may set just one of several axes.
                    # Complete it with a real slice rather than dropping the others.
                    axes = {dim for option in z_members for dim in option.dimension_constraints}
                    requested = {dim: val for dim, val in active_constraints.items() if dim in axes}
                    match = next(
                        (option for option in z_members
                         if all(option.dimension_constraints.get(dim) == val
                                for dim, val in requested.items())),
                        None,
                    )
                    if match is None:
                        raise ValueError("Selected members are not in the Z-axis hierarchy.")
                    active_index = match.index
                    active_constraints.update(match.dimension_constraints)
                else:
                    active_index = next(
                        (
                            idx
                            for idx, opt in enumerate(z_members)
                            if opt.dimension_constraints == active_constraints
                        ),
                        0,
                    )

            # Build X-axis (column) and Y-axis (row) header grids
            col_header = _build_axis_grid(table.x_breakdown, self._taxonomy, lang_pref)
            row_header = _build_row_axis_grid(table.y_breakdown, self._taxonomy, lang_pref)

            # Build body cell grid
            body = _build_body(
                row_header, col_header, active_constraints, self._taxonomy,
                table_elr=table.extended_link_role,
                typed_z_member=z_members[active_index] if typed_aspects else None,
                missing_typed_z=bool(typed_aspects and not z_members[active_index].typed_values),
                checker=self.dimension_checker,
                cancelled=cancelled,
                max_cells=max_cells,
                report=report_dimensions(instance) if instance is not None else self._report_dimensions,
            )

            # Optionally wire fact values
            if instance is not None and (not typed_aspects or z_members[active_index].typed_values):
                if self._fact_mapper is None:
                    from bde_xbrl_editor.table_renderer.fact_mapper import (
                        FactMapper,  # noqa: PLC0415
                    )

                    self._fact_mapper = FactMapper(self._taxonomy)
                mapper = self._fact_mapper
                table_elr = table.extended_link_role or ""
                for row in body:
                    if cancelled is not None and cancelled():
                        raise CancelledError
                    for cell in row:
                        result: FactMatchResult = mapper.match(
                            cell.coordinate, instance, table_elr=table_elr
                        )
                        if result.matched or result.duplicate_count > 0:
                            cell.fact_value = result.fact_value
                            cell.fact_decimals = result.fact_decimals
                            cell.is_duplicate = result.duplicate_count > 1
                            cell.displayed_fact_index = result.fact_index

            table_label = (
                _preferred_variant(getattr(table, "label_variants", ()), lang_pref)
                or table.label
                or table.table_id
            )

        except (CancelledError, TableLayoutError, ZIndexOutOfRangeError):
            raise
        except Exception as exc:  # noqa: BLE001
            raise TableLayoutError(table_id=table.table_id, reason=str(exc)) from exc

        return ComputedTableLayout(
            table_id=table.table_id,
            table_label=table_label,
            column_header=col_header,
            row_header=row_header,
            z_members=z_members,
            active_z_index=active_index,
            active_z_constraints=active_constraints,
            body=body,
            table_extended_link_role=table.extended_link_role or "",
            typed_z_dimensions=tuple(typed_aspects),
        )

    def populate_facts(
        self,
        layout: ComputedTableLayout,
        instance: XbrlInstance | None,
    ) -> ComputedTableLayout:
        """Return a copy of layout with fact values refreshed from instance."""
        if instance is None:
            for row in layout.body:
                for cell in row:
                    cell.fact_value = None
                    cell.fact_decimals = None
                    cell.is_duplicate = False
                    cell.displayed_fact_index = None
            return layout

        if self._fact_mapper is None:
            from bde_xbrl_editor.table_renderer.fact_mapper import FactMapper  # noqa: PLC0415

            self._fact_mapper = FactMapper(self._taxonomy)
        mapper = self._fact_mapper
        table_elr = getattr(layout, "table_extended_link_role", "") or ""
        for row in layout.body:
            for cell in row:
                result: FactMatchResult = mapper.match(cell.coordinate, instance, table_elr=table_elr)
                if result.matched or result.duplicate_count > 0:
                    cell.fact_value = result.fact_value
                    cell.fact_decimals = result.fact_decimals
                    cell.is_duplicate = result.duplicate_count > 1
                    cell.displayed_fact_index = result.fact_index
                else:
                    cell.fact_value = None
                    cell.fact_decimals = None
                    cell.is_duplicate = False
                    cell.displayed_fact_index = None
        return layout
