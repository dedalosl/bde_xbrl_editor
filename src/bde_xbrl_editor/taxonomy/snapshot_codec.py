"""Versioned, data-only encoding for a parsed taxonomy snapshot (no pickle)."""

from __future__ import annotations

import base64
import enum
import json
import zlib
from collections.abc import Iterator
from dataclasses import fields, is_dataclass
from datetime import datetime
from decimal import Decimal
from functools import cache
from pathlib import Path
from typing import Any

from bde_xbrl_editor.taxonomy import models
from bde_xbrl_editor.taxonomy.label_resolver import LabelResolver

_MAX_JSON = 256 * 1024**2
_CHUNK_SIZE = 1024**2
_MODELS = {
    cls.__name__: cls
    for cls in vars(models).values()
    if isinstance(cls, type) and cls.__module__ == models.__name__
    and is_dataclass(cls) and not issubclass(cls, Exception)
}


@cache
def _enums() -> dict[str, type[enum.Enum]]:
    from bde_xbrl_editor.validation.models import ValidationSeverity

    return {"ValidationSeverity": ValidationSeverity}


@cache
def _fields(cls):
    return tuple(field.name for field in fields(cls))


class _Encoder:
    """Intern immutable model objects, QNames and repeated XML namespace maps."""

    def __init__(self) -> None:
        self.objects: dict[int, int] = {}
        self.members: dict[tuple, int] = {}
        self.dicts: dict[tuple[tuple[str, str], ...], int] = {}
        self.qnames: dict[tuple[str, str, str | None], int] = {}

    def encode(self, value: Any) -> Any:
        cls = type(value)
        if cls in (str, bool, int, float) or value is None:
            return value
        if isinstance(value, Path):
            return ["p", str(value)]
        if isinstance(value, datetime):
            return ["d", value.isoformat()]
        if isinstance(value, Decimal):
            return ["n", str(value)]
        if isinstance(value, bytes):
            return ["b", base64.b64encode(value).decode("ascii")]
        if isinstance(value, enum.Enum) and _enums().get(cls.__name__) is cls:
            return ["e", cls.__name__, value.value]
        if cls in (list, tuple, set, frozenset):
            tag = {list: "l", tuple: "t", set: "s", frozenset: "f"}[cls]
            return [tag, *map(self.encode, value)]
        if cls is dict:
            if all(type(key) is str for key in value):
                return {key: self.encode(v) for key, v in value.items()}
            return ["m", *([self.encode(k), self.encode(v)] for k, v in value.items())]
        if cls is LabelResolver:
            return ["r", self.encode(value._labels), self.encode(value._default_lang_pref)]
        if cls is models.QName:
            parts = (value.namespace, value.local_name, value.prefix)
            index = self.qnames.get(parts)
            if index is not None:
                return ["Q", index]
            index = self.qnames[parts] = len(self.qnames)
            return ["q", index, *parts]
        if _MODELS.get(cls.__name__) is cls:
            identity = id(value)
            if identity in self.objects:
                return ["@", self.objects[identity]]
            if len(self.objects) >= 1_000_000:
                raise ValueError("Taxonomy snapshot exceeds the object budget")
            index = self.objects[identity] = len(self.objects)
            return ["o", index, cls.__name__, *(self._field(value, name) for name in _fields(cls))]
        raise TypeError(f"Unsupported taxonomy snapshot value: {cls.__name__}")

    def _field(self, value: Any, name: str) -> Any:
        item = getattr(value, name)
        if name == "members" and isinstance(value, models.DimensionModel) and type(item) is tuple:
            # Large taxonomies repeat entire subtrees across dimensions.
            # QName equality intentionally ignores prefixes, but the display
            # prefix of both the child and parent must survive a round trip.
            entries = ["D"]
            for member in item:
                key = (member, member.qname.prefix, member.parent.prefix if member.parent else None)
                index = self.members.get(key)
                if index is None:
                    entries.append(self.encode(member))
                    self.members[key] = self.objects[id(member)]
                else:
                    entries.append(index)
            return entries
        if (
            name in {"namespaces", "namespace_map"} and type(item) is dict
            and all(type(k) is str and type(v) is str for k, v in item.items())
        ):
            key = tuple(item.items())
            index = self.dicts.get(key)
            if index is not None:
                return ["N", index]
            index = self.dicts[key] = len(self.dicts)
            return ["u", index, item]
        return self.encode(item)


class _Memo:
    """Dense, per-snapshot tables in the same order used by _Encoder."""

    def __init__(self) -> None:
        self.objects: list[Any] = []
        self.qnames: list[models.QName] = []
        self.namespaces: list[dict] = []
        self.strings: dict[str, str] = {}
        self.paths: dict[str, str] = {}

    @staticmethod
    def append(table: list, index: int, value: Any) -> None:
        if type(index) is not int or index != len(table):
            raise ValueError("Invalid snapshot index")
        table.append(value)

    @staticmethod
    def reference(table: list, index: int) -> Any:
        if type(index) is not int or index < 0 or index >= len(table) or table[index] is None:
            raise ValueError("Invalid snapshot reference")
        return table[index]


