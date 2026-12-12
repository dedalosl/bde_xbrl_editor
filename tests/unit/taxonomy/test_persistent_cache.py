"""Parsed snapshots must never alter data or survive stale dependencies."""

from __future__ import annotations

import zlib
from pathlib import Path
from zipfile import ZipFile

import pytest
from py7zr import SevenZipFile

from bde_xbrl_editor.taxonomy import LoaderSettings, TaxonomyCache, TaxonomyLoader, zip_cache
from bde_xbrl_editor.taxonomy.models import DimensionModel, DomainMember, QName
from bde_xbrl_editor.taxonomy.snapshot_codec import decode, encode
from bde_xbrl_editor.validation.relationships import RelationshipSetValidator

ENTRY = """<xs:schema xmlns:xs="http://www.w3.org/2001/XMLSchema"
  xmlns:xbrli="http://www.xbrl.org/2003/instance"
  xmlns:link="http://www.xbrl.org/2003/linkbase"
  xmlns:xlink="http://www.w3.org/1999/xlink"
  targetNamespace="http://example.test/tax">
  <xs:annotation><xs:appinfo>
    <link:linkbaseRef xlink:type="simple" xlink:href="{formula}"/>
  </xs:appinfo></xs:annotation>
  <xs:element name="Amount" id="Amount" substitutionGroup="xbrli:item"
    type="xbrli:stringItemType" xbrli:periodType="duration"/>
</xs:schema>"""

RULES = """<link:linkbase xmlns:link="http://www.xbrl.org/2003/linkbase"
  xmlns:gen="http://xbrl.org/2008/generic"
  xmlns:va="http://xbrl.org/2008/assertion/value"
  xmlns:variable="http://xbrl.org/2008/variable"
  xmlns:xlink="http://www.w3.org/1999/xlink">
  <gen:link xlink:type="extended">
    <va:valueAssertion id="a" xlink:label="a" xlink:type="resource" test="true()"/>
    <va:valueAssertion id="b" xlink:label="b" xlink:type="resource" test="true()"/>
    <variable:parameter xlink:type="resource" xlink:label="p" name="p" select="1"/>
  </gen:link>
</link:linkbase>"""


def loader(**kwargs):
    return TaxonomyLoader(TaxonomyCache(), LoaderSettings(defer_formula_assertions=True, **kwargs))


def load_parts(source, entry):
    messages = []
    progress = lambda message, *_: messages.append(message)  # noqa: E731
    structure = source.load(entry, progress_callback=progress)
    assert structure.formula_assertion_set.assertions == ()
    assert structure.deferred_formula_plan is not None
    hydrated = source.hydrate_deferred_formula_assertions(structure, progress_callback=progress)
    return structure, hydrated, messages


def test_roundtrip_reuses_structure_and_rules_in_separate_steps(tmp_path, monkeypatch):
    monkeypatch.setenv("BDE_XBRL_PARSED_CACHE_DIR", str(tmp_path / "snapshot"))
    source = tmp_path / "source"
    source.mkdir()
    entry = source / "entry.xsd"
    entry.write_text(ENTRY.format(formula="rules.xml"), encoding="utf-8")
    (source / "rules.xml").write_text(RULES, encoding="utf-8")
    structure, hydrated, _ = load_parts(loader(), entry)
    warm, hydrated_warm, messages = load_parts(loader(), entry)
    assert "Loaded from saved taxonomy" in messages
    assert "Loaded saved validation rules" in messages
    assert warm.metadata == structure.metadata
    assert warm.concepts == structure.concepts
    assert hydrated_warm.formula_assertion_set == hydrated.formula_assertion_set
    assert len(hydrated_warm.formula_assertion_set.assertions) == 2

    prepared = hydrated_warm.formula_assertion_set
    assert prepared.assertions[0].parameters[0] is prepared.assertions[1].parameters[0]
    assert prepared.assertions[0].parameters[0] is prepared.global_parameters[0]


