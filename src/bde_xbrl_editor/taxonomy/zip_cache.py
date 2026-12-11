"""Resolve ZIP and 7z members to lazily materialised, versioned local paths.

The DTS loader continues to receive real paths. No ZIP is unpacked in bulk.
"""
from __future__ import annotations

import contextlib
import hashlib
import os
import re
import shutil
import stat
from collections import OrderedDict
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from fnmatch import fnmatchcase
from functools import lru_cache
from pathlib import Path, PurePosixPath
from tempfile import NamedTemporaryFile, TemporaryDirectory
from threading import RLock
from urllib.parse import quote, unquote, urlsplit
from zipfile import BadZipFile, ZipFile, ZipInfo

from bde_xbrl_editor.paths import first_existing_cache_root
from bde_xbrl_editor.taxonomy.seven_zip import is_seven_zip, prepare_seven_zip

ARCHIVE_SUFFIXES = {".zip", ".7z"}
PACKAGE_HOSTS = {
    "es-bde.zip": ("www.bde.es",),
    "es-bde-aux.zip": ("www.eba.europa.eu",),
    "eu-eurofiling.zip": ("www.eurofiling.info", "www.eurofilling.info", "eurofiling.info"),
}
# The official BdE bundle includes a ~670 MiB assertions XML; copy it streaming.
MAX_MEMBER_BYTES = 1024**3
_STAGE_LOCK = RLock()
_WINDOWS_DEVICE = re.compile(r"^(?:CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])(?:\.|$)", re.I)
_FORBIDDEN_PATH_CHAR = re.compile(r'[\\:\x00-\x1f<>"?|*]')
_stage: TemporaryDirectory[str] | None = None
_borrowed_stage: Path | None = None
_original_urls: dict[Path, str] = {}
_open_archives: OrderedDict[tuple[Path, int, int], ZipFile] = OrderedDict()
_preparation_callbacks: ContextVar[tuple[Callable[[str], None], Callable[[], bool]] | None] = (
    ContextVar("archive_preparation_callbacks", default=None)
)


@contextlib.contextmanager
def archive_preparation_progress(
    report: Callable[[str], None], should_cancel: Callable[[], bool] = lambda: False,
) -> Iterator[None]:
    token = _preparation_callbacks.set((report, should_cancel))
    try:
        yield
    finally:
        _preparation_callbacks.reset(token)


def _archive_reader(path: Path, size: int, modified: int) -> ZipFile:
    key = (path, size, modified)
    existing = _open_archives.get(key)
    if existing is not None:
        _open_archives.move_to_end(key)
        return existing
    reader = ZipFile(_compatible_archive(path, size, modified))
    _open_archives[key] = reader
    while len(_open_archives) > 8:
        _, oldest = _open_archives.popitem(last=False)
        oldest.close()
    return reader


def _derived_archive(path: Path, size: int, modified: int) -> Path:
    key = hashlib.sha256(os.fsencode(path)).hexdigest()[:24]
    return managed_zip_dir() / ".archive-index-v1" / key / f"{size}-{modified}.zip"


def _retire_derived(directory: Path, keep: Path | None = None) -> None:
    for older in directory.glob("*.zip"):
        if older != keep:
            with contextlib.suppress(OSError):
                older.unlink()


def _publish_derived(source: Path, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    source.replace(destination)
    _retire_derived(destination.parent, keep=destination)


def _compatible_archive(path: Path, size: int, modified: int) -> Path:
    if not is_seven_zip(path):
        return path
    destination = _derived_archive(path, size, modified)
    if destination.is_file():
        return destination
    callbacks = _preparation_callbacks.get()
    should_cancel = callbacks[1] if callbacks else lambda: False
    if should_cancel():
        raise InterruptedError("Preparación del 7z cancelada.")
    if callbacks:
        callbacks[0](f"Preparando índice de caché: {path.name}…")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=destination.parent, suffix=".part", delete=False) as handle:
        temporary = Path(handle.name)
    try:
        prepare_seven_zip(
            path, temporary, safe_name=_safe_relative, max_member_bytes=MAX_MEMBER_BYTES,
            should_cancel=should_cancel,
        )
        if should_cancel():
            raise InterruptedError("Preparación del 7z cancelada.")
        actual = path.stat()
        if (actual.st_size, actual.st_mtime_ns) != (size, modified):
            raise OSError("El 7z cambió mientras se preparaba.")
        if not destination.is_file():
            _publish_derived(temporary, destination)
    finally:
        temporary.unlink(missing_ok=True)
    return destination


