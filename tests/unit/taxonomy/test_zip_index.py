"""Parity of the compact index with standard ZIP reads and cache resolution."""

from __future__ import annotations

import stat
import zipfile
from zipfile import ZIP_DEFLATED, ZIP_STORED, BadZipFile, ZipFile, ZipInfo

import pytest

from bde_xbrl_editor import paths
from bde_xbrl_editor.taxonomy import zip_index
from bde_xbrl_editor.taxonomy.discovery import discover_dts
from bde_xbrl_editor.taxonomy.settings import LoaderSettings
from bde_xbrl_editor.taxonomy.zip_cache import (
    archive_glob,
    install_managed_archive,
    resolve_mapped_url,
)
from bde_xbrl_editor.taxonomy.zip_index import IndexedArchive


@pytest.fixture(autouse=True)
def compact_small_fixtures(monkeypatch):
    monkeypatch.setattr(zip_index, "_MIN_ENTRIES", 1)


@pytest.mark.parametrize("compression", [ZIP_STORED, ZIP_DEFLATED])
def test_compact_lookup_matches_zipfile_with_zip64_count(tmp_path, monkeypatch, compression):
    path = tmp_path / "package.zip"
    with monkeypatch.context() as patch:
        patch.setattr(zipfile, "ZIP_FILECOUNT_LIMIT", 2)
        with ZipFile(path, "w", compression) as out:
            out.comment = b"taxonomy"
            out.writestr("pkg/rules/entry.xml", b"")
            out.writestr("pkg/es/", b"")
            out.writestr("pkg/es/entrada-ñ.xsd", b"second")
            out.writestr("pkg/es/entry.xml", b"last")
    with IndexedArchive(path) as indexed, ZipFile(path) as original:
        assert indexed._records
        assert indexed.comment == original.comment
        assert indexed.wrapper == "pkg"
        assert set(indexed.names_in("pkg/es")) == {"entrada-ñ.xsd", "entry.xml"}
        assert indexed.lookup("pkg/missing/entry.xml") is None
        for expected in original.infolist():
            if expected.is_dir():
                assert indexed.lookup(expected.filename) is None
                continue
            info = indexed.lookup(expected.filename)
            assert info.header_offset == expected.header_offset
            assert info._end_offset == expected._end_offset
            assert info.CRC == expected.CRC
            assert indexed.read(info) == original.read(expected)
        assert indexed.lookup("pkg/es/entry.xml") is not indexed.lookup("pkg/es/entry.xml")


def test_general_reader_fallback_keeps_only_safe_members(tmp_path):
    path = tmp_path / "package.zip"
    with ZipFile(path, "w") as out:
        out.writestr("pkg/one.xsd", "one")
        extra = ZipInfo("pkg/two.xsd")
        extra.comment = b"switch to standard reader after a compact record"
        out.writestr(extra, "two")
        out.writestr("../outside", "ignored")
        link = ZipInfo("pkg/link")
        link.external_attr = stat.S_IFLNK << 16
        out.writestr(link, "one.xsd")
    with IndexedArchive(path) as indexed:
        assert not indexed._records
        assert set(indexed.names_in("pkg")) == {"one.xsd", "two.xsd"}
        assert indexed.read(indexed.lookup("pkg/one.xsd")) == b"one"
        assert indexed.lookup("../outside") is None
        assert indexed.lookup("pkg/link") is None


def test_duplicate_is_rejected_and_compact_stream_checks_crc(tmp_path):
    path = tmp_path / "package.zip"
    with ZipFile(path, "w") as out:
        out.writestr("entry.xsd", "first")
        with pytest.warns(UserWarning, match="Duplicate name"):
            out.writestr("entry.xsd", "second")
    with pytest.raises(BadZipFile, match="duplicada"):
        IndexedArchive(path)
    with ZipFile(path, "w", ZIP_STORED) as out:
        out.writestr("entry.xsd", "original")
    path.write_bytes(path.read_bytes().replace(b"original", b"modified"))
    with IndexedArchive(path) as indexed:
        assert indexed._records
        with pytest.raises(BadZipFile, match="CRC"):
            indexed.read(indexed.lookup("entry.xsd"))


def test_glob_and_replacement_use_current_directory_only(tmp_path, monkeypatch):
    monkeypatch.setenv("BDE_XBRL_ZIP_CACHE_DIR", str(tmp_path))
    path = tmp_path / "es-bde.zip"
    base = "https://www.bde.es/es/fr/xbrl/tab/"
    for name in ("first", "replacement"):
        incoming = tmp_path / "incoming"
        with ZipFile(incoming, "w", ZIP_DEFLATED) as out:
            out.writestr(f"edition/www.bde.es/es/fr/xbrl/tab/{name}-pre.xml", name)
            out.writestr("edition/www.bde.es/es/fr/xbrl/tab/sub/other-pre.xml", "unrelated")
        install_managed_archive(incoming, path)
        assert [p.read_text() for p in archive_glob(base, "*pre.xml")] == [name]
    assert resolve_mapped_url(base + "first-pre.xml", use_zip=True) is None


def test_archive_mirrors_are_resolved_once_per_discovery(tmp_path, monkeypatch):
    lookups = []

    def mirrors():
        lookups.append(True)
        yield tmp_path / "cache"

    path = tmp_path / "bundle.zip"
    with ZipFile(path, "w") as out:
        out.writestr(
            "tax.xsd",
            '<xs:schema xmlns:xs="http://www.w3.org/2001/XMLSchema">'
            '<xs:include schemaLocation="a.xsd"/><xs:include schemaLocation="b.xsd"/>'
            "</xs:schema>",
        )
        for name in ("a.xsd", "b.xsd"):
            out.writestr(name, '<xs:schema xmlns:xs="http://www.w3.org/2001/XMLSchema"/>')
    catalog = {"https://example.test/": path}
    settings = LoaderSettings(cache_mode="zip", local_catalog=catalog)
    entry = resolve_mapped_url("https://example.test/tax.xsd", catalog, use_zip=True)
    monkeypatch.setattr(paths, "_candidate_cache_roots", mirrors)
    for count in (1, 2):
        schemas, *_ = discover_dts(entry, settings)
        assert {p.name for p in schemas} == {"tax.xsd", "a.xsd", "b.xsd"}
        assert len(lookups) == count
    assert tuple(paths.iter_existing_cache_roots()) == ()
    assert len(lookups) == 3
