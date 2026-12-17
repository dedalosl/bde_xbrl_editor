"""TaxonomyLoader — orchestrates full DTS discovery, parsing, and assembly.

Progress is reported via a plain Python callback (no Qt dependency) so the
taxonomy module remains PySide6-free.
"""

from __future__ import annotations

import os
import re
from collections import deque
from collections.abc import Callable, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime
from functools import cache
from io import BytesIO
from pathlib import Path
from typing import Any

from lxml import etree

from bde_xbrl_editor.paths import iter_existing_cache_roots
from bde_xbrl_editor.taxonomy.cache import TaxonomyCache
from bde_xbrl_editor.taxonomy.constants import (
    ARCROLE_ALL,
    ARCROLE_ASSERTION_SATISFIED_MESSAGE,
    ARCROLE_ASSERTION_UNSATISFIED_MESSAGE,
    ARCROLE_DIMENSION_DEFAULT,
    ARCROLE_DIMENSION_DOMAIN,
    ARCROLE_DOMAIN_MEMBER,
    ARCROLE_ELEMENT_LABEL,
    ARCROLE_HYPERCUBE_DIMENSION,
    ARCROLE_NOT_ALL,
    NS_LINK,
    NS_TABLE_NAMESPACES,
    NS_XBRLDT,
    NS_XBRLI,
    NS_XSD,
)
from bde_xbrl_editor.taxonomy.discovery import (
    _resolve_href,
    _should_skip_linkbase,
    discover_dts,
    find_taxonomy_cache_root,
)
from bde_xbrl_editor.taxonomy.label_resolver import LabelResolver
from bde_xbrl_editor.taxonomy.linkbases.assertion_resources import (
    parse_assertion_resource_linkbase,
)
from bde_xbrl_editor.taxonomy.linkbases.calculation import (
    parse_calculation_linkbase,
    parse_calculation_linkbase_from_root,
)
from bde_xbrl_editor.taxonomy.linkbases.custom_functions import (
    linkbase_contains_custom_functions,
    parse_custom_function_linkbase,
)
from bde_xbrl_editor.taxonomy.linkbases.definition import parse_definition_linkbase
from bde_xbrl_editor.taxonomy.linkbases.formula import (
    formula_document_alias,
    formula_document_key,
    formula_locator_targets,
    linkbase_contains_formula_assertions,
    parse_assertion_table_mappings,
    parse_formula_linkbase,
    parse_formula_linkbase_bundle,
)
from bde_xbrl_editor.taxonomy.linkbases.generic_label import parse_generic_label_linkbase
from bde_xbrl_editor.taxonomy.linkbases.label import parse_label_linkbase
from bde_xbrl_editor.taxonomy.linkbases.presentation import (
    PresentationLinkbaseParseResult,
    parse_presentation_linkbase,
)
from bde_xbrl_editor.taxonomy.linkbases.table import parse_table_linkbase
from bde_xbrl_editor.taxonomy.models import (
    AssertionTextResource,
    CalculationArc,
    Concept,
    CustomFunctionDefinition,
    DeferredFormulaPlan,
    DefinitionArc,
    DimensionModel,
    DomainMember,
    FormulaAssertion,
    FormulaAssertionSet,
    FormulaOutputDefinition,
    HypercubeModel,
    QName,
    SchemaElementDefaults,
    TableDefinitionPWD,
    TaxonomyMetadata,
    TaxonomyParseError,
    TaxonomyStructure,
    UnsupportedTaxonomyFormatError,
)
from bde_xbrl_editor.taxonomy.persistent_cache import (
    PersistentTaxonomyCache,
    PreparedTaxonomySnapshot,
    ResolutionTrace,
    snapshot_writer,
)
from bde_xbrl_editor.taxonomy.schema import (
    XBRL_SG_ROOTS,
    build_global_named_type_registry,
    build_named_type_base_map,
    collect_schema_element_defaults,
    extract_concept_enumerations_for_schema,
    extract_monetary_value_type_qnames,
    parse_schema_raw,
)
from bde_xbrl_editor.taxonomy.settings import CacheMode, LoaderSettings
from bde_xbrl_editor.taxonomy.xml_utils import parse_xml_file
from bde_xbrl_editor.taxonomy.zip_cache import (
    archive_glob,
    observe_catalog_resolution,
    relative_archive_url,
    staged_entry_url,
    zip_cache_revision,
)

ProgressCallback = Callable[[str, int, int], None]
FormulaChunkCallback = Callable[[Any], None]
FormulaCancelCallback = Callable[[], bool]

# Total loading steps for progress reporting.
_TOTAL_STEPS = 10

_NS_XLINK = "http://www.w3.org/1999/xlink"
_XSD_ELEMENT = f"{{{NS_XSD}}}element"
_XSD_COMPLEX_TYPE = f"{{{NS_XSD}}}complexType"
_XSD_SIMPLE_TYPE = f"{{{NS_XSD}}}simpleType"

_XBRLI_PREFIX_COLON_RE = re.compile(r"\bxbrli\s*:")
_XBRLI_INSTANCE_IMPORT_NS_RE = re.compile(
    r"""namespace\s*=\s*["']http://www\.xbrl\.org/2003/instance["']""",
    re.IGNORECASE,
)


def _is_true(raw: str | None) -> bool:
    return str(raw or "").strip().lower() in {"true", "1"}


def _schema_declares_xsd_model_tags(path: Path) -> bool:
    """True when the file looks like a vocabulary/taxonomy schema (not an empty shell)."""
    try:
        snippet = path.read_text(encoding="utf-8", errors="ignore")[:524_288]
    except OSError:
        return False
    return bool(
        re.search(r"<\s*(?:xs:)?(?:element|simpleType|complexType)\b", snippet, re.IGNORECASE)
    )


def _schema_text_references_xbrl_linkbase_namespace(path: Path) -> bool:
    """True when the XSD text references the XBRL linkbase namespace URI."""
    try:
        snippet = path.read_text(encoding="utf-8", errors="ignore")[:524_288]
    except OSError:
        return False
    return NS_LINK in snippet


_XSD_APPINFO = f"{{{NS_XSD}}}appinfo"
_EMBEDDED_LINKBASE = f"{{{NS_LINK}}}linkbase"


def _parse_embedded_calculation_linkbases(
    roots: dict[Path, etree._Element],
    concept_id_map: dict[str, QName],
) -> dict[str, list[CalculationArc]]:
    """Parse calculation links embedded in XSD annotation/appinfo."""
    merged: dict[str, list[CalculationArc]] = {}
    for root in roots.values():
        for appinfo in root.iter(_XSD_APPINFO):
            for child in appinfo:
                if child.tag != _EMBEDDED_LINKBASE:
                    continue
                parsed = parse_calculation_linkbase_from_root(child, concept_id_map)
                for elr, arc_list in parsed.items():
                    merged.setdefault(elr, []).extend(arc_list)
    return merged


def _schema_embeds_linkbase_or_role_declarations(path: Path) -> bool:
    """Return True when XSD text contains XBRL link metadata from the DTS model."""
    try:
        snippet = path.read_text(encoding="utf-8", errors="ignore")[:524_288]
    except OSError:
        return False
    return any(
        marker in snippet
        for marker in (
            "link:linkbaseRef",
            "link:roleType",
            "link:arcroleType",
        )
    )


def _schema_text_references_xbrl_instance_model(path: Path) -> bool:
    """Return True when XSD text ties to the XBRL instance schema model.

    Segment-only vocabulary schemas (XBRL conformance 302.01) often declare
    ``xmlns:xbrli`` for documentation but do not reference ``xbrli:`` QNames or
    import the instance namespace. Stub files such as ``Nautilus.xsd`` do, and
    must still be rejected when they yield no item/tuple concepts.
    """
    try:
        snippet = path.read_text(encoding="utf-8", errors="ignore")[:524_288]
    except OSError:
        return False
    return bool(_XBRLI_PREFIX_COLON_RE.search(snippet))


def _schema_defines_xbrli_item_type(path: Path) -> bool:
    try:
        snippet = path.read_text(encoding="utf-8", errors="ignore")[:524_288]
    except OSError:
        return False
    return bool(re.search(r"""base\s*=\s*["']xbrli:[A-Za-z0-9]+ItemType["']""", snippet))


def _sniff_linkbase_type(path: Path, root: etree._Element | None = None) -> str:
    """Return a crude type string for a linkbase file: label/generic/pres/calc/def/table/unknown.

    Formula / validation assertions are **not** classified here; they are detected
    structurally via :func:`linkbase_contains_formula_assertions` on every discovered
    ``.xml`` linkbase (see ``_do_load``).
    """
    name = path.stem.lower()
    if re.search(r"(?:^|[-_])pre(?:sentation)?(?:$|[-_])", name):
        return "pres"
    if "label" in name or "lab" in name:
        if "gen" in name:
            return "generic"
        return "label"
    if "pres" in name or "presentation" in name:
        return "pres"
    if "calc" in name or "calculation" in name:
        return "calc"
    if "def" in name or "definition" in name:
        return "def"
    if "table" in name or "tbl" in name or "rend" in name:
        return "table"

    try:
        if root is None:
            events = etree.iterparse(BytesIO(path.read_bytes()), events=("start",))
            elements = (element for _, element in events)
        else:
            elements = root.iter(tag=etree.Element)
        for el in elements:
            tag = str(el.tag)
            local = tag.split("}")[-1] if "}" in tag else tag
            if local == "presentationLink":
                return "pres"
            if any(table_ns in tag for table_ns in NS_TABLE_NAMESPACES):
                return "table"
    except Exception:  # noqa: BLE001
        pass
    return "unknown"


def _classify_linkbases(
    linkbase_paths: list[Path], known_types: dict[Path, str] | None = None,
) -> dict[str, list[Path]]:
    """Group linkbase paths by type while preserving the original order."""
    classified = {
        "label": [],
        "generic": [],
        "pres": [],
        "calc": [],
        "def": [],
        "table": [],
        "unknown": [],
    }
    for path in linkbase_paths:
        lb_type = (known_types or {}).get(path) or _sniff_linkbase_type(path)
        classified.setdefault(lb_type, []).append(path)
    return classified


def _find_companion_tab_presentation_linkbases(
    entry_point: Path,
    known_linkbases: list[Path],
    settings: LoaderSettings | None = None,
) -> list[Path]:
    """Find sibling ``tab/*pre*.xml`` files that DTS discovery may miss."""
    known = set(known_linkbases)
    search_roots: list[Path] = []
    if entry_point.parent.name in {"mod", "tab"}:
        search_roots.append(entry_point.parent.parent)
    search_roots.append(entry_point.parent)

    discovered: list[Path] = []
    seen: set[Path] = set()
    for root in search_roots:
        tab_dir = root / "tab"
        paths = set(tab_dir.glob("*pre*.xml"))
        if settings is not None and settings.cache_mode == "zip":
            cache_root = find_taxonomy_cache_root(entry_point)
            remote = relative_archive_url(tab_dir.resolve(), cache_root, settings.local_catalog)
            if remote is not None:
                roots = (cache_root,) if cache_root is not None else ()
                paths.update(archive_glob(remote, "*pre*.xml", settings.local_catalog, roots))
        for path in sorted(paths):
            if path in known or path in seen:
                continue
            if _sniff_linkbase_type(path) != "pres":
                continue
            seen.add(path)
            discovered.append(path)
    return discovered


def _build_group_table_order(
    presentation_results: list[PresentationLinkbaseParseResult],
) -> dict[str, int]:
    """Compute flat table order from already-parsed presentation metadata."""
    children: dict[str, list[tuple[float, str]]] = {}
    rend_fragments: set[str] = set()
    fallback_roots: list[str] = []
    child_fragments: set[str] = set()

    for result in presentation_results:
        for parent, child_entries in result.group_table_children.items():
            children.setdefault(parent, []).extend(child_entries)
            child_fragments.update(child for _, child in child_entries)
        rend_fragments.update(result.group_table_rend_fragments)
        if (
            result.group_table_root_fragment is not None
            and result.group_table_root_fragment not in fallback_roots
        ):
            fallback_roots.append(result.group_table_root_fragment)

    if not children:
        return {}

    for parent in children:
        children[parent].sort(key=lambda item: item[0])

    root_fragments = [parent for parent in children if parent not in child_fragments]
    if not root_fragments:
        root_fragments = [root for root in fallback_roots if root in children]
    else:
        for root in fallback_roots:
            if root in children and root not in root_fragments:
                root_fragments.append(root)

    if not root_fragments:
        root_fragments = list(children)

    flat_order: dict[str, int] = {}
    counter = 0
    visited: set[str] = set()

    for root_fragment in root_fragments:
        stack: list[str] = [root_fragment]
        while stack:
            node = stack.pop()
            if node in visited:
                continue
            visited.add(node)
            if node in rend_fragments:
                flat_order[node] = counter
                counter += 1
            for _, child_frag in reversed(children.get(node, [])):
                if child_frag not in visited:
                    stack.append(child_frag)
    return flat_order


