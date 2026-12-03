"""Dimensional eligibility for a proposed cell or a saved fact.

This tests dimensional relationships, not whether a value has the right type
or whether a fact belongs to one particular displayed table. No XML is changed.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Mapping

from bde_xbrl_editor.instance.constants import BDE_DIM_NS
from bde_xbrl_editor.taxonomy.models import DefinitionArc, HypercubeModel, QName, TaxonomyStructure

AGRUPACION = QName(BDE_DIM_NS, "Agrupacion")
_ARC_PREFIX = "http://xbrl.org/int/dim/arcrole/"
_ARCS = ("hypercube-dimension", "dimension-domain", "domain-member")
_MAX_RESULTS = 16_384

Dimensions = Mapping[QName, QName | None]
# None: valid. Empty string: insufficient information. Other string: reason.
Decision = str | None


def report_dimensions(instance) -> dict[QName, QName]:
    """The report-level BdE grouping is carried in segment, not a table axis."""
    if instance is not None:
        for ctx in instance.contexts.values():
            if AGRUPACION in ctx.dimensions:
                return {AGRUPACION: ctx.dimensions[AGRUPACION]}
    return {}


class CellDimensionChecker:
    """Index the DRS once and resolve domain scopes on first use."""

    def __init__(self, taxonomy: TaxonomyStructure) -> None:
        self._taxonomy = taxonomy
        coverage: dict[QName, dict[str, list[HypercubeModel]]] = defaultdict(
            lambda: defaultdict(list)
        )
        self._containers: dict[str, str] = {}
        for hc in taxonomy.hypercubes:
            self._containers.setdefault(hc.extended_link_role, hc.context_element)
            for concept in hc.primary_items:
                coverage[concept][hc.extended_link_role].append(hc)
        self._coverage = coverage
        self._roles: dict[str, dict[tuple[str, QName], list[DefinitionArc]]] = {}
        self._domains: dict[tuple[str, QName], frozenset[QName] | None] = {}
        self._specs: dict[int, tuple] = {}
        self._groups: dict[QName, tuple] = {}
        self._results: dict[tuple, Decision] = {}

    def table_container(self, role: str) -> str:
        return self._containers.get(role, "scenario")

    def _arcs(self, role: str, arc: str, source: QName) -> tuple | list[DefinitionArc]:
        if role not in self._roles:
            idx = defaultdict(list)
            for rel in self._taxonomy.definition.get(role, ()):
                if rel.arcrole.startswith(_ARC_PREFIX):
                    name = rel.arcrole[len(_ARC_PREFIX):]
                    if name in _ARCS:
                        idx[name, rel.source].append(rel)
            self._roles[role] = idx
        return self._roles[role].get((arc, source), ())

    def _members(self, role: str, dim: QName) -> frozenset[QName] | None:
        key = (role, dim)
        if key in self._domains:
            return self._domains[key]
        roots = self._arcs(role, "dimension-domain", dim)
        if not roots:
            self._domains[key] = None
            return None
        good: set[QName] = set()
        bad: set[QName] = set()
        visited: set[tuple[str, QName]] = set()
        stack = [(root, role) for root in roots]
        while stack:
            arc, current = stack.pop()
            (bad if arc.usable is False else good).add(arc.target)
            # An unusable parent does not make its descendants unusable.
            target = (arc.target_role or current, arc.target)
            if target not in visited:
                visited.add(target)
                stack.extend(
                    (rel, target[0]) for rel in self._arcs(target[0], "domain-member", target[1])
                )
        members = frozenset(good - bad)
        self._domains[key] = members
        return members

    def _spec(self, hc: HypercubeModel) -> tuple:
        key = id(hc)
        if key not in self._specs:
            role = hc.dimension_link_role or hc.extended_link_role
            targets = defaultdict(list)
            for arc in self._arcs(role, "hypercube-dimension", hc.qname):
                targets[arc.target].append(arc.target_role or role)
            rules = []
            for dim in sorted(hc.dimensions, key=str):
                model = self._taxonomy.dimensions.get(dim)
                lanes = targets[dim]
                members = (
                    self._members(lanes[0], dim)
                    if len(lanes) == 1 and model and model.dimension_type == "explicit" else None
                )
                rules.append((dim, model, members))
            self._specs[key] = (
                hc.context_element, hc.closed, hc.arcrole == "notAll",
                frozenset(hc.dimensions), tuple(rules), hc.extended_link_role,
            )
        return self._specs[key]

    def _for_concept(self, concept: QName) -> tuple:
        if concept not in self._groups:
            self._groups[concept] = tuple(
                tuple(self._spec(hc) for hc in sorted(hcs, key=lambda h: (
                    str(h.qname), h.dimension_link_role or "", h.context_element, h.arcrole,
                    h.closed, tuple(map(str, h.dimensions)),
                )))
                for _, hcs in sorted(self._coverage[concept].items())
            )
        return self._groups[concept]

    def check(
        self, concept: QName, segment: Dimensions, scenario: Dimensions, *,
        extra_segment: bool = False, extra_scenario: bool = False,
        preferred_role: str = "",
    ) -> Decision:
        """Check all relationships in each role; one passing role suffices."""
        if concept not in self._coverage:
            return ""
        key = (
            concept, frozenset(segment.items()), frozenset(scenario.items()),
            extra_segment, extra_scenario, preferred_role,
        )
        if key in self._results:
            return self._results[key]
        segment_dims, scenario_dims = set(segment), set(scenario)
        reasons: list[tuple[int, int, int, str]] = []
        uncertain = False
        for group in self._for_concept(concept):
            unknown_group = False
            failures = []
            for container, closed, negative, dimensions, rules, role in group:
                actual, keys, extra = (
                    (segment, segment_dims, extra_segment) if container == "segment"
                    else (scenario, scenario_dims, extra_scenario)
                )
                reason, score = None, 2
                unknown = False
                if closed and (extra or not keys <= dimensions):
                    reason = f"Dimensiones o contenido no admitidos en {container} ({role})"
                else:
                    for dim, model, members in rules:
                        if model is None:
                            unknown = True
                            continue
                        value = actual.get(dim, model.default_member)
                        if model.dimension_type == "typed":
                            if dim not in actual:
                                reason, score = f"Falta la dimensión tipada {dim} ({role})", 1
                                break
                            if actual[dim] is not None:
                                reason, score = f"La dimensión {dim} debe ser tipada ({role})", 1
                                break
                            continue
                        if value is None:
                            reason, score = f"Falta la dimensión {dim} ({role})", 1
                            break
                        if members is None:
                            unknown = True
                        elif value not in members:
                            aspect = "Miembro" if dim in actual else "Miembro por defecto"
                            reason, score = f"{aspect} no admitido para {dim}: {value} ({role})", 1
                            break
                if negative:
                    if reason is not None:
                        # A definitely failing positive shape satisfies notAll,
                        # even if some other dimension networks were unresolved.
                        continue
                    if not unknown:
                        reason, score = f"Combinación prohibida por notAll ({role})", 0
                if reason is not None:
                    local = not preferred_role or role == preferred_role or role.startswith(
                        preferred_role + "/"
                    )
                    compatible = 0
                    if preferred_role and local:
                        compatible = sum(
                            d in actual and allowed is not None and actual[d] in allowed
                            for d, _, allowed in rules
                        )
                    failures.append((not local, -compatible, score, reason))
                    break
                if reason is None and unknown:
                    unknown_group = True
            if failures:
                reasons.extend(failures)
            elif unknown_group:
                uncertain = True
            else:
                result = None
                break
        else:
            result = "" if uncertain else min(reasons)[-1]
        if len(self._results) >= _MAX_RESULTS:
            self._results.clear()
        self._results[key] = result
        return result

    def check_cell(
        self, concept: QName, explicit: Mapping[QName, QName], typed: Mapping[QName, str],
        role: str, report: Mapping[QName, QName],
    ) -> Decision:
        dims: dict[QName, QName | None] = dict(explicit)
        dims.update(dict.fromkeys(typed))
        # Do not let the report grouping override an explicit table assignment.
        segment: dict[QName, QName | None] = dict(report)
        if AGRUPACION in dims:
            segment[AGRUPACION] = dims.pop(AGRUPACION)
        if self.table_container(role) == "segment":
            return self.check(concept, {**segment, **dims}, {}, preferred_role=role)
        return self.check(concept, segment, dims, preferred_role=role)

    def check_context(self, concept: QName, context) -> Decision:
        from bde_xbrl_editor.validation.dimensional import (
            _has_unexpected_dimensional_container_content,
        )

        segment: dict[QName, QName | None] = {}
        scenario: dict[QName, QName | None] = {}
        for dim, value in context.dimensions.items():
            (segment if context.dim_containers.get(dim, context.context_element) == "segment" else scenario)[dim] = value
        for dim in context.typed_dimensions:
            (segment if context.dim_containers.get(dim, context.context_element) == "segment" else scenario)[dim] = None
        return self.check(
            concept, segment, scenario,
            extra_segment=_has_unexpected_dimensional_container_content(context, "segment"),
            extra_scenario=_has_unexpected_dimensional_container_content(context, "scenario"),
        )


def count_dimensional_issues(
    instance, taxonomy: TaxonomyStructure, *, cancelled: Callable[[], bool] = lambda: False,
) -> int:
    """Count dimensional issues on opening, without filtering or changing facts."""
    if not taxonomy.hypercubes or not instance.facts:
        return 0
    checker = CellDimensionChecker(taxonomy)
    flagged = 0
    results = {}
    for fact in instance.facts:
        if cancelled():
            return 0
        key = (fact.concept, fact.context_ref)
        if key not in results:
            ctx = instance.contexts.get(fact.context_ref)
            results[key] = bool(ctx is not None and checker.check_context(fact.concept, ctx))
        flagged += results[key]
    return flagged
