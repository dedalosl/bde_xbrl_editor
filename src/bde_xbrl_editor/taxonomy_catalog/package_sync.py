"""Download recognised BdE distribution archives without editing the folder cache."""
from __future__ import annotations

import contextlib
import json
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from zipfile import BadZipFile, ZipFile

from bde_xbrl_editor.taxonomy.zip_cache import (
    PACKAGE_HOSTS,
    expected_package_schema,
    install_managed_archive,
    managed_zip_dir,
    safe_member,
)
from bde_xbrl_editor.taxonomy_catalog.models import ModuleFile, TaxonomyCatalogData

_MAX_PACKAGE = 10 * 1024**3
_MAX_EXPANDED = 48 * 1024**3
_CHUNK = 1024**2


@dataclass(frozen=True)
class PackageSyncResult:
    installed: tuple[str, ...] = ()
    failed: tuple[str, ...] = ()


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


def _download(url: str, target: Path, should_cancel: Callable[[], bool]) -> None:
    if package_name(url) != target.name:
        raise ValueError("URL de paquete del BdE no reconocida.")
    temporary: Path | None = None
    try:
        with NamedTemporaryFile(dir=target.parent, suffix=".zip.part", delete=False) as out:
            temporary = Path(out.name)
            with build_opener(_OfficialRedirect()).open(
                Request(url, headers={"Accept-Encoding": "identity", "User-Agent": "BDE-XBRL-Editor"}), timeout=30
            ) as response:
                raw_size = response.headers.get("Content-Length")
                size = int(raw_size) if raw_size is not None else None
                if size is not None and not 0 < size <= _MAX_PACKAGE:
                    raise OSError("Tamaño del ZIP fuera del límite.")
                written = 0
                while not should_cancel():
                    chunk = response.read(_CHUNK)
                    if not chunk:
                        break
                    written += len(chunk)
                    if written > _MAX_PACKAGE:
                        raise OSError("Tamaño del ZIP fuera del límite.")
                    out.write(chunk)
                if should_cancel():
                    raise InterruptedError("Descarga cancelada.")
                if size is not None and size != written:
                    raise OSError("Descarga incompleta.")
        with ZipFile(temporary) as archive:
            members = [info for info in archive.infolist() if not info.is_dir()]
            if (
                not members or len(members) > 500_000
                or not any(expected_package_schema(target.name, info) for info in members)
                or sum(info.file_size for info in members) > _MAX_EXPANDED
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
        if should_cancel():
            raise InterruptedError("Descarga cancelada.")
        install_managed_archive(temporary, target)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def sync_changed_packages(
    previous: TaxonomyCatalogData | None,
    current: TaxonomyCatalogData,
    *,
    root: Path | None = None,
    should_cancel: Callable[[], bool] = lambda: False,
) -> PackageSyncResult:
    directory = root if root is not None else managed_zip_dir()
    old, installed, failed = _packages(previous), [], []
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
            _download(item.url, target, should_cancel)
            installed.append(name)
            with contextlib.suppress(OSError):
                stamp.write_text(signature, encoding="utf-8")
                pending.unlink(missing_ok=True)
        except InterruptedError:
            break
        except (OSError, ValueError, BadZipFile, RuntimeError) as exc:
            failed.append(f"{name}: {exc}")
    return PackageSyncResult(tuple(installed), tuple(failed))
