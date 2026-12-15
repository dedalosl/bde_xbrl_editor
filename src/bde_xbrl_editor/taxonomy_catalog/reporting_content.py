"""Read state codes from Banco de España presentations, workbooks and PDFs."""

from __future__ import annotations

import argparse
import json
import logging
import re
import ssl
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from email.utils import parsedate_to_datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, HTTPSHandler, build_opener
from zipfile import ZipFile

import truststore
from lxml import etree

# Preserve segment boundaries: FI_151-1, FI_151-10 and FI_151-2 are distinct.
_CODE = re.compile(
    r"(?<![\w])(?:(?:es|eba)_t)?"
    r"([a-z]{1,6})[ _\xa0]*(\d{1,4}(?:[._-]\d{1,3})*(?:\.[a-z]){0,2})"
    r"(?!\w|[.-]\d)",
    re.I | re.ASCII,
)
_ROMAN = re.compile(r"(?<!\w)(?:es_t)?(estado_[IVXL]+(?:_(?:[a-d]|\d+|cont?))?)(?!\w)", re.I)
_EDITION = re.compile(r"(?:taxonom[ií]a\s*:\s*|^estados de +)([a-z][\w.-]*\d)\b", re.I)
_RENDERING = re.compile(r"-rend\.xml#(?:es|eba)_t([^#]+)$", re.I)


def _xml(payload: bytes) -> etree._Element:
    return etree.fromstring(
        payload, parser=etree.XMLParser(resolve_entities=False, no_network=True)
    )


def state_codes(text: str) -> set[str]:
    numeric = {f"{m[1]}_{m[2]}".upper() for m in _CODE.finditer(text)}
    return numeric | {m[1].upper() for m in _ROMAN.finditer(text)}


def presentation_codes(payload: bytes) -> list[str]:
    """Only actual table locators count, never groups or cross-table formula refs."""
    result = set()
    for locator in _xml(payload).iter("{*}loc"):
        href = locator.get("{http://www.w3.org/1999/xlink}href", "")
        if match := _RENDERING.search(href):
            # Older BSI linkbases use "uem1a" where newer ones use "uem1.a".
            table = re.sub(r"^(uem\d+)([a-z])$", r"\1.\2", match[1], flags=re.I)
            result.update(state_codes(table))
    return sorted(result)


def index_presentations(entries: list[dict], cache: Path) -> dict[str, list[str]]:
    index = {}
    for entry in entries:
        url = entry["url"]
        parsed = urlsplit(url)
        if (
            parsed.hostname != "www.bde.es"
            or not re.fullmatch(r"/es/fr/xbrl/fws/[\w./-]+\.xsd", parsed.path)
            or ".." in parsed.path
        ):
            continue
        xsd = cache / parsed.hostname / parsed.path.lstrip("/")
        pre = xsd.with_name(xsd.stem + "-pre.xml")
        if pre.is_file() and (codes := presentation_codes(pre.read_bytes())):
            index[url] = codes
    return index


def _text(node: etree._Element) -> str:
    return "".join(t.text or "" for t in node.iter("{*}t"))


def workbook_text(path: Path) -> Iterator[str]:
    """Use referenced strings only. Ignore stale shared strings, formulas and macros."""
    with ZipFile(path) as book:
        if sum(item.file_size for item in book.infolist()) > 96 * 1024 * 1024:
            raise ValueError("Workbook too large")
        for sheet in _xml(book.read("xl/workbook.xml")).iter("{*}sheet"):
            yield sheet.get("name", "")
        strings = []
        if "xl/sharedStrings.xml" in book.namelist():
            strings = [_text(s) for s in _xml(book.read("xl/sharedStrings.xml")).iter("{*}si")]
        for name in book.namelist():
            if not re.fullmatch(r"xl/worksheets/sheet\d+\.xml", name):
                continue
            for cell in _xml(book.read(name)).iter("{*}c"):
                kind = cell.get("t")
                if kind == "inlineStr":
                    yield _text(cell)
                elif kind in ("s", "str"):
                    value = cell.findtext("{*}v") or ""
                    if kind == "str":
                        yield value
                    elif value.isdecimal() and int(value) < len(strings):
                        yield strings[int(value)]


def pdf_text(path: Path) -> Iterator[str]:
    from PySide6.QtPdf import QPdfDocument

    document = QPdfDocument()
    try:
        if document.load(str(path)) != QPdfDocument.Error.None_:
            raise ValueError("Cannot load PDF")
        # BdE validation books can span thousands of pages. Tables of contents
        # and the taxonomy identifier appear at the beginning.
        for page in range(min(document.pageCount(), 40)):
            yield document.getAllText(page).text()
    finally:
        document.close()