def install_managed_archive(temporary: Path, destination: Path, derived: Path | None = None) -> None:
    """Replace the validated original; a derived ZIP can be rebuilt if needed."""
    with _STAGE_LOCK:
        resolved = destination.resolve()
        for key in [key for key in _open_archives if key[0] == resolved]:
            _open_archives.pop(key).close()
        temporary.replace(destination)
        _index.cache_clear()
        state = destination.stat()
        index = _derived_archive(resolved, state.st_size, state.st_mtime_ns)
        with contextlib.suppress(OSError):
            if derived is None:
                _retire_derived(index.parent)
            else:
                _publish_derived(derived, index)


def _legacy_archive_dir() -> Path:
    return Path.home() / ".bde_xbrl_editor" / "taxonomy-zips"


def managed_zip_dir() -> Path:
    """Place archives beside the active directory cache, not inside it."""
    override = os.environ.get("BDE_XBRL_ZIP_CACHE_DIR")
    if override:
        return Path(override).expanduser()
    cache_root = first_existing_cache_root()
    if cache_root is not None:
        return cache_root.with_name("taxonomy-zips")
    return _legacy_archive_dir()


def _managed_archive_path(name: str) -> Path:
    path = managed_zip_dir() / name
    if not os.environ.get("BDE_XBRL_ZIP_CACHE_DIR") and not path.is_file():
        legacy = _legacy_archive_dir() / name
        if legacy.is_file():
            return legacy
    return path