def _preferred_group_table_results(
    presentation_results: list[tuple[Path, PresentationLinkbaseParseResult]],
) -> list[PresentationLinkbaseParseResult]:
    """Choose the presentation results that should drive table ordering.

    When a taxonomy ships both a module-level ``*-pre.xml`` and a dedicated
    ``tab/tab-pre.xml``, the latter reflects the table browser order users
    expect. Prefer presentation linkbases discovered under a ``tab`` folder
    when they provide ``group-table`` metadata; otherwise fall back to every
    presentation result that contains such metadata.
    """

    tab_results = [
        result
        for path, result in presentation_results
        if result.group_table_children and "tab" in path.parts
    ]
    if tab_results:
        return tab_results
    return [result for _path, result in presentation_results if result.group_table_children]


def _find_cache_root(entry_point: Path) -> Path | None:
    """Return the nearest ancestor named ``cache`` for *entry_point*, if any."""
    for parent in entry_point.resolve().parents:
        if parent.name == "cache":
            return parent
    return None


def _loader_cache_key(entry_point: Path, seed_paths: tuple[Path, ...]) -> str:
    cache_key = str(entry_point)
    if seed_paths:
        seed_key = ";".join(str(path) for path in seed_paths)
        cache_key = f"{cache_key}|linkbase-seeds={seed_key}"
    return cache_key


def _normalize_seed_paths(seed_paths: list[Path] | tuple[Path, ...] | None) -> tuple[Path, ...]:
    return tuple(sorted({Path(path).resolve() for path in (seed_paths or ())}))


def _infer_local_catalog_from_cache(entry_point: Path) -> dict[str, Path]:
    """Infer a URL-prefix mapping for the cache host that contains *entry_point*.

    Other mirrored hosts (e.g. ``www.eba.europa.eu``) are resolved on demand during
    DTS discovery via :func:`bde_xbrl_editor.taxonomy.discovery.find_taxonomy_cache_root`
    so we do not pre-register every directory under ``cache/``.
    """
    cache_root = _find_cache_root(entry_point)
    if cache_root is None or not cache_root.is_dir():
        return {}

    try:
        host = entry_point.resolve().relative_to(cache_root).parts[0]
    except ValueError:
        return {}
    host_dir = cache_root / host
    if not host_dir.is_dir():
        return {}

    catalog: dict[str, Path] = {}
    for scheme in ("http", "https", "ftp"):
        catalog[f"{scheme}://{host}/"] = host_dir
    return catalog


def _build_concept_id_map(concepts: dict[QName, Concept]) -> dict[str, QName]:
    """Build a map from XML id-style fragment → QName.

    XBRL uses element @id attributes of the form "{prefix}_{localName}" or
    just "{localName}" as XLink locator href fragments.

    This map is the *fallback* used by parse_definition_linkbase when the
    primary namespace-qualified lookup (which uses the schema URL from the
    locator href) cannot resolve a concept — e.g. because the schema that
    declares it was not reached via xs:import discovery.

    When multiple concepts share the same xml:id (e.g. a dimension in
    dict/dim/dim.xsd and a domain member in dict/dom/exp.xsd both declare
    id="eba_NAC"), xbrldt:dimensionItem / xbrldt:hypercubeItem concepts must
    win so that the fallback still returns the structurally-correct concept.
    Achieve this by sorting so dimensional concepts are written last and
    therefore overwrite any earlier entry with the same key.
    """

    def _sg_priority(item: tuple[QName, Concept]) -> int:
        sg = item[1].substitution_group
        return 1 if (sg and sg.namespace == NS_XBRLDT) else 0

    id_map: dict[str, QName] = {}
    for qname, concept in sorted(concepts.items(), key=_sg_priority):
        # Standard XBRL id: prefixed or bare local name
        id_map[qname.local_name] = qname
        if qname.prefix:
            id_map[f"{qname.prefix}_{qname.local_name}"] = qname
        # Also add namespace-derived prefix
        ns_short = qname.namespace.rstrip("/").split("/")[-1].replace("-", "").replace(".", "")[:8]
        id_map[f"{ns_short}_{qname.local_name}"] = qname
        # Use the actual @id attribute from the XSD element (most reliable)
        if concept.xml_id:
            id_map[concept.xml_id] = qname
    return id_map


def _build_concept_prefix_map(concepts: dict[QName, Concept]) -> dict[str, str]:
    """Return preferred QName prefixes declared by parsed taxonomy concepts."""
    prefix_map: dict[str, str] = {}
    for qname in concepts:
        if qname.prefix and qname.namespace:
            prefix_map.setdefault(qname.prefix, qname.namespace)
    return prefix_map


def _build_schema_prefix_map(
    schema_paths: list[Path], roots: dict[Path, etree._Element] | None = None,
) -> dict[str, str]:
    """Return prefix declarations from DTS schema roots."""
    prefix_map: dict[str, str] = {}
    for schema_path in schema_paths:
        try:
            root = roots[schema_path] if roots is not None else parse_xml_file(schema_path).getroot()
        except (OSError, etree.XMLSyntaxError):
            continue
        for prefix, namespace in (root.nsmap or {}).items():
            if prefix and namespace:
                prefix_map.setdefault(prefix, namespace)
    return prefix_map


def _extract_metadata(entry_point: Path, declared_languages: list[str], root: etree._Element) -> TaxonomyMetadata:
    """Extract taxonomy name, version, publisher from the entry-point schema annotations."""
    name = entry_point.stem
    version = ""
    publisher = ""
    period_type = None

    try:
        # Try to find annotation/documentation with taxonomy info
        for doc in root.iter("{http://www.w3.org/2001/XMLSchema}documentation"):
            text = (doc.text or "").strip()
            if text:
                name = text[:80]
                break
        # Version from schema @version attribute
        version = root.get("version", "")
    except Exception:  # noqa: BLE001
        pass

    return TaxonomyMetadata(
        name=name or entry_point.stem,
        version=version or "unknown",
        publisher=publisher or "unknown",
        entry_point_path=entry_point,
        loaded_at=datetime.now(),
        declared_languages=tuple(sorted(set(declared_languages))),
        period_type=period_type,
    )


def _best_assertion_resources(
    resources: list[AssertionTextResource],
    *,
    arcrole: str,
    language_preference: list[str],
) -> tuple[AssertionTextResource, ...]:
    """Select the best assertion resources for one arcrole."""
    matched = [resource for resource in resources if resource.arcrole == arcrole]
    if not matched:
        return ()

    for language in language_preference:
        localized = [resource for resource in matched if resource.language == language]
        if localized:
            return tuple(sorted(localized, key=lambda item: item.priority, reverse=True))

    return tuple(sorted(matched, key=lambda item: item.priority, reverse=True))


def _collect_schema_fragment_index(
    roots: dict[Path, etree._Element],
) -> tuple[dict[tuple[str, str], tuple[QName, bool]], dict[tuple[str, str], str]]:
    """Index schema fragments needed for xbrldt:typedDomainRef checks."""
    global_elements: dict[tuple[str, str], tuple[QName, bool]] = {}
    fragment_kinds: dict[tuple[str, str], str] = {}

    for schema_path, root in roots.items():
        schema_key = str(schema_path)
        target_ns = root.get("targetNamespace", "")

        for child in root:
            if not isinstance(child.tag, str):
                continue
            fragment = child.get("id")
            if child.tag == _XSD_ELEMENT:
                name = child.get("name")
                if name:
                    fragment = fragment or name
                    if fragment:
                        qname = QName(namespace=target_ns, local_name=name)
                        global_elements[(schema_key, fragment)] = (
                            qname,
                            _is_true(child.get("abstract")),
                        )
                        fragment_kinds[(schema_key, fragment)] = "global-element"
                continue
            if child.tag in {_XSD_COMPLEX_TYPE, _XSD_SIMPLE_TYPE} and fragment:
                fragment_kinds[(schema_key, fragment)] = "type"

        for el in root.iter(_XSD_ELEMENT):
            if el.getparent() is root:
                continue
            fragment = el.get("id")
            if fragment:
                fragment_kinds.setdefault((schema_key, fragment), "local-element")

    return global_elements, fragment_kinds


def _resolve_typed_domain_ref_path(
    source_schema_path: str | None,
    typed_domain_ref: str,
    local_catalog: dict[str, Path] | None = None,
    *,
    cache_root: Path | None = None,
    cache_mode: CacheMode = "folders",
) -> Path | None:
    if not source_schema_path or "#" not in typed_domain_ref:
        return None
    ref_path, _fragment = typed_domain_ref.rsplit("#", 1)
    if not ref_path:
        return Path(source_schema_path).resolve()
    return _resolve_href(
        ref_path,
        Path(source_schema_path).parent,
        LoaderSettings(local_catalog=local_catalog, cache_mode=cache_mode),
        cache_root=cache_root,
    )


def _apply_and_check_typed_domain_refs(
    concepts: dict[QName, Concept],
    dimension_qnames: set[QName],
    roots: dict[Path, etree._Element],
    local_catalog: dict[str, Path] | None = None,
    *,
    cache_root: Path | None = None,
    cache_mode: CacheMode = "folders",
) -> dict[QName, Concept]:
    """Validate typedDomainRef syntax rules and attach resolved domain elements."""
    if not any(concept.typed_domain_ref for concept in concepts.values()):
        return concepts
    global_elements, fragment_kinds = _collect_schema_fragment_index(roots)
    dts_schema_paths = {str(path) for path in roots}
    updated: dict[QName, Concept] = {}

    for qname, concept in concepts.items():
        typed_domain_ref = concept.typed_domain_ref
        if not typed_domain_ref:
            updated[qname] = concept
            continue

        if qname not in dimension_qnames:
            raise TaxonomyParseError(
                file_path=concept.schema_path or "",
                message=(
                    "xbrldte:TypedDomainRefError: "
                    f"typedDomainRef appears on non-dimension declaration {qname}"
                ),
            )

        target_path = _resolve_typed_domain_ref_path(
            concept.schema_path,
            typed_domain_ref,
            local_catalog,
            cache_root=cache_root,
            cache_mode=cache_mode,
        )
        if target_path is None or "#" not in typed_domain_ref:
            raise TaxonomyParseError(
                file_path=concept.schema_path or "",
                message=(
                    "xbrldte:TypedDimensionError: "
                    f"typedDomainRef '{typed_domain_ref}' does not locate a global element"
                ),
            )
        _ref_path, fragment = typed_domain_ref.rsplit("#", 1)
        target_key = str(target_path)
        if target_key not in dts_schema_paths:
            raise TaxonomyParseError(
                file_path=concept.schema_path or "",
                message=(
                    "xbrldte:OutOfDTSSchemaError: "
                    f"typedDomainRef '{typed_domain_ref}' points outside the DTS"
                ),
            )

        element_info = global_elements.get((target_key, fragment))
        if element_info is None:
            kind = fragment_kinds.get((target_key, fragment), "missing")
            raise TaxonomyParseError(
                file_path=concept.schema_path or "",
                message=(
                    "xbrldte:TypedDimensionError: "
                    f"typedDomainRef '{typed_domain_ref}' locates {kind}, not a "
                    "non-abstract global element"
                ),
            )

        typed_domain_element, is_abstract = element_info
        if is_abstract:
            raise TaxonomyParseError(
                file_path=concept.schema_path or "",
                message=(
                    "xbrldte:TypedDimensionError: "
                    f"typedDomainRef '{typed_domain_ref}' locates an abstract element"
                ),
            )

        updated[qname] = replace(concept, typed_domain_element=typed_domain_element)

    return updated


_SG_HYPERCUBE = QName(NS_XBRLDT, "hypercubeItem")
_SG_DIMENSION = QName(NS_XBRLDT, "dimensionItem")

