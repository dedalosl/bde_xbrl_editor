"""Shared background workers for long-running UI loading flows."""

from __future__ import annotations

import logging
import multiprocessing
import queue
import threading
from pathlib import Path

from PySide6.QtCore import QObject, QThread, Signal, Slot

from bde_xbrl_editor.taxonomy import (
    LoaderSettings,
    TaxonomyCache,
    TaxonomyLoader,
    TaxonomyLoadError,
)
from bde_xbrl_editor.taxonomy.loader import publish_taxonomy_snapshot
from bde_xbrl_editor.taxonomy.models import TaxonomyStructure
from bde_xbrl_editor.taxonomy.persistent_cache import PreparedTaxonomySnapshot
from bde_xbrl_editor.taxonomy.zip_cache import (
    archive_preparation_progress,
    current_stage_directory,
    prepare_local_archives,
    use_parent_archive_stage,
)
from bde_xbrl_editor.taxonomy_catalog.models import ModuleFile
from bde_xbrl_editor.taxonomy_catalog.package_sync import (
    PackageSyncResult,
    sync_missing_packages,
    sync_selected_packages,
)
from bde_xbrl_editor.taxonomy_catalog.resolve import resolve_entry_point_path


def _instance_open_dimensional_issues(instance, taxonomy, **kwargs) -> int:
    """A warning must not turn a successfully parsed file into a failed open."""
    from bde_xbrl_editor.validation.cell_dimensions import count_dimensional_issues

    try:
        return count_dimensional_issues(instance, taxonomy, **kwargs)
    except Exception:  # noqa: BLE001
        logging.getLogger(__name__).exception("Could not check dimensions on instance open")
        return 0


class MissingTaxonomyPackagesThread(QThread):
    """Install the official archives without blocking the editor."""

    progress = Signal(str)

    def __init__(
        self, local_catalog: dict[str, Path] | None = None, *, parent: QObject,
        selected: tuple[ModuleFile, ...] | None = None,
    ) -> None:
        super().__init__(parent)
        self.cancelled = threading.Event()
        self.result = PackageSyncResult()
        self._local_catalog = local_catalog
        self.selected = selected

    def run(self) -> None:
        try:
            if self.selected is not None:
                self.result = sync_selected_packages(
                    self.selected, should_cancel=self.cancelled.is_set, report=self.progress.emit,
                )
                return
            result = sync_missing_packages(
                should_cancel=self.cancelled.is_set, report=self.progress.emit,
            )
            prepared, failed = prepare_local_archives(
                self._local_catalog, report=self.progress.emit, should_cancel=self.cancelled.is_set,
            )
            self.result = PackageSyncResult(result.installed, result.failed + failed, prepared)
        except Exception as exc:  # noqa: BLE001
            self.result = PackageSyncResult(failed=(str(exc),))


def _instance_load_process_entry(
    path: str,
    settings: LoaderSettings,
    preloaded_taxonomy: object | None,
    result_queue,
    archive_stage: Path | None = None,
) -> None:
    """Run instance parsing in a dedicated process to avoid UI-thread starvation."""
    from bde_xbrl_editor.instance.models import (  # noqa: PLC0415
        InstanceParseError,
        TaxonomyResolutionError,
    )
    from bde_xbrl_editor.instance.parser import InstanceParser  # noqa: PLC0415

    if archive_stage is not None:
        use_parent_archive_stage(archive_stage)
    resolved_taxonomy = None
    prepared_snapshot: tuple[TaxonomyStructure, PreparedTaxonomySnapshot] | None = None

    def on_snapshot_prepared(taxonomy: TaxonomyStructure, snapshot: PreparedTaxonomySnapshot) -> None:
        nonlocal prepared_snapshot
        prepared_snapshot = (taxonomy, snapshot)

    loader = TaxonomyLoader(
        cache=TaxonomyCache(), settings=settings, snapshot_prepared=on_snapshot_prepared,
    )
    parser = InstanceParser(taxonomy_loader=loader)

    def on_progress(message: str, current: int, total: int) -> None:
        result_queue.put(("progress", message, current, total))

    def on_taxonomy_ready(taxonomy: object) -> None:
        nonlocal resolved_taxonomy
        resolved_taxonomy = taxonomy

    try:
        with archive_preparation_progress(lambda message: on_progress(message, 0, 0)):
            instance, orphaned_facts = parser.load(
                path,
                progress_callback=on_progress,
                taxonomy_resolved_callback=on_taxonomy_ready,
                preloaded_taxonomy=preloaded_taxonomy,
            )
        taxonomy = resolved_taxonomy or preloaded_taxonomy
        if taxonomy is None:
            on_progress("Preparing editor…", 96, 100)
            taxonomy = loader.load(
                instance.taxonomy_entry_point,
                progress_callback=on_progress,
                instance_linkbase_seeds=instance.instance_linkbase_refs,
            )
        if issues := _instance_open_dimensional_issues(instance, taxonomy):
            result_queue.put(("dimensional_issues", issues))
        # A structure prepared for a base DTS cannot be used for a merged instance DTS.
        snapshot = prepared_snapshot[1] if prepared_snapshot and prepared_snapshot[0] is taxonomy else None
        result_queue.put(("finished", instance, taxonomy, len(orphaned_facts), snapshot))
    except TaxonomyResolutionError as exc:
        result_queue.put(("error", str(exc)))
    except InstanceParseError as exc:
        result_queue.put(("error", str(exc)))
    except Exception as exc:  # noqa: BLE001
        result_queue.put(("error", f"Unexpected error: {exc}"))