def _decode(value: Any, relocate, memo: _Memo) -> Any:
    if isinstance(value, dict):
        return {key: _decode(v, relocate, memo) for key, v in value.items()}
    if not isinstance(value, list):
        return value
    tag = value[0]
    if tag == "p":
        return Path(relocate(value[1]))
    if tag == "d":
        return datetime.fromisoformat(value[1])
    if tag == "n":
        return Decimal(value[1])
    if tag == "b":
        return base64.b64decode(value[1], validate=True)
    if tag == "e":
        return _enums()[value[1]](value[2])
    if tag in ("l", "t", "s", "f"):
        return {"l": list, "t": tuple, "s": set, "f": frozenset}[tag](
            _decode(v, relocate, memo) for v in value[1:]
        )
    if tag == "D":
        members = []
        for entry in value[1:]:
            member = memo.reference(memo.objects, entry) if type(entry) is int else _decode(entry, relocate, memo)
            if not isinstance(member, models.DomainMember):
                raise ValueError("Invalid domain member reference")
            members.append(member)
        return tuple(members)
    if tag == "m":
        return {_decode(k, relocate, memo): _decode(v, relocate, memo) for k, v in value[1:]}
    if tag == "r":
        return LabelResolver(_decode(value[1], relocate, memo), _decode(value[2], relocate, memo))
    if tag == "@":
        return memo.reference(memo.objects, value[1])
    if tag == "q":
        _, index, namespace, local_name, prefix = value
        result = models.QName(memo.strings.setdefault(namespace, namespace), local_name, prefix)
        memo.append(memo.qnames, index, result)
        return result
    if tag == "Q":
        return memo.reference(memo.qnames, value[1])
    if tag == "u":
        _, index, namespaces = value
        memo.append(memo.namespaces, index, namespaces)
        return namespaces
    if tag == "N":
        return memo.reference(memo.namespaces, value[1])
    if tag == "o":
        index, class_name = value[1:3]
        # Reserve the slot before decoding nested objects. A back-reference
        # can only read a completed slot, never the object being built.
        memo.append(memo.objects, index, None)
        cls = _MODELS[class_name]
        decoded = {}
        for name, item in zip(_fields(cls), value[3:], strict=True):
            if name in {"source_path", "schema_path", "xpath_base_uri"} and isinstance(item, str):
                if item not in memo.paths:
                    memo.paths[item] = relocate(item)
                decoded[name] = memo.paths[item]
            elif name in {"extended_link_role", "role", "arcrole", "target_role"} and isinstance(item, str):
                decoded[name] = memo.strings.setdefault(item, item)
            else:
                decoded[name] = _decode(item, relocate, memo)
        result = cls(**decoded)
        memo.objects[index] = result
        return result
    raise ValueError(f"Invalid taxonomy snapshot tag: {tag}")


# One JSON document per structural field. A single shared memo preserves
# references across fields without retaining the whole intermediate JSON tree.
_STRUCTURE = b"T2\n"
_SECTIONS = tuple(name for name in _fields(models.TaxonomyStructure) if name != "deferred_linkbases")


def _json_bytes(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()


def encode(value: Any) -> bytes:
    encoder = _Encoder()
    if type(value) is models.TaxonomyStructure:
        compressor = zlib.compressobj(level=1)
        parts = [compressor.compress(_STRUCTURE)]
        size = len(_STRUCTURE)
        for name in _SECTIONS:
            data = _json_bytes(encoder.encode(getattr(value, name))) + b"\n"
            size += len(data)
            if size > _MAX_JSON:
                raise ValueError("Taxonomy snapshot exceeds the encoded size limit")
            parts.append(compressor.compress(data))
        parts.append(compressor.flush())
        return b"".join(parts)
    data = _json_bytes(encoder.encode(value))
    if len(data) > _MAX_JSON:
        raise ValueError("Taxonomy snapshot exceeds the encoded size limit")
    return zlib.compress(data, level=1)


def _lines(payload: bytes) -> Iterator[bytearray]:
    """Inflate one JSON record at a time, limiting the whole uncompressed stream."""
    decoder = zlib.decompressobj()
    remaining = _MAX_JSON
    line = bytearray()
    # zlib copies unconsumed_tail whenever the output limit is reached.
    # Bound the input too, so it never copies the rest of a large snapshot.
    source = memoryview(payload)
    offset = 0
    while offset < len(source) or decoder.unconsumed_tail:
        block = decoder.unconsumed_tail
        if not block:
            block = source[offset:offset + _CHUNK_SIZE]
            offset += len(block)
        chunk = decoder.decompress(block, min(_CHUNK_SIZE, remaining + 1))
        remaining -= len(chunk)
        if remaining < 0 or decoder.unused_data:
            raise ValueError("Invalid or oversized taxonomy snapshot")
        start = 0
        while (end := chunk.find(b"\n", start)) != -1:
            line.extend(chunk[start:end])
            yield line
            line = bytearray()
            start = end + 1
        line.extend(chunk[start:])
    if not decoder.eof:
        raise ValueError("Truncated taxonomy snapshot")
    if line:
        yield line


def decode(payload: bytes, relocate=lambda text: text) -> Any:
    records = _lines(payload)
    first = next(records, None)
    if first is None:
        raise ValueError("Empty taxonomy snapshot")
    memo = _Memo()
    if first == _STRUCTURE.rstrip():
        fields_by_name = {
            name: _decode(json.loads(line), relocate, memo)
            for name, line in zip(_SECTIONS, records, strict=True)
        }
        return models.TaxonomyStructure(**fields_by_name)
    if next(records, None) is not None:
        raise ValueError("Unexpected extra snapshot data")
    return _decode(json.loads(first), relocate, memo)
