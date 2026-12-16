"""Download recognised BdE distribution archives without editing the folder cache."""
from __future__ import annotations

import contextlib
import json
import logging
import ssl
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, HTTPSHandler, Request, build_opener
from zipfile import BadZipFile, ZipFile

import truststore

from bde_xbrl_editor.taxonomy.seven_zip import (
    MAX_EXPANDED_BYTES,
    MAX_MEMBERS,
    is_seven_zip,
    prepare_seven_zip,
)
from bde_xbrl_editor.taxonomy.zip_cache import (
    MAX_MEMBER_BYTES,
    PACKAGE_HOSTS,
    _derived_archive,
    _managed_archive_path,
    _safe_relative,
    expected_package_schema,
    expected_schema_path,
    install_managed_archive,
    managed_zip_dir,
    safe_member,
)
from bde_xbrl_editor.taxonomy_catalog.models import ModuleFile, TaxonomyCatalogData
from bde_xbrl_editor.taxonomy_catalog.package_history import (
    archive_manifest,
    prepare_history,
    seven_zip_manifest,
)

_LOGGER = logging.getLogger(__name__)
_MAX_PACKAGE = 10 * 1024**3
_CHUNK = 1024**2
_SYNC_LOCK = Lock()
OFFICIAL_PACKAGE_URLS = {
    name: f"https://www.bde.es/es/fr/documentacion/taxonomias/{name[:-4]}/{name}"
    for name in PACKAGE_HOSTS
}


@dataclass(frozen=True)
class PackageSyncResult:
    installed: tuple[str, ...] = ()
    failed: tuple[str, ...] = ()
    prepared: tuple[str, ...] = ()


def package_name(url: str) -> str | None:
    try:
        parsed = urlsplit(url)
    except ValueError:
        return None
    name = Path(parsed.path).name
    if (
        parsed.scheme == "https"
        and parsed.netloc in ("www.bde.es", "bde.es")
        and name in PACKAGE_HOSTS
        and parsed.path == f"/es/fr/documentacion/taxonomias/{name[:-4]}/{name}"
    ):
        return name
    return None


class _OfficialRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if package_name(newurl) != package_name(req.full_url):
            raise OSError("El paquete redirige fuera de su URL oficial.")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _packages(data: TaxonomyCatalogData | None) -> dict[str, ModuleFile]:
    return {
        name: item
        for item in (data.taxonomy_related_links if data else ())
        if (name := package_name(item.url)) is not None
    }


def _revision(item: ModuleFile) -> tuple[object, ...]:
    # A range request may report an HTTP content length of 1, not the package size.
    return (item.url, item.etag, item.last_modified, item.content_length)


