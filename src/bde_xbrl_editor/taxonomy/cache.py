"""Session cache for parsed taxonomies, bounded by recency and estimated memory."""

from __future__ import annotations

import os
from collections import OrderedDict
from dataclasses import is_dataclass
from datetime import datetime
from itertools import islice
from pathlib import Path
from sys import getsizeof
from threading import RLock

from bde_xbrl_editor.taxonomy.label_resolver import LabelResolver
from bde_xbrl_editor.taxonomy.models import TaxonomyCacheEntry, TaxonomyMetadata, TaxonomyStructure

_DEFAULT_MIB = 512
_SAMPLE_SIZE = 24
_MAX_VISITS = 100_000


def _memory_budget() -> int:
    try:
        mib = int(os.environ.get("BDE_XBRL_MEMORY_CACHE_MIB", str(_DEFAULT_MIB)))
    except ValueError:
        mib = _DEFAULT_MIB
    return (mib if mib >= 0 else _DEFAULT_MIB) * 1024**2


class _SampleTooLarge(Exception):
    """Skip admission if estimating the model itself would be expensive."""


class _SizeEstimator:
    """Estimate retained Python data without serializing or walking the whole DTS.

    Count containers directly and extrapolate from evenly spaced samples of their
    contents. Track object identities only during this estimate. Costs are per
    entry, so objects shared between different cache keys are charged to each.
    """

    def __init__(self) -> None:
        self._seen: set[int] = set()

    def size(self, value: object) -> int:
        if value is None or type(value) in (bool, int) or id(value) in self._seen:
            return 0
        if len(self._seen) >= _MAX_VISITS:
            raise _SampleTooLarge
        self._seen.add(id(value))
        cost = getsizeof(value, 0)
        if isinstance(value, (dict, list, tuple, set, frozenset)) and value:
            count = len(value)
            stride = (count + _SAMPLE_SIZE - 1) // _SAMPLE_SIZE
            start = stride // 2
            sampled = len(range(start, count, stride))
            if isinstance(value, dict):
                items = islice(value.items(), start, None, stride)
                children = sum(self.size(k) + self.size(v) for k, v in items)
            elif isinstance(value, (tuple, list)):
                children = sum(self.size(value[i]) for i in range(start, count, stride))
            else:
                children = sum(map(self.size, islice(value, start, None, stride)))
            return cost + children * count // sampled
        if type(value) in (str, bytes, float):
            return cost
        if isinstance(value, Path):
            return cost + getsizeof(str(value))
        if is_dataclass(type(value)) or isinstance(value, LabelResolver):
            return cost + getsizeof(vars(value)) + sum(map(self.size, vars(value).values()))
        return cost

    def estimate(self, structure: TaxonomyStructure) -> int:
        # A single role can contain most of the definition arcs. Count all arcs
        # directly, charging the record and order, with shared QNames and roles
        # already represented in the other fields.
        total = getsizeof(structure) + getsizeof(vars(structure)) + getsizeof(structure.definition)
        for role, arcs in structure.definition.items():
            total += self.size(role) + getsizeof(arcs)
            if arcs:
                arc = arcs[0]
                total += len(arcs) * (getsizeof(arc) + getsizeof(vars(arc)) + getsizeof(arc.order))

        # Large axes often share the same subtrees. Sample matching positions so
        # those members are charged once, but count the slots of every tuple.
        total += getsizeof(structure.dimensions)
        remaining = _MAX_VISITS
        for axis in structure.dimensions.values():
            members = axis.members
            total += getsizeof(axis) + getsizeof(vars(axis)) + getsizeof(members)
            positions = range(0, len(members), _SAMPLE_SIZE)
            remaining -= 1 + len(positions)
            if remaining < 0:
                raise _SampleTooLarge
            for pos in positions:
                total += self.size(members[pos]) * min(_SAMPLE_SIZE, len(members) - pos)

        return total + sum(
            self.size(value)
            for name, value in vars(structure).items()
            if name not in {"definition", "dimensions"}
        )


class TaxonomyCache:
    """Keep up to five recent models within a configurable byte budget by default."""

    def __init__(self, max_size: int = 5, *, max_bytes: int | None = None) -> None:
        self._max_size = max_size
        self._max_bytes = _memory_budget() if max_bytes is None else max_bytes
        if self._max_size < 0 or self._max_bytes < 0:
            raise ValueError("Cache limits cannot be negative")
        self._cache: OrderedDict[str, tuple[TaxonomyCacheEntry, int]] = OrderedDict()
        self._lock = RLock()

    def get(self, entry_point: str) -> TaxonomyStructure | None:
        with self._lock:
            item = self._cache.get(entry_point)
            if item is None:
                return None
            self._cache.move_to_end(entry_point)
            return item[0].structure

    def put(self, entry_point: str, structure: TaxonomyStructure) -> None:
        """Reweigh replacements, including models with newly hydrated rules."""
        if not self._max_size or not self._max_bytes:
            return
        try:
            weight = _SizeEstimator().estimate(structure)
        except (_SampleTooLarge, RecursionError):
            self.invalidate(entry_point)
            return

        with self._lock:
            # Never serve the old revision if the new one cannot be retained.
            self._cache.pop(entry_point, None)
            if weight > self._max_bytes:
                return
            entry = TaxonomyCacheEntry(
                entry_point_key=entry_point,
                structure=structure,
                cached_at=datetime.now(),
                source_path=Path(entry_point).parent,
            )
            self._cache[entry_point] = entry, weight
            while len(self._cache) > self._max_size or self.current_bytes > self._max_bytes:
                self._cache.popitem(last=False)

    def invalidate(self, entry_point: str) -> None:
        with self._lock:
            self._cache.pop(entry_point, None)

    def clear(self) -> None:
        with self._lock:
            self._cache.clear()

    def is_cached(self, entry_point: str) -> bool:
        with self._lock:
            return entry_point in self._cache

    def list_cached(self) -> list[TaxonomyMetadata]:
        """List oldest first, without promoting any entries."""
        with self._lock:
            return [entry.structure.metadata for entry, _ in self._cache.values()]

    @property
    def max_size(self) -> int:
        return self._max_size

    @property
    def max_bytes(self) -> int:
        return self._max_bytes

    @property
    def current_bytes(self) -> int:
        """Estimated bytes retained by the session cache, excluding the active UI."""
        with self._lock:
            return sum(weight for _, weight in self._cache.values())