# XBRL 2.1 §5.1.3 — predefined roles that are always resolved without needing a roleRef.
_PREDEFINED_XBRL_ROLES: frozenset[str] = frozenset(
    {
        "http://www.xbrl.org/2003/role/link",
        "http://www.xbrl.org/2003/role/label",
        "http://www.xbrl.org/2003/role/terseLabel",
        "http://www.xbrl.org/2003/role/verboseLabel",
        "http://www.xbrl.org/2003/role/positiveLabel",
        "http://www.xbrl.org/2003/role/positiveTerseLabel",
        "http://www.xbrl.org/2003/role/positiveVerboseLabel",
        "http://www.xbrl.org/2003/role/negativeLabel",
        "http://www.xbrl.org/2003/role/negativeTerseLabel",
        "http://www.xbrl.org/2003/role/negativeVerboseLabel",
        "http://www.xbrl.org/2003/role/zeroLabel",
        "http://www.xbrl.org/2003/role/zeroTerseLabel",
        "http://www.xbrl.org/2003/role/zeroVerboseLabel",
        "http://www.xbrl.org/2003/role/totalLabel",
        "http://www.xbrl.org/2003/role/periodStartLabel",
        "http://www.xbrl.org/2003/role/periodEndLabel",
        "http://www.xbrl.org/2003/role/documentation",
        "http://www.xbrl.org/2003/role/definitionGuidance",
        "http://www.xbrl.org/2003/role/disclosureGuidance",
        "http://www.xbrl.org/2003/role/presentationGuidance",
        "http://www.xbrl.org/2003/role/measurementGuidance",
        "http://www.xbrl.org/2003/role/commentaryGuidance",
        "http://www.xbrl.org/2003/role/exampleGuidance",
        "http://www.xbrl.org/2003/role/reference",
        "http://www.xbrl.org/2003/role/definitionRef",
        "http://www.xbrl.org/2003/role/disclosureRef",
        "http://www.xbrl.org/2003/role/mandatoryDisclosureRef",
        "http://www.xbrl.org/2003/role/recommendedDisclosureRef",
        "http://www.xbrl.org/2003/role/unspecifiedDisclosureRef",
        "http://www.xbrl.org/2003/role/presentationRef",
        "http://www.xbrl.org/2003/role/measurementRef",
        "http://www.xbrl.org/2003/role/commentaryRef",
        "http://www.xbrl.org/2003/role/exampleRef",
    }
)


def _dimension_and_hypercube_qnames(
    concepts: dict[QName, Concept],
) -> tuple[set[QName], set[QName]]:
    """Return transitive dimension and hypercube concept sets."""
    sg_map: dict[QName, QName] = {
        q: c.substitution_group for q, c in concepts.items() if c.substitution_group is not None
    }
    dimension_qnames: set[QName] = set()
    hypercube_qnames: set[QName] = set()
    for q in concepts:
        sg = sg_map.get(q)
        while sg is not None:
            if sg == _SG_HYPERCUBE:
                hypercube_qnames.add(q)
                break
            if sg == _SG_DIMENSION:
                dimension_qnames.add(q)
                break
            sg = sg_map.get(sg)
    return dimension_qnames, hypercube_qnames


def _check_dimensional_constraints(
    concepts: dict[QName, Concept],
    definition_arcs: dict[str, list],
    hypercubes: list[HypercubeModel] | None = None,
    declared_roles: set[str] | None = None,
) -> None:
    """Check XBRL Dimensions 1.0 taxonomy structure constraints (xbrldte:* errors).

    Raises TaxonomyParseError with the appropriate xbrldte: error code in the
    message when a constraint is violated. The conformance runner's
    _match_outcome() detects these codes in the exception message.
    """
    # Compute transitive hypercube and dimension sets — a concept is a hypercube
    # (dimension) item if its substitution group chain reaches xbrldt:hypercubeItem
    # (xbrldt:dimensionItem), regardless of how many hops.
    dimension_qnames, hypercube_qnames = _dimension_and_hypercube_qnames(concepts)

    # Check 1: hypercube items (including transitive) must be abstract
    # (xbrldte:HypercubeElementIsNotAbstractError)
    for qname in hypercube_qnames:
        if not concepts[qname].abstract:
            raise TaxonomyParseError(
                file_path="",
                message=(
                    f"xbrldte:HypercubeElementIsNotAbstractError: "
                    f"Hypercube element {qname} must be abstract"
                ),
            )

    # Check 2: dimension items (including transitive) must be abstract
    # (xbrldte:DimensionElementIsNotAbstractError)
    for qname in dimension_qnames:
        if not concepts[qname].abstract:
            raise TaxonomyParseError(
                file_path="",
                message=(
                    f"xbrldte:DimensionElementIsNotAbstractError: "
                    f"Dimension element {qname} must be abstract"
                ),
            )

    dim_and_hc: set[QName] = hypercube_qnames | dimension_qnames

    # Track cross-ELR dimension-default combinations to detect too many defaults.
    # Per XBRL Dimensions §2.7.1.1, dimension-default relationships are NOT scoped
    # by ELR — a dimension may only have one default across the entire DTS.
    dim_defaults_seen: dict[QName, set[QName]] = {}

    for _elr, arcs in definition_arcs.items():
        for arc in arcs:
            arcrole = arc.arcrole

            # Check 3: source of hypercube-dimension arc must be a hypercube
            # (xbrldte:HypercubeDimensionSourceError)
            # Only enforced when the source concept is known to us — if its
            # declaring schema was not loaded (e.g. remote schema not cached)
            # the concept is absent from `concepts` and we cannot verify.
            if arcrole == ARCROLE_HYPERCUBE_DIMENSION:
                if arc.source in concepts and arc.source not in hypercube_qnames:
                    raise TaxonomyParseError(
                        file_path="",
                        message=(
                            f"xbrldte:HypercubeDimensionSourceError: "
                            f"Source of hypercube-dimension arc must be a hypercube item, "
                            f"got {arc.source}"
                        ),
                    )
                # Check 4: target of hypercube-dimension arc must be a dimension
                # (xbrldte:HypercubeDimensionTargetError)
                if arc.target in concepts and arc.target not in dimension_qnames:
                    raise TaxonomyParseError(
                        file_path="",
                        message=(
                            f"xbrldte:HypercubeDimensionTargetError: "
                            f"Target of hypercube-dimension arc must be a dimension item, "
                            f"got {arc.target}"
                        ),
                    )
                # Check: targetRole must be a declared role (xbrldte:TargetRoleNotResolvedError)
                if (
                    declared_roles is not None
                    and arc.target_role is not None
                    and arc.target_role not in declared_roles
                ):
                    raise TaxonomyParseError(
                        file_path="",
                        message=(
                            f"xbrldte:TargetRoleNotResolvedError: "
                            f"targetRole '{arc.target_role}' is not declared via a roleRef"
                        ),
                    )

            # Check 5: all/notAll arc constraints
            if arcrole in (ARCROLE_ALL, ARCROLE_NOT_ALL):
                # Check 5a: source must not be a hypercube or dimension item
                # (xbrldte:HasHypercubeSourceError)
                if arc.source in concepts and arc.source in dim_and_hc:
                    raise TaxonomyParseError(
                        file_path="",
                        message=(
                            f"xbrldte:HasHypercubeSourceError: "
                            f"Source of hasHypercube arc must be a primary item, "
                            f"got {arc.source}"
                        ),
                    )
                # Check 5b: target must be a hypercube (xbrldte:HasHypercubeTargetError)
                if arc.target in concepts and arc.target not in hypercube_qnames:
                    raise TaxonomyParseError(
                        file_path="",
                        message=(
                            f"xbrldte:HasHypercubeTargetError: "
                            f"Target of hasHypercube arc must be a hypercube item, "
                            f"got {arc.target}"
                        ),
                    )
                # Check 6: all/notAll arc must have contextElement attribute
                # (xbrldte:HasHypercubeMissingContextElementAttributeError)
                if arc.context_element is None:
                    raise TaxonomyParseError(
                        file_path="",
                        message=(
                            "xbrldte:HasHypercubeMissingContextElementAttributeError: "
                            "hasHypercube arc missing xbrldt:contextElement attribute"
                        ),
                    )
                # Check: targetRole must be a declared role (xbrldte:TargetRoleNotResolvedError)
                if (
                    declared_roles is not None
                    and arc.target_role is not None
                    and arc.target_role not in declared_roles
                ):
                    raise TaxonomyParseError(
                        file_path="",
                        message=(
                            f"xbrldte:TargetRoleNotResolvedError: "
                            f"targetRole '{arc.target_role}' is not declared via a roleRef"
                        ),
                    )

            # Check 7: source of dimension-domain arc must be a dimension item
            # (xbrldte:DimensionDomainSourceError)
            if arcrole == ARCROLE_DIMENSION_DOMAIN:
                if arc.source in concepts and (
                    arc.source not in dimension_qnames
                    or concepts[arc.source].typed_domain_ref is not None
                ):
                    raise TaxonomyParseError(
                        file_path="",
                        message=(
                            f"xbrldte:DimensionDomainSourceError: "
                            f"Source of dimension-domain arc must be an explicit dimension item, "
                            f"got {arc.source}"
                        ),
                    )
                # Check: target of dimension-domain arc must not be a hypercube or dimension
                # (xbrldte:DimensionDomainTargetError)
                if arc.target in concepts and arc.target in dim_and_hc:
                    raise TaxonomyParseError(
                        file_path="",
                        message=(
                            f"xbrldte:DimensionDomainTargetError: "
                            f"Target of dimension-domain arc must not be a hypercube or "
                            f"dimension item, got {arc.target}"
                        ),
                    )
                # Check: targetRole must be a declared role (xbrldte:TargetRoleNotResolvedError)
                if (
                    declared_roles is not None
                    and arc.target_role is not None
                    and arc.target_role not in declared_roles
                ):
                    raise TaxonomyParseError(
                        file_path="",
                        message=(
                            f"xbrldte:TargetRoleNotResolvedError: "
                            f"targetRole '{arc.target_role}' is not declared via a roleRef"
                        ),
                    )

            # Check: domain-member arc source/target must not be hypercube or dimension
            if arcrole == ARCROLE_DOMAIN_MEMBER:
                if arc.source in concepts and arc.source in dim_and_hc:
                    raise TaxonomyParseError(
                        file_path="",
                        message=(
                            f"xbrldte:DomainMemberSourceError: "
                            f"Source of domain-member arc must not be a hypercube or "
                            f"dimension item, got {arc.source}"
                        ),
                    )
                if arc.target in concepts and arc.target in dim_and_hc:
                    raise TaxonomyParseError(
                        file_path="",
                        message=(
                            f"xbrldte:DomainMemberTargetError: "
                            f"Target of domain-member arc must not be a hypercube or "
                            f"dimension item, got {arc.target}"
                        ),
                    )
                # Check: targetRole must be a declared role (xbrldte:TargetRoleNotResolvedError)
                if (
                    declared_roles is not None
                    and arc.target_role is not None
                    and arc.target_role not in declared_roles
                ):
                    raise TaxonomyParseError(
                        file_path="",
                        message=(
                            f"xbrldte:TargetRoleNotResolvedError: "
                            f"targetRole '{arc.target_role}' is not declared via a roleRef"
                        ),
                    )

            # Check 8: dimension-default arcs
            # (xbrldte:TooManyDefaultMembersError, DimensionDefaultSourceError,
            #  DimensionDefaultTargetError)
            if arcrole == ARCROLE_DIMENSION_DEFAULT:
                # Source must be a dimension item (xbrldte:DimensionDefaultSourceError)
                if arc.source in concepts and arc.source not in dimension_qnames:
                    raise TaxonomyParseError(
                        file_path="",
                        message=(
                            f"xbrldte:DimensionDefaultSourceError: "
                            f"Source of dimension-default arc must be a dimension item, "
                            f"got {arc.source}"
                        ),
                    )
                # Target must not be a hypercube or dimension item (xbrldte:DimensionDefaultTargetError)
                if arc.target in concepts and arc.target in dim_and_hc:
                    raise TaxonomyParseError(
                        file_path="",
                        message=(
                            f"xbrldte:DimensionDefaultTargetError: "
                            f"Target of dimension-default arc must not be a hypercube or "
                            f"dimension item, got {arc.target}"
                        ),
                    )
                # Track per-dimension (cross-ELR) to detect too many defaults.
                targets = dim_defaults_seen.setdefault(arc.source, set())
                targets.add(arc.target)
                if len(targets) > 1:
                    raise TaxonomyParseError(
                        file_path="",
                        message=(
                            f"xbrldte:TooManyDefaultMembersError: "
                            f"Dimension {arc.source} has more than one default member "
                            f"across the DTS"
                        ),
                    )

    _check_drs_directed_cycles(definition_arcs)
    if hypercubes is not None:
        _check_primary_item_polymorphism(definition_arcs, hypercubes)