def _download(
    url: str, target: Path, should_cancel: Callable[[], bool], report: Callable[[str], None],
) -> ModuleFile:
    if package_name(url) != target.name:
        raise ValueError("URL de paquete del BdE no reconocida.")
    temporary: Path | None = None
    derived: Path | None = None
    history_part: Path | None = None
    try:
        report(f"Descargando del BdE: {target.name}…")
        with NamedTemporaryFile(dir=target.parent, suffix=".archive.part", delete=False) as out:
            temporary = Path(out.name)
            context = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            with build_opener(_OfficialRedirect(), HTTPSHandler(context=context)).open(
                Request(url, headers={"Accept-Encoding": "identity", "User-Agent": "BDE-XBRL-Editor"}), timeout=30
            ) as response:
                raw_size = response.headers.get("Content-Length")
                size = int(raw_size) if raw_size is not None else None
                if size is not None and not 0 < size <= _MAX_PACKAGE:
                    raise OSError("Tamaño del paquete fuera del límite.")
                metadata = ModuleFile(
                    url=url, etag=response.headers.get("ETag"),
                    last_modified=response.headers.get("Last-Modified"), content_length=size,
                )
                written = 0
                while not should_cancel():
                    chunk = response.read(_CHUNK)
                    if not chunk:
                        break
                    written += len(chunk)
                    if written > _MAX_PACKAGE:
                        raise OSError("Tamaño del paquete fuera del límite.")
                    out.write(chunk)
                if should_cancel():
                    raise InterruptedError("Descarga cancelada.")
                if size is not None and size != written:
                    raise OSError("Descarga incompleta.")
        if is_seven_zip(temporary):
            report(f"Preparando índice de caché: {target.name}…")
            with NamedTemporaryFile(dir=target.parent, suffix=".index.part", delete=False) as index:
                derived = Path(index.name)
            prepare_seven_zip(
                temporary, derived,
                safe_name=_safe_relative,
                max_member_bytes=MAX_MEMBER_BYTES,
                expected_schema=lambda name: expected_schema_path(target.name, name),
                should_cancel=should_cancel,
            )
        else:
            report(f"Verificando paquete: {target.name}…")
            _validate_zip(temporary, target.name, should_cancel)
        if should_cancel():
            raise InterruptedError("Descarga cancelada.")
        previous_path = target
        if not target.is_file() and target.parent == managed_zip_dir():
            previous_path = _managed_archive_path(target.name)
        previous = None
        baseline = "missing"
        if previous_path.is_file():
            report(f"Comparando paquetes: {target.name}…")
            baseline = "unreadable"
            try:
                state = previous_path.stat()
                if is_seven_zip(previous_path):
                    # Prefer the index; fall back to metadata without inflating the old 7z.
                    index = _derived_archive(previous_path.resolve(), state.st_size, state.st_mtime_ns)
                    previous = (
                        archive_manifest(index, should_cancel) if index.is_file()
                        else seven_zip_manifest(previous_path, should_cancel)
                    )
                else:
                    previous = archive_manifest(previous_path, should_cancel)
                baseline = "available"
            except InterruptedError:
                raise
            except (OSError, ValueError, BadZipFile):
                pass
        current = archive_manifest(derived or temporary, should_cancel)
        history_part, history_path = prepare_history(
            target.parent, target.name, previous, current, baseline_status=baseline,
            url=url, etag=metadata.etag, last_modified=metadata.last_modified,
        )
        if should_cancel():
            raise InterruptedError("Actualización cancelada.")
        install_managed_archive(temporary, target, derived)
        try:
            history_part.replace(history_path)
        except OSError:
            # The archive has already been installed: callers must invalidate
            # their in-memory taxonomy cache even if the history cannot publish.
            _LOGGER.exception("Paquete instalado; no se pudo guardar el historial de %s", target.name)
        return metadata
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
        if derived is not None:
            derived.unlink(missing_ok=True)
        if history_part is not None:
            history_part.unlink(missing_ok=True)


def _validate_zip(path: Path, package: str, should_cancel: Callable[[], bool]) -> None:
    with ZipFile(path) as archive:
        members = [info for info in archive.infolist() if not info.is_dir()]
        if (
            not members or len(members) > MAX_MEMBERS
            or not any(expected_package_schema(package, info) for info in members)
            or sum(info.file_size for info in members) > MAX_EXPANDED_BYTES
            or any(not safe_member(info) for info in members)
            or len({info.filename for info in members}) != len(members)
        ):
            raise BadZipFile("El ZIP no tiene una estructura de taxonomías compatible.")
        for member in members:
            if should_cancel():
                raise InterruptedError("Descarga cancelada.")
            # Reading through EOF verifies the CRC without unpacking to disk.
            with archive.open(member) as source:
                while source.read(_CHUNK):
                    if should_cancel():
                        raise InterruptedError("Descarga cancelada.")


def missing_managed_packages(root: Path | None = None) -> tuple[str, ...]:
    directory = root if root is not None else managed_zip_dir()
    return tuple(name for name in OFFICIAL_PACKAGE_URLS if not (directory / name).is_file())


@contextlib.contextmanager
def _serialized_sync(should_cancel: Callable[[], bool]) -> Iterator[bool]:
    # The catalog refresh and first-time install can run in separate workers.
    while not should_cancel():
        if _SYNC_LOCK.acquire(timeout=0.1):
            try:
                yield not should_cancel()
            finally:
                _SYNC_LOCK.release()
            return
    yield False


