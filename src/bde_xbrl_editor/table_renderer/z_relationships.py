"""Resolve literal PWD dimension relationships used by Z breakdowns."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterator
from concurrent.futures import CancelledError
from typing import TYPE_CHECKING

from bde_xbrl_editor.taxonomy.constants import ARCROLE_DOMAIN_MEMBER
from bde_xbrl_editor.taxonomy.models import DefinitionArc, QName

if TYPE_CHECKING:
    from bde_xbrl_editor.taxonomy.models import TaxonomyStructure


class ZRelationshipResolver:
    def __init__(self, taxonomy: TaxonomyStructure, cancelled: Callable[[], bool] | None):
        self.taxonomy = taxonomy
        self.cancelled = cancelled
        self.indices: dict[str, dict[QName, list[DefinitionArc]]] = {}

    def _arcs(self, source: QName, role: str) -> list[DefinitionArc]:
        if role not in self.indices:
            index: dict[QName, list[DefinitionArc]] = defaultdict(list)
            for arc in sorted(self.taxonomy.definition.get(role, ()), key=lambda a: a.order):
                if arc.arcrole == ARCROLE_DOMAIN_MEMBER:
                    index[arc.source].append(arc)
            self.indices[role] = index
        return self.indices[role].get(source, [])

    def members(self, relationship: dict) -> Iterator[QName]:
        role = relationship["linkrole"]
        axis = relationship["axis"]
        limit = relationship["generations"]
        if axis.startswith("child"):
            limit = 1
        emitted: set[QName] = set()
        visited: dict[tuple[QName, str], int] = {}
        for source in relationship["sources"]:
            root = QName.from_clark(source)
            if role not in self.taxonomy.definition:
                continue
            # A member can appear in more than one path or target role. An
            # unusable incoming arc doesn't prevent traversing its descendants.
            stack = [(root, role, 0, axis.endswith("-or-self"))]
            while stack:
                if self.cancelled is not None and self.cancelled():
                    raise CancelledError
                member, elr, level, include = stack.pop()
                # Explicit members are often abstract concepts; that only
                # prevents using them as fact primary items, not as members.
                if include and member not in emitted:
                    emitted.add(member)
                    yield member
                state = (member, elr)
                if (state in visited and visited[state] <= level) or (limit and level >= limit):
                    continue
                visited[state] = level
                stack.extend(
                    (arc.target, arc.target_role or elr, level + 1, arc.usable is not False)
                    for arc in reversed(self._arcs(member, elr))
                )