def prepare_local_archives(
    local_catalog: dict[str, Path] | None,
    *,
    report: Callable[[str], None],
    should_cancel: Callable[[], bool],
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Warm missing 7z sidecars for managed files and explicit archive mappings."""
    paths = [_managed_archive_path(name) for name in PACKAGE_HOSTS]
    paths.extend(
        path.expanduser() for path in (local_catalog or {}).values()
        if path.suffix.lower() in ARCHIVE_SUFFIXES
    )
    prepared, failed, seen = [], [], set()
    with archive_preparation_progress(report, should_cancel):
        for candidate in paths:
            if should_cancel():
                break
            try:
                path = candidate.resolve()
                if path in seen or not path.is_file():
                    continue
                seen.add(path)
                while not should_cancel():
                    if _STAGE_LOCK.acquire(timeout=0.1):
                        try:
                            if should_cancel():
                                break
                            state = path.stat()
                            if is_seven_zip(path) and not _derived_archive(
                                path, state.st_size, state.st_mtime_ns
                            ).is_file():
                                _compatible_archive(path, state.st_size, state.st_mtime_ns)
                                prepared.append(path.name)
                        finally:
                            _STAGE_LOCK.release()
                        break
            except InterruptedError:
                break
            except (OSError, BadZipFile, RuntimeError) as exc:
                failed.append(f"{candidate.name}: {exc}")
    return tuple(prepared), tuple(failed)


def url_suffixes(relative: str) -> tuple[str, ...]:
    rel = unquote(relative).lstrip("/")
    if not rel or not _safe_relative(rel):
        return ()
    parts = rel.split("/")
    return (rel, "/".join([parts[0], *parts[2:]])) if len(parts) >= 3 and parts[1] == "fr" else (rel,)


def _safe_component(part: str) -> bool:
    return (
        part not in ("", ".", "..")
        and not part.endswith((".", " "))
        and not _WINDOWS_DEVICE.match(part)
        and _FORBIDDEN_PATH_CHAR.search(part) is None
    )


@lru_cache(maxsize=1024)
def _safe_directory(directory: str) -> bool:
    """Archive members often share the same deeply nested parent."""
    return all(map(_safe_component, directory.split("/")))


def _safe_relative(name: str) -> bool:
    directory, separator, leaf = name.rpartition("/")
    return _safe_component(leaf) and (not separator or _safe_directory(directory))


def safe_member(info: ZipInfo) -> bool:
    return (
        not info.is_dir()
        and _safe_relative(info.filename)
        and not stat.S_ISLNK(info.external_attr >> 16)
        and not info.flag_bits & 1
        and info.file_size <= MAX_MEMBER_BYTES
    )


@lru_cache(maxsize=24)
def _index(path: Path, size: int, modified: int) -> tuple[dict[str, ZipInfo], str | None]:
    with _STAGE_LOCK:
        archive = _archive_reader(path, size, modified)
        members: dict[str, ZipInfo] = {}
        for info in archive.infolist():
            if safe_member(info):
                if info.filename in members:
                    raise BadZipFile(f"Entrada duplicada: {info.filename}")
                members[info.filename] = info
        roots = {n.split("/", 1)[0] for n in members if "/" in n}
        return members, next(iter(roots)) if len(roots) == 1 else None


def use_parent_archive_stage(directory: Path) -> None:
    """Let a spawned worker materialise members without owning their cleanup."""
    global _borrowed_stage
    _borrowed_stage = directory.resolve()


def _stage_root() -> Path:
    global _stage
    with _STAGE_LOCK:
        if _borrowed_stage is not None:
            return _borrowed_stage
        if _stage is None:
            _stage = TemporaryDirectory(prefix="bde-xbrl-zip-")
        return Path(_stage.name).resolve()


def is_staged(path: Path) -> bool:
    root = current_stage_directory()
    return root is not None and path.is_relative_to(root)


def staged_url(path: Path) -> str | None:
    root = current_stage_directory()
    if root is None or not path.is_relative_to(root):
        return None
    parts = path.relative_to(root).parts
    if len(parts) < 4:
        return None
    return "https://" + quote("/".join(parts[2:]), safe="/")


def staged_entry_url(path: Path) -> str | None:
    resolved = path.resolve()
    return _original_urls.get(resolved) or staged_url(resolved)


def zip_cache_revision(local_catalog: dict[str, Path] | None) -> str:
    paths = [root.expanduser() for root in (local_catalog or {}).values() if root.suffix.lower() in ARCHIVE_SUFFIXES]
    paths.extend(_managed_archive_path(name) for name in PACKAGE_HOSTS)
    stamps = []
    for path in paths:
        try:
            state = path.stat()
        except OSError:
            continue
        stamps.append((str(path.resolve()), state.st_size, state.st_mtime_ns))
    return hashlib.sha256(repr(stamps).encode()).hexdigest()[:20]


def expected_package_schema(package: str, member: ZipInfo) -> bool:
    return expected_schema_path(package, member.filename)


def expected_schema_path(package: str, filename: str) -> bool:
    if not filename.lower().endswith(".xsd"):
        return False
    parts = filename.split("/")
    if any(host in parts[:-1] for host in PACKAGE_HOSTS[package]):
        return True
    anchors = {"es-bde.zip": {"es"}, "es-bde-aux.zip": {"eu", "fr"}, "eu-eurofiling.zip": {"eu", "xbrl"}}
    return any(part in anchors[package] for part in parts[:3])


def _official_variants(archive: Path, rel: str, members: dict[str, ZipInfo], wrapper: str | None) -> list[str]:
    aliases = PACKAGE_HOSTS[archive.name]
    dirs = (archive.stem, *aliases)
    names = [f"{h}/{rel}" for h in aliases]
    names.extend(f"{archive.stem}/{name}" for name in tuple(names))
    names.extend([rel, *(f"{d}/{rel}" for d in dirs)])
    # Regulators can wrap the URI tree in a versioned top-level directory.
    if wrapper and not any(n in members for n in names):
        names.extend(f"{wrapper}/{name}" for name in tuple(names))
    return list(dict.fromkeys(names))


def _zip_path(archive: Path, host: str, full_rel: str, relative: str, *, official: bool) -> Path | None:
    try:
        archive_path = archive.resolve()
        version = archive_path.stat()
        members, wrapper = _index(archive_path, version.st_size, version.st_mtime_ns)
    except (OSError, BadZipFile):
        return None
    names = _official_variants(archive, relative, members, wrapper) if official else [relative, f"{host}/{full_rel}"]
    if not official and wrapper:
        names.extend([f"{wrapper}/{relative}", f"{wrapper}/{host}/{full_rel}"])
    member = next((members[n] for n in names if n in members), None)
    if member is None:
        return None
    revision = f"{archive_path}:{version.st_size}:{version.st_mtime_ns}"
    # One tree per archive revision, with the original host/path hierarchy.
    generation = hashlib.sha256(revision.encode()).hexdigest()[:20]
    target = _stage_root() / generation / "cache" / host / full_rel
    if target.is_file():
        return target
    with _STAGE_LOCK:
        if target.is_file():
            return target
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary: Path | None = None
        try:
            actual = archive.stat()
            if (actual.st_size, actual.st_mtime_ns) != (version.st_size, version.st_mtime_ns):
                raise OSError("La versión del ZIP cambió durante la lectura; vuelve a abrir la taxonomía.")
            source = _archive_reader(archive_path, version.st_size, version.st_mtime_ns)
            token = hashlib.sha256(f"{revision}:{member.filename}:{full_rel}".encode()).hexdigest()[:16]
            with source.open(member) as src, NamedTemporaryFile(
                dir=target.parent, prefix=f".{token}-", delete=False
            ) as out:
                temporary = Path(out.name)
                shutil.copyfileobj(src, out, length=1024**2)
            # The editor and another loader process may materialise the same
            # immutable member. Either completed copy is safe to reuse.
            if not target.is_file():
                try:
                    temporary.replace(target)
                except PermissionError:
                    if not target.is_file():
                        raise
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
    return target


def _mapping_relative(url: str, prefix: str) -> str | None:
    address, mapping = urlsplit(url), urlsplit(prefix)
    if address.hostname != mapping.hostname or address.port != mapping.port:
        return None
    schemes = {address.scheme, mapping.scheme}
    if len(schemes) != 1 and not schemes <= {"http", "https"}:
        return None
    base = mapping.path.rstrip("/")
    if base and not address.path.startswith(base + "/"):
        return None
    return address.path[len(base):].lstrip("/")


def _safe_folder_file(root: Path, rel: str) -> Path | None:
    root = root.expanduser().resolve()
    for suffix in url_suffixes(rel):
        match = (root / suffix).resolve()
        if match.is_relative_to(root) and match.is_file():
            return match
    return None


_resolution_observer = ContextVar("archive_resolution_observer", default=None)


@contextmanager
def observe_catalog_resolution(observer):
    """Record the exact local catalog decisions made by the current loader."""
    token = _resolution_observer.set(observer)
    try:
        yield
    finally:
        _resolution_observer.reset(token)


def current_stage_directory(*, create: bool = False) -> Path | None:
    if create:
        return _stage_root()
    if _borrowed_stage is not None:
        return _borrowed_stage
    return Path(_stage.name).resolve() if _stage is not None else None


def resolve_mapped_url(
    url: str, local_catalog: dict[str, Path] | None = None, cache_roots: tuple[Path, ...] = (),
    *, use_zip: bool = False,
) -> Path | None:
    result = _resolve_mapped_url(url, local_catalog, cache_roots, use_zip=use_zip)
    if (observe := _resolution_observer.get()) is not None:
        observe(url, local_catalog, cache_roots, use_zip, result)
    return result


def _resolve_mapped_url(
    url: str, local_catalog: dict[str, Path] | None = None, cache_roots: tuple[Path, ...] = (),
    *, use_zip: bool = False,
) -> Path | None:
    """Resolve explicit folder/archive mappings, then managed archives, then mirrors."""
    try:
        parsed = urlsplit(url)
        host = parsed.hostname or ""
        if parsed.scheme not in ("http", "https", "ftp") or not re.fullmatch(r"[a-z0-9.-]+", host):
            return None
        if host in (".", "..") or parsed.username or parsed.password:
            return None
        for prefix, root in (local_catalog or {}).items():
            rel = _mapping_relative(url, prefix)
            if not rel:
                continue
            root = root.expanduser()
            if root.suffix.lower() in ARCHIVE_SUFFIXES and not root.is_dir():
                if not use_zip:
                    continue
                full_paths = url_suffixes(parsed.path)
                if not full_paths:
                    continue
                for i, suffix in enumerate(url_suffixes(rel)):
                    full = full_paths[min(i, len(full_paths) - 1)]
                    hit = _zip_path(root, host, full, suffix, official=False)
                    if hit is not None:
                        _original_urls.setdefault(hit, url)
                        return hit
            else:
                hit = _safe_folder_file(root, rel)
                if hit is not None:
                    return hit
        for package, hosts in (PACKAGE_HOSTS.items() if use_zip else ()):
            if host in hosts:
                for rel in url_suffixes(parsed.path):
                    hit = _zip_path(_managed_archive_path(package), host, rel, rel, official=True)
                    if hit is not None:
                        _original_urls.setdefault(hit, url)
                        return hit
        for root in cache_roots:
            if not is_staged(root):
                hit = _safe_folder_file(root / host, parsed.path)
                if hit is not None:
                    return hit
    except (UnicodeError, ValueError):
        return None
    return None


def relative_archive_url(
    target: Path, cache_root: Path | None, local_catalog: dict[str, Path] | None = None,
) -> str | None:
    url = staged_url(target)
    if url is not None:
        return url
    if cache_root is not None and not is_staged(cache_root) and target.is_relative_to(cache_root):
        parts = target.relative_to(cache_root).parts
        if len(parts) >= 2 and "." in parts[0]:
            return "https://" + quote(PurePosixPath(*parts).as_posix(), safe="/")
    for prefix, root in (local_catalog or {}).items():
        root = root.expanduser().resolve()
        if root.is_dir() and target.is_relative_to(root):
            return prefix.rstrip("/") + "/" + quote(target.relative_to(root).as_posix(), safe="/")
    return None


def archive_glob(
    directory_url: str, pattern: str, local_catalog: dict[str, Path] | None = None,
    cache_roots: tuple[Path, ...] = (),
) -> list[Path]:
    """Resolve a small set of implicit DTS companions, never unpack whole directories."""
    parsed = urlsplit(directory_url)
    host = parsed.hostname or ""
    directory = directory_url.rstrip("/") + "/"
    sources = []
    for prefix, root in (local_catalog or {}).items():
        if root.suffix.lower() in ARCHIVE_SUFFIXES and not root.is_dir():
            rel = _mapping_relative(directory, prefix)
            if rel is not None:
                sources.append((root.expanduser(), rel, False))
    sources.extend((_managed_archive_path(n), parsed.path, True) for n, hosts in PACKAGE_HOSTS.items() if host in hosts)
    names: set[str] = set()
    for archive, relative, official in sources:
        rels = url_suffixes(relative.rstrip("/")) if relative.strip("/") else ("",)
        full_paths = url_suffixes(parsed.path.rstrip("/")) if parsed.path.strip("/") else ("",)
        try:
            state = archive.resolve().stat()
            members, wrapper = _index(archive.resolve(), state.st_size, state.st_mtime_ns)
        except (OSError, BadZipFile):
            continue
        def join(*parts: str) -> str:
            return "/".join(part for part in parts if part)
        parents = set(rels)
        if official:
            for rel in rels:
                for alias in PACKAGE_HOSTS[archive.name]:
                    parents.update((join(alias, rel), join(archive.stem, alias, rel)))
                parents.add(join(archive.stem, rel))
        else:
            parents.update(join(host, rel) for rel in full_paths)
        if wrapper:
            parents.update(join(wrapper, parent) for parent in tuple(parents))
        for member in members:
            parent, _, name = member.rpartition("/")
            if parent in parents and fnmatchcase(name, pattern):
                names.add(name)
    return [
        hit for name in sorted(names)
        if (hit := resolve_mapped_url(directory + quote(name), local_catalog, cache_roots, use_zip=True))
        is not None
    ]