def test_warm_cache_is_invalidated_by_dependency_change_and_reload(tmp_path, monkeypatch):
    monkeypatch.setenv("BDE_XBRL_PARSED_CACHE_DIR", str(tmp_path / "snapshot"))
    source = tmp_path / "source"
    source.mkdir()
    entry = source / "entry.xsd"
    entry.write_text(ENTRY.format(formula="rules.xml"), encoding="utf-8")
    rule_path = source / "rules.xml"
    rule_path.write_text(RULES, encoding="utf-8")
    load_parts(loader(), entry)
    rule_path.write_text(RULES.replace("true()", "false()"), encoding="utf-8")
    cold, hydrated, messages = load_parts(loader(), entry)
    assert "Loaded from saved taxonomy" not in messages
    assert hydrated.formula_assertion_set.assertions[0].test_xpath == "false()"
    fresh = loader().reload(entry)
    assert fresh.metadata.loaded_at != cold.metadata.loaded_at
    assert loader().hydrate_deferred_formula_assertions(fresh).formula_assertion_set == (
        hydrated.formula_assertion_set
    )


def test_staged_paths_are_restored_even_when_original_stage_has_gone(tmp_path, monkeypatch):
    monkeypatch.setenv("BDE_XBRL_PARSED_CACHE_DIR", str(tmp_path / "snapshot"))
    monkeypatch.setenv("BDE_XBRL_ZIP_CACHE_DIR", str(tmp_path / "no-managed-archives"))
    entry_zip, rules_zip = tmp_path / "entry.zip", tmp_path / "rules.zip"
    url = "https://taxonomy.example.test/entry.xsd"
    with ZipFile(entry_zip, "w") as archive:
        archive.writestr("entry.xsd", ENTRY.format(formula="https://rules.example.test/rules.xml"))
    with ZipFile(rules_zip, "w") as archive:
        archive.writestr("rules.xml", RULES)
    catalog = {"https://taxonomy.example.test": entry_zip, "https://rules.example.test": rules_zip}
    monkeypatch.setattr(zip_cache, "_stage", None)
    entry = zip_cache.resolve_mapped_url(url, catalog, use_zip=True)
    assert entry is not None
    _, hydrated, _ = load_parts(loader(cache_mode="zip", local_catalog=catalog), entry)
    old = zip_cache._stage
    old.cleanup()
    zip_cache._stage = None
    new_entry = zip_cache.resolve_mapped_url(url, catalog, use_zip=True)
    assert new_entry is not None and new_entry != entry
    warm, rules, messages = load_parts(loader(cache_mode="zip", local_catalog=catalog), new_entry)
    assert "Loaded from saved taxonomy" in messages
    assert "Loaded saved validation rules" in messages
    assert warm.linkbase_files and all(path.is_file() for path in warm.linkbase_files)
    assert warm.metadata.entry_point_path == new_entry
    assert rules.formula_assertion_set == hydrated.formula_assertion_set
    for concept in warm.concepts.values():
        assert concept.schema_path and Path(concept.schema_path).is_file()
    zip_cache._stage.cleanup()


def test_without_opt_in_or_with_network_access_cache_is_not_written(tmp_path, monkeypatch):
    monkeypatch.delenv("BDE_XBRL_PARSED_CACHE_DIR", raising=False)
    entry = tmp_path / "entry.xsd"
    entry.write_text(ENTRY.format(formula="rules.xml"), encoding="utf-8")
    (tmp_path / "rules.xml").write_text(RULES, encoding="utf-8")
    assert loader().load(entry)
    snapshot = tmp_path / "snapshot"
    monkeypatch.setenv("BDE_XBRL_PARSED_CACHE_DIR", str(snapshot))
    assert loader(allow_network=True).load(entry)
    assert not snapshot.exists()


def test_scheme_only_serializes_known_data_types():
    with pytest.raises(TypeError):
        encode(object())
    with pytest.raises(zlib.error):
        decode(b"bad")


def test_new_catalog_override_invalidates_warm_cache_even_if_old_source_unchanged(
    tmp_path, monkeypatch,
):
    monkeypatch.setenv("BDE_XBRL_PARSED_CACHE_DIR", str(tmp_path / "snapshot"))
    source = tmp_path / "source"
    source.mkdir()
    first = tmp_path / "priority"
    first.mkdir()
    second = tmp_path / "fallback"
    second.mkdir()
    entry = source / "entry.xsd"
    entry.write_text(ENTRY.format(formula="https://rules.example.test/shared/rules.xml"), encoding="utf-8")
    (second / "rules.xml").write_text(RULES, encoding="utf-8")
    catalog = {"https://rules.example.test": first, "http://rules.example.test/shared": second}
    load_parts(loader(local_catalog=catalog), entry)
    _, _, messages = load_parts(loader(local_catalog=catalog), entry)
    assert "Loaded from saved taxonomy" in messages
    (first / "shared").mkdir()
    (first / "shared" / "rules.xml").write_text(RULES.replace("true()", "false()"), encoding="utf-8")
    _, current, messages = load_parts(loader(local_catalog=catalog), entry)
    assert "Loaded from saved taxonomy" not in messages
    assert current.formula_assertion_set.assertions[0].test_xpath == "false()"