def _check_drs_directed_cycles(definition_arcs: dict[str, list[DefinitionArc]]) -> None:
    drs_elrs = {
        arc.target_role or elr
        for elr, arcs in definition_arcs.items()
        for arc in arcs
        if arc.arcrole in (ARCROLE_ALL, ARCROLE_NOT_ALL)
    }
    if not drs_elrs:
        return

    graph: dict[QName, set[QName]] = {}
    for start_elr in drs_elrs:
        reachable_elrs: set[str] = set()
        queue: deque[str] = deque([start_elr])
        while queue:
            elr = queue.popleft()
            if elr in reachable_elrs:
                continue
            reachable_elrs.add(elr)
            for arc in definition_arcs.get(elr, []):
                if (
                    arc.arcrole
                    in (
                        ARCROLE_HYPERCUBE_DIMENSION,
                        ARCROLE_DIMENSION_DOMAIN,
                        ARCROLE_DOMAIN_MEMBER,
                    )
                    and arc.target_role
                ):
                    queue.append(arc.target_role)

        for elr in reachable_elrs:
            for arc in definition_arcs.get(elr, []):
                if arc.arcrole in (ARCROLE_DIMENSION_DOMAIN, ARCROLE_DOMAIN_MEMBER):
                    graph.setdefault(arc.source, set()).add(arc.target)

    visiting: set[QName] = set()
    visited: set[QName] = set()

    def visit(node: QName) -> bool:
        if node in visiting:
            return True
        if node in visited:
            return False
        visiting.add(node)
        for child in graph.get(node, ()):
            if visit(child):
                return True
        visiting.remove(node)
        visited.add(node)
        return False

    if any(visit(node) for node in graph):
        raise TaxonomyParseError(
            file_path="",
            message="xbrldte:DRSDirectedCycleError: directed cycle in dimensional DRS",
        )


def _collect_drs_members(
    definition_arcs: dict[str, list[DefinitionArc]],
    root: QName,
    start_elr: str,
    *,
    start_usable: bool = True,
) -> set[QName]:
    members: set[QName] = set()
    queue: deque[tuple[QName, str, bool]] = deque([(root, start_elr, start_usable)])
    seen: set[tuple[QName, str, bool]] = {(root, start_elr, start_usable)}
    while queue:
        current, elr, inherited_usable = queue.popleft()
        if inherited_usable:
            members.add(current)
        for arc in definition_arcs.get(elr, []):
            if arc.arcrole != ARCROLE_DOMAIN_MEMBER or arc.source != current:
                continue
            effective_usable = inherited_usable and (arc.usable is not False)
            next_elr = arc.target_role or elr
            state = (arc.target, next_elr, effective_usable)
            if state not in seen:
                seen.add(state)
                queue.append(state)
    return members


def _check_primary_item_polymorphism(
    definition_arcs: dict[str, list[DefinitionArc]],
    hypercubes: list[HypercubeModel],
) -> None:
    for hc in hypercubes:
        if hc.arcrole not in {"all", "notAll"}:
            continue
        primary_items = set(hc.primary_items)
        if not primary_items:
            continue
        dimension_elr = hc.dimension_link_role or hc.extended_link_role
        dimension_members: set[QName] = set()
        for dim_qname in hc.dimensions:
            hc_dim_arcs = [
                arc
                for arc in definition_arcs.get(dimension_elr, [])
                if arc.arcrole == ARCROLE_HYPERCUBE_DIMENSION
                and arc.source == hc.qname
                and arc.target == dim_qname
            ]
            if not hc_dim_arcs:
                hc_dim_arcs = [
                    arc
                    for arc in definition_arcs.get(hc.extended_link_role, [])
                    if arc.arcrole == ARCROLE_HYPERCUBE_DIMENSION
                    and arc.source == hc.qname
                    and arc.target == dim_qname
                ]
            for hc_dim_arc in hc_dim_arcs:
                dim_elr = hc_dim_arc.target_role or hc_dim_arc.extended_link_role
                for arc in definition_arcs.get(dim_elr, []):
                    if arc.arcrole != ARCROLE_DIMENSION_DOMAIN or arc.source != dim_qname:
                        continue
                    domain_usable = arc.usable is not False
                    dimension_members.update(
                        _collect_drs_members(
                            definition_arcs,
                            arc.target,
                            arc.target_role or dim_elr,
                            start_usable=domain_usable,
                        )
                    )
        if primary_items & dimension_members:
            raise TaxonomyParseError(
                file_path="",
                message=(
                    "xbrldte:PrimaryItemPolymorphismError: primary item is also "
                    "a member of a declared dimension domain"
                ),
            )


def _rebuild_dimensions(
    definition_arcs: dict[str, list],
    concepts: dict[QName, Concept],
) -> dict[QName, DimensionModel]:
    """Build DimensionModel objects by BFS-walking the complete merged definition arc set.

    The per-file approach in parse_definition_linkbase cannot associate domain-member
    arcs from extension linkbases (where dim_domain is not yet known) with their
    parent dimensions.  By using the globally merged definition_arcs we see all arcs
    across all files and correctly populate every dimension's member set.
    """
    # dimension → list of (root domain concept, order, domain_usable)
    # Preserves xbrldt:usable on the dimension-domain arc for the domain root.
    # Some taxonomies declare multiple direct roots for one explicit dimension.
    dim_domain_roots: dict[QName, list[tuple[QName, float, bool]]] = {}
    dim_defaults: dict[QName, QName] = {}
    # Children in the domain-member arc graph, indexed by parent concept.
    # For duplicate (parent, child) pairs (e.g. after arc override/prohibition),
    # usability is ANDed across all arcs — if any arc marks a member non-usable,
    # it is treated as non-usable overall.
    dm_children_usable: dict[QName, dict[QName, tuple[float, bool]]] = {}

    for _elr, arcs in definition_arcs.items():
        for arc in arcs:
            if arc.arcrole == ARCROLE_DIMENSION_DOMAIN:
                domain_usable = arc.usable if arc.usable is not None else True
                dim_domain_roots.setdefault(arc.source, []).append(
                    (arc.target, arc.order, domain_usable)
                )
            elif arc.arcrole == ARCROLE_DOMAIN_MEMBER:
                usable = arc.usable if arc.usable is not None else True
                parent_map = dm_children_usable.setdefault(arc.source, {})
                if arc.target in parent_map:
                    prev_order, prev_usable = parent_map[arc.target]
                    parent_map[arc.target] = (prev_order, prev_usable and usable)
                else:
                    parent_map[arc.target] = (arc.order, usable)
            elif arc.arcrole == ARCROLE_DIMENSION_DEFAULT:
                dim_defaults[arc.source] = arc.target

    # Flatten the AND-merged children map into a list form for BFS.
    dm_children: dict[QName, list[tuple[QName, float, bool]]] = {
        parent: [(child, order, usable) for child, (order, usable) in child_map.items()]
        for parent, child_map in dm_children_usable.items()
    }

    # Many dimensions share an identical domain. Members are immutable, and
    # the merged child graph is fixed for the duration of this load.
    @cache
    def domain_members(roots: tuple[tuple[QName, float, bool], ...]) -> tuple[DomainMember, ...]:
        # BFS from every root domain concept to collect all members transitively.
        all_members: list[DomainMember] = []
        visited: set[QName] = set()
        # queue entries: (concept, parent, order, usable)
        queue = deque(
            (domain, None, order, usable)
            for domain, order, usable in sorted(roots, key=lambda item: item[1])
        )
        while queue:
            current_q, parent_q, order, usable = queue.popleft()
            if current_q in visited:
                continue
            visited.add(current_q)
            all_members.append(
                DomainMember(qname=current_q, parent=parent_q, order=order, usable=usable)
            )
            for child_q, child_order, child_usable in dm_children.get(current_q, []):
                if child_q not in visited:
                    queue.append((child_q, current_q, child_order, child_usable))

        return tuple(all_members)

    dimensions: dict[QName, DimensionModel] = {}
    for dim_q, roots in dim_domain_roots.items():
        dimensions[dim_q] = DimensionModel(
            qname=dim_q,
            dimension_type="typed"
            if concepts.get(dim_q) and concepts[dim_q].typed_domain_ref
            else "explicit",
            default_member=dim_defaults.get(dim_q),
            domain=roots[0][0],
            members=domain_members(tuple(roots)),
        )

    return dimensions


def _collect_primary_descendant_states(
    source: QName,
    start_elr: str,
    definition_arcs: dict[str, list[DefinitionArc]],
) -> list[tuple[QName, str]]:
    descendants: list[tuple[QName, str]] = []
    queue: deque[tuple[QName, str]] = deque([(source, start_elr)])
    seen_states: set[tuple[QName, str]] = {(source, start_elr)}
    seen_targets: set[tuple[QName, str]] = set()

    while queue:
        current, current_elr = queue.popleft()
        for arc in definition_arcs.get(current_elr, []):
            if arc.arcrole != ARCROLE_DOMAIN_MEMBER or arc.source != current:
                continue

            next_elr = arc.target_role or current_elr
            target = (arc.target, next_elr)
            if target not in seen_targets:
                seen_targets.add(target)
                descendants.append(target)

            state = (arc.target, next_elr)
            if state not in seen_states:
                seen_states.add(state)
                queue.append(state)

    return descendants


def _rebuild_hypercubes(definition_arcs: dict[str, list]) -> list[HypercubeModel]:
    """Build hypercubes from the complete merged definition arc set."""
    hc_primary: dict[str, list[tuple[QName, QName, str, bool, str, str | None, str]]] = {}
    hc_dims: dict[str, list[tuple[QName, QName]]] = {}

    for elr, arcs in definition_arcs.items():
        for arc in arcs:
            if arc.arcrole in (ARCROLE_ALL, ARCROLE_NOT_ALL):
                hc_primary.setdefault(elr, []).append(
                    (
                        arc.source,
                        arc.target,
                        arc.arcrole,
                        bool(arc.closed),
                        arc.context_element or "segment",
                        arc.target_role,
                        elr,
                    )
                )
            elif arc.arcrole == ARCROLE_HYPERCUBE_DIMENSION:
                hc_dims.setdefault(elr, []).append((arc.source, arc.target))

    hypercubes: list[HypercubeModel] = []
    for elr, prim_list in hc_primary.items():
        direct_primary_by_hc: dict[QName, list[QName]] = {}
        for primary, hc, *_rest in prim_list:
            direct_primary_by_hc.setdefault(hc, []).append(primary)

        expanded_relationships: set[tuple[QName, QName, str, bool, str, str | None, str]] = set(
            prim_list
        )
        bfs_queue: list[tuple[QName, QName, str, bool, str, str | None, str]] = list(prim_list)
        for primary, hc, arcrole, closed, ctx, tgt_role, inheritance_elr in bfs_queue:
            start_elrs = [inheritance_elr]
            if inheritance_elr == elr and tgt_role and tgt_role != elr:
                start_elrs.append(tgt_role)
            for start_elr in start_elrs:
                for child, child_elr in _collect_primary_descendant_states(
                    primary,
                    start_elr,
                    definition_arcs,
                ):
                    new_entry = (child, hc, arcrole, closed, ctx, tgt_role, child_elr)
                    if new_entry not in expanded_relationships:
                        expanded_relationships.add(new_entry)
                        prim_list.append(new_entry)
                        bfs_queue.append(new_entry)

        hc_map: dict[QName, tuple[str, bool, str, str | None]] = {}
        primary_by_hc: dict[QName, list[QName]] = {}
        for primary, hc, arcrole, closed, ctx, tgt_role, _inheritance_elr in prim_list:
            hc_map[hc] = (arcrole, closed, ctx, tgt_role)
            primary_by_hc.setdefault(hc, []).append(primary)

        dims_by_hc: dict[QName, list[QName]] = {}
        dim_elr_by_hc: dict[QName, str] = {}
        for hc, (_arcrole, _closed, _ctx, tgt_role) in hc_map.items():
            lookup_elr = tgt_role if tgt_role else elr
            for hc_q, dim_q in hc_dims.get(lookup_elr, []):
                if hc_q == hc:
                    dims_by_hc.setdefault(hc, []).append(dim_q)
                    dim_elr_by_hc[hc] = lookup_elr

        for hc, (arcrole, closed, ctx, _tgt_role) in hc_map.items():
            hypercubes.append(
                HypercubeModel(
                    qname=hc,
                    arcrole="all" if arcrole == ARCROLE_ALL else "notAll",
                    closed=closed,
                    context_element="segment" if ctx == "segment" else "scenario",
                    primary_items=tuple(primary_by_hc.get(hc, [])),
                    dimensions=tuple(dims_by_hc.get(hc, [])),
                    extended_link_role=elr,
                    dimension_link_role=dim_elr_by_hc.get(hc, elr),
                    direct_primary_items=tuple(direct_primary_by_hc.get(hc, ())),
                )
            )

    return hypercubes


