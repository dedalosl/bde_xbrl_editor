"""Tests for taxonomy catalog JSON loading."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from bde_xbrl_editor.taxonomy_catalog.loader import load_catalog, parse_catalog_document
from bde_xbrl_editor.taxonomy_catalog.models import TaxonomyCatalogData


def test_parse_minimal_catalog() -> None:
    raw = {
        "metadata": {
            "lastRun": "2026-01-01T00:00:00.000Z",
            "totalCount": 1,
            "taxonomiesWithUpdates": 1,
            "entryPointsWithUpdates": 1,
            "filesWithUpdates": 2,
        },
        "taxonomies": [
            {
                "id": "t1",
                "name": "Test Taxonomy",
                "category": "Cat",
                "subcategory": "",
                "status": "vigente",
                "owner": "BDE",
                "date": "2026-01-01",
                "specVersion": "XBRL 2.1",
                "comments": "",
                "urlBase": "",
                "entryPoints": [
                    {
                        "name": "http://example.com/tax.xsd",
                        "url": "https://example.com/tax.xsd",
                        "isUpdatedSinceLastCheck": True,
                    }
                ],
                "sourceUrl": "https://example.com/page",
                "scrapedAt": "2026-01-01T00:00:00.000Z",
                "hasEntryPointUpdates": True,
            }
        ],
    }
    data = parse_catalog_document(raw)
    assert isinstance(data, TaxonomyCatalogData)
    assert data.metadata.total_count == 1
    assert data.metadata.taxonomies_with_updates == 1
    assert data.metadata.entry_points_with_updates == 1
    assert data.metadata.files_with_updates == 2
    assert len(data.taxonomies) == 1
    tax = data.taxonomies[0]
    assert tax.name == "Test Taxonomy"
    assert tax.entry_points[0].is_updated_since_last_check is True
    assert tax.has_updates is True


def test_load_catalog_from_file(tmp_path: Path) -> None:
    raw = {
        "metadata": {"lastRun": "2026-01-02T00:00:00.000Z", "totalCount": 0},
        "taxonomies": [],
    }
    path = tmp_path / "taxonomies.json"
    path.write_text(json.dumps(raw), encoding="utf-8")
    data = load_catalog(path)
    assert data.metadata.last_run == "2026-01-02T00:00:00.000Z"


def test_repairs_bsi_documents_in_older_catalog() -> None:
    raw = {
        "taxonomies": [
            {
                "name": "Información para el BCE (es-be-bsi-mar-2026)",
                "reportingModuleUrl": "https://www.bde.es/old-finrep",
                "reportingFiles": [{"label": "FINREP", "url": "https://www.bde.es/finrep.pdf"}],
            }
        ]
    }
    taxonomy, = parse_catalog_document(raw).taxonomies
    assert taxonomy.reporting_module_url.endswith("/informacion-balance-ifm/impresos-y-documentos/")
    assert [file.url.rsplit("/", 1)[-1] for file in taxonomy.reporting_files] == [
        "UEM_Informacion_a_remitir.xlsx",
        "UEM_Cuadres.pdf",
        "UEM_Plantillas.xlsx",
    ]


def test_load_catalog_missing_file(tmp_path: Path) -> None:
    from bde_xbrl_editor.taxonomy_catalog.loader import TaxonomyCatalogError

    with pytest.raises(TaxonomyCatalogError):
        load_catalog(tmp_path / "missing.json")


def test_legacy_catalog_recovers_only_the_matching_historical_workbook() -> None:
    from bde_xbrl_editor.taxonomy_catalog.scraper import bundled_catalog_path

    raw = json.loads(bundled_catalog_path().read_text(encoding="utf-8"))
    row = next(t for t in raw["taxonomies"] if t.get("reportingScope") == "reservados_t_2022-03")
    row.pop("reportingScope")
    row["reportingFiles"] = [{"url": "https://www.bde.es/incorrect.xlsx"}]
    legacy, = parse_catalog_document({"taxonomies": [row]}).taxonomies
    workbook, = legacy.reporting_files
    assert "marzo 2022" in workbook.label
    assert workbook.entry_point_urls == tuple(ep.url for ep in legacy.entry_points)
    assert "historico-circular" in workbook.source_page_url

    row["entryPoints"] = [{"url": "https://www.bde.es/other/mod/fi_t12.xsd"}]
    other, = parse_catalog_document({"taxonomies": [row]}).taxonomies
    assert not other.reporting_files


def test_empty_reviewed_result_does_not_restore_stale_files() -> None:
    row = {
        "name": "Remuneración (REM-4.2)",
        "reportingScope": "rem-4.2",
        "reportingFiles": [],
    }
    taxonomy, = parse_catalog_document({"taxonomies": [row]}).taxonomies
    assert not taxonomy.reporting_files
    assert taxonomy.reporting_module_url is None


def test_repairs_ecm_finrep_documents_in_older_catalog() -> None:
    raw = {
        "taxonomies": [
            {
                "name": "Información financiera de establecimientos de cambio de moneda (es-be-ecm)",
                "reportingModuleUrl": "https://www.bde.es/old-finrep",
                "reportingFiles": [{"label": "FINREP", "url": "https://www.bde.es/finrep.pdf"}],
            }
        ]
    }
    taxonomy, = parse_catalog_document(raw).taxonomies
    assert taxonomy.reporting_module_url.endswith(
        "/establecimientos-cambio-moneda/informacion-financiera-contable/"
    )
    files = [file.url for file in taxonomy.reporting_files]
    assert len(files) == 8
    for name in ("Estado_I_Balance_reservado", "Estado_II_Cuenta", "Estados_EP_7"):
        assert any(name in url for url in files)
    assert not any("finrep" in url.casefold() for url in files)


def test_audited_reporting_overrides_repair_an_old_web_or_desktop_snapshot() -> None:
    raw = {"taxonomies": [
        {
            "name": "Pagos instantáneos (eba_PAY-4.2)",
            "reportingModuleUrl": "https://www.bde.es/estado-mir",
            "reportingFiles": [{"label": "MIR", "url": "https://www.bde.es/estado-mir.pdf"}],
        },
        {
            "name": "Planes de financiación (FP_4.2)",
            "reportingModuleUrl": "https://www.bde.es/remuneracion",
            "reportingFiles": [{"label": "Remuneración", "url": "https://www.bde.es/remuneracion.pdf"}],
        },
        {
            "id": "remuneraci_n_circular_3_2008_actualizada_a_circular_4_2011",
            "name": "Remuneración (Circular 3/2008 actualizada a Circular 4/2011)",
            "reportingModuleUrl": "https://www.bde.es/remuneracion-moderna",
            "reportingFiles": [{"label": "RMHE", "url": "https://www.bde.es/rmhe.pdf"}],
        },
    ]}
    pay, fp, rem = parse_catalog_document(raw).taxonomies
    assert "/proveedores-servicios-pago/" in pay.reporting_module_url
    assert len(pay.reporting_files) == 2
    assert all("SEPA_IPR" in file.url for file in pay.reporting_files)
    assert not fp.reporting_files and fp.reporting_module_url is None
    assert not rem.reporting_files and rem.reporting_module_url is None


def test_legacy_resolution_catalog_filters_shared_page_by_verified_revision() -> None:
    from bde_xbrl_editor.taxonomy_catalog.scraper import bundled_catalog_path

    data = bundled_catalog_path().parent
    rules = json.loads((data / "reportingEditionFiles.json").read_text(encoding="utf-8"))
    pages = json.loads((data / "reportingModuleOverrides.json").read_text(encoding="utf-8"))
    files = rules["resol-4.2"] + rules["resol-4.4"]
    raw = {"taxonomies": [
        {"name": f"Resolución ({key})", "reportingModuleUrl": pages[key], "reportingFiles": files}
        for key in ("resol-4.2", "resol-4.4")
    ]}
    old, current = parse_catalog_document(raw).taxonomies
    assert len(old.reporting_files) == 2
    assert all(f.url.endswith(".pdf") for f in old.reporting_files)
    assert [f.url for f in current.reporting_files] == [rules["resol-4.4"][0]["url"]]
    files[-1]["lastModified"] = "invalid"
    assert not parse_catalog_document(raw).taxonomies[1].reporting_files