def _parse_instance_with_preloaded_taxonomy(
    path: str,
    settings: LoaderSettings,
    preloaded_taxonomy: object,
    *,
    progress_callback,
) -> tuple[object, object, int]:
    """Parse an instance in the current worker thread when taxonomy is already loaded.

    This avoids serializing a large TaxonomyStructure into and back out of a
    spawned process for the common "open another instance for the current
    taxonomy" workflow.
    """
    from bde_xbrl_editor.instance.parser import InstanceParser  # noqa: PLC0415

    loader = TaxonomyLoader(cache=TaxonomyCache(), settings=settings)
    parser = InstanceParser(taxonomy_loader=loader)
    resolved_taxonomy = None

    def on_taxonomy_ready(taxonomy: object) -> None:
        nonlocal resolved_taxonomy
        resolved_taxonomy = taxonomy

    instance, orphaned_facts = parser.load(
        path,
        progress_callback=progress_callback,
        taxonomy_resolved_callback=on_taxonomy_ready,
        preloaded_taxonomy=preloaded_taxonomy,
    )
    if resolved_taxonomy is None:
        raise RuntimeError("Instance parser did not resolve a taxonomy")
    return instance, resolved_taxonomy, len(orphaned_facts)


def _table_layout_process_entry(
    table: object,
    taxonomy: object,
    instance: object,
    z_index: int,
    z_constraints: object,
    language_preference: object,
    result_queue,
) -> None:
    """Compute a table layout in a dedicated process to keep the UI responsive."""
    from bde_xbrl_editor.table_renderer.errors import (  # noqa: PLC0415
        TableLayoutError,
        ZIndexOutOfRangeError,
    )
    from bde_xbrl_editor.table_renderer.layout_engine import TableLayoutEngine  # noqa: PLC0415

    engine = TableLayoutEngine(taxonomy)

    try:
        layout = engine.compute(
            table,
            instance=instance,
            z_index=z_index,
            z_constraints=z_constraints,
            language_preference=list(language_preference or []),
        )
        result_queue.put(("finished", layout, ""))
    except TableLayoutError as exc:
        try:
            layout = engine.compute(
                table,
                instance=None,
                z_index=z_index,
                z_constraints=z_constraints,
                language_preference=list(language_preference or []),
            )
        except Exception:  # noqa: BLE001
            result_queue.put(("error", f"Table layout warning: {exc.reason}"))
        else:
            result_queue.put(("finished", layout, exc.reason))
    except ZIndexOutOfRangeError as exc:
        result_queue.put(("error", str(exc)))
    except Exception as exc:  # noqa: BLE001
        result_queue.put(("error", f"Unexpected error: {exc}"))


class TaxonomyLoadWorker(QObject):
    """Worker that runs ``TaxonomyLoader.load()`` in a background thread."""

    finished = Signal(object)
    error = Signal(str)
    progress = Signal(str, int, int)

    entry_not_found = Signal()

    def __init__(
        self, loader: TaxonomyLoader, path: str | Path,
        *, resolve_with: LoaderSettings | None = None, alternate_urls: tuple[str, ...] = (),
    ) -> None:
        super().__init__()
        self._loader = loader
        self._path = str(path)
        self._resolve_with = resolve_with
        self._alternate_urls = alternate_urls
        self.resolved_path = None if resolve_with is not None else self._path
        self._cancel_event = threading.Event()

    def cancel(self) -> None:
        """Discard callbacks from a load whose owner has been closed."""
        self._cancel_event.set()

    def run(self) -> None:
        def on_progress(message: str, current: int, total: int) -> None:
            if not self._cancel_event.is_set():
                self.progress.emit(message, current, total)

        try:
            with archive_preparation_progress(
                lambda message: on_progress(message, 0, 0), self._cancel_event.is_set,
            ):
                if self._resolve_with is not None:
                    local = resolve_entry_point_path(
                        self._path, local_catalog=self._resolve_with.local_catalog,
                        alternate_urls=self._alternate_urls,
                        use_zip=self._resolve_with.cache_mode == "zip",
                    )
                    if self._cancel_event.is_set():
                        return
                    if local is None:
                        self.entry_not_found.emit()
                        return
                    self.resolved_path = str(local)
                assert self.resolved_path is not None
                structure = self._loader.load(self.resolved_path, progress_callback=on_progress)
            if self._cancel_event.is_set():
                return
            skipped = self._loader.last_skipped_urls
            self.finished.emit((structure, skipped))
        except TaxonomyLoadError as exc:
            if not self._cancel_event.is_set():
                self.error.emit(str(exc))
        except Exception as exc:  # noqa: BLE001
            if not self._cancel_event.is_set():
                self.error.emit(f"Unexpected error: {exc}")