def _member_qname_to_expanded_name_uri(member: QName) -> str:
    """EE 2.0 expanded name URI: ``namespace-uri#localname``."""
    return f"{member.namespace}#{member.local_name}"


def _collect_enumeration_domain_members(
    linkrole: str,
    domain_head: QName,
    *,
    head_usable: bool,
    definition_arcs: dict[str, list],
    role_index: dict[str, dict[QName, list[DefinitionArc]]] | None = None,
) -> list[QName]:
    """Domain of allowed values per Extensible Enumerations 1.0/2.0 (XDT domain-member walk)."""
    if role_index is None:
        role_index = {}
    queue: deque[tuple[QName, str]] = deque([(domain_head, linkrole)])
    seen_states: set[tuple[QName, str]] = set()
    emitted: set[QName] = set()
    result: list[QName] = []

    while queue:
        node, elr = queue.popleft()
        state = (node, elr)
        if state in seen_states:
            continue
        seen_states.add(state)

        if node == domain_head:
            if head_usable and node not in emitted:
                emitted.add(node)
                result.append(node)
        elif node not in emitted:
            emitted.add(node)
            result.append(node)

        if elr not in role_index:
            index: dict[QName, list[DefinitionArc]] = {}
            for arc in definition_arcs.get(elr, ()):
                if arc.arcrole == ARCROLE_DOMAIN_MEMBER and arc.usable is not False:
                    index.setdefault(arc.source, []).append(arc)
            role_index[elr] = index
        for arc in role_index[elr].get(node, ()):
            next_elr = arc.target_role or elr
            queue.append((arc.target, next_elr))

    return result


def _apply_extensible_enumeration_values(
    concepts: dict[QName, Concept],
    definition_arcs: dict[str, list],
) -> dict[QName, Concept]:
    """Populate ``enumeration_values`` from EE domain-member networks (overrides XSD-only enums)."""
    role_index: dict[str, dict[QName, list[DefinitionArc]]] = {}
    updated: dict[QName, Concept] = {}
    for qn, c in concepts.items():
        if not c.enumeration_linkrole or c.enumeration_domain is None:
            updated[qn] = c
            continue
        members = _collect_enumeration_domain_members(
            c.enumeration_linkrole,
            c.enumeration_domain,
            head_usable=c.enumeration_head_usable,
            role_index=role_index,
            definition_arcs=definition_arcs,
        )
        if not members:
            updated[qn] = c
            continue
        uris = tuple(_member_qname_to_expanded_name_uri(m) for m in members)
        updated[qn] = replace(c, enumeration_values=uris)
    return updated


def _schema_parse_workers(schema_count: int) -> int:
    """Return a bounded worker count for concurrent schema parsing."""
    if schema_count <= 1:
        return 1
    cpu_count = os.cpu_count() or 1
    return max(1, min(schema_count, cpu_count, 8))


def _linkbase_parse_workers(linkbase_count: int) -> int:
    """Return a bounded worker count for concurrent linkbase parsing."""
    if linkbase_count <= 1:
        return 1
    cpu_count = os.cpu_count() or 1
    return max(1, min(linkbase_count, cpu_count, 8))


# Large BDE taxonomies (e.g. FINREP) ship thousands of formula/message linkbases.
# Parallel parsing duplicates full DOM trees in memory and can exceed tens of GB.
_LARGE_LINKBASE_SEQUENTIAL_THRESHOLD = 64
_SKIP_ASSERTION_MESSAGES_THRESHOLD = 1000
_SKIP_FORMULA_ENRICHMENT_THRESHOLD = 256
_SKIP_EAGER_FORMULA_PARSE_THRESHOLD = 1000
_FORMULA_CHUNK_ASSERTION_THRESHOLD = 1000


def _is_assertion_message_linkbase(path: Path) -> bool:
    name = path.name.lower()
    return "-err-" in name or "-lab-" in name


def _assertion_message_linkbases(paths: list[Path]) -> list[Path]:
    """Linkbases that carry formula assertion labels or validation messages."""
    return [
        path
        for path in paths
        if path.suffix.lower() in (".xml", ".xbrl") and _is_assertion_message_linkbase(path)
    ]


def _discover_formula_linkbases(
    linkbase_paths: list[Path], local_catalog: dict[str, Path] | None = None,
) -> list[Path]:
    """Return the complete local Formula relationship graph."""
    candidates = [
        path
        for path in linkbase_paths
        if path.suffix.lower() in (".xml", ".xbrl")
        and not _should_skip_linkbase(path)
        and not _is_assertion_message_linkbase(path)
    ]
    if len(candidates) <= _LARGE_LINKBASE_SEQUENTIAL_THRESHOLD:
        formula_paths = [path for path in candidates if linkbase_contains_formula_assertions(path)]
        return _include_formula_locator_targets(formula_paths, candidates, local_catalog)

    # FINREP/EBA: thousands of label/presentation files — skip iterparse when the
    # path cannot be a validation-rule linkbase.
    likely: list[Path] = []
    uncertain: list[Path] = []
    for path in candidates:
        name = path.name.lower()
        directories = {part.lower() for part in path.parent.parts}
        if (
            name.startswith("vr-")
            or "val" in directories
            or "assertion" in name
            or "formula" in name
        ):
            likely.append(path)
        elif any(
            token in name for token in ("-pre", "-calc", "-def", "-ref", "-lab", "presentation")
        ):
            continue
        else:
            uncertain.append(path)

    formula_paths = list(dict.fromkeys(likely))
    for path in uncertain:
        if linkbase_contains_formula_assertions(path):
            formula_paths.append(path)
    return _include_formula_locator_targets(formula_paths, candidates, local_catalog)


def _include_formula_locator_targets(
    formula_paths: list[Path],
    candidates: list[Path],
    local_catalog: dict[str, Path] | None = None,
) -> list[Path]:
    """Include local linkbases reached by ``link:loc`` from Formula files.

    Formula resources and their relationship arcs may be split across linkbases.
    A target file containing only a parameter or filter is therefore part of the
    Formula graph even though it has no assertion or output-formula resource of
    its own.
    """
    by_uri: dict[str | tuple[str, str], set[Path]] = {}
    aliases: dict[Path, str | None] = {}
    physical_paths = {path: path.resolve() for path in candidates}
    for physical in physical_paths.values():
        alias = formula_document_alias(physical, local_catalog)
        aliases[physical] = alias
        by_uri.setdefault(physical.as_uri(), set()).add(physical)
        if alias and (key := formula_document_key(alias)) is not None:
            by_uri.setdefault(key, set()).add(physical)
    discovered = list(dict.fromkeys(formula_paths))
    seen = {physical_paths[path] for path in discovered}
    pending = deque(discovered)
    locator_tag = f"{{{NS_LINK}}}loc"

    while pending:
        source = pending.popleft()
        try:
            root = parse_xml_file(source).getroot()
        except (OSError, etree.XMLSyntaxError):
            continue
        physical = physical_paths.get(source, source)
        document = physical.as_uri()
        for locator in root.iter(locator_tag):
            uris, fragment = formula_locator_targets(locator, document, aliases.get(physical))
            if not fragment:
                continue
            for uri in uris:
                key = formula_document_key(uri)
                matches = by_uri.get(key, ()) if key is not None else ()
                if len(matches) == 1:
                    (target,) = matches
                    if target not in seen:
                        seen.add(target)
                        discovered.append(target)
                        pending.append(target)
                    break
    return discovered


def _discover_custom_function_linkbases(
    linkbase_paths: list[Path],
    formula_linkbases: list[Path] | tuple[Path, ...] = (),
) -> list[Path]:
    """Return linkbases that may declare Formula custom functions.

    Function-only DTS files such as Eurofiling interval-arithmetics.xml do not
    contain assertions, so they are not discovered by _discover_formula_linkbases.
    """
    candidates = [
        path
        for path in linkbase_paths
        if path.suffix.lower() in (".xml", ".xbrl")
        and not _should_skip_linkbase(path)
        and not _is_assertion_message_linkbase(path)
    ]
    if len(candidates) <= _LARGE_LINKBASE_SEQUENTIAL_THRESHOLD:
        function_paths = [path for path in candidates if linkbase_contains_custom_functions(path)]
    else:
        function_paths = []
        for path in candidates:
            name = path.name.lower()
            directories = {part.lower() for part in path.parent.parts}
            if (
                "func" in directories or "function" in name or "arith" in name
            ) and linkbase_contains_custom_functions(path):
                function_paths.append(path)

    if len(candidates) > _LARGE_LINKBASE_SEQUENTIAL_THRESHOLD:
        remaining = set(candidates).difference(function_paths)
        formula_candidates = [path for path in formula_linkbases if path in remaining]
        if len(formula_candidates) <= _LARGE_LINKBASE_SEQUENTIAL_THRESHOLD:
            function_paths.extend(
                path for path in formula_candidates if linkbase_contains_custom_functions(path)
            )

    return list(dict.fromkeys(function_paths))


def _run_path_jobs(
    paths: list[Path],
    parse_fn: Callable[[Path], Any],
    *,
    workers: int,
    error_message_factory: Callable[[Exception], str] | None = None,
) -> list[tuple[Path, Any]]:
    """Run independent file parses concurrently while preserving input order."""
    if not paths:
        return []
    if workers <= 1 or len(paths) <= 1:
        results: list[tuple[Path, Any]] = []
        for path in paths:
            try:
                results.append((path, parse_fn(path)))
            except TaxonomyParseError:
                raise
            except Exception as exc:  # noqa: BLE001
                message = (
                    error_message_factory(exc)
                    if error_message_factory is not None
                    else f"Unexpected error: {exc}"
                )
                raise TaxonomyParseError(file_path=str(path), message=message) from exc
        return results

    with ThreadPoolExecutor(max_workers=workers) as executor:
        futures: list[Future[Any]] = [executor.submit(parse_fn, path) for path in paths]
        results = []
        for path, future in zip(paths, futures, strict=False):
            try:
                results.append((path, future.result()))
            except TaxonomyParseError:
                raise
            except Exception as exc:  # noqa: BLE001
                message = (
                    error_message_factory(exc)
                    if error_message_factory is not None
                    else f"Unexpected error: {exc}"
                )
                raise TaxonomyParseError(file_path=str(path), message=message) from exc
        return results


