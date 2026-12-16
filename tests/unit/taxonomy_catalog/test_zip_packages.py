from __future__ import annotations

import io
from pathlib import Path
from unittest.mock import patch
from zipfile import ZIP_DEFLATED, ZipFile

import pytest
from py7zr import SevenZipFile

from bde_xbrl_editor.taxonomy.discovery import discover_dts
from bde_xbrl_editor.taxonomy.settings import LoaderSettings
from bde_xbrl_editor.taxonomy.zip_cache import (
    _safe_relative,
    is_staged,
    managed_zip_dir,
    prepare_local_archives,
    resolve_mapped_url,
)
from bde_xbrl_editor.taxonomy_catalog.models import CatalogMetadata, ModuleFile, TaxonomyCatalogData
from bde_xbrl_editor.taxonomy_catalog.package_sync import (
    package_name,
    sync_changed_packages,
    sync_missing_packages,
)
from bde_xbrl_editor.taxonomy_catalog.resolve import resolve_entry_point_path

NS = "http://www.w3.org/2001/XMLSchema"
URL = "https://www.bde.es/es/fr/documentacion/taxonomias/es-bde/es-bde.zip"
ENTRY = "https://www.bde.es/es/fr/xbrl/main/tax.xsd"


def _archive(files: dict[str, str]) -> bytes:
    stream = io.BytesIO()
    with ZipFile(stream, "w", ZIP_DEFLATED) as z:
        for name, value in files.items():
            z.writestr(name, value)
    return stream.getvalue()


def _seven_zip(files: dict[str, str]) -> bytes:
    stream = io.BytesIO()
    with SevenZipFile(stream, "w") as archive:
        for name, value in files.items():
            archive.writestr(value, name)
    return stream.getvalue()


def _data(etag: str) -> TaxonomyCatalogData:
    return TaxonomyCatalogData(CatalogMetadata("2026-12-03", 0), (), taxonomy_related_links=(
        ModuleFile(label="Taxonomías del Banco de España", url=URL, etag=etag),
    ))


class _Response(io.BytesIO):
    @property
    def headers(self) -> dict[str, str]:
        return {"Content-Length": str(len(self.getbuffer()))}


def test_bootstrap_installs_only_missing_official_archives(tmp_path: Path, monkeypatch) -> None:
    cache = tmp_path / "cache"
    cache.mkdir()
    (cache / "keep.txt").write_text("folder cache")
    monkeypatch.setenv("BDE_XBRL_CACHE_DIR", str(cache))
    monkeypatch.delenv("BDE_XBRL_ZIP_CACHE_DIR", raising=False)
    directory = tmp_path / "taxonomy-zips"
    directory.mkdir()
    (directory / "es-bde.zip").write_bytes(b"already installed")
    (directory / "www.eurofiling.info.zip").write_bytes(b"manual archive")
    aux = _seven_zip({"eu/fr/tax.xsd": "<aux/>"})
    euro = _archive({"xbrl/tax.xsd": "<euro/>"})
    with patch("bde_xbrl_editor.taxonomy_catalog.package_sync.build_opener") as opener:
        opener.return_value.open.side_effect = [_Response(aux), _Response(euro)]
        result = sync_missing_packages()
        assert result.installed == ("es-bde-aux.zip", "eu-eurofiling.zip")
        assert not result.failed
        assert [c.args[0].full_url for c in opener.return_value.open.call_args_list] == [
            "https://www.bde.es/es/fr/documentacion/taxonomias/es-bde-aux/es-bde-aux.zip",
            "https://www.bde.es/es/fr/documentacion/taxonomias/eu-eurofiling/eu-eurofiling.zip",
        ]
        assert not sync_missing_packages().installed
        assert opener.return_value.open.call_count == 2

    assert (directory / "es-bde.zip").read_bytes() == b"already installed"
    assert (directory / "es-bde-aux.zip").read_bytes() == aux
    assert (directory / "eu-eurofiling.zip").read_bytes() == euro
    assert (directory / "www.eurofiling.info.zip").read_bytes() == b"manual archive"
    assert (cache / "keep.txt").read_text() == "folder cache"