class FormulaHydrationWorker(QObject):
    """Loads deferred formula assertions after the taxonomy workspace is visible."""

    progress = Signal(str, int, int)
    partial = Signal(object)
    finished = Signal(object)
    error = Signal(str)

    def __init__(self, loader: TaxonomyLoader, taxonomy: object) -> None:
        super().__init__()
        self._loader = loader
        self._taxonomy = taxonomy
        self._cancel_event = threading.Event()

    @Slot()
    def run(self) -> None:
        def on_progress(message: str, current: int, total: int) -> None:
            if not self._cancel_event.is_set():
                self.progress.emit(message, current, total)

        def on_chunk(assertion_set: object) -> None:
            if self._cancel_event.is_set():
                return
            from dataclasses import replace  # noqa: PLC0415

            self.partial.emit(replace(self._taxonomy, formula_assertion_set=assertion_set))

        try:
            updated = self._loader.hydrate_deferred_formula_assertions(
                self._taxonomy,
                progress_callback=on_progress,
                chunk_callback=on_chunk,
                cancel_callback=self._cancel_event.is_set,
            )
        except Exception as exc:  # noqa: BLE001
            if not self._cancel_event.is_set():
                self.error.emit(str(exc))
            return

        if not self._cancel_event.is_set():
            self.finished.emit(updated)

    @Slot()
    def cancel(self) -> None:
        self._cancel_event.set()


class InstanceLoadWorker(QObject):
    """Supervisor that performs instance loading in a separate process."""

    finished = Signal(object, object)  # (XbrlInstance, TaxonomyStructure)
    error = Signal(str)
    orphaned = Signal(int)
    dimensional_issues = Signal(int)
    progress = Signal(str, int, int)
    taxonomy_resolved = Signal(object)

    def __init__(self, cache: TaxonomyCache, settings: LoaderSettings, path: str | Path) -> None:
        super().__init__()
        self._settings = settings
        self._path = str(path)
        self._preloaded_taxonomy = None
        self._cancel_event = threading.Event()
        self._process = None

    def set_preloaded_taxonomy(self, taxonomy: object | None) -> None:
        """Provide a resolved taxonomy that can be reused inside the worker process."""
        self._preloaded_taxonomy = taxonomy

    def cancel(self) -> None:
        """Stop the supervised process and suppress late UI callbacks."""
        self._cancel_event.set()
        process = self._process
        if process is not None and process.is_alive():
            process.terminate()

    def run(self) -> None:
        if self._cancel_event.is_set():
            return
        if self._preloaded_taxonomy is not None:
            self._run_with_preloaded_taxonomy()
            return

        ctx = multiprocessing.get_context("spawn")
        # Formula hydration runs after the child exits, so its ZIP members
        # must live in the editor's stage, not in the child's temporary tree.
        try:
            archive_stage = (
                current_stage_directory(create=True) if self._settings.cache_mode == "zip" else None
            )
        except OSError as exc:
            self.error.emit(f"Could not prepare temporary archive storage: {exc}")
            return

        result_queue = ctx.Queue()
        process = ctx.Process(
            target=_instance_load_process_entry,
            args=(self._path, self._settings, self._preloaded_taxonomy, result_queue, archive_stage),
            daemon=True,
        )
        self._process = process

        finished = False
        process.start()

        try:
            while True:
                if self._cancel_event.is_set():
                    break
                try:
                    message = result_queue.get(timeout=0.1)
                except queue.Empty:
                    if process.is_alive():
                        continue
                    if not finished:
                        exit_code = process.exitcode
                        if exit_code == 0:
                            self.error.emit("Instance load ended unexpectedly without a result.")
                        else:
                            self.error.emit(
                                f"Instance load process exited unexpectedly (code {exit_code})."
                            )
                    break

                kind = message[0]
                if self._cancel_event.is_set():
                    break
                if kind == "progress":
                    _, text, current, total = message
                    self.progress.emit(text, current, total)
                elif kind == "taxonomy_resolved":
                    _, taxonomy = message
                    self.taxonomy_resolved.emit(taxonomy)
                elif kind == "dimensional_issues":
                    self.dimensional_issues.emit(message[1])
                elif kind == "finished":
                    _, instance, taxonomy, orphaned_count, snapshot = message
                    # Hand off the manifest before the UI starts hydrating rules in this process.
                    if snapshot is not None:
                        publish_taxonomy_snapshot(taxonomy, snapshot, self._settings)
                    if orphaned_count:
                        self.orphaned.emit(orphaned_count)
                    self.progress.emit(
                        f"Instance ready — {len(instance.facts)} facts, {len(instance.contexts)} contexts",
                        100,
                        100,
                    )
                    self.finished.emit(instance, taxonomy)
                    finished = True
                    break
                elif kind == "error":
                    _, error_message = message
                    self.error.emit(error_message)
                    finished = True
                    break
        finally:
            if process.is_alive():
                process.join(timeout=0.2)
            if process.is_alive():
                process.terminate()
                process.join(timeout=0.5)
            result_queue.close()
            self._process = None

    def _run_with_preloaded_taxonomy(self) -> None:
        """Load an instance in this worker thread when the taxonomy is already warm."""

        def on_progress(message: str, current: int, total: int) -> None:
            self.progress.emit(message, current, total)

        try:
            with archive_preparation_progress(
                lambda message: on_progress(message, 0, 0), self._cancel_event.is_set,
            ):
                instance, taxonomy, orphaned_count = _parse_instance_with_preloaded_taxonomy(
                    self._path,
                    self._settings,
                    self._preloaded_taxonomy,
                    progress_callback=on_progress,
                )
            if self._cancel_event.is_set():
                return
            issues = _instance_open_dimensional_issues(
                instance, taxonomy, cancelled=self._cancel_event.is_set,
            )
            if self._cancel_event.is_set():
                return
            if issues:
                self.dimensional_issues.emit(issues)
            if orphaned_count:
                self.orphaned.emit(orphaned_count)
            self.progress.emit(
                f"Instance ready — {len(instance.facts)} facts, {len(instance.contexts)} contexts",
                100,
                100,
            )
            self.finished.emit(instance, taxonomy)
        except Exception as exc:  # noqa: BLE001
            if not self._cancel_event.is_set():
                self.error.emit(str(exc))