def _load_formula_bundle(
    plan: DeferredFormulaPlan,
    tables: Sequence[TableDefinitionPWD],
    progress: Callable[[str, int], None],
    cancel_callback: FormulaCancelCallback | None = None,
    *,
    local_catalog: dict[str, Path] | None = None,
) -> FormulaAssertionSet:
    formula_linkbases = list(plan.formula_paths)
    message_linkbases = list(plan.message_paths)
    formula_namespace_map = plan.namespace_map
    declared_languages = plan.declared_languages
    linkbase_workers = _linkbase_parse_workers(len(formula_linkbases) + len(message_linkbases))
    formula_workers = (
        1
        if len(formula_linkbases) > _LARGE_LINKBASE_SEQUENTIAL_THRESHOLD
        else linkbase_workers
    )
    progress(
        f"Parsing formula linkbases ({len(formula_linkbases)} files)…",
        6,
    )
    if cancel_callback is not None:
        bundled_formula_set = parse_formula_linkbase_bundle(
            formula_linkbases, namespace_map=formula_namespace_map, local_catalog=local_catalog,
            cancel_callback=cancel_callback,
            file_progress=lambda done, total: progress(
                f"Loading validation rules… {done}/{total} files", 6,
            ) if done and done % 10 == 0 else None,
        )
        if cancel_callback():
            raise InterruptedError("Formula loading cancelled")
    else:
        bundled_formula_set = parse_formula_linkbase_bundle(
            formula_linkbases, namespace_map=formula_namespace_map, local_catalog=local_catalog,
        )
    all_assertions = list(bundled_formula_set.assertions)
    all_output_formulas = list(bundled_formula_set.output_formulas)
    all_global_parameters = list(bundled_formula_set.global_parameters)

    # Aggregator linkbases and their locator-discovered targets can expose
    # the same formula resources more than once. Keep one effective copy so
    # downstream static checks do not see duplicated variable/parameter sets.
    _seen_assertion_ids: set[str] = set()
    _deduped_assertions: list[FormulaAssertion] = []
    for assertion in all_assertions:
        if assertion.assertion_id in _seen_assertion_ids:
            continue
        _seen_assertion_ids.add(assertion.assertion_id)
        _deduped_assertions.append(assertion)
    all_assertions = _deduped_assertions

    _seen_formula_ids: set[str] = set()
    _deduped_output_formulas: list[FormulaOutputDefinition] = []
    for formula in all_output_formulas:
        if formula.formula_id in _seen_formula_ids:
            continue
        _seen_formula_ids.add(formula.formula_id)
        _deduped_output_formulas.append(formula)
    all_output_formulas = _deduped_output_formulas

    _seen_global_parameter_names: set[str] = set()
    _deduped_global_parameters = []
    for parameter in all_global_parameters:
        if parameter.parameter_name in _seen_global_parameter_names:
            continue
        _seen_global_parameter_names.add(parameter.parameter_name)
        _deduped_global_parameters.append(parameter)
    all_global_parameters = _deduped_global_parameters

    assertion_resources: dict[str, list[AssertionTextResource]] = {}
    assertion_table_ids: dict[str, str] = {}
    if len(message_linkbases) <= _SKIP_ASSERTION_MESSAGES_THRESHOLD:
        message_workers = (
            1
            if len(message_linkbases) > _LARGE_LINKBASE_SEQUENTIAL_THRESHOLD
            else linkbase_workers
        )
        progress(
            f"Loading assertion labels and messages ({len(message_linkbases)} files)…",
            7,
        )
        parsed_assertion_resource_linkbases = _run_path_jobs(
            message_linkbases,
            parse_assertion_resource_linkbase,
            workers=message_workers,
        )
        for _resource_path, resource_map in parsed_assertion_resource_linkbases:
            for assertion_id, resources in resource_map.items():
                assertion_resources.setdefault(assertion_id, []).extend(resources)
    else:
        progress(
            "Skipping assertion labels/messages (large taxonomy — validation still runs)",
            7,
        )

    if len(formula_linkbases) <= _SKIP_FORMULA_ENRICHMENT_THRESHOLD:
        progress("Mapping assertions to tables…", 8)
        parsed_assertion_table_linkbases = _run_path_jobs(
            formula_linkbases,
            parse_assertion_table_mappings,
            workers=formula_workers,
        )
        for _mapping_path, table_map in parsed_assertion_table_linkbases:
            for assertion_id, table_id in table_map.items():
                assertion_table_ids.setdefault(assertion_id, table_id)
    else:
        progress("Skipping assertion-to-table mapping (large taxonomy)", 8)

    if cancel_callback is not None and cancel_callback():
        raise InterruptedError("Formula loading cancelled")
    table_labels = {table.table_id: (table.display_code or table.table_id) for table in tables}

    language_preference = [*declared_languages, "es", "en"]
    enriched_assertions: list[FormulaAssertion] = []
    for assertion in all_assertions:
        resources = assertion_resources.get(assertion.assertion_id, [])
        table_id = assertion_table_ids.get(assertion.assertion_id)
        enriched_assertions.append(
            replace(
                assertion,
                table_id=table_id,
                table_label=table_labels.get(table_id) if table_id else None,
                label_resources=_best_assertion_resources(
                    resources,
                    arcrole=ARCROLE_ELEMENT_LABEL,
                    language_preference=language_preference,
                ),
                message_resources=(
                    _best_assertion_resources(
                        resources,
                        arcrole=ARCROLE_ASSERTION_UNSATISFIED_MESSAGE,
                        language_preference=language_preference,
                    )
                    + _best_assertion_resources(
                        resources,
                        arcrole=ARCROLE_ASSERTION_SATISFIED_MESSAGE,
                        language_preference=language_preference,
                    )
                ),
            )
        )
    return FormulaAssertionSet(
        assertions=tuple(enriched_assertions),
        output_formulas=tuple(all_output_formulas),
        global_parameters=tuple(all_global_parameters),
    )


def publish_taxonomy_snapshot(
    taxonomy: TaxonomyStructure, snapshot: PreparedTaxonomySnapshot, settings: LoaderSettings,
) -> None:
    """Queue the structure independently, even if rule hydration is cancelled."""
    store = PersistentTaxonomyCache(snapshot.directory)

    def write() -> None:
        if store.key(taxonomy.metadata.entry_point_path, settings, snapshot.roots) == snapshot.key:
            store.write_structure(snapshot.key, taxonomy, snapshot.manifest)

    if not settings.background_snapshot_writes:
        write()
    else:
        snapshot_writer.submit(write)