def sync_missing_packages(
    *,
    root: Path | None = None,
    should_cancel: Callable[[], bool] = lambda: False,
    report: Callable[[str], None] = lambda _message: None,
) -> PackageSyncResult:
    """Install only missing files in the active archive folder, without a catalog check."""
    directory = root if root is not None else managed_zip_dir()
    installed, failed = [], []
    with _serialized_sync(should_cancel) as active:
        if not active:
            return PackageSyncResult()
        for name in missing_managed_packages(directory):
            if should_cancel():
                break
            try:
                directory.mkdir(parents=True, exist_ok=True)
                _download(OFFICIAL_PACKAGE_URLS[name], directory / name, should_cancel, report)
                installed.append(name)
            except InterruptedError:
                break
            except (OSError, ValueError, BadZipFile, RuntimeError) as exc:
                failed.append(f"{name}: {exc}")
    return PackageSyncResult(tuple(installed), tuple(failed))


def sync_changed_packages(
    previous: TaxonomyCatalogData | None,
    current: TaxonomyCatalogData,
    *,
    root: Path | None = None,
    should_cancel: Callable[[], bool] = lambda: False,
    report: Callable[[str], None] = lambda _message: None,
) -> PackageSyncResult:
    directory = root if root is not None else managed_zip_dir()
    old, installed, failed = _packages(previous), [], []
    with _serialized_sync(should_cancel) as active:
        if not active:
            return PackageSyncResult()
        for name, item in _packages(current).items():
            if should_cancel():
                break
            pending = directory / (name + ".pending")
            prior = old.get(name)
            changed = previous is not None and (prior is None or (
                _revision(prior) != _revision(item) and any((item.etag, item.last_modified, item.content_length))
            ))
            if not changed and not pending.is_file():
                continue
            signature = json.dumps(_revision(item), ensure_ascii=False)
            stamp = directory / (name + ".revision")
            target = directory / name
            try:
                if target.is_file() and stamp.is_file() and stamp.read_text(encoding="utf-8") == signature:
                    pending.unlink(missing_ok=True)
                    continue
                directory.mkdir(parents=True, exist_ok=True)
                pending.touch()
                _download(item.url, target, should_cancel, report)
                installed.append(name)
                with contextlib.suppress(OSError):
                    stamp.write_text(signature, encoding="utf-8")
                    pending.unlink(missing_ok=True)
            except InterruptedError:
                break
            except (OSError, ValueError, BadZipFile, RuntimeError) as exc:
                failed.append(f"{name}: {exc}")
    return PackageSyncResult(tuple(installed), tuple(failed))


def sync_selected_packages(
    packages: tuple[ModuleFile, ...],
    *,
    root: Path | None = None,
    should_cancel: Callable[[], bool] = lambda: False,
    report: Callable[[str], None] = lambda _message: None,
) -> PackageSyncResult:
    """Download only the packages explicitly approved by the operator."""
    directory = root if root is not None else managed_zip_dir()
    installed, failed = [], []
    with _serialized_sync(should_cancel) as active:
        if not active:
            return PackageSyncResult()
        for item in packages:
            if should_cancel():
                break
            name = package_name(item.url)
            if name is None:
                continue
            try:
                directory.mkdir(parents=True, exist_ok=True)
                actual = _download(item.url, directory / name, should_cancel, report)
                installed.append(name)
                with contextlib.suppress(OSError):
                    receipt = ModuleFile(
                        url=item.url, etag=actual.etag or item.etag,
                        last_modified=actual.last_modified or item.last_modified,
                        content_length=actual.content_length or (directory / name).stat().st_size,
                    )
                    (directory / (name + ".revision")).write_text(
                        json.dumps(_revision(receipt)), encoding="utf-8",
                    )
                    (directory / (name + ".pending")).unlink(missing_ok=True)
            except InterruptedError:
                break
            except (OSError, ValueError, BadZipFile, RuntimeError) as exc:
                failed.append(f"{name}: {exc}")
    return PackageSyncResult(tuple(installed), tuple(failed))
