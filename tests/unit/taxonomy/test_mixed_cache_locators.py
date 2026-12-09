"""Regression coverage for definition locators across taxonomy cache sources."""

from pathlib import Path
from zipfile import ZipFile

import pytest

from bde_xbrl_editor.taxonomy.cache import TaxonomyCache
from bde_xbrl_editor.taxonomy.loader import TaxonomyLoader
from bde_xbrl_editor.taxonomy.models import QName
from bde_xbrl_editor.taxonomy.settings import LoaderSettings
from bde_xbrl_editor.taxonomy.zip_cache import is_staged, resolve_mapped_url

_METRICS_NS = "urn:cache-locator-test:metrics"
_REPORT_NS = "urn:cache-locator-test:report"
_ENTRY_URL = "https://reports.example.test/reports/entry.xsd"


def _schema(namespace: str, content: str) -> str:
    return f"""<xs:schema xmlns:xs="http://www.w3.org/2001/XMLSchema"
      xmlns:link="http://www.xbrl.org/2003/linkbase" xmlns:xlink="http://www.w3.org/1999/xlink"
      xmlns:xbrli="http://www.xbrl.org/2003/instance" xmlns:xbrldt="http://xbrl.org/2005/xbrldt"
      targetNamespace="{namespace}">{content}</xs:schema>"""


def _definition(href: str) -> str:
    return f"""<link:linkbase xmlns:link="http://www.xbrl.org/2003/linkbase"
        xmlns:xlink="http://www.w3.org/1999/xlink">
      <link:definitionLink xlink:type="extended" xlink:role="http://www.xbrl.org/2003/role/link">
        <link:loc xlink:type="locator" xlink:href="{href}#axis" xlink:label="a"/>
        <link:loc xlink:type="locator" xlink:href="{href}#member" xlink:label="b"/>
        <link:definitionArc xlink:type="arc" xlink:from="a" xlink:to="b" order="1"
          xlink:arcrole="http://xbrl.org/int/dim/arcrole/dimension-domain"/>
      </link:definitionLink>
    </link:linkbase>"""


@pytest.mark.parametrize("source", ["folders", "archives", "mixed-absolute", "mixed-relative"])
def test_definition_locator_loads_dimension_domain_across_cache_sources(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, source: str
) -> None:
    cache_root = tmp_path / ("cache" if source == "folders" else "my-taxonomies")
    archive_root = tmp_path / "archives"
    archive_root.mkdir()
    monkeypatch.setenv("BDE_XBRL_CACHE_DIR", str(cache_root))
    monkeypatch.setenv("BDE_XBRL_ZIP_CACHE_DIR", str(archive_root))
    monkeypatch.delenv("BDE_XBRL_PARSED_CACHE_DIR", raising=False)

    host = "metrics.example.test" if source == "folders" else "reports.example.test"
    metrics_url = f"https://{host}/dict/metrics.xsd"
    locator = (
        f"http://{host}/dict/metrics.xsd"
        if source in {"folders", "mixed-absolute"}
        else "../dict/metrics.xsd"
    )
    entry_xml = _schema(
        _REPORT_NS,
        f"""<xs:annotation><xs:appinfo>
          <link:linkbaseRef xlink:type="simple" xlink:href="sample-def.xml"/>
        </xs:appinfo></xs:annotation>
        <xs:import namespace="{_METRICS_NS}" schemaLocation="{metrics_url}"/>""",
    )
    metrics_xml = _schema(
        _METRICS_NS,
        """<xs:element name="Axis" id="axis" abstract="true" type="xs:string"
          substitutionGroup="xbrldt:dimensionItem" xbrli:periodType="instant"/>
        <xs:element name="Member" id="member" type="xs:string"
          substitutionGroup="xbrli:item" xbrli:periodType="instant"/>""",
    )

    catalog: dict[str, Path] = {}
    if source == "folders":
        entry_point = cache_root / "reports.example.test" / "reports" / "entry.xsd"
        entry_point.parent.mkdir(parents=True)
        entry_point.write_text(entry_xml, encoding="utf-8")
        entry_point.with_name("sample-def.xml").write_text(_definition(locator), encoding="utf-8")
    else:
        archive = archive_root / "reports.zip"
        with ZipFile(archive, "w") as bundle:
            bundle.writestr("entry.xsd", entry_xml)
            bundle.writestr("sample-def.xml", _definition(locator))
        catalog["https://reports.example.test/reports"] = archive
        entry_point = resolve_mapped_url(_ENTRY_URL, catalog, use_zip=True)
        assert entry_point is not None and is_staged(entry_point)

    if source == "archives":
        metrics_archive = archive_root / "metrics.zip"
        with ZipFile(metrics_archive, "w") as bundle:
            bundle.writestr("metrics.xsd", metrics_xml)
        catalog[f"https://{host}/dict"] = metrics_archive
    else:
        mirror = cache_root / host / "dict" / "metrics.xsd"
        mirror.parent.mkdir(parents=True)
        mirror.write_text(metrics_xml, encoding="utf-8")

    mode = "folders" if source == "folders" else "zip"
    taxonomy = TaxonomyLoader(
        TaxonomyCache(), LoaderSettings(local_catalog=catalog or None, cache_mode=mode)
    ).load(entry_point)
    axis, member = QName(_METRICS_NS, "Axis"), QName(_METRICS_NS, "Member")
    # Prove both schemas were discovered before asserting the definition relationship.
    assert axis in taxonomy.concepts and member in taxonomy.concepts
    assert [item.qname for item in taxonomy.dimensions[axis].members] == [member]