class TaxonomyLoader:
    """Orchestrates taxonomy loading from a local filesystem path.

    A single loader can be reused for multiple load() / reload() calls.
    The TaxonomyCache is the shared state; the loader is stateless between calls.
    """

    def __init__(
        self, cache: TaxonomyCache, settings: LoaderSettings | None = None, *,
        snapshot_prepared: Callable[[TaxonomyStructure, PreparedTaxonomySnapshot], None] | None = None,
    ) -> None:
        self._cache = cache
        self._settings = settings or LoaderSettings()
        self._snapshot_prepared = snapshot_prepared
        self._last_skipped_urls: list[str] = []

    @property
    def last_skipped_urls(self) -> list[str]:
        """Remote URLs that were skipped (not in local catalog) during the last load."""
        return self._last_skipped_urls

    @property
    def settings(self) -> LoaderSettings:
        return self._settings

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def load(
        self,
        entry_point: str | Path,
        progress_callback: ProgressCallback | None = None,
        instance_linkbase_seeds: list[Path] | tuple[Path, ...] | None = None,
    ) -> TaxonomyStructure:
        """Load the taxonomy at entry_point.

        Returns a cached TaxonomyStructure if already loaded.

        Raises:
            UnsupportedTaxonomyFormatError — not a valid XBRL taxonomy.
            TaxonomyDiscoveryError — DTS references unresolvable.
            TaxonomyParseError — structural parse error.
        """
        entry_point = Path(entry_point).resolve()
        seed_paths = _normalize_seed_paths(instance_linkbase_seeds)
        cache_key = self._cache_key(entry_point, seed_paths)

        cached = self._cache.get(cache_key)
        if cached is not None:
            # Older cached structures lack provenance; the seed-keyed cache
            # entry still identifies it. Repair by replacement, never mutation.
            if not hasattr(cached, "instance_dts_roots") or (
                seed_paths and cached.instance_dts_roots != seed_paths
            ):
                cached = replace(cached, instance_dts_roots=seed_paths)
                self._cache.put(cache_key, cached)
            if progress_callback:
                progress_callback(
                    (
                        "Loaded from cache — "
                        f"{len(cached.tables)} tables, {len(cached.concepts)} concepts"
                    ),
                    _TOTAL_STEPS,
                    _TOTAL_STEPS,
                )
            return cached

        structure = self._load_structure(entry_point, seed_paths, progress_callback)
        if seed_paths:
            structure = replace(structure, instance_dts_roots=tuple(seed_paths))
        self._cache.put(cache_key, structure)
        return structure

    def reload(
        self,
        entry_point: str | Path,
        progress_callback: ProgressCallback | None = None,
        instance_linkbase_seeds: list[Path] | tuple[Path, ...] | None = None,
    ) -> TaxonomyStructure:
        """Force-reload the taxonomy, bypassing and replacing the cache entry."""
        entry_point = Path(entry_point).resolve()
        seed_paths = _normalize_seed_paths(instance_linkbase_seeds)
        cache_key = self._cache_key(entry_point, seed_paths)
        self._cache.invalidate(cache_key)
        structure = self._load_structure(entry_point, seed_paths, progress_callback, reload=True)
        if seed_paths:
            structure = replace(structure, instance_dts_roots=tuple(seed_paths))
        self._cache.put(cache_key, structure)
        return structure

    def _persistent_context(self, entry_point: Path, seed_paths: tuple[Path, ...]):
        if seed_paths:
            return None
        try:
            store = PersistentTaxonomyCache.configured(self._settings)
            if store is not None:
                roots = tuple(iter_existing_cache_roots())
                return store, store.key(entry_point, self._settings, roots), roots
        except (OSError, ValueError):
            pass
        return None

    def _load_structure(
        self, entry_point: Path, seed_paths: tuple[Path, ...],
        progress_callback: ProgressCallback | None, *, reload: bool = False,
    ) -> TaxonomyStructure:
        context = self._persistent_context(entry_point, seed_paths)
        if context is None:
            return self._do_load(entry_point, progress_callback, seed_linkbases=seed_paths)
        store, key, roots = context
        if reload:
            store.invalidate(key)
        else:
            if progress_callback is not None:
                progress_callback("Checking saved taxonomy…", 1, _TOTAL_STEPS)
            cached = store.read_structure(key, self._settings, roots)
            if cached is not None:
                structure, self._last_skipped_urls = cached
                if progress_callback is not None:
                    progress_callback("Loaded from saved taxonomy", _TOTAL_STEPS, _TOTAL_STEPS)
                return structure
        trace = ResolutionTrace()
        with observe_catalog_resolution(trace.record):
            structure = self._do_load(entry_point, progress_callback, seed_linkbases=seed_paths)
        # Do not publish a model under a revision that changed while loading.
        current = self._persistent_context(entry_point, seed_paths)
        if current is not None and current[1] == key:
            manifest = store.prepare_structure(structure, self._last_skipped_urls, trace)
            if manifest is not None:
                snapshot = PreparedTaxonomySnapshot(store.directory, key, roots, manifest)
                if self._snapshot_prepared is None:
                    publish_taxonomy_snapshot(structure, snapshot, self._settings)
                else:
                    self._snapshot_prepared(structure, snapshot)
        return structure

    def _cache_key(self, entry_point: Path, seed_paths: tuple[Path, ...]) -> str:
        key = _loader_cache_key(entry_point, seed_paths)
        if self._settings.cache_mode == "zip":
            key += "|zip=" + zip_cache_revision(self._settings.local_catalog)
        if self._settings.defer_formula_assertions:
            key += "|deferred-formula"
        if self._settings.defer_linkbase_extraction:
            key += "|deferred-linkbases"
        return key

    def remember_hydrated_taxonomy(self, taxonomy: TaxonomyStructure) -> None:
        entry_point = taxonomy.metadata.entry_point_path.resolve()
        seeds = _normalize_seed_paths(taxonomy.instance_dts_roots)
        self._cache.put(self._cache_key(entry_point, seeds), taxonomy)

    def has_deferred_formula_assertions(self, taxonomy: TaxonomyStructure) -> bool:
        """Return True when taxonomy open intentionally skipped a large formula set."""
        if getattr(taxonomy, "deferred_formula_plan", None) is not None:
            return True
        if taxonomy.formula_assertion_set.assertions or self._settings.defer_formula_assertions:
            return False
        formula_linkbases = _discover_formula_linkbases(list(taxonomy.linkbase_files), self._settings.local_catalog)
        return len(formula_linkbases) > _SKIP_EAGER_FORMULA_PARSE_THRESHOLD

    def hydrate_deferred_formula_assertions(
        self,
        taxonomy: TaxonomyStructure,
        progress_callback: ProgressCallback | None = None,
        chunk_callback: FormulaChunkCallback | None = None,
        cancel_callback: FormulaCancelCallback | None = None,
    ) -> TaxonomyStructure:
        if taxonomy.formula_assertion_set.assertions or (cancel_callback and cancel_callback()):
            return taxonomy
        context = self._persistent_context(taxonomy.metadata.entry_point_path, taxonomy.instance_dts_roots)
        if context is not None and taxonomy.deferred_formula_plan is not None:
            store, key, _ = context
            rules = store.read_rules(key, taxonomy)
            if rules is not None:
                # Static checks can read the original formula:decimals XML.
                for formula in rules.output_formulas:
                    if formula.source_path:
                        path = Path(formula.source_path)
                        if source := taxonomy.deferred_linkbases.get(path):
                            source.restore(path)
                if progress_callback is not None:
                    progress_callback("Loaded saved validation rules", 0, 0)
                return replace(taxonomy, formula_assertion_set=rules, deferred_formula_plan=None)
            updated = self._hydrate_deferred_formula_assertions(
                taxonomy, progress_callback, chunk_callback, cancel_callback,
            )
            if updated.deferred_formula_plan is None and not (cancel_callback and cancel_callback()):
                if self._settings.background_snapshot_writes:
                    # The single FIFO writer commits the structure first.
                    snapshot_writer.submit(lambda: store.write_rules(key, updated))
                else:
                    store.write_rules(key, updated)
            return updated
        return self._hydrate_deferred_formula_assertions(
            taxonomy, progress_callback, chunk_callback, cancel_callback,
        )

    def _hydrate_deferred_formula_assertions(
        self,
        taxonomy: TaxonomyStructure,
        progress_callback: ProgressCallback | None = None,
        chunk_callback: FormulaChunkCallback | None = None,
        cancel_callback: FormulaCancelCallback | None = None,
    ) -> TaxonomyStructure:
        """Load deferred formula assertions for a taxonomy already shown in the UI.

        Large regulatory taxonomies are opened without eagerly materializing every
        validation rule. This method performs that rule parsing later and emits
        partial assertion sets so the UI can populate the Validations activity
        while parsing continues.
        """
        if taxonomy.formula_assertion_set.assertions:
            return taxonomy

        plan = getattr(taxonomy, "deferred_formula_plan", None)
        # A missing/corrupt rule snapshot falls back to the full XML parser,
        # which may follow locators into any of the original linkbases.
        for path, source in getattr(taxonomy, "deferred_linkbases", {}).items():
            if cancel_callback and cancel_callback():
                return taxonomy
            source.restore(path)
        if plan is not None:
            missing = next((path for path in plan.formula_paths if not path.is_file()), None)
            if missing is not None:
                raise FileNotFoundError(
                    f"Validation linkbase unavailable: {missing.name}. Reopen the taxonomy or instance."
                )
        if plan is not None and len(plan.formula_paths) <= _SKIP_EAGER_FORMULA_PARSE_THRESHOLD:
            if cancel_callback is not None and cancel_callback():
                return taxonomy

            def report(message: str, step: int) -> None:
                if progress_callback is not None:
                    progress_callback(message, 0, 0)

            assertion_set = _load_formula_bundle(
                plan, taxonomy.tables, report, cancel_callback or (lambda: False),
                local_catalog=self._settings.local_catalog,
            )
            return replace(taxonomy, formula_assertion_set=assertion_set, deferred_formula_plan=None)

        formula_namespace_map = _build_schema_prefix_map(list(taxonomy.schema_files))
        formula_namespace_map.update(
            {
                prefix: namespace
                for prefix, namespace in _build_concept_prefix_map(taxonomy.concepts).items()
                if prefix not in formula_namespace_map
            }
        )
        formula_linkbases = _discover_formula_linkbases(list(taxonomy.linkbase_files), self._settings.local_catalog)
        total = len(formula_linkbases)
        if not formula_linkbases:
            if progress_callback:
                progress_callback("No deferred formula assertions to load", 0, 0)
            return taxonomy

        assertions: list[FormulaAssertion] = []
        output_formulas: list[FormulaOutputDefinition] = []
        global_parameters = []
        seen_assertion_ids: set[str] = set()
        seen_formula_ids: set[str] = set()
        seen_global_parameter_names: set[str] = set()
        abstract_count = 0
        pending_new_assertions = 0

        def emit_chunk() -> None:
            if chunk_callback is None:
                return
            chunk_callback(
                FormulaAssertionSet(
                    assertions=tuple(assertions),
                    output_formulas=tuple(output_formulas),
                    global_parameters=tuple(global_parameters),
                    abstract_count=abstract_count,
                )
            )

        if progress_callback:
            progress_callback(f"Loading validation rules… 0/{total}", 0, total)

        for index, linkbase_path in enumerate(formula_linkbases, start=1):
            if cancel_callback is not None and cancel_callback():
                break
            formula_set = parse_formula_linkbase(
                linkbase_path,
                namespace_map=formula_namespace_map,
            )
            if cancel_callback is not None and cancel_callback():
                break
            for assertion in formula_set.assertions:
                if assertion.assertion_id in seen_assertion_ids:
                    continue
                seen_assertion_ids.add(assertion.assertion_id)
                assertions.append(assertion)
                pending_new_assertions += 1
                if assertion.abstract:
                    abstract_count += 1
            for formula in formula_set.output_formulas:
                if formula.formula_id in seen_formula_ids:
                    continue
                seen_formula_ids.add(formula.formula_id)
                output_formulas.append(formula)
            for parameter in formula_set.global_parameters:
                if parameter.parameter_name in seen_global_parameter_names:
                    continue
                seen_global_parameter_names.add(parameter.parameter_name)
                global_parameters.append(parameter)

            if pending_new_assertions >= _FORMULA_CHUNK_ASSERTION_THRESHOLD:
                emit_chunk()
                pending_new_assertions = 0

            if progress_callback and (index == total or index % 50 == 0):
                progress_callback(
                    (
                        f"Loading validation rules… {index}/{total} files, "
                        f"{len(assertions)} assertions"
                    ),
                    index,
                    total,
                )

        formula_assertion_set = FormulaAssertionSet(
            assertions=tuple(assertions),
            output_formulas=tuple(output_formulas),
            global_parameters=tuple(global_parameters),
            abstract_count=abstract_count,
        )
        emit_chunk()
        if progress_callback:
            progress_callback(
                f"Loaded {len(assertions)} validation assertion(s)",
                total,
                total,
            )
        if cancel_callback is not None and cancel_callback():
            return taxonomy
        return replace(taxonomy, formula_assertion_set=formula_assertion_set, deferred_formula_plan=None)

    # ------------------------------------------------------------------
    # Internal loading pipeline
    # ------------------------------------------------------------------

    def _do_load(
        self,
        entry_point: Path,
        cb: ProgressCallback | None,
        *,
        seed_linkbases: tuple[Path, ...] = (),
    ) -> TaxonomyStructure:
        def progress(msg: str, step: int) -> None:
            if cb:
                cb(msg, step, _TOTAL_STEPS)

        inferred_catalog = _infer_local_catalog_from_cache(entry_point) if self._settings.cache_mode == "folders" else {}
        if self._settings.local_catalog:
            local_catalog = dict(self._settings.local_catalog)
            for prefix, local_root in inferred_catalog.items():
                local_catalog.setdefault(prefix, local_root)
        else:
            local_catalog = inferred_catalog or None
        effective_settings = (
            self._settings
            if local_catalog == self._settings.local_catalog
            else replace(self._settings, local_catalog=local_catalog)
        )

        # Keep schema roots only for this load. Linkbases can be much larger, so
        # remember their classification without retaining their XML trees.
        roots: dict[Path, etree._Element] = {}
        linkbase_types: dict[Path, str] = {}

        def inspect_document(path: Path, is_linkbase: bool, root: etree._Element) -> None:
            if is_linkbase:
                linkbase_types[path] = _sniff_linkbase_type(path, root)
            else:
                roots[path] = root

        # Step 1: DTS discovery
        progress("Discovering DTS…", 1)
        schema_paths, linkbase_paths, skipped_urls, include_ns_map, discovered_roles = discover_dts(
            entry_point,
            effective_settings,
            progress_callback=(lambda message, _current, _total: progress(message, 1)),
            seed_linkbases=list(seed_linkbases),
            on_document=inspect_document,
        )
        companion_tab_linkbases = _find_companion_tab_presentation_linkbases(
            entry_point,
            linkbase_paths,
            effective_settings,
        )
        all_linkbase_paths = list(linkbase_paths)
        all_linkbase_paths.extend(companion_tab_linkbases)
        self._last_skipped_urls: list[str] = skipped_urls
        progress(
            f"DTS discovered — {len(schema_paths)} schemas, {len(all_linkbase_paths)} linkbases",
            1,
        )
        classified_linkbases = _classify_linkbases(all_linkbase_paths, linkbase_types)
        # Merge embedded links in the same order as the other schema passes.
        roots = {path: roots[path] for path in schema_paths}
        label_linkbases = classified_linkbases["label"]
        generic_label_linkbases = classified_linkbases["generic"]
        presentation_linkbases = classified_linkbases["pres"]
        calculation_linkbases = classified_linkbases["calc"]
        definition_linkbases = classified_linkbases["def"]
        table_linkbases = classified_linkbases["table"]
        formula_linkbases = _discover_formula_linkbases(all_linkbase_paths, self._settings.local_catalog)
        linkbase_workers = _linkbase_parse_workers(len(all_linkbase_paths))

        # Step 2: Parse schemas → concepts (with cross-schema transitive SG resolution)
        progress("Parsing schemas…", 2)
        # Collect every xs:element-with-SG from every schema as raw candidates.
        # We defer filtering to after all schemas are collected so that
        # cross-schema transitive chains (A substitutes B substitutes xbrli:item,
        # where A and B live in different files) are resolved correctly.
        all_candidates: dict[QName, tuple[Concept, QName]] = {}
        # schema_path_to_ns: local abs path → targetNamespace (used to build the
        # namespace-qualified concept map for unambiguous locator resolution).
        schema_path_to_ns: dict[str, str] = {}
        # A concept can declare balance on a type derived in an imported schema.
        # Index the discovered DTS before applying the per-schema XBRL checks.
        type_enum_registry = build_global_named_type_registry(schema_paths, include_ns_map, roots=roots)
        type_bases = build_named_type_base_map(type_enum_registry)
        schema_workers = _schema_parse_workers(len(schema_paths))
        parsed_schemas = _run_path_jobs(
            schema_paths,
            lambda schema_path: parse_schema_raw(
                schema_path, include_ns_map.get(schema_path), dts_type_bases=type_bases,
                root=roots[schema_path],
            ),
            workers=schema_workers,
        )

        for schema_path, (raw, target_ns) in parsed_schemas:
            all_candidates.update(raw)
            if target_ns:
                schema_path_to_ns[str(schema_path)] = target_ns
        schema_substitution_groups = {
            qname: substitution_group
            for qname, (_concept, substitution_group) in all_candidates.items()
        }

        # Transitive closure: start with concepts whose SG is a known XBRL root,
        # then iteratively promote candidates whose SG is already resolved.
        concepts: dict[QName, Concept] = {
            qn: c for qn, (c, sg) in all_candidates.items() if sg in XBRL_SG_ROOTS
        }
        pending = [(qn, c, sg) for qn, (c, sg) in all_candidates.items() if sg not in XBRL_SG_ROOTS]
        prev = -1
        while prev != len(concepts):
            prev = len(concepts)
            still_pending = []
            for qn, c, sg in pending:
                if sg in concepts:
                    concepts[qn] = c
                else:
                    still_pending.append((qn, c, sg))
            pending = still_pending

        if not concepts:
            # Allow empty item/tuple maps only for tiny segment-extension entry
            # points (no linkbases, no xbrli QName/import wiring) — conformance
            # 302.01.  Schemas that reference linkbases or the XBRL instance model
            # must still surface as unsupported when nothing resolved to a concept.
            metadata_only_taxonomy = bool(schema_paths) and any(
                _schema_embeds_linkbase_or_role_declarations(p) for p in schema_paths
            )
            type_only_taxonomy = bool(schema_paths) and any(
                _schema_defines_xbrli_item_type(p) for p in schema_paths
            )
            segment_style_taxonomy = (
                bool(schema_paths)
                and not linkbase_paths
                and any(_schema_declares_xsd_model_tags(p) for p in schema_paths)
                and not any(
                    _schema_text_references_xbrl_instance_model(p)
                    or _schema_embeds_linkbase_or_role_declarations(p)
                    or _schema_text_references_xbrl_linkbase_namespace(p)
                    for p in schema_paths
                )
            )
            if not segment_style_taxonomy and not metadata_only_taxonomy and not type_only_taxonomy:
                raise UnsupportedTaxonomyFormatError(
                    entry_point=str(entry_point),
                    reason="No XBRL concepts found — file may not be a valid XBRL taxonomy entry point",
                )
        progress(f"Schemas parsed — {len(concepts)} concepts ready", 2)

        element_defaults: dict[QName, SchemaElementDefaults] = {}
        for schema_path in schema_paths:
            element_defaults.update(
                collect_schema_element_defaults(
                    schema_path,
                    include_ns_map.get(schema_path),
                    root=roots[schema_path],
                )
            )
        for concept in concepts.values():
            if concept.schema_default_value and concept.qname not in element_defaults:
                element_defaults[concept.qname] = SchemaElementDefaults(
                    value=concept.schema_default_value,
                    attributes=(),
                )

        monetary_workers = _schema_parse_workers(len(schema_paths))
        parsed_monetary_types = _run_path_jobs(
            schema_paths,
            lambda p: extract_monetary_value_type_qnames(p, include_ns_map.get(p), root=roots[p]),
            workers=monetary_workers,
        )
        monetary_derived_types: set[QName] = set()
        for _path, mt_set in parsed_monetary_types:
            monetary_derived_types.update(mt_set)

        enum_workers = _schema_parse_workers(len(schema_paths))
        parsed_concept_enums = _run_path_jobs(
            schema_paths,
            lambda p: extract_concept_enumerations_for_schema(
                p, include_ns_map.get(p), type_enum_registry, root=roots[p]
            ),
            workers=enum_workers,
        )
        enum_by_concept: dict[QName, tuple[str, ...]] = {}
        for _path, emap in parsed_concept_enums:
            for qn, vals in emap.items():
                if vals:
                    enum_by_concept[qn] = vals

        def _concept_is_monetary_item(c: Concept) -> bool:
            if c.data_type.namespace == NS_XBRLI and c.data_type.local_name == "monetaryItemType":
                return True
            return c.data_type in monetary_derived_types or (
                QName(NS_XBRLI, "monetaryItemType") in _data_type_ancestry(c.data_type)
            )

        def _data_type_ancestry(data_type: QName) -> tuple[QName, ...]:
            ancestry: list[QName] = []
            seen: set[QName] = set()
            current = type_bases.get(data_type)
            while current is not None and current not in seen:
                ancestry.append(current)
                seen.add(current)
                current = type_bases.get(current)
            return tuple(ancestry)

        concepts = {
            qn: replace(
                c,
                monetary_item_type=_concept_is_monetary_item(c),
                enumeration_values=enum_by_concept.get(qn, ()),
                data_type_ancestry=_data_type_ancestry(c.data_type),
            )
            for qn, c in concepts.items()
        }

        concept_id_map = _build_concept_id_map(concepts)
        formula_namespace_map = _build_schema_prefix_map(schema_paths, roots)
        formula_namespace_map.update(
            {
                prefix: namespace
                for prefix, namespace in _build_concept_prefix_map(concepts).items()
                if prefix not in formula_namespace_map
            }
        )

        # Build namespace-qualified map: "{namespace}#{xml_id}" → QName
        # Used by parse_definition_linkbase to resolve locator hrefs unambiguously
        # when two concepts share the same xml_id in different namespaces.
        ns_qualified_map: dict[str, QName] = {}
        for qname, concept in concepts.items():
            if concept.xml_id and qname.namespace:
                ns_qualified_map[f"{qname.namespace}#{concept.xml_id}"] = qname

        # Match local paths as well as URLs of schemas discovered in archives
        # and host mirrors, including a configured mirror not named "cache".
        schema_ns_map: dict[str, str] = dict(schema_path_to_ns)
        cache_roots = tuple(iter_existing_cache_roots())
        for path_str, ns in schema_path_to_ns.items():
            path = Path(path_str)
            staged = staged_entry_url(path)
            root = None
            if staged is None:
                root = next((candidate for candidate in cache_roots if path.is_relative_to(candidate)), None)
                if root is None:
                    root = _find_cache_root(path)
            for remote in (relative_archive_url(path, root), staged):
                if remote is not None and remote.startswith(("http://", "https://")):
                    for scheme in ("http", "https"):
                        schema_ns_map.setdefault(scheme + ":" + remote.split(":", 1)[1], ns)
        if effective_settings.local_catalog:
            for url_prefix, local_root in effective_settings.local_catalog.items():
                url_prefix_stripped = url_prefix.rstrip("/")
                for path_str, ns in schema_path_to_ns.items():
                    try:
                        rel = Path(path_str).relative_to(local_root)
                        url = f"{url_prefix_stripped}/{rel.as_posix()}"
                        schema_ns_map[url] = ns
                    except ValueError:
                        pass

        # Step 3: Parse label linkbases
        progress("Parsing label linkbases…", 3)
        standard_labels: dict[QName, list] = {}
        generic_labels: dict[QName, list] = {}
        formula_linkbase_path: Path | None = None

        if formula_linkbases:
            formula_linkbase_path = formula_linkbases[0]

        parsed_label_linkbases = _run_path_jobs(
            label_linkbases,
            lambda lb_path: parse_label_linkbase(
                lb_path,
                concept_id_map,
                ns_qualified_map=ns_qualified_map,
                schema_ns_map=schema_ns_map,
            ),
            workers=linkbase_workers,
        )
        for _lb_path, parsed in parsed_label_linkbases:
            for qname, labels in parsed.items():
                standard_labels.setdefault(qname, []).extend(labels)

        parsed_generic_label_linkbases = _run_path_jobs(
            generic_label_linkbases,
            lambda lb_path: parse_generic_label_linkbase(
                lb_path,
                concept_id_map,
                ns_qualified_map=ns_qualified_map,
                schema_ns_map=schema_ns_map,
            ),
            workers=linkbase_workers,
        )
        for _lb_path, parsed in parsed_generic_label_linkbases:
            for qname, labels in parsed.items():
                generic_labels.setdefault(qname, []).extend(labels)

        declared_languages: list[str] = list(
            {
                lb.language
                for labels in list(standard_labels.values()) + list(generic_labels.values())
                for lb in labels
                if lb.language
            }
        )

        label_resolver = LabelResolver.build(
            standard_labels,
            generic_labels,
            self._settings.language_preference,
        )
        progress(f"Labels resolved — {len(declared_languages)} language set(s) available", 3)

        # Step 4: Parse structural linkbases
        progress("Parsing structural linkbases…", 4)
        presentation: dict[str, Any] = {}
        calculation: dict[str, Any] = {}
        definition_arcs: dict[str, Any] = {}

        parsed_presentation_linkbases = _run_path_jobs(
            presentation_linkbases,
            lambda lb_path: parse_presentation_linkbase(lb_path, concept_id_map),
            workers=linkbase_workers,
        )
        presentation_parse_results: list[tuple[Path, PresentationLinkbaseParseResult]] = []
        for _lb_path, result in parsed_presentation_linkbases:
            presentation.update(result.networks)
            presentation_parse_results.append((_lb_path, result))

        parsed_calculation_linkbases = _run_path_jobs(
            calculation_linkbases,
            lambda lb_path: parse_calculation_linkbase(lb_path, concept_id_map),
            workers=linkbase_workers,
        )
        for _lb_path, arcs in parsed_calculation_linkbases:
            for elr, arc_list in arcs.items():
                calculation.setdefault(elr, []).extend(arc_list)

        for elr, arc_list in _parse_embedded_calculation_linkbases(
            roots,
            concept_id_map,
        ).items():
            calculation.setdefault(elr, []).extend(arc_list)

        parsed_definition_linkbases = _run_path_jobs(
            definition_linkbases,
            lambda lb_path: parse_definition_linkbase(
                lb_path,
                concept_id_map,
                ns_qualified_map=ns_qualified_map,
                schema_ns_map=schema_ns_map,
                build_models=False,
            ),
            workers=linkbase_workers,
        )
        for _lb_path, (arcs_by_elr, _, _) in parsed_definition_linkbases:
            for elr, arc_list in arcs_by_elr.items():
                definition_arcs.setdefault(elr, []).extend(arc_list)

        dimension_qnames, _hypercube_qnames = _dimension_and_hypercube_qnames(concepts)
        concepts = _apply_and_check_typed_domain_refs(
            concepts,
            dimension_qnames,
            roots,
            effective_settings.local_catalog,
            cache_root=find_taxonomy_cache_root(entry_point),
            cache_mode=effective_settings.cache_mode,
        )
        entry_root = roots[entry_point]
        roots.clear()
        type_enum_registry.clear()
        concepts = _apply_extensible_enumeration_values(concepts, definition_arcs)
        hypercubes = _rebuild_hypercubes(definition_arcs)

        # Build dimensions once from the complete merged arc set so that
        # domain-member arcs in extension linkbases are correctly associated
        # with their parent dimensions (which may be declared in a different file).
        dimensions = _rebuild_dimensions(definition_arcs, concepts)

        # Step 4b: XBRL Dimensions 1.0 taxonomy constraint checks (xbrldte:* errors)
        declared_roles = set(_PREDEFINED_XBRL_ROLES)
        declared_roles.update(discovered_roles)
        _check_dimensional_constraints(
            concepts,
            definition_arcs,
            hypercubes=hypercubes,
            declared_roles=declared_roles,
        )
        progress(
            f"Structure mapped — {len(dimensions)} dimensions, {len(hypercubes)} hypercubes",
            4,
        )

        # Step 5: Parse table linkbases
        progress("Parsing table linkbases…", 5)
        tables: list[Any] = []
        parsed_table_linkbases = _run_path_jobs(
            table_linkbases,
            lambda lb_path: parse_table_linkbase(
                lb_path,
                language_preference=tuple(effective_settings.language_preference),
                settings=effective_settings,
            ),
            workers=linkbase_workers,
            error_message_factory=lambda exc: f"Unexpected error parsing table linkbase: {exc}",
        )
        for _lb_path, parsed_tables in parsed_table_linkbases:
            tables.extend(parsed_tables)

        # Sort tables by the order attribute on group-table arcs in presentation linkbases.
        group_table_order = _build_group_table_order(
            _preferred_group_table_results(presentation_parse_results)
        )
        if group_table_order:
            tables.sort(key=lambda t: group_table_order.get(t.table_id, float("inf")))
        progress(f"Tables prepared — {len(tables)} available", 5)

        # Formula work does not affect table layout. For interactive loads, preserve
        # the same inputs and hand them to the existing hydration worker.
        deferred_formula_plan: DeferredFormulaPlan | None = None
        formula_assertion_set = FormulaAssertionSet()
        if formula_linkbases:
            plan = DeferredFormulaPlan(
                formula_paths=tuple(formula_linkbases),
                message_paths=tuple(_assertion_message_linkbases(all_linkbase_paths)),
                namespace_map=formula_namespace_map,
                declared_languages=tuple(declared_languages),
            )
            if self._settings.defer_formula_assertions or len(formula_linkbases) > _SKIP_EAGER_FORMULA_PARSE_THRESHOLD:
                deferred_formula_plan = plan
                message = (
                    f"Validation rules queued for background loading ({len(formula_linkbases)} files)…"
                    if self._settings.defer_formula_assertions
                    else f"Skipping eager formula assertion parse ({len(formula_linkbases)} files; large taxonomy)"
                )
                progress(message, 6)
            else:
                formula_assertion_set = _load_formula_bundle(
                    plan, tables, progress, local_catalog=self._settings.local_catalog,
                )
        else:
            progress("No formula linkbases in DTS", 6)

        custom_functions: list[CustomFunctionDefinition] = []
        custom_function_linkbases = _discover_custom_function_linkbases(
            all_linkbase_paths,
            formula_linkbases,
        )
        if (
            custom_function_linkbases
            and len(custom_function_linkbases) <= _SKIP_FORMULA_ENRICHMENT_THRESHOLD
        ):
            custom_function_workers = (
                1
                if len(custom_function_linkbases) > _LARGE_LINKBASE_SEQUENTIAL_THRESHOLD
                else linkbase_workers
            )
            progress(
                f"Parsing custom formula functions ({len(custom_function_linkbases)} files)…",
                9,
            )
            parsed_custom_function_linkbases = _run_path_jobs(
                custom_function_linkbases,
                parse_custom_function_linkbase,
                workers=custom_function_workers,
            )
            seen_custom_functions: set[tuple[str, tuple[str, ...]]] = set()
            for _custom_linkbase_path, definitions in parsed_custom_function_linkbases:
                for definition in definitions:
                    key = (definition.name, definition.input_types)
                    if key in seen_custom_functions:
                        continue
                    seen_custom_functions.add(key)
                    custom_functions.append(definition)
        elif custom_function_linkbases:
            progress("Skipping custom formula function scan (large taxonomy)", 9)

        metadata = _extract_metadata(entry_point, declared_languages, entry_root)
        progress(f"Assembled {metadata.name} v{metadata.version}", 9)

        # Step 10: Assemble TaxonomyStructure
        structure = TaxonomyStructure(
            metadata=metadata,
            concepts=concepts,
            labels=label_resolver,
            presentation=presentation,
            calculation=calculation,
            definition=definition_arcs,
            hypercubes=hypercubes,
            dimensions=dimensions,
            tables=tables,
            formula_linkbase_path=formula_linkbase_path,
            formula_assertion_set=formula_assertion_set,
            custom_functions=tuple(custom_functions),
            schema_files=tuple(sorted(schema_paths)),
            linkbase_files=tuple(sorted(all_linkbase_paths)),
            schema_substitution_groups=schema_substitution_groups,
            element_defaults=element_defaults,
            deferred_formula_plan=deferred_formula_plan,
        )

        progress("Taxonomy loaded successfully", _TOTAL_STEPS)
        return structure