class TableLayoutLoadWorker(QThread):
    """Send the layout to the view while the child process is being retired."""

    outcome_ready = Signal()

    def __init__(
        self,
        *,
        table: object,
        taxonomy: TaxonomyStructure,
        instance: object,
        z_index: int = 0,
        z_constraints: object = None,
        language_preference: object = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._table = table
        self._taxonomy = taxonomy
        self._instance = instance
        self._z_index = z_index
        self._z_constraints = z_constraints
        self._language_preference = tuple(language_preference or ())
        self._cancel_event = threading.Event()
        self.outcome: tuple | None = None

    def cancel(self) -> None:
        self._cancel_event.set()

    def run(self) -> None:
        if self._cancel_event.is_set():
            return

        # Send only the inputs the layout engine uses. The main process still
        # holds the full taxonomy for validation, formatting and editing.
        taxonomy = TaxonomyStructure(
            metadata=self._taxonomy.metadata,
            concepts={},
            labels=self._taxonomy.labels,
            presentation={},
            calculation={},
            definition=self._taxonomy.definition,
            hypercubes=self._taxonomy.hypercubes,
            dimensions=self._taxonomy.dimensions,
            tables=(),
        )
        ctx = multiprocessing.get_context("spawn")
        result_queue = ctx.Queue()
        process = ctx.Process(
            target=_table_layout_process_entry,
            args=(
                self._table,
                taxonomy,
                self._instance,
                self._z_index,
                self._z_constraints,
                self._language_preference,
                result_queue,
            ),
            daemon=True,
        )

        try:
            process.start()
            while not self._cancel_event.is_set():
                try:
                    self.outcome = result_queue.get(timeout=0.1)
                    break
                except queue.Empty:
                    if process.is_alive():
                        continue
                    self.outcome = (
                        "error",
                        f"Table layout process exited without a result (code {process.exitcode}).",
                    )
                    break
        except Exception as exc:  # noqa: BLE001
            self.outcome = ("error", f"Could not load table layout: {exc}")
        finally:
            if self.outcome is not None and not self._cancel_event.is_set():
                self.outcome_ready.emit()
            if process.pid is not None:
                if not self._cancel_event.is_set():
                    process.join(timeout=0.2)
                if process.is_alive():
                    process.terminate()
                    process.join(timeout=0.5)
                if process.is_alive():
                    process.kill()
                    process.join()
                process.close()
            result_queue.close()