def test_invalid_database_falls_back_to_original_xml(tmp_path, monkeypatch):
    snapshot = tmp_path / "snapshot"
    monkeypatch.setenv("BDE_XBRL_PARSED_CACHE_DIR", str(snapshot))
    snapshot.mkdir()
    (snapshot / "taxonomies-v1.sqlite3").write_bytes(b"not a database")
    source = tmp_path / "source"
    source.mkdir()
    entry = source / "entry.xsd"
    entry.write_text(ENTRY.format(formula="rules.xml"), encoding="utf-8")
    (source / "rules.xml").write_text(RULES, encoding="utf-8")
    _, hydrated, messages = load_parts(loader(), entry)
    assert "Loaded from saved taxonomy" not in messages
    assert len(hydrated.formula_assertion_set.assertions) == 2


def test_background_snapshot_does_not_block_load_or_rule_hydration(tmp_path, monkeypatch):
    from threading import Event

    from bde_xbrl_editor.taxonomy import loader as loader_module
    from bde_xbrl_editor.taxonomy import snapshot_codec
    from bde_xbrl_editor.taxonomy.persistent_cache import SnapshotWriter

    writer = SnapshotWriter()
    monkeypatch.setattr(loader_module, "snapshot_writer", writer)
    monkeypatch.setenv("BDE_XBRL_PARSED_CACHE_DIR", str(tmp_path / "snapshot"))
    entry = tmp_path / "entry.xsd"
    entry.write_text(ENTRY.format(formula="rules.xml"), encoding="utf-8")
    (tmp_path / "rules.xml").write_text(RULES, encoding="utf-8")
    encoding = Event()
    release = Event()
    encode_normally = snapshot_codec.encode

    def slow_encode(value):
        encoding.set()
        if not release.wait(timeout=5):
            raise TimeoutError("Snapshot encoding blocked the caller")
        return encode_normally(value)

    monkeypatch.setattr(snapshot_codec, "encode", slow_encode)
    try:
        # The editor uses separate loader instances for structure and rules.
        source = loader(background_snapshot_writes=True)
        structure = source.load(entry)
        assert not encoding.is_set()
        assert structure.deferred_formula_plan is not None
        hydrated = loader(background_snapshot_writes=True).hydrate_deferred_formula_assertions(structure)
        assert len(hydrated.formula_assertion_set.assertions) == 2
        assert encoding.wait(timeout=5)
        assert not release.is_set()
    finally:
        release.set()
        writer._queue.join()
    _, warm, messages = load_parts(loader(background_snapshot_writes=True), entry)
    assert "Loaded from saved taxonomy" in messages
    assert "Loaded saved validation rules" in messages
    assert warm.formula_assertion_set == hydrated.formula_assertion_set


def test_dependency_change_during_background_delay_is_not_cached(tmp_path, monkeypatch):
    from bde_xbrl_editor.taxonomy import loader as loader_module
    from bde_xbrl_editor.taxonomy.persistent_cache import SnapshotWriter

    writer = SnapshotWriter()
    jobs = []
    monkeypatch.setattr(writer, "submit", jobs.append)
    monkeypatch.setattr(loader_module, "snapshot_writer", writer)
    monkeypatch.setenv("BDE_XBRL_PARSED_CACHE_DIR", str(tmp_path / "snapshot"))
    entry = tmp_path / "entry.xsd"
    entry.write_text(ENTRY.format(formula="rules.xml"), encoding="utf-8")
    rules = tmp_path / "rules.xml"
    rules.write_text(RULES, encoding="utf-8")
    load_parts(loader(background_snapshot_writes=True), entry)
    assert len(jobs) == 2  # Structure, then rules on the same FIFO writer.
    rules.write_text(RULES.replace("true()", "false()"), encoding="utf-8")
    for job in jobs:
        job()
    _, hydrated, messages = load_parts(loader(), entry)
    assert "Loaded from saved taxonomy" not in messages
    assert hydrated.formula_assertion_set.assertions[0].test_xpath == "false()"


