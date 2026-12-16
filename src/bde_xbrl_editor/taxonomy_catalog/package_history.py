"""Local history of installed official archives, independent of disposable caches."""
from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from tempfile import NamedTemporaryFile
from uuid import uuid4
from zipfile import BadZipFile, ZipFile

from py7zr import SevenZipFile
from py7zr.exceptions import ArchiveError

from bde_xbrl_editor.taxonomy.seven_zip import MAX_MEMBERS

Fingerprint = tuple[int, int]
Manifest = dict[str, Fingerprint]
HISTORY_DIR = "package-history"


def archive_manifest(path: Path, should_cancel: Callable[[], bool]) -> Manifest:
    """Compare uncompressed size and CRC, without reading member payloads again."""
    with ZipFile(path) as archive:
        members = archive.infolist()
        if len(members) > MAX_MEMBERS:
            raise BadZipFile("Demasiadas entradas para comparar el paquete.")
        result = {}
        for member in members:
            if should_cancel():
                raise InterruptedError("Comparación cancelada.")
            if member.is_dir():
                continue
            name = member.filename
            if name in result:
                raise BadZipFile("Rutas duplicadas en el paquete.")
            result[name] = (member.file_size, member.CRC)
        if not result:
            raise BadZipFile("Paquete sin archivos para comparar.")
        return result


def seven_zip_manifest(path: Path, should_cancel: Callable[[], bool]) -> Manifest:
    """Fallback for an older solid 7z whose derived ZIP is absent."""
    try:
        with SevenZipFile(path) as archive:
            members = archive.list()
            if len(members) > MAX_MEMBERS or archive.needs_password():
                raise BadZipFile("7z cifrado o con demasiadas entradas.")
            result = {}
            for member in members:
                if should_cancel():
                    raise InterruptedError("Comparación cancelada.")
                if member.is_directory:
                    continue
                crc = member.crc32 if member.uncompressed else 0
                if not member.is_file or crc is None or member.filename in result:
                    raise BadZipFile("No hay una huella por archivo para comparar este 7z.")
                result[member.filename] = (member.uncompressed, crc)
            if not result:
                raise BadZipFile("Paquete sin archivos para comparar.")
            return result
    except (ArchiveError, EOFError) as exc:
        raise BadZipFile("No se pudo leer el 7z anterior.") from exc


def _manifest_id(manifest: Manifest) -> str:
    digest = hashlib.sha256()
    for path in sorted(manifest):
        digest.update(json.dumps((path, manifest[path]), separators=(",", ":")).encode())
        digest.update(b"\n")
    return digest.hexdigest()


def prepare_history(
    root: Path,
    package: str,
    previous: Manifest | None,
    current: Manifest,
    *,
    baseline_status: str,
    url: str,
    etag: str | None,
    last_modified: str | None,
) -> tuple[Path, Path]:
    """Stage an event; only make it visible after the archive is installed."""
    now = datetime.now(UTC)
    directory = root / HISTORY_DIR
    directory.mkdir(parents=True, exist_ok=True)
    changes: dict[str, list[str]] = {"added": [], "modified": [], "removed": []}
    if previous is not None:
        changes = {
            "added": sorted(current.keys() - previous.keys()),
            "modified": sorted(p for p in current.keys() & previous.keys() if previous[p] != current[p]),
            "removed": sorted(previous.keys() - current.keys()),
        }
    event = {
        "schemaVersion": 1,
        "package": package,
        "installedAt": now.isoformat(),
        "sourceUrl": url,
        "etag": etag,
        "lastModified": last_modified,
        "baselineStatus": baseline_status,
        "fingerprintMethod": "zip-member-size-and-crc32",
        "before": _manifest_id(previous) if previous is not None else None,
        "after": _manifest_id(current),
        "fileCount": len(current),
        "changes": changes if previous is not None else None,
    }
    final = directory / f"{now:%Y%m%dT%H%M%S.%fZ}--{package}--{uuid4().hex}.json"
    temporary: Path | None = None
    try:
        with NamedTemporaryFile(dir=directory, suffix=".part", mode="w", encoding="utf-8", delete=False) as out:
            temporary = Path(out.name)
            json.dump(event, out, ensure_ascii=False, indent=2)
            out.write("\n")
    except BaseException:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
        raise
    return temporary, final


def format_history(event: dict, *, max_files: int = 1500) -> str:
    lines = [f"{event['package']} · {event['installedAt'][:19].replace('T', ' ')} UTC"]
    if event.get("lastModified"):
        lines.append(f"Fecha del BdE: {event['lastModified']}")
    changes = event["changes"]
    if changes is None:
        if event["baselineStatus"] == "missing":
            lines.append("Primera instalación registrada: no había un paquete anterior.")
        else:
            lines.append("No se pudo leer el paquete anterior. No hay una comparación fiable.")
        return "\n".join(lines)
    counts = [len(changes[key]) for key in ("added", "modified", "removed")]
    if not any(counts):
        lines.append("Paquete actualizado, sin cambios de contenido detectados.")
        return "\n".join(lines)
    lines.append(f"{counts[0]} añadidos · {counts[1]} modificados · {counts[2]} eliminados")
    groups: dict[str, list[str]] = {}
    for key, prefix in (("added", "+"), ("modified", "~"), ("removed", "−")):
        for path in changes[key]:
            if max_files <= 0:
                break
            file = PurePosixPath(path)
            groups.setdefault(str(file.parent), []).append(f"  {prefix} {file.name}")
            max_files -= 1
    for directory, files in sorted(groups.items()):
        lines.extend(("", directory, *files))
    if sum(counts) > sum(map(len, groups.values())):
        lines.extend(("", "Vista abreviada. El JSON del historial contiene todos los cambios."))
    return "\n".join(lines)
