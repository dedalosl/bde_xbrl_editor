"""Offline regression tests for content-based matching."""

from zipfile import ZipFile

import pytest

from bde_xbrl_editor.taxonomy_catalog import reporting_content as content


def test_index_uses_rendering_locators_and_preserves_subtables(tmp_path):
    url = "http://www.bde.es/es/fr/xbrl/fws/rem/4.2/mod/test.xsd"
    path = tmp_path / "www.bde.es/es/fr/xbrl/fws/rem/4.2/mod/test-pre.xml"
    path.parent.mkdir(parents=True)
    path.write_text("""<linkbase xmlns:xlink="http://www.w3.org/1999/xlink">
        <loc xlink:href="../tab/r_06.00.a-rend.xml#eba_tR_06.00.a"/>
        <loc xlink:href="../tab/r_06.00.b-rend.xml#eba_tR_06.00.b"/>
        <loc xlink:href="../tab/tab.xsd#eba_tgR_07.00"/>
        <loc xlink:href="../tab/test-rend.xml#es_tFI_151-1"/>
    </linkbase>""")
    index = content.index_presentations([{"url": url}, {"url": url + "/../test.xsd"}], tmp_path)
    assert index == {url: ["FI_151-1", "R_06.00.A", "R_06.00.B"]}
    assert "R_06.00" in content.vocabulary(index)
    assert "FI_151" not in content.vocabulary(index)


def test_xlsx_reads_sheet_names_rich_strings_inline_cells_and_not_unused_strings(tmp_path):
    path = tmp_path / "test.xlsx"
    with ZipFile(path, "w") as book:
        book.writestr("xl/workbook.xml", '<workbook><sheet name="FI 151-1"/></workbook>')
        book.writestr(
            "xl/sharedStrings.xml",
            """<sst>
            <si><r><t>R </t></r><r><t>06.00</t></r></si><si><t>R 07.00</t></si>
        </sst>""",
        )
        book.writestr(
            "xl/worksheets/sheet1.xml",
            """<worksheet>
            <c t="s"><v>0</v></c><c t="inlineStr"><is><t>estado_VIII_1</t></is></c>
            <c t="str"><v>FI_151-10</v></c><c><f>R_09.00</f></c>
        </worksheet>""",
        )
    assert content.extract_document(path)["codes"] == [
        "ESTADO_VIII_1",
        "FI_151-1",
        "FI_151-10",
        "R_06.00",
    ]


def test_pdf_reads_real_text_layer_and_edition(tmp_path):
    pytest.importorskip("PySide6.QtPdf")
    path = tmp_path / "small.pdf"
    stream = b"BT /F1 14 Tf 40 700 Td (Taxonomia: REM-4.2  R 06.00) Tj ET"
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Count 1 /Kids [3 0 R] >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    doc = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, obj in enumerate(objects, 1):
        offsets.append(len(doc))
        doc.extend(b"%d 0 obj\n" % i + obj + b"\nendobj\n")
    start = len(doc)
    doc.extend(b"xref\n0 6\n0000000000 65535 f \n")
    for offset in offsets:
        doc.extend(b"%010d 00000 n \n" % offset)
    doc.extend(b"trailer << /Size 6 /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF" % start)
    path.write_bytes(doc)
    result = content.extract_document(path)
    assert result["editions"] == ["rem-4.2"]
    assert "R_06.00" in result["codes"]


def test_refresh_reuses_verified_revision_and_retries_changed_file(monkeypatch):
    file = {
        "url": "https://www.bde.es/f/doc.pdf",
        "contentLength": 4,
        "lastModified": "Mon, 23 Mar 2026 07:15:47 GMT",
    }
    catalog = {"reportingModules": [{"files": [file, file]}]}
    index = {"entries": {}, "documents": {file["url"]: dict(file)}}
    calls = []

    def download(item, _allowed):
        calls.append(item["url"])
        raise ValueError("Malformed PDF")

    monkeypatch.setattr(content, "_download", download)
    assert content.refresh_index(catalog, index) == index
    assert not calls
    file["contentLength"] = 5
    content.refresh_index(catalog, index, should_cancel=lambda: True)
    assert not calls
    content.refresh_index(catalog, index)
    assert calls == [file["url"]]


@pytest.mark.parametrize(
    "url",
    [
        "file:///tmp/doc.pdf",
        "https://www.bde.es.other/f/test.xlsx",
        "http://www.bde.es/f/doc.pdf",
        "https://www.bde.es/f/doc.xls",
    ],
)
def test_no_download_outside_supported_official_sources(url):
    assert (
        content._download({"url": url, "contentLength": 9, "lastModified": "date"}, set()) is None
    )