def test_structure_is_saved_even_when_rule_loading_never_starts(tmp_path, monkeypatch):
    from bde_xbrl_editor.taxonomy import loader as loader_module
    from bde_xbrl_editor.taxonomy.persistent_cache import SnapshotWriter

    writer = SnapshotWriter()
    jobs = []
    monkeypatch.setattr(writer, "submit", jobs.append)
    monkeypatch.setattr(loader_module, "snapshot_writer", writer)
    monkeypatch.setenv("BDE_XBRL_PARSED_CACHE_DIR", str(tmp_path / "snapshot"))
    source = tmp_path / "source"
    source.mkdir()
    entry = source / "entry.xsd"
    entry.write_text(ENTRY.format(formula="rules.xml"), encoding="utf-8")
    (source / "rules.xml").write_text(RULES, encoding="utf-8")
    cold = loader(background_snapshot_writes=True).load(entry)
    assert len(jobs) == 1
    jobs[0]()
    warm, hydrated, messages = load_parts(loader(), entry)
    assert warm.metadata == cold.metadata
    assert "Loaded from saved taxonomy" in messages
    assert "Loaded saved validation rules" not in messages
    assert len(hydrated.formula_assertion_set.assertions) == 2


@pytest.mark.parametrize("suffix", [".zip", ".7z"])
@pytest.mark.parametrize("saved_rules", [True, False])
def test_interactive_restore_defers_xml_until_needed(tmp_path, monkeypatch, suffix, saved_rules):
    monkeypatch.setenv("BDE_XBRL_PARSED_CACHE_DIR", str(tmp_path / "snapshot"))
    monkeypatch.setenv("BDE_XBRL_ZIP_CACHE_DIR", str(tmp_path / "managed"))
    package = tmp_path / ("test" + suffix)
    prefix = "https://example.test/tax"
    catalog = {prefix: package}
    files = {"entry.xsd": ENTRY.format(formula=prefix + "/rules.xml"), "rules.xml": RULES}
    if suffix == ".7z":
        with SevenZipFile(package, "w") as archive:
            for name, body in files.items():
                archive.writestr(body.encode(), name)
    else:
        with ZipFile(package, "w") as archive:
            for name, body in files.items():
                archive.writestr(name, body)

    def open_stage(stage):
        monkeypatch.setattr(zip_cache, "_borrowed_stage", tmp_path / stage)
        return zip_cache.resolve_mapped_url(prefix + "/entry.xsd", catalog, use_zip=True)

    options = dict(cache_mode="zip", local_catalog=catalog, defer_linkbase_extraction=True)
    source = loader(**options)
    cold = source.load(open_stage("first"))
    if saved_rules:
        source.hydrate_deferred_formula_assertions(cold)
    expected = RelationshipSetValidator().validate_taxonomy(cold)
    current = loader(**options)
    warm = current.load(open_stage("second"))
    assert warm.metadata.loaded_at == cold.metadata.loaded_at
    assert all(path.is_file() for path in warm.schema_files)
    xml = next(path for path in warm.linkbase_files if path.name == "rules.xml")
    assert xml in warm.deferred_linkbases
    assert not xml.exists()
    messages = []
    hydrated = current.hydrate_deferred_formula_assertions(warm, lambda msg, *_: messages.append(msg))
    assert ("Loaded saved validation rules" in messages) == saved_rules
    assert len(hydrated.formula_assertion_set.assertions) == 2
    assert xml.exists() != saved_rules
    findings = RelationshipSetValidator().validate_taxonomy(hydrated)
    assert xml.read_text(encoding="utf-8") == RULES
    assert [f.rule_id for f in findings] == [f.rule_id for f in expected]

    # Replacing a package must not satisfy a pending read from its old revision.
    previous = loader(**options).load(open_stage("third"))
    assert previous.deferred_linkbases
    incoming = tmp_path / "new.zip"
    with ZipFile(incoming, "w") as archive:
        archive.writestr("rules.xml", "unrelated replacement")
    zip_cache.install_managed_archive(incoming, package)
    findings = RelationshipSetValidator().validate_taxonomy(previous)
    assert findings[0].rule_id == "xbrl:linkbase-unavailable"


