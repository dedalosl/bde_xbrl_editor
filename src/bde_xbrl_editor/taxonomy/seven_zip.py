"""Stream 7z members into a seekable compressed cache, without unpacking a tree."""
from __future__ import annotations

import zlib
from collections.abc import Callable
from lzma import LZMAError
from pathlib import Path
from struct import error as StructError
from zipfile import ZIP_DEFLATED, BadZipFile, ZipFile

from py7zr import SevenZipFile
from py7zr.exceptions import ArchiveError, PasswordRequired
from py7zr.io import Py7zIO, WriterFactory

SEVEN_ZIP_MAGIC = b"7z\xbc\xaf\x27\x1c"
MAX_MEMBERS = 500_000
MAX_EXPANDED_BYTES = 48 * 1024**3


def is_seven_zip(path: Path) -> bool:
    with path.open("rb") as source:
        return source.read(len(SEVEN_ZIP_MAGIC)) == SEVEN_ZIP_MAGIC


class _ZipSink(Py7zIO):
    def __init__(self, stream, expected_size: int, should_cancel: Callable[[], bool]):
        self.stream = stream
        self.expected_size = expected_size
        self.should_cancel = should_cancel
        self.written = 0

    def write(self, data: bytes | bytearray) -> int:
        if self.should_cancel():
            raise InterruptedError("Preparación del 7z cancelada.")
        if self.written + len(data) > self.expected_size:
            raise BadZipFile("Una entrada 7z supera su tamaño declarado.")
        count = self.stream.write(data)
        self.written += count
        return count

    def read(self, size: int | None = None) -> bytes:
        raise OSError("La salida ZIP es de solo escritura.")

    def seekable(self) -> bool:
        return False

    def seek(self, offset: int, whence: int = 0) -> int:
        raise OSError("La salida ZIP no admite posicionamiento.")

    def flush(self) -> None:
        pass

    def size(self) -> int:
        return self.written

    def close(self) -> None:
        self.stream.close()


class _ZipFactory(WriterFactory):
    def __init__(self, output: ZipFile, remaining: dict[str, int], should_cancel: Callable[[], bool]):
        self.output = output
        self.remaining = remaining
        self.should_cancel = should_cancel
        self.sink: _ZipSink | None = None

    def create(self, filename: str) -> Py7zIO:
        if self.should_cancel():
            raise InterruptedError("Preparación del 7z cancelada.")
        # py7zr supplies platform-native separators.
        name = Path(filename).as_posix()
        if name not in self.remaining:
            raise BadZipFile("Entrada 7z inesperada o duplicada.")
        self.check_previous()
        self.sink = _ZipSink(self.output.open(name, "w"), self.remaining.pop(name), self.should_cancel)
        return self.sink

    def check_previous(self) -> None:
        if self.sink is not None and self.sink.written != self.sink.expected_size:
            raise BadZipFile("Una entrada 7z está incompleta.")

    def close(self) -> None:
        if self.sink is not None:
            self.sink.close()


def prepare_seven_zip(
    source: Path,
    destination: Path,
    *,
    safe_name: Callable[[str], bool],
    max_member_bytes: int,
    expected_schema: Callable[[str], bool] | None = None,
    should_cancel: Callable[[], bool] = lambda: False,
) -> None:
    """Read the real archive once; 7z solid blocks need not be decoded per XSD."""
    try:
        # Passing an open stream keeps writer callbacks serial even for archives
        # with multiple independent compression blocks.
        with source.open("rb") as raw, SevenZipFile(raw) as archive:
            if archive.needs_password() or len(archive.files) > MAX_MEMBERS:
                raise BadZipFile("7z cifrado o con demasiadas entradas.")
            files: dict[str, int] = {}
            total = 0
            for member in archive.list():
                if should_cancel():
                    raise InterruptedError("Preparación del 7z cancelada.")
                if not safe_name(member.filename.rstrip("/") if member.is_directory else member.filename):
                    raise BadZipFile("El 7z contiene una ruta no válida.")
                if member.is_directory:
                    continue
                if (not member.is_file or member.filename in files
                        or not 0 <= member.uncompressed <= max_member_bytes):
                    raise BadZipFile("El 7z contiene una entrada no compatible.")
                total += member.uncompressed
                if total > MAX_EXPANDED_BYTES:
                    raise BadZipFile("El contenido del 7z supera el tamaño permitido.")
                files[member.filename] = member.uncompressed
            if not files or (expected_schema is not None and not any(map(expected_schema, files))):
                raise BadZipFile("El 7z no tiene una estructura de taxonomías compatible.")
            with ZipFile(destination, "w", compression=ZIP_DEFLATED, compresslevel=3) as output:
                factory = _ZipFactory(output, files, should_cancel)
                try:
                    archive.extractall(factory=factory)
                    factory.check_previous()
                    if factory.remaining:
                        raise BadZipFile("El 7z no devolvió todas las entradas esperadas.")
                finally:
                    factory.close()
    except (ArchiveError, PasswordRequired, EOFError, LZMAError, StructError, ValueError, zlib.error) as exc:
        raise BadZipFile(f"No se pudo leer el 7z: {exc}") from exc
