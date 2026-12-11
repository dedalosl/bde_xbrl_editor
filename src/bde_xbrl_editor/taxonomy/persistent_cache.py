"""Opt-in local cache of immutable, parsed offline taxonomies."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import sqlite3
import sys
import threading
import time
import zlib
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from functools import cache
from pathlib import Path
from queue import Empty, Full, Queue

from lxml import etree

from bde_xbrl_editor.paths import reuse_cache_roots
from bde_xbrl_editor.taxonomy import snapshot_codec, zip_cache
from bde_xbrl_editor.taxonomy.models import FormulaAssertionSet, TaxonomyStructure
from bde_xbrl_editor.taxonomy.settings import LoaderSettings

_LOG = logging.getLogger(__name__)
# Keep the same bounded SQLite store when the snapshot encoding changes.
_FORMAT = 1
_SNAPSHOT_VERSION = 2
_MAX_ENTRY_BYTES = 64 * 1024**2
_MAX_TOTAL_BYTES = 256 * 1024**2
_MAX_ENTRIES = 8
_MAX_MANIFEST_BYTES = 8 * 1024**2
_ERRORS = (
    OSError, sqlite3.Error, ValueError, TypeError, KeyError, IndexError, AttributeError,
    RecursionError, OverflowError, zlib.error,
)
_SCHEMA = """
CREATE TABLE IF NOT EXISTS snapshots (
    cache_key TEXT PRIMARY KEY,
    revision TEXT NOT NULL,
    manifest TEXT NOT NULL,
    structure BLOB NOT NULL,
    rules BLOB,
    rules_stage TEXT,
    last_used INTEGER NOT NULL
)
"""


def _stamp(path: Path) -> list[int]:
    info = path.stat()
    return [info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_ino, info.st_dev]


@cache
def _parser_identity() -> list:
    if getattr(sys, "frozen", False):
        return _stamp(Path(sys.executable))
    return [
        hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(Path(__file__).parent.rglob("*.py"))
    ]


def _portable_path(path: Path) -> str:
    if zip_cache.is_staged(path):
        root = zip_cache.current_stage_directory()
        assert root is not None
        return "<archive>/" + path.relative_to(root).as_posix()
    return str(path)


@dataclass(frozen=True)
class PreparedTaxonomySnapshot:
    """A cache write prepared where the taxonomy's dependencies were resolved."""

    directory: Path
    key: str
    roots: tuple[Path, ...]
    manifest: dict


class ResolutionTrace:
    """Deduplicate absolute URL decisions, including misses and shadowing."""

    def __init__(self) -> None:
        self.contexts: dict[tuple, int] = {}
        self.decisions: dict[tuple[str, int], str | None] = {}

    def record(self, url, catalog, roots, use_zip, result) -> None:
        context = (
            tuple((prefix, _portable_path(path.expanduser())) for prefix, path in (catalog or {}).items()),
            tuple(_portable_path(root) for root in roots),
            use_zip,
        )
        index = self.contexts.setdefault(context, len(self.contexts))
        self.decisions[url, index] = _portable_path(result) if result is not None else None