def extract_document(path: Path) -> dict:
    suffix = path.suffix.lower()
    if suffix not in (".pdf", ".xlsx"):
        raise ValueError("Unsupported reporting document")
    codes, editions = set(), set()
    for text in pdf_text(path) if suffix == ".pdf" else workbook_text(path):
        codes.update(state_codes(text))
        editions.update(
            m[1].lower() for m in _EDITION.finditer(text) if any(c.isdigit() for c in m[1])
        )
    return {"codes": sorted(codes), "editions": sorted(editions)}


def vocabulary(entries: dict[str, list[str]]) -> set[str]:
    codes = set()
    for tables in entries.values():
        for code in tables:
            codes.add(code)
            while re.search(r"\.[A-Z]$", code):
                code = code[:-2]
                codes.add(code)
    return codes


def same_revision(file: dict, evidence: dict) -> bool:
    if not file.get("contentLength") or file["contentLength"] != evidence.get("contentLength"):
        return False
    try:
        delta = parsedate_to_datetime(file["lastModified"]) - parsedate_to_datetime(
            evidence["lastModified"]
        )
        return abs(delta.total_seconds()) <= 2
    except (KeyError, TypeError, ValueError, OverflowError):
        return False


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


_MAX_BYTES = 16 * 1024 * 1024


def _download(file: dict, allowed: set[str]) -> dict | None:
    url = file["url"]
    parsed = urlsplit(url)
    suffix = Path(parsed.path).suffix.lower()
    if not (
        parsed.scheme == "https"
        and parsed.netloc == "www.bde.es"
        and parsed.path.startswith("/f/")
        and suffix in (".pdf", ".xlsx")
        and 0 < (file.get("contentLength") or 0) <= _MAX_BYTES
        and file.get("lastModified")
    ):
        return None
    context = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    opener = build_opener(_NoRedirect, HTTPSHandler(context=context))
    with opener.open(url, timeout=10) as response:
        payload = response.read(_MAX_BYTES + 1)
        revision = {
            "contentLength": len(payload),
            "lastModified": response.headers.get("Last-Modified"),
        }
    if not same_revision(file, revision):
        return None
    with TemporaryDirectory() as folder:
        path = Path(folder) / ("report" + suffix)
        path.write_bytes(payload)
        result = extract_document(path)
    result["codes"] = sorted(allowed.intersection(result["codes"]))
    return {**revision, **result}


def refresh_index(
    catalog: dict,
    index: dict,
    *,
    cache: Path | None = None,
    should_cancel: Callable[[], bool] | None = None,
    limit: int | None = None,
) -> dict:
    entries = dict(index["entries"])
    if cache:
        points = [ep for t in catalog["taxonomies"] for ep in t["entryPoints"]]
        entries.update(index_presentations(points, cache))
    allowed = vocabulary(entries)
    # A new table vocabulary may reveal codes previously filtered as noise.
    docs = dict(index["documents"]) if allowed == vocabulary(index["entries"]) else {}
    files = {f["url"]: f for m in catalog["reportingModules"] for f in m["files"]}
    pending = [f for url, f in files.items() if not same_revision(f, docs.get(url, {}))]
    pending.sort(key=lambda f: not f.get("isUpdatedSinceLastCheck"))
    started = time.monotonic()

    def fetch(file: dict) -> tuple[str, dict | None]:
        if (limit is not None and time.monotonic() - started >= limit) or (
            should_cancel and should_cancel()
        ):
            return file["url"], None
        try:
            return file["url"], _download(file, allowed)
        except Exception as exc:
            # One broken workbook or unavailable PDF must not invalidate a scrape.
            logging.getLogger(__name__).warning("Cannot index %s: %s", file["url"], exc)
            return file["url"], None

    with ThreadPoolExecutor(max_workers=3) as pool:
        for url, evidence in pool.map(fetch, pending):
            if evidence:
                docs[url] = evidence
    return {"entries": entries, "documents": docs}


def save_index(path: Path, index: dict) -> None:
    # One line per source keeps reviews and incremental diffs manageable.
    sections = []
    for key in ("entries", "documents"):
        lines = [
            f"    {json.dumps(url)}: {json.dumps(value, sort_keys=True)}"
            for url, value in sorted(index[key].items())
        ]
        sections.append('  "' + key + '": {\n' + ",\n".join(lines) + "\n  }")
    path.write_text("{\n" + ",\n".join(sections) + "\n}\n", encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Index reporting documents using cached BdE presentations."
    )
    parser.add_argument("catalog", type=Path)
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    catalog = json.loads(args.catalog.read_text(encoding="utf-8"))
    index = (
        json.loads(args.output.read_text(encoding="utf-8"))
        if args.output.exists()
        else {
            "entries": {},
            "documents": {},
        }
    )
    save_index(args.output, refresh_index(catalog, index, cache=args.cache))


if __name__ == "__main__":
    main()