def test_bootstrap_leaves_failed_archive_uninstalled_and_retries(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("BDE_XBRL_ZIP_CACHE_DIR", str(tmp_path))
    fixtures = [
        _archive({"www.bde.es/es/tax.xsd": "<bde/>"}),
        _archive({"eu/fr/tax.xsd": "<aux/>"}),
        _archive({"xbrl/tax.xsd": "<euro/>"}),
    ]
    with patch("bde_xbrl_editor.taxonomy_catalog.package_sync.build_opener") as opener:
        opener.return_value.open.side_effect = [
            _Response(fixtures[0]), _Response(b"not an archive"), _Response(fixtures[2]),
            _Response(fixtures[1]),
        ]
        result = sync_missing_packages()
        assert result.installed == ("es-bde.zip", "eu-eurofiling.zip")
        assert len(result.failed) == 1 and result.failed[0].startswith("es-bde-aux.zip:")
        assert not (tmp_path / "es-bde-aux.zip").exists()
        assert not list(tmp_path.glob("*.part"))
        assert sync_missing_packages(should_cancel=lambda: True).installed == ()
        assert sync_missing_packages().installed == ("es-bde-aux.zip",)
        assert not sync_missing_packages().failed
        assert opener.return_value.open.call_count == 4


def test_first_download_reports_and_reuses_prepared_7z(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("BDE_XBRL_ZIP_CACHE_DIR", str(tmp_path))
    (tmp_path / "es-bde-aux.zip").touch()
    (tmp_path / "eu-eurofiling.zip").touch()
    contents = _seven_zip({"www.bde.es/es/fr/xbrl/main/tax.xsd": "<first/>"})
    messages = []
    with patch("bde_xbrl_editor.taxonomy_catalog.package_sync.build_opener") as opener:
        opener.return_value.open.return_value = _Response(contents)
        assert sync_missing_packages(report=messages.append).installed == ("es-bde.zip",)
    assert messages == [
        "Descargando del BdE: es-bde.zip…", "Preparando índice de caché: es-bde.zip…",
    ]
    assert len(list((tmp_path / ".archive-index-v1").rglob("*.zip"))) == 1
    with patch("bde_xbrl_editor.taxonomy.zip_cache.prepare_seven_zip") as prepare:
        assert prepare_local_archives(None, report=messages.append, should_cancel=lambda: False) == ((), ())
        assert resolve_entry_point_path(ENTRY, use_zip=True).read_text() == "<first/>"
        prepare.assert_not_called()


def test_prepare_7z_already_on_disk(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("BDE_XBRL_ZIP_CACHE_DIR", str(tmp_path))
    local = tmp_path / "mapped.7z"
    local.write_bytes(_seven_zip({"schema.xsd": "<schema/>"}))
    mappings = {"http://test.example/": local}
    messages = []
    assert prepare_local_archives(
        mappings, report=messages.append, should_cancel=lambda: False,
    ) == (("mapped.7z",), ())
    assert messages == ["Preparando índice de caché: mapped.7z…"]
    assert prepare_local_archives(
        mappings, report=messages.append, should_cancel=lambda: False,
    ) == ((), ())
    assert len(messages) == 1


def test_sync_retry_and_keep_previous_archive(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("BDE_XBRL_ZIP_CACHE_DIR", str(tmp_path))
    first = _archive({"es-bde/www.bde.es/es/xbrl/main/tax.xsd": "<original/>"})
    second = _archive({"es-bde/www.bde.es/es/xbrl/main/tax.xsd": "<updated/>"})
    with patch("bde_xbrl_editor.taxonomy_catalog.package_sync.build_opener") as opener:
        opener.return_value.open.side_effect = lambda *a, **k: _Response(first)
        assert not sync_changed_packages(None, _data("a")).installed
        assert sync_changed_packages(_data("old"), _data("a")).installed == ("es-bde.zip",)
        opener.return_value.open.side_effect = lambda *a, **k: _Response(b"not a zip")
        assert sync_changed_packages(_data("a"), _data("b")).failed
        assert (tmp_path / "es-bde.zip").read_bytes() == first
        staged = resolve_entry_point_path(ENTRY, use_zip=True)
        assert staged is not None and staged.read_text() == "<original/>"
        opener.return_value.open.side_effect = lambda *a, **k: _Response(second)
        assert sync_changed_packages(_data("b"), _data("b")).installed == ("es-bde.zip",)
        updated = resolve_entry_point_path(ENTRY, use_zip=True)
        assert updated is not None and updated.read_text() == "<updated/>"
        assert staged.read_text() == "<original/>"
        assert not sync_changed_packages(_data("a"), _data("b")).installed
        assert opener.return_value.open.call_count == 3
    assert not list(tmp_path.glob("*.part"))
    assert not list(tmp_path.glob("*.pending"))


def test_reject_unsafe_paths_and_non_official_packages(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("BDE_XBRL_ZIP_CACHE_DIR", str(tmp_path))
    assert package_name(URL.replace("www.bde.es", "example.com")) is None
    assert package_name(URL.replace("https:", "http:")) is None
    assert package_name(URL.replace("www.bde.es", "www.bde.es@example.com")) is None
    bad = _archive({"../../escape.xsd": "<schema/>", "some/tax.xsd": "<schema/>"})
    with patch("bde_xbrl_editor.taxonomy_catalog.package_sync.build_opener") as opener:
        opener.return_value.open.side_effect = lambda *a, **k: _Response(bad)
        assert sync_changed_packages(_data("a"), _data("b")).failed
        assert not (tmp_path / "es-bde.zip").exists()
    assert resolve_mapped_url("https://www.bde.es/es/%2E%2E/escape.xsd") is None


def test_archive_path_filter_preserves_filename_and_component_checks() -> None:
    for character in '\\:<>"?|*' + "".join(map(chr, range(32))):
        assert not _safe_relative(f"es/tax{character}onomy/entry.xsd")
    for path in ("/es/tax.xsd", "es//tax.xsd", "es/../tax.xsd", "es/./tax.xsd",
                 "es/ver. /tax.xsd", "es/ver./tax.xsd", "es/LPT1.xml"):
        assert not _safe_relative(path)
    assert _safe_relative("es/taxonomía 2026/entrada.xsd")


@pytest.mark.parametrize("suffix", [".zip", ".7z"])
def test_cross_archive_import_and_relative_include(tmp_path: Path, monkeypatch, suffix: str) -> None:
    monkeypatch.setenv("BDE_XBRL_ZIP_CACHE_DIR", str(tmp_path / "managed"))
    main = tmp_path / "main.zip"
    other = tmp_path / ("other" + suffix)
    symbols = tmp_path / "symbols"
    symbols.mkdir()
    (symbols / "types.xsd").write_text(f'<xs:schema xmlns:xs="{NS}" targetNamespace="urn:types"/>')
    main.write_bytes(_archive({
        "tax.xsd": f'<xs:schema xmlns:xs="{NS}" targetNamespace="urn:main">'
        '<xs:include schemaLocation="../shared/common.xsd"/>'
        '<xs:import namespace="urn:types" schemaLocation="http://folder.example/types.xsd"/>'
        '<xs:import namespace="urn:third" schemaLocation="https://same.example/shared/third.xsd"/>'
        '</xs:schema>',
        "unused.xml": "<unused/>",
    }))
    pack = _seven_zip if suffix == ".7z" else _archive
    other.write_bytes(pack({
        "package/common.xsd": f'<xs:schema xmlns:xs="{NS}"/>',
        "package/third.xsd": f'<xs:schema xmlns:xs="{NS}" targetNamespace="urn:third"/>',
    }))
    mappings = {
        "https://same.example/main/": main,
        "https://same.example/shared/": other,
        "https://folder.example/": symbols,
    }
    entry = resolve_entry_point_path("http://same.example/main/tax.xsd", local_catalog=mappings, use_zip=True)
    assert resolve_entry_point_path("http://same.example/main/tax.xsd", local_catalog=mappings) is None
    assert entry is not None and is_staged(entry)
    schemas, _, skipped, included, _ = discover_dts(entry, LoaderSettings(local_catalog=mappings, cache_mode="zip"))
    assert {p.name for p in schemas} == {"tax.xsd", "common.xsd", "third.xsd", "types.xsd"}
    assert next(iter(included)).name == "common.xsd"
    assert not skipped
    assert not (entry.parent / "unused.xml").exists()
    assert (tmp_path / "managed").exists() == (suffix == ".7z")


def test_folder_mode_keeps_existing_cache_and_zip_mode_prefers_managed(tmp_path, monkeypatch):
    folder = tmp_path / "cache"
    previous = folder / "www.bde.es/es/fr/xbrl/main/tax.xsd"
    previous.parent.mkdir(parents=True)
    previous.write_text("<previous/>")
    managed = tmp_path / "managed"
    managed.mkdir()
    monkeypatch.setenv("BDE_XBRL_ZIP_CACHE_DIR", str(managed))
    (managed / "es-bde.zip").write_bytes(_archive({"www.bde.es/es/fr/xbrl/main/tax.xsd": "<new/>"}))
    assert resolve_mapped_url(ENTRY, cache_roots=(folder,)) == previous.resolve()
    visible = resolve_mapped_url(ENTRY, cache_roots=(folder,), use_zip=True)
    assert visible is not None and visible.read_text() == "<new/>"
    assert previous.read_text() == "<previous/>"
    kept = resolve_mapped_url(ENTRY, {"http://www.bde.es/": folder / "www.bde.es"}, use_zip=True)
    assert kept == previous.resolve()


def test_implicit_presentation_companion_is_loaded_from_zip(tmp_path: Path):
    from bde_xbrl_editor.taxonomy import TaxonomyCache, TaxonomyLoader

    archive = tmp_path / "bundle.zip"
    archive.write_bytes(_archive({
        "taxonomy/mod/entry.xsd": (
            f'<xs:schema xmlns:xs="{NS}" xmlns:xbrli="http://www.xbrl.org/2003/instance" targetNamespace="urn:main">'
            '<xs:element name="Item" substitutionGroup="xbrli:item" type="xbrli:stringItemType" xbrli:periodType="duration"/>'
            '</xs:schema>'
        ),
        "taxonomy/tab/entry-pre.xml": (
            '<link:linkbase xmlns:link="http://www.xbrl.org/2003/linkbase" '
            'xmlns:xlink="http://www.w3.org/1999/xlink">'
            '<link:presentationLink xlink:type="extended" xlink:role="http://www.xbrl.org/2003/role/link"/>'
            '</link:linkbase>'
        ),
        "taxonomy/tab/unused.xml": "<unknown/>",
    }))
    mappings = {"http://test.example/": archive}
    entry = resolve_entry_point_path(
        "http://test.example/taxonomy/mod/entry.xsd", local_catalog=mappings, use_zip=True,
    )
    assert entry is not None
    taxonomy = TaxonomyLoader(
        TaxonomyCache(), LoaderSettings(local_catalog=mappings, cache_mode="zip"),
    ).load(entry)
    assert {Path(p).name for p in taxonomy.linkbase_files} == {"entry-pre.xml"}
    assert not (entry.parent.parent / "tab/unused.xml").exists()


def test_managed_7z_keeps_original_despite_zip_filename(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("BDE_XBRL_ZIP_CACHE_DIR", str(tmp_path))
    good = _seven_zip({"www.bde.es/es/fr/xbrl/main/tax.xsd": "<original/>"})
    bad = b"7z\xbc\xaf\x27\x1c" + bytes(8)
    with patch("bde_xbrl_editor.taxonomy_catalog.package_sync.build_opener") as opener:
        opener.return_value.open.side_effect = lambda *a, **k: _Response(good)
        result = sync_changed_packages(_data("a"), _data("b"))
        assert result.installed == ("es-bde.zip",), result.failed
        target = tmp_path / "es-bde.zip"
        assert target.read_bytes() == good
        indexes = list((tmp_path / ".archive-index-v1").rglob("*.zip"))
        assert len(indexes) == 1
        with ZipFile(indexes[0]) as index:
            assert index.testzip() is None
        entry = resolve_entry_point_path(ENTRY, use_zip=True)
        assert entry is not None and entry.read_text() == "<original/>"
        opener.return_value.open.side_effect = lambda *a, **k: _Response(bad)
        assert sync_changed_packages(_data("b"), _data("c")).failed
        assert target.read_bytes() == good
        assert not list(tmp_path.rglob("*.part"))
        replacement = _archive({"www.bde.es/es/fr/xbrl/main/tax.xsd": "<replacement/>"})
        opener.return_value.open.side_effect = lambda *a, **k: _Response(replacement)
        assert sync_changed_packages(_data("c"), _data("c")).installed == ("es-bde.zip",)
        assert target.read_bytes() == replacement
        assert not list((tmp_path / ".archive-index-v1").rglob("*.zip"))
        updated = resolve_entry_point_path(ENTRY, use_zip=True)
        assert updated is not None and updated.read_text() == "<replacement/>"
        assert entry.read_text() == "<original/>"

def test_archive_directory_follows_folder_cache_and_reads_legacy_package(tmp_path, monkeypatch):
    home = tmp_path / "home"
    cache = tmp_path / "project" / "cache"
    cache.mkdir(parents=True)
    monkeypatch.setattr(Path, "home", lambda: home)
    monkeypatch.setenv("BDE_XBRL_CACHE_DIR", str(cache))
    monkeypatch.delenv("BDE_XBRL_ZIP_CACHE_DIR", raising=False)
    legacy = home / ".bde_xbrl_editor" / "taxonomy-zips"
    legacy.mkdir(parents=True)
    (legacy / "es-bde.zip").write_bytes(_archive({"www.bde.es/es/fr/xbrl/main/tax.xsd": "<legacy/>"}))
    sibling = cache.with_name("taxonomy-zips")
    assert managed_zip_dir() == sibling
    legacy_hit = resolve_mapped_url(ENTRY, use_zip=True)
    assert legacy_hit is not None and legacy_hit.read_text() == "<legacy/>"
    with patch("bde_xbrl_editor.taxonomy_catalog.package_sync.build_opener") as opener:
        new = _archive({"www.bde.es/es/fr/xbrl/main/tax.xsd": "<new/>"})
        opener.return_value.open.side_effect = lambda *a, **k: _Response(new)
        assert sync_changed_packages(_data("a"), _data("b")).installed == ("es-bde.zip",)
    assert (legacy / "es-bde.zip").exists()
    assert (sibling / "es-bde.zip").read_bytes() == new
    sibling_hit = resolve_mapped_url(ENTRY, use_zip=True)
    assert sibling_hit is not None and sibling_hit.read_text() == "<new/>"
    override = tmp_path / "custom"
    monkeypatch.setenv("BDE_XBRL_ZIP_CACHE_DIR", str(override))
    assert managed_zip_dir() == override
    assert resolve_mapped_url(ENTRY, use_zip=True) is None


def test_archive_directory_without_existing_folder_cache(tmp_path, monkeypatch):
    monkeypatch.delenv("BDE_XBRL_ZIP_CACHE_DIR", raising=False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr("bde_xbrl_editor.taxonomy.zip_cache.first_existing_cache_root", lambda: None)
    assert managed_zip_dir() == tmp_path / ".bde_xbrl_editor" / "taxonomy-zips"


def test_package_history_compares_across_formats_and_survives_updates(tmp_path, monkeypatch):
    import json

    monkeypatch.setenv("BDE_XBRL_ZIP_CACHE_DIR", str(tmp_path))
    path = tmp_path / "es-bde.zip"
    old = {
        "www.bde.es/es/fr/xbrl/main/tax.xsd": "<old/>",
        "www.bde.es/es/fr/xbrl/main/old.xml": "<gone/>",
    }
    new = {
        "www.bde.es/es/fr/xbrl/main/tax.xsd": "<new/>",
        "www.bde.es/es/fr/xbrl/main/tables.xml": "<table/>",
    }
    path.write_bytes(_archive(old))
    with patch("bde_xbrl_editor.taxonomy_catalog.package_sync.build_opener") as opener:
        opener.return_value.open.side_effect = [
            _Response(_seven_zip(new)),
            _Response(_archive(dict(reversed(list(new.items()))))),
            _Response(b"invalid archive"),
        ]
        for previous, current in (("a", "b"), ("b", "c")):
            assert sync_changed_packages(_data(previous), _data(current)).installed == (path.name,)
        assert sync_changed_packages(_data("c"), _data("d")).failed
    reports = sorted((tmp_path / "package-history").glob("*.json"))
    assert len(reports) == 2
    first, second = [json.loads(p.read_text()) for p in reports]
    assert first["changes"] == {
        "added": ["www.bde.es/es/fr/xbrl/main/tables.xml"],
        "modified": ["www.bde.es/es/fr/xbrl/main/tax.xsd"],
        "removed": ["www.bde.es/es/fr/xbrl/main/old.xml"],
    }
    assert second["changes"] == {"added": [], "modified": [], "removed": []}
    assert first["after"] == second["before"] == second["after"]
    assert not list((tmp_path / "package-history").glob("*.part"))


def test_package_history_compares_older_7z_without_an_index(tmp_path, monkeypatch):
    import json

    monkeypatch.setenv("BDE_XBRL_ZIP_CACHE_DIR", str(tmp_path))
    path = tmp_path / "es-bde.zip"
    name = "www.bde.es/es/fr/xbrl/main/tax.xsd"
    path.write_bytes(_seven_zip({name: "<old/>"}))
    assert not (tmp_path / ".archive-index-v1").exists()
    with patch("bde_xbrl_editor.taxonomy_catalog.package_sync.build_opener") as opener:
        opener.return_value.open.return_value = _Response(_archive({name: "<new/>"}))
        assert sync_changed_packages(_data("a"), _data("b")).installed == (path.name,)
    [report] = (tmp_path / "package-history").glob("*.json")
    assert json.loads(report.read_text())["changes"]["modified"] == [name]
