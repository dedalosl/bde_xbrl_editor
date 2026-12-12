"""Directory lookup for the large, uniform ZIPs produced by the 7z converter."""

from __future__ import annotations

import re
import stat
import zipfile
from collections.abc import Iterator
from functools import lru_cache
from pathlib import Path
from struct import Struct
from zipfile import BadZipFile, ZipFile, ZipInfo

# The official BdE bundle includes a ~670 MiB assertions XML; copy it streaming.
MAX_MEMBER_BYTES = 1024**3
_WINDOWS_DEVICE = re.compile(r"^(?:CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])(?:\.|$)", re.I)
_FORBIDDEN_PATH_CHAR = re.compile(r'[\\:\x00-\x1f<>"?|*]')

# ZIP central directory file header (APPNOTE 4.3.12). Keep the original bytes
# and one offset per name instead of hundreds of thousands of ZipInfo objects.
# Only read the fields needed for indexing. ZipFile.open handles extraction.
_HEADER = Struct("<4s2x3H8x2I4H2x2I")
_SIZES = Struct("<3I")  # CRC, compressed and uncompressed lengths at byte 16
_OFFSET = Struct("<I")
_MIN_ENTRIES = 4096
_MAX_DIRECTORY_BYTES = 128 * 1024**2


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


class IndexedArchive(ZipFile):
    """Read-only reader for taxonomy members, accessed via lookup and names_in."""

    def __init__(self, path: Path) -> None:
        self._records = b""
        self._folders: dict[str, dict[str, int | ZipInfo]] = {}
        super().__init__(path, "r")
        try:
            if not self._records:
                for info in self.infolist():
                    if safe_member(info):
                        self._add(info.filename, info)
            roots = {folder.partition("/")[0] for folder in self._folders if folder}
            self.wrapper = next(iter(roots)) if len(roots) == 1 else None
        except Exception:
            self.close()
            raise

    def _add(self, name: str, record: int | ZipInfo) -> None:
        parent, _, leaf = name.rpartition("/")
        entries = self._folders.setdefault(parent, {})
        if leaf in entries:
            raise BadZipFile(f"Entrada duplicada: {name}")
        entries[leaf] = record

    def _RealGetContents(self, *args, **kwargs) -> None:
        # CPython's ZipFile constructor calls this hook before it creates any
        # ZipInfo. Delegate all other layouts and unsupported runtimes to it.
        try:
            if not args and not kwargs and self._read_compact_directory():
                return
        except (AttributeError, UnicodeError, IndexError):
            pass
        self._folders.clear()
        super()._RealGetContents(*args, **kwargs)

    def _read_compact_directory(self) -> bool:
        end = zipfile._EndRecData(self.fp)
        if not end or not hasattr(ZipInfo, "_end_offset"):
            return False
        count = end[zipfile._ECD_ENTRIES_TOTAL]
        size = end[zipfile._ECD_SIZE]
        start = end[zipfile._ECD_OFFSET]
        if (
            count < _MIN_ENTRIES
            or size > _MAX_DIRECTORY_BYTES
            or end[zipfile._ECD_DISK_NUMBER]
            or end[zipfile._ECD_DISK_START]
            or end[zipfile._ECD_ENTRIES_THIS_DISK] != count
        ):
            return False
        # ZIP64 is common for the entry count. Individual ZIP64 records, split
        # archives and prepended data use the general-purpose reader.
        # CPython patch releases disagree on whether _ECD_LOCATION points
        # at the classic or ZIP64 end record. Count fixed trailers from EOF.
        self._comment = end[zipfile._ECD_COMMENT]
        boundary = self.fp.seek(0, 2) - zipfile.sizeEndCentDir - len(self._comment)
        if end[zipfile._ECD_SIGNATURE] == zipfile.stringEndArchive64:
            boundary -= zipfile.sizeEndCentDir64 + zipfile.sizeEndCentDir64Locator
        if start + size != boundary:
            return False
        self.fp.seek(start)
        data = self.fp.read(size)
        if len(data) != size:
            return False
        pos = 0
        previous = -1
        for _ in range(count):
            if pos + _HEADER.size > size:
                return False
            (
                signature,
                version,
                flags,
                method,
                packed,
                length,
                name_len,
                extra,
                comment,
                disk,
                attributes,
                offset,
            ) = _HEADER.unpack_from(data, pos)
            name_start = pos + _HEADER.size
            next_pos = name_start + name_len
            if (
                signature != b"PK\x01\x02"
                or version > 20
                or flags not in (0, 0x800)
                or method not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
                or extra
                or comment
                or disk
                or next_pos > size
                or not previous < offset < start
                or packed == 0xFFFFFFFF
                or length > MAX_MEMBER_BYTES
                or stat.S_ISLNK(attributes >> 16)
            ):
                return False
            name = data[name_start:next_pos].decode("utf-8" if flags else "ascii")
            if not name.endswith("/"):
                if not _safe_relative(name):
                    return False
                self._add(name, pos)
            previous = offset
            pos = next_pos
        if pos != size:
            return False
        self._records = data
        self.start_dir = start
        return True

    def names_in(self, parent: str) -> Iterator[str]:
        return iter(self._folders.get(parent, ()))

    def lookup(self, name: str) -> ZipInfo | None:
        if name.startswith("/"):
            return None
        parent, _, leaf = name.rpartition("/")
        record = self._folders.get(parent, {}).get(leaf)
        if record is None or isinstance(record, ZipInfo):
            return record
        fields = _HEADER.unpack_from(self._records, record)
        info = ZipInfo(name)
        info.flag_bits, info.compress_type = fields[2:4]
        info.CRC, info.compress_size, info.file_size = _SIZES.unpack_from(self._records, record + 16)
        info.external_attr, info.header_offset = fields[-2:]
        # Supply the same overlap bound as ZipFile. Its open() still checks
        # the local header and its stream verifies the CRC through EOF.
        following = record + _HEADER.size + fields[6]
        info._end_offset = (
            self.start_dir
            if following == len(self._records)
            else _OFFSET.unpack_from(self._records, following + _HEADER.size - _OFFSET.size)[0]
        )
        return info if safe_member(info) else None