class SnapshotWriter:
    """Best-effort, bounded disk queue. Exiting never waits for optional cache data."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._queue: Queue[Callable[[], None]] = Queue(maxsize=2)
        self._worker: threading.Thread | None = None

    def submit(self, job: Callable[[], None]) -> None:
        with self._lock:
            try:
                self._queue.put_nowait(job)
            except Full:
                return
            if self._worker is None:
                self._worker = threading.Thread(target=self._run, name="taxonomy-cache-writer", daemon=True)
                self._worker.start()

    def _run(self) -> None:
        while True:
            try:
                job = self._queue.get(timeout=10)
            except Empty:
                with self._lock:
                    if self._queue.empty():
                        self._worker = None
                        return
                continue
            try:
                # A head start for delivering the table/rules to the workspace.
                time.sleep(0.75)
                job()
            except Exception:  # noqa: BLE001
                _LOG.debug("Cannot complete background snapshot", exc_info=True)
            finally:
                self._queue.task_done()
                del job


snapshot_writer = SnapshotWriter()


class PersistentTaxonomyCache:
    def __init__(self, directory: Path) -> None:
        self.directory = directory

    @classmethod
    def configured(cls, settings: LoaderSettings) -> PersistentTaxonomyCache | None:
        directory = os.environ.get("BDE_XBRL_PARSED_CACHE_DIR")
        if not directory or settings.allow_network or not settings.defer_formula_assertions:
            return None
        return cls(Path(directory).expanduser().resolve())

    @contextmanager
    def _conn(self) -> Iterator[sqlite3.Connection]:
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        conn = sqlite3.connect(self.directory / f"taxonomies-v{_FORMAT}.sqlite3", timeout=0.25)
        try:
            conn.execute("PRAGMA trusted_schema=OFF")
            if conn.execute("PRAGMA user_version").fetchone()[0] == 0:
                conn.execute("PRAGMA auto_vacuum=INCREMENTAL")
                conn.execute(_SCHEMA)
                conn.execute(f"PRAGMA user_version={_FORMAT}")
            with conn:
                yield conn
            if conn.execute("PRAGMA freelist_count").fetchone()[0] > 1024:
                conn.execute("PRAGMA incremental_vacuum(4096)")
        finally:
            conn.close()

    @staticmethod
    def key(entry: Path, settings: LoaderSettings, roots: tuple[Path, ...]) -> str:
        # Source-code hashing is unnecessary for the frozen executable: its
        # identity changes on installation. During development, include the
        # parsing source contents so an unchanged package version cannot hit.
        state = (
            _FORMAT, _SNAPSHOT_VERSION, _parser_identity(), tuple(sys.version_info[:3]), etree.LXML_VERSION,
            _portable_path(entry), settings.cache_mode,
            tuple(settings.language_preference),
            [(prefix, str(path.expanduser().resolve())) for prefix, path in (settings.local_catalog or {}).items()],
            [str(path) for path in roots],
            zip_cache.zip_cache_revision(settings.local_catalog) if settings.cache_mode == "zip" else None,
        )
        return hashlib.sha256(json.dumps(state, separators=(",", ":")).encode()).hexdigest()

    @reuse_cache_roots()
    def read_structure(
        self, key: str, settings: LoaderSettings, roots: tuple[Path, ...],
    ) -> tuple[TaxonomyStructure, list[str]] | None:
        try:
            with self._conn() as conn:
                row = conn.execute(
                    "SELECT manifest, structure FROM snapshots WHERE cache_key=? "
                    "AND length(manifest)<=? AND length(structure)<=?",
                    (key, _MAX_MANIFEST_BYTES, _MAX_ENTRY_BYTES),
                ).fetchone()
            if row is None:
                return None
            raw_manifest, payload = row
            manifest = json.loads(raw_manifest)
            old_stage = manifest["stage"]
            new_stage = zip_cache.current_stage_directory(create=True) if old_stage else None

            def physical(path: str) -> Path:
                if path.startswith("<archive>/"):
                    suffix = path.removeprefix("<archive>/")
                    if new_stage is not None and suffix == ".":
                        return new_stage
                    if new_stage is None or any(part in {"", ".", ".."} for part in suffix.split("/")):
                        raise ValueError("Invalid archive snapshot path")
                    return new_stage.joinpath(*suffix.split("/"))
                return Path(path)

            # Check directory membership too: nearby table linkbases may be discovered by glob.
            if any(_stamp(Path(path)) != info for path, info in manifest["local"]):
                return None
            contexts = [
                ({prefix: physical(path) for prefix, path in paths},
                 tuple(physical(path) for path in cache_roots), use_zip)
                for paths, cache_roots, use_zip in manifest["contexts"]
            ]
            deferred = {}
            for url, index, expected in manifest["decisions"]:
                if type(index) is not int or index < 0:
                    raise ValueError("Invalid snapshot catalog index")
                catalog, mirrors, use_zip = contexts[index]
                # Always repeat the lookup, including misses and catalog overrides.
                # Only defer copying XML for a verified archive hit.
                lazy = (
                    settings.defer_linkbase_extraction and use_zip and expected is not None
                    and expected.startswith("<archive>/") and expected.lower().endswith(".xml")
                )
                actual = zip_cache.resolve_mapped_url(
                    url, catalog, mirrors, use_zip=use_zip, materialize=not lazy,
                )
                if (None if actual is None else _portable_path(actual)) != expected:
                    return None
                if lazy and actual is not None:
                    deferred[actual] = zip_cache.ArchiveSource(url, catalog, mirrors)
            for expected, url in manifest["archive"]:
                path = physical(expected)
                if not path.is_file():
                    actual = zip_cache.resolve_mapped_url(url, settings.local_catalog, roots, use_zip=True)
                    if actual != path:
                        return None
            tax = snapshot_codec.decode(payload, self._relocator(old_stage, new_stage))
            if not isinstance(tax, TaxonomyStructure):
                raise ValueError("Invalid structural snapshot")
            if deferred:
                # A schema can also have an XML extension. Keep schemas and
                # any other files outside the linkbase list immediately usable.
                eligible = set(tax.linkbase_files).difference(tax.schema_files)
                for path in deferred.keys() - eligible:
                    deferred.pop(path).restore(path)
            tax = replace(tax, deferred_linkbases=deferred)
            with self._conn() as conn:
                conn.execute("UPDATE snapshots SET last_used=? WHERE cache_key=?", (time.time_ns(), key))
            return tax, manifest["skipped"]
        except _ERRORS:
            _LOG.debug("Cannot read taxonomy snapshot", exc_info=True)
            return None

    @staticmethod
    def _relocator(old_stage, new_stage):
        if not old_stage or new_stage is None or Path(old_stage) == new_stage:
            return lambda value: value
        old_file = Path(old_stage).as_uri() + "/"
        old_path = old_stage + os.sep

        def relocate(value):
            if value.startswith(old_file):
                return new_stage.as_uri() + "/" + value[len(old_file):]
            if value.startswith(old_path):
                return str(new_stage / value[len(old_path):])
            return value

        return relocate

    def prepare_structure(
        self, taxonomy: TaxonomyStructure, skipped: list[str], trace: ResolutionTrace,
    ) -> dict | None:
        # Capture local dependency stamps now, not seconds later in the writer.
        # A file changed during the delay must invalidate rather than bless stale data.
        try:
            if taxonomy.instance_dts_roots:
                return None
            paths = set((*taxonomy.schema_files, *taxonomy.linkbase_files, taxonomy.metadata.entry_point_path))
            # A resolved decision already carries both the URL and the
            # expected staged path. Only keep a separate record for the rest.
            resolved = set(trace.decisions.values())
            local, archived = set(), []
            for path in sorted(paths):
                if zip_cache.is_staged(path):
                    portable = _portable_path(path)
                    if portable in resolved:
                        continue
                    url = zip_cache.staged_entry_url(path)
                    if not url:
                        return None
                    archived.append((portable, url))
                else:
                    local.update((path, path.parent))
            stage = zip_cache.current_stage_directory()
            return {
                "stage": str(stage) if stage is not None else None,
                "local": [(str(path), _stamp(path)) for path in sorted(local)],
                "archive": archived,
                "decisions": [(url, i, path) for (url, i), path in trace.decisions.items()],
                "contexts": list(trace.contexts),
                "skipped": tuple(skipped),
            }
        except _ERRORS:
            _LOG.debug("Cannot prepare taxonomy snapshot", exc_info=True)
            return None

    def write_structure(
        self, key: str, taxonomy: TaxonomyStructure, prepared: dict,
    ) -> None:
        try:
            manifest = json.dumps(prepared, separators=(",", ":"))
            if len(manifest.encode()) > _MAX_MANIFEST_BYTES:
                _LOG.debug("Taxonomy dependency manifest exceeds the cache limit")
                return
            payload = snapshot_codec.encode(taxonomy)
            if len(payload) > _MAX_ENTRY_BYTES:
                return
            with self._conn() as conn:
                conn.execute(
                    "INSERT INTO snapshots VALUES (?, ?, ?, ?, NULL, NULL, ?) "
                    "ON CONFLICT(cache_key) DO UPDATE SET revision=excluded.revision, "
                    "manifest=excluded.manifest, structure=excluded.structure, rules=NULL, "
                    "rules_stage=NULL, last_used=excluded.last_used WHERE excluded.revision >= snapshots.revision",
                    (key, taxonomy.metadata.loaded_at.isoformat(), manifest, payload, time.time_ns()),
                )
                self._prune(conn)
        except _ERRORS:
            _LOG.debug("Cannot write taxonomy snapshot", exc_info=True)

    def read_rules(self, key: str, taxonomy: TaxonomyStructure) -> FormulaAssertionSet | None:
        try:
            with self._conn() as conn:
                row = conn.execute(
                    "SELECT rules_stage, rules FROM snapshots WHERE cache_key=? AND revision=? "
                    "AND length(rules)<=?",
                    (key, taxonomy.metadata.loaded_at.isoformat(), _MAX_ENTRY_BYTES),
                ).fetchone()
            if row:
                stage_origin, rules = row
                result = snapshot_codec.decode(
                    rules, self._relocator(stage_origin, zip_cache.current_stage_directory()),
                )
                if isinstance(result, FormulaAssertionSet):
                    return result
        except _ERRORS:
            _LOG.debug("Cannot read Formula snapshot", exc_info=True)
        return None

    def write_rules(self, key: str, taxonomy: TaxonomyStructure) -> None:
        try:
            payload = snapshot_codec.encode(taxonomy.formula_assertion_set)
            if len(payload) > _MAX_ENTRY_BYTES:
                return
            with self._conn() as conn:
                stage = zip_cache.current_stage_directory()
                conn.execute(
                    "UPDATE snapshots SET rules=?, rules_stage=?, last_used=? "
                    "WHERE cache_key=? AND revision=?",
                    (payload, str(stage) if stage is not None else None, time.time_ns(),
                     key, taxonomy.metadata.loaded_at.isoformat()),
                )
                self._prune(conn)
        except _ERRORS:
            _LOG.debug("Cannot write Formula snapshot", exc_info=True)

    def invalidate(self, key: str) -> None:
        try:
            with self._conn() as conn:
                conn.execute("DELETE FROM snapshots WHERE cache_key=?", (key,))
        except _ERRORS:
            _LOG.debug("Cannot clear taxonomy snapshot", exc_info=True)

    @staticmethod
    def _prune(conn: sqlite3.Connection) -> None:
        total = 0
        for index, (key, size) in enumerate(conn.execute(
            "SELECT cache_key,length(manifest)+length(structure)+coalesce(length(rules),0) "
            "FROM snapshots ORDER BY last_used DESC"
        ).fetchall()):
            total += size
            if index >= _MAX_ENTRIES or total > _MAX_TOTAL_BYTES:
                conn.execute("DELETE FROM snapshots WHERE cache_key=?", (key,))