def test_repeated_domain_members_keep_both_prefixes_and_order():
    def item(child="c", parent="p", order=1.0):
        return DomainMember(QName("urn:test", "item", child), QName("urn:test", "parent", parent), order)

    dimension = DimensionModel(
        QName("urn:test", "dim"), "explicit",
        members=(item(), item(), item(child="other"), item(parent="root"), item(order=2.0)),
    )
    restored = decode(encode(dimension))
    assert restored == dimension
    assert restored.members[0] is restored.members[1]
    assert restored.members[2].qname.prefix == "other"
    assert restored.members[3].parent.prefix == "root"
    assert restored.members[4].order == 2.0


def test_compact_manifest_interns_catalogs_and_keeps_misses(tmp_path):
    from bde_xbrl_editor.taxonomy.persistent_cache import ResolutionTrace

    trace = ResolutionTrace()
    catalog = {"https://example.test": tmp_path}
    for i in range(1000):
        trace.record(f"https://example.test/{i}", catalog, (tmp_path,), True, None)
    trace.record("https://example.test/0", {}, (tmp_path,), True, None)
    assert len(trace.contexts) == 2
    assert len(trace.decisions) == 1001


def test_decode_keeps_shared_namespaces_and_rejects_bad_references():
    namespace = "http://example.test/a-long-common-namespace"
    a, b, same = decode(encode((
        QName(namespace, "first"), QName(namespace, "second"), QName(namespace, "first"),
    )))
    assert a.namespace is b.namespace
    assert a is same
    for malformed in (
        b'["l",["q",0,"ns","name",null],["Q",-1]]',
        b'["q",999999999,"ns","name",null]',
        b'["o",0,"DomainMember",["@",0],null,1,true]',
        b'["N",false]',
    ):
        with pytest.raises(ValueError):
            decode(zlib.compress(malformed))


def test_snapshot_stream_handles_split_unicode_and_rejects_trailing_or_truncated_data(monkeypatch):
    from bde_xbrl_editor.taxonomy import snapshot_codec

    # Split the three-byte character across the output boundary and force
    # multiple input blocks even for this highly compressible value.
    monkeypatch.setattr(snapshot_codec, "_CHUNK_SIZE", 16)
    value = "x" * 14 + "€" + "y" * 1024
    payload = encode(value)
    assert decode(payload) == value
    with pytest.raises(ValueError):
        decode(payload[:-1])
    with pytest.raises(ValueError):
        decode(payload + encode("another"))
    with pytest.raises(ValueError):
        decode(zlib.compress(b'123\n456'))
    monkeypatch.setattr(snapshot_codec, "_MAX_JSON", len(zlib.decompress(payload)) - 1)
    with pytest.raises(ValueError):
        decode(payload)


def test_hydration_above_session_budget_reopens_from_saved_structure_and_rules(tmp_path, monkeypatch):
    monkeypatch.setenv("BDE_XBRL_PARSED_CACHE_DIR", str(tmp_path / "snapshot"))
    entry = tmp_path / "entry.xsd"
    entry.write_text(ENTRY.format(formula="rules.xml"), encoding="utf-8")
    (tmp_path / "rules.xml").write_text(RULES.replace("true()", "x" * 80_000), encoding="utf-8")
    cache = TaxonomyCache(max_bytes=50_000)
    source = TaxonomyLoader(cache, LoaderSettings(defer_formula_assertions=True))
    structure, hydrated, _ = load_parts(source, entry)
    assert 0 < cache.current_bytes <= cache.max_bytes
    assert source.load(entry) is structure
    source.remember_hydrated_taxonomy(hydrated)
    assert cache.current_bytes == 0
    assert len(hydrated.formula_assertion_set.assertions) == 2

    warm, restored, messages = load_parts(source, entry)
    assert "Loaded from saved taxonomy" in messages
    assert "Loaded saved validation rules" in messages
    assert warm is not structure
    assert warm.concepts == structure.concepts
    assert restored.formula_assertion_set == hydrated.formula_assertion_set
