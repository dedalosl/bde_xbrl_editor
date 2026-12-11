"""InstanceParser — reads an XBRL 2.1 XML file into a populated XbrlInstance."""

from __future__ import annotations

from collections.abc import Callable
from copy import deepcopy
from dataclasses import replace
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING

from lxml import etree

from bde_xbrl_editor.instance.constants import (
    BDE_PBLO_NS,
    FILING_IND_NS,
    LINK_NS,
    XBRLDI_NS,
    XBRLI_NS,
    XLINK_NS,
)
from bde_xbrl_editor.instance.models import (
    BdeEstadoReportado,
    BdePreambulo,
    ContextId,
    Fact,
    FilingIndicator,
    InstanceParseError,
    InstanceSource,
    OrphanedFact,
    ReportingEntity,
    ReportingPeriod,
    TaxonomyResolutionError,
    UnitId,
    XbrlContext,
    XbrlInstance,
    XbrlUnit,
)
from bde_xbrl_editor.instance.s_equal import build_s_equal_key_from_xml_fragments
from bde_xbrl_editor.instance.temporal import normalize_lexical, parse_boundary
from bde_xbrl_editor.paths import iter_existing_cache_roots
from bde_xbrl_editor.taxonomy.models import QName
from bde_xbrl_editor.taxonomy.xml_utils import parse_xml_bytes
from bde_xbrl_editor.taxonomy.zip_cache import resolve_mapped_url

if TYPE_CHECKING:
    from bde_xbrl_editor.taxonomy.loader import TaxonomyLoader
    from bde_xbrl_editor.taxonomy.models import TaxonomyStructure

# lxml Clark-notation tag helpers
_XBRLI_XBRL = f"{{{XBRLI_NS}}}xbrl"
_LINK_SCHEMA_REF = f"{{{LINK_NS}}}schemaRef"
_LINK_LINKBASE_REF = f"{{{LINK_NS}}}linkbaseRef"
_LINK_ROLE_REF = f"{{{LINK_NS}}}roleRef"
_LINK_ARCROLE_REF = f"{{{LINK_NS}}}arcroleRef"
_XBRLI_CONTEXT = f"{{{XBRLI_NS}}}context"
_XBRLI_UNIT = f"{{{XBRLI_NS}}}unit"
_XBRLI_ENTITY = f"{{{XBRLI_NS}}}entity"
_XBRLI_IDENTIFIER = f"{{{XBRLI_NS}}}identifier"
_XBRLI_PERIOD = f"{{{XBRLI_NS}}}period"
_XBRLI_INSTANT = f"{{{XBRLI_NS}}}instant"
_XBRLI_START = f"{{{XBRLI_NS}}}startDate"
_XBRLI_END = f"{{{XBRLI_NS}}}endDate"
_XBRLI_FOREVER = f"{{{XBRLI_NS}}}forever"
_XBRLI_MEASURE = f"{{{XBRLI_NS}}}measure"
_XBRLI_DIVIDE = f"{{{XBRLI_NS}}}divide"
_XBRLI_UNIT_NUMERATOR = f"{{{XBRLI_NS}}}unitNumerator"
_XBRLI_UNIT_DENOMINATOR = f"{{{XBRLI_NS}}}unitDenominator"
_XBRLI_SCENARIO = f"{{{XBRLI_NS}}}scenario"
_XBRLI_SEGMENT = f"{{{XBRLI_NS}}}segment"
_XBRLDI_MEMBER = f"{{{XBRLDI_NS}}}explicitMember"
_XBRLDI_TYPED_MEMBER = f"{{{XBRLDI_NS}}}typedMember"
_FILING_IND = f"{{{FILING_IND_NS}}}filingIndicator"
_XLINK_HREF = f"{{{XLINK_NS}}}href"
_XLINK_TYPE = f"{{{XLINK_NS}}}type"
_XLINK_ROLE = f"{{{XLINK_NS}}}role"
_LINK_FOOTNOTE_LINK = f"{{{LINK_NS}}}footnoteLink"
_LINK_LOC = f"{{{LINK_NS}}}loc"
_LINK_FOOTNOTE = f"{{{LINK_NS}}}footnote"
_LINK_FOOTNOTE_ARC = f"{{{LINK_NS}}}footnoteArc"
_LINK_DOCUMENTATION = f"{{{LINK_NS}}}documentation"
_ARCROLE_FACT_FOOTNOTE = "http://www.xbrl.org/2003/arcrole/fact-footnote"
_ROLE_LINK = "http://www.xbrl.org/2003/role/link"
_ROLE_FOOTNOTE = "http://www.xbrl.org/2003/role/footnote"
_STANDARD_ROLE_PREFIX = "http://www.xbrl.org/2003/role/"
_XLINK_LABEL = f"{{{XLINK_NS}}}label"
_XLINK_FROM = f"{{{XLINK_NS}}}from"
_XLINK_TO = f"{{{XLINK_NS}}}to"
_XLINK_ARCROLE = f"{{{XLINK_NS}}}arcrole"
_ROLE_URI = "roleURI"
_ARCROLE_URI = "arcroleURI"
_XML_LANG = "{http://www.w3.org/XML/1998/namespace}lang"
_XML_BASE = "{http://www.w3.org/XML/1998/namespace}base"
_XSI_NIL = "{http://www.w3.org/2001/XMLSchema-instance}nil"
_XBRLI_TUPLE_QNAME = QName(namespace=XBRLI_NS, local_name="tuple")
_FOOTNOTE_LINK_ALLOWED_CHILD = frozenset(
    {
        _LINK_LOC,
        _LINK_FOOTNOTE,
        _LINK_FOOTNOTE_ARC,
        _LINK_DOCUMENTATION,
    }
)

# BDE IE_2008_02 preamble Clark-notation tags
_BDE_ENTIDAD = f"{{{BDE_PBLO_NS}}}EntidadPresentadora"
_BDE_TIPO_ENVIO = f"{{{BDE_PBLO_NS}}}TipoEnvio"
_BDE_ESTADOS_REPORTADOS = f"{{{BDE_PBLO_NS}}}EstadosReportados"
_BDE_CODIGO_ESTADO = f"{{{BDE_PBLO_NS}}}CodigoEstado"

# Known non-fact tags (skipped when iterating facts)
# All es-be-cm-pblo namespace elements are BDE preamble data, not XBRL facts.
_NON_FACT_TAGS = frozenset(
    [
        _LINK_SCHEMA_REF,
        _XBRLI_CONTEXT,
        _XBRLI_UNIT,
        _FILING_IND,
        f"{{{FILING_IND_NS}}}fIndicators",
        _BDE_ENTIDAD,
        _BDE_TIPO_ENVIO,
        _BDE_ESTADOS_REPORTADOS,
        _LINK_FOOTNOTE_LINK,
        _LINK_LOC,
        _LINK_FOOTNOTE,
        _LINK_FOOTNOTE_ARC,
    ]
)

_OFFICIAL_SECONDARY_SCHEMA_REFS = frozenset(
    {
        "http://www.xbrl.org/2003/xbrl-instance-2003-12-31.xsd",
        "https://www.xbrl.org/2003/xbrl-instance-2003-12-31.xsd",
        "http://www.xbrl.org/2006/xbrldi-2006.xsd",
        "https://www.xbrl.org/2006/xbrldi-2006.xsd",
    }
)
_XBRL_ORG_REMOTE_PREFIXES = (
    "http://www.xbrl.org/",
    "https://www.xbrl.org/",
)
_SOURCE_DEFAULT_XBRL_ORG_CACHE_ROOT = Path(__file__).resolve().parents[3] / "cache" / "www.xbrl.org"
_DEFAULT_XBRL_ORG_CACHE_ROOT = _SOURCE_DEFAULT_XBRL_ORG_CACHE_ROOT


def _iter_xbrl_org_cache_roots() -> tuple[Path, ...]:
    roots = [_DEFAULT_XBRL_ORG_CACHE_ROOT]
    if _DEFAULT_XBRL_ORG_CACHE_ROOT == _SOURCE_DEFAULT_XBRL_ORG_CACHE_ROOT:
        roots.extend(cache_root / "www.xbrl.org" for cache_root in iter_existing_cache_roots())
    seen: set[Path] = set()
    result: list[Path] = []
    for root in roots:
        resolved = root.resolve()
        if resolved in seen:
            continue
        seen.add(resolved)
        result.append(resolved)
    return tuple(result)


def _catalog_path_candidates(local_root: Path, rel: str) -> list[Path]:
    """Return local-cache candidates for a remote schemaRef suffix.

    Banco de Espana schemaRef URLs can use ``/es/fr/xbrl/...`` while the local
    cache stores the same DTS under ``/es/xbrl/...``.  Prefer the direct mapping
    and fall back to the normalized cache path when needed.
    """
    rel = rel.lstrip("/")
    candidates = [(local_root / rel).resolve()]

    parts = Path(rel).parts
    if len(parts) >= 3 and parts[1] == "fr" and parts[2] == "xbrl":
        alt_rel = Path(parts[0], *parts[2:])
        alt_candidate = (local_root / alt_rel).resolve()
        if alt_candidate not in candidates:
            candidates.append(alt_candidate)

    return candidates


def _is_official_secondary_schema_ref(href: str) -> bool:
    """Return true for standard XBRL infrastructure schemas, not taxonomy entry points."""
    return href in _OFFICIAL_SECONDARY_SCHEMA_REFS


def _resolve_default_xbrl_org_cache_path(href: str) -> Path | None:
    """Resolve mirrored www.xbrl.org URLs from the bundled cache when present."""
    href = href.split("#", 1)[0]
    for prefix in _XBRL_ORG_REMOTE_PREFIXES:
        if href.startswith(prefix):
            rel = href[len(prefix) :].lstrip("/")
            for xbrl_org_cache_root in _iter_xbrl_org_cache_roots():
                candidate = (xbrl_org_cache_root / rel).resolve()
                if candidate.exists():
                    return candidate
            return None
    return None


def _reject_xbrli_in_segment_or_scenario(container: etree._Element, context_id: ContextId) -> None:
    """XBRL 2.1: segment and scenario open content must not use xbrli:* elements."""
    for el in container.iter():
        if el is container:
            continue
        if isinstance(el.tag, str) and el.tag.startswith(f"{{{XBRLI_NS}}}"):
            raise InstanceParseError(
                "",
                f"Illegal element in xbrli namespace inside segment or scenario "
                f"of context '{context_id}' ({el.tag})",
            )


def _parse_date_boundary(text: str, *, date_only_is_end_boundary: bool = False) -> date:
    return parse_boundary(text, end=date_only_is_end_boundary).wall.date()


def _parse_date(text: str) -> date:
    return parse_boundary(text).wall.date()


def _has_inherited_xml_lang(el: etree._Element) -> bool:
    current: etree._Element | None = el
    while current is not None:
        if current.get(_XML_LANG) is not None:
            return True
        current = current.getparent()
    return False


def _source_element_xml(el: etree._Element) -> bytes:
    """Retain effective language when a fact is detached from its ancestors."""
    source = deepcopy(el)
    current = el
    while current is not None:
        language = current.get(_XML_LANG)
        if language is not None:
            source.set(_XML_LANG, language)
            break
        current = current.getparent()
    return etree.tostring(source, encoding="utf-8", with_tail=False)


def _reject_duplicate_instance_refs(root: etree._Element, path_str: str) -> None:
    seen_roles: set[str] = set()
    for role_ref in root.findall(_LINK_ROLE_REF):
        role_uri = (role_ref.get(_ROLE_URI) or "").strip()
        if not role_uri:
            continue
        if role_uri in seen_roles:
            raise InstanceParseError(
                path_str,
                f"xbrl:duplicate-role-ref: Duplicate roleRef for roleURI '{role_uri}'",
            )
        seen_roles.add(role_uri)

    seen_arcroles: set[str] = set()
    for arcrole_ref in root.findall(_LINK_ARCROLE_REF):
        arcrole_uri = (arcrole_ref.get(_ARCROLE_URI) or "").strip()
        if not arcrole_uri:
            continue
        if arcrole_uri in seen_arcroles:
            raise InstanceParseError(
                path_str,
                f"xbrl:duplicate-arcrole-ref: Duplicate arcroleRef for arcroleURI '{arcrole_uri}'",
            )
        seen_arcroles.add(arcrole_uri)


def _period_s_equal_key(period_el: etree._Element) -> tuple:
    instant_el = period_el.find(_XBRLI_INSTANT)
    if instant_el is not None:
        return (
            "instant",
            parse_boundary(instant_el.text or "", end=True).isoformat(canonical=True),
        )

    if period_el.find(_XBRLI_FOREVER) is not None:
        return ("forever",)

    start_el = period_el.find(_XBRLI_START)
    end_el = period_el.find(_XBRLI_END)
    return (
        "duration",
        parse_boundary((start_el.text or "") if start_el is not None else "").isoformat(canonical=True),
        parse_boundary((end_el.text or "") if end_el is not None else "", end=True).isoformat(canonical=True),
    )


def _parse_context(el: etree._Element) -> XbrlContext:
    """Parse a single xbrli:context element into an XbrlContext."""
    context_id: ContextId = el.get("id", "")

    entity_el = el.find(_XBRLI_ENTITY)
    if entity_el is None:
        raise InstanceParseError("", f"context '{context_id}' missing xbrli:entity")
    id_el = entity_el.find(_XBRLI_IDENTIFIER)
    if id_el is None:
        raise InstanceParseError("", f"context '{context_id}' missing xbrli:identifier")
    identifier = id_el.text or ""
    scheme = id_el.get("scheme", "")
    entity = ReportingEntity(identifier=identifier, scheme=scheme)

    period_el = el.find(_XBRLI_PERIOD)
    if period_el is None:
        raise InstanceParseError("", f"context '{context_id}' missing xbrli:period")
    instant_el = period_el.find(_XBRLI_INSTANT)
    if instant_el is not None:
        instant_text = normalize_lexical(instant_el.text or "")
        period = ReportingPeriod(
            period_type="instant",
            instant_date=_parse_date(instant_text),
            instant_date_only="T" not in instant_text,
            instant_lexical=instant_text,
        )
    elif period_el.find(_XBRLI_FOREVER) is not None:
        period = ReportingPeriod(period_type="forever")
    else:
        start_el = period_el.find(_XBRLI_START)
        end_el = period_el.find(_XBRLI_END)
        period = ReportingPeriod(
            period_type="duration",
            start_lexical=normalize_lexical(start_el.text or "") if start_el is not None else None,
            end_lexical=normalize_lexical(end_el.text or "") if end_el is not None else None,
            start_date=_parse_date((start_el.text or "") if start_el is not None else ""),
            end_date=_parse_date((end_el.text or "") if end_el is not None else ""),
            end_date_only=(end_el is not None and "T" not in (end_el.text or "")),
        )

    # Parse explicit and typed dimensions from scenario/segment.
    # Dimensions must be unique across BOTH segment and scenario combined.
    # NOTE: scenario is a direct child of context; segment is inside entity.
    dimensions: dict[QName, QName] = {}
    typed_dimensions: dict[QName, str] = {}
    typed_dimension_elements: dict[QName, QName] = {}
    typed_dimension_xml: dict[QName, bytes] = {}
    dim_containers: dict[QName, str] = {}
    context_element: str = "scenario"
    _segment_container = entity_el.find(_XBRLI_SEGMENT) if entity_el is not None else None
    _containers: list[tuple[etree._Element, str]] = []
    if el.find(_XBRLI_SCENARIO) is not None:
        _containers.append((el.find(_XBRLI_SCENARIO), "scenario"))
    if _segment_container is not None:
        _containers.append((_segment_container, "segment"))
    for container, _ce in _containers:
        if _ce == "segment":
            context_element = "segment"
        _reject_xbrli_in_segment_or_scenario(container, context_id)
        # Explicit dimensions
        for member_el in container.findall(_XBRLDI_MEMBER):
            dim_str = member_el.get("dimension", "")
            mem_str = (member_el.text or "").strip()
            if dim_str and mem_str:
                dim_qname = _parse_dimension_qname(
                    member_el,
                    dim_str,
                    context_id=context_id,
                    role="explicit dimension",
                )
                if dim_qname in dimensions:
                    raise InstanceParseError(
                        "",
                        f"xbrldie:RepeatedDimensionInInstanceError: "
                        f"Dimension {dim_qname} appears more than once in "
                        f"context '{context_id}'",
                    )
                dimensions[dim_qname] = _parse_dimension_qname(
                    member_el,
                    mem_str,
                    context_id=context_id,
                    role=f"explicit dimension member for {dim_str}",
                )
                dim_containers[dim_qname] = _ce
        # Typed dimensions (value is an XML child, not text)
        for member_el in container.findall(_XBRLDI_TYPED_MEMBER):
            dim_str = member_el.get("dimension", "")
            if dim_str:
                dim_qname = _parse_dimension_qname(
                    member_el,
                    dim_str,
                    context_id=context_id,
                    role="typed dimension",
                )
                if dim_qname in dimensions:
                    raise InstanceParseError(
                        "",
                        f"xbrldie:RepeatedDimensionInInstanceError: "
                        f"Dimension {dim_qname} appears more than once in "
                        f"context '{context_id}'",
                    )
                # Preserve typed-member lexical content and child element while also
                # keeping the legacy placeholder in dimensions for validators that
                # still use member_qname == dim_qname to identify typed dimensions.
                dimensions[dim_qname] = dim_qname
                child_el = next((child for child in member_el if isinstance(child.tag, str)), None)
                if child_el is not None:
                    typed_dimensions[dim_qname] = "".join(child_el.itertext()).strip()
                    typed_dimension_elements[dim_qname] = _tag_to_qname(str(child_el.tag))
                    typed_dimension_xml[dim_qname] = etree.tostring(
                        child_el,
                        encoding="utf-8",
                        with_tail=False,
                    )
                else:
                    typed_dimensions[dim_qname] = (member_el.text or "").strip()
                dim_containers[dim_qname] = _ce

    scenario_el = el.find(_XBRLI_SCENARIO)
    segment_el = entity_el.find(_XBRLI_SEGMENT) if entity_el is not None else None
    scenario_xml = (
        etree.tostring(scenario_el, encoding="utf-8", with_tail=False)
        if scenario_el is not None
        else None
    )
    segment_xml = (
        etree.tostring(segment_el, encoding="utf-8", with_tail=False)
        if segment_el is not None
        else None
    )
    s_equal_key = build_s_equal_key_from_xml_fragments(
        entity,
        period,
        scenario_el,
        segment_el,
        period_key=_period_s_equal_key(period_el),
    )

    return XbrlContext(
        context_id=context_id,
        entity=entity,
        period=period,
        dimensions=dimensions,
        typed_dimensions=typed_dimensions,
        typed_dimension_elements=typed_dimension_elements,
        typed_dimension_xml=typed_dimension_xml,
        context_element=context_element,  # type: ignore[arg-type]
        dim_containers=dim_containers,  # type: ignore[arg-type]
        s_equal_key=s_equal_key,
        scenario_xml=scenario_xml,
        segment_xml=segment_xml,
    )


def _parse_measure_qname(measure_el: etree._Element, measure_text: str) -> QName | None:
    """Resolve the QName of an xbrli:measure element (prefix or Clark notation)."""
    if not measure_text:
        return None
    if measure_text.startswith("{"):
        return QName.from_clark(measure_text)
    if ":" in measure_text:
        return QName.from_clark(_resolve_prefixed_qname(measure_el, measure_text))
    return QName(namespace=(measure_el.nsmap or {}).get(None, ""), local_name=measure_text)


def _parse_unit(el: etree._Element) -> XbrlUnit:
    """Parse a single xbrli:unit element into an XbrlUnit."""
    unit_id: UnitId = el.get("id", "")
    children = [c for c in el if isinstance(c.tag, str)]
    has_divide = any(c.tag == _XBRLI_DIVIDE for c in children)
    if has_divide:
        divide_el = next((c for c in children if c.tag == _XBRLI_DIVIDE), None)
        numerator_qnames: list[QName] = []
        denominator_qnames: list[QName] = []
        if divide_el is not None:
            numerator_el = divide_el.find(_XBRLI_UNIT_NUMERATOR)
            denominator_el = divide_el.find(_XBRLI_UNIT_DENOMINATOR)
            if numerator_el is not None:
                numerator_qnames = [
                    mq
                    for m in numerator_el.findall(_XBRLI_MEASURE)
                    if (mq := _parse_measure_qname(m, (m.text or "").strip())) is not None
                ]
            if denominator_el is not None:
                denominator_qnames = [
                    mq
                    for m in denominator_el.findall(_XBRLI_MEASURE)
                    if (mq := _parse_measure_qname(m, (m.text or "").strip())) is not None
                ]
        return XbrlUnit(
            unit_id=unit_id,
            measure_uri="",
            measure_qname=None,
            unit_form="divide",
            simple_measure_count=0,
            numerator_measure_qnames=tuple(numerator_qnames),
            denominator_measure_qnames=tuple(denominator_qnames),
        )

    direct_measures = [c for c in children if c.tag == _XBRLI_MEASURE]
    count = len(direct_measures)
    measure_qnames = tuple(
        mq
        for m in direct_measures
        if (mq := _parse_measure_qname(m, (m.text or "").strip())) is not None
    )
    if count != 1:
        joined = " ".join((m.text or "").strip() for m in direct_measures if (m.text or "").strip())
        return XbrlUnit(
            unit_id=unit_id,
            measure_uri=joined,
            measure_qname=None,
            unit_form="simple",
            simple_measure_count=count,
            simple_measure_qnames=measure_qnames,
        )

    measure_el = direct_measures[0]
    measure_uri = (measure_el.text or "").strip()
    mq = _parse_measure_qname(measure_el, measure_uri)
    return XbrlUnit(
        unit_id=unit_id,
        measure_uri=measure_uri,
        measure_qname=mq,
        unit_form="simple",
        simple_measure_count=1,
        simple_measure_qnames=(mq,) if mq is not None else (),
    )


def _resolve_prefixed_qname(el: etree._Element, prefixed: str) -> str:
    """Resolve a QName string to Clark notation using element namespace map.

    Handles both standard prefix:local notation and Clark {namespace}local notation
    (written by the serializer when the QName has no prefix).
    """
    if prefixed.startswith("{"):
        return prefixed  # Already Clark notation — pass through unchanged
    if ":" in prefixed:
        prefix, local = prefixed.split(":", 1)
        nsmap = el.nsmap or {}
        ns = nsmap.get(prefix, "")
        return f"{{{ns}}}{local}" if ns else local
    return prefixed


def _parse_dimension_qname(
    el: etree._Element,
    raw_value: str,
    *,
    context_id: ContextId,
    role: str,
) -> QName:
    """Parse a dimension/member QName and surface bad lexical values clearly."""
    value = raw_value.strip()
    try:
        if not value:
            raise ValueError("empty QName")
        if value.startswith("{"):
            qname = QName.from_clark(value)
        elif ":" in value:
            prefix, local = value.split(":", 1)
            namespace = (el.nsmap or {}).get(prefix)
            if not prefix or not local:
                raise ValueError("QName prefix and local name must both be present")
            if namespace is None:
                raise ValueError(f"prefix '{prefix}' is not declared")
            qname = QName(namespace=namespace, local_name=local, prefix=prefix)
        else:
            qname = QName(namespace="", local_name=value)
        if not qname.local_name:
            raise ValueError("QName local name is empty")
        return qname
    except ValueError as exc:
        raise InstanceParseError(
            "",
            f"Invalid {role} QName '{raw_value}' in context '{context_id}': {exc}",
        ) from exc


def _tag_to_qname(tag: str) -> QName:
    """Convert Clark notation to QName."""
    return QName.from_clark(tag)


def _concept_substitution_chain_reaches(
    concept_qname: QName,
    taxonomy: TaxonomyStructure,
    target: QName,
) -> bool:
    current = taxonomy.concepts.get(concept_qname)
    seen: set[QName] = set()
    while current is not None and current.substitution_group is not None:
        sg = current.substitution_group
        if sg == target:
            return True
        if sg in seen:
            return False
        seen.add(sg)
        current = taxonomy.concepts.get(sg)
    return False


def _resolve_instance_linkbase_refs(instance_path: Path, root: etree._Element) -> list[Path]:
    """Resolve local link:linkbaseRef hrefs on an instance document.

    XBRL instance linkbaseRefs are DTS discovery roots. They are especially
    important for formula conformance cases where a referenced linkbase contains
    only locators that discover the real arc/resource linkbases.
    """
    refs: list[Path] = []
    seen: set[Path] = set()
    for lb_ref in root.findall(_LINK_LINKBASE_REF):
        href = (lb_ref.get(_XLINK_HREF) or "").strip()
        if not href:
            continue
        href = href.split("#", 1)[0]
        if not href or href.startswith(("http://", "https://")):
            continue
        base_dir = instance_path.parent
        xml_base = (lb_ref.get(_XML_BASE) or "").strip()
        if xml_base and not xml_base.startswith(("http://", "https://")):
            base_dir = (base_dir / xml_base).resolve()
        candidate = (
            (base_dir / href).resolve() if not href.startswith("/") else Path(href).resolve()
        )
        if candidate.exists() and candidate not in seen:
            seen.add(candidate)
            refs.append(candidate)
    return refs


def _reject_xbrl_defined_attrs_on_tuple_fact(
    el: etree._Element,
    concept_qname: QName,
    taxonomy: TaxonomyStructure,
    path_str: str,
) -> None:
    if not _concept_substitution_chain_reaches(concept_qname, taxonomy, _XBRLI_TUPLE_QNAME):
        return
    for raw_name in el.attrib:
        attr_qname = QName.from_clark(raw_name) if raw_name.startswith("{") else QName("", raw_name)
        if attr_qname.namespace in {XBRLI_NS, XLINK_NS}:
            raise InstanceParseError(
                path_str,
                "xbrl:schema-validation-error: Tuple fact "
                f"'{concept_qname}' must not use XBRL-defined attribute '{attr_qname}'",
            )


def _collect_facts_under_element(
    el: etree._Element,
    *,
    tuple_path: tuple[int, ...],
    tuple_ancestor_concepts: tuple[QName, ...],
    path_str: str,
    known_concepts: dict,
    taxonomy: TaxonomyStructure | None,
    facts: list[Fact],
    tuple_facts: list[Fact],
    orphaned: list[OrphanedFact],
) -> None:
    """Collect item facts nested under tuples (XBRL 2.1 summation-item binding)."""
    for idx, child in enumerate(el):
        if not isinstance(child.tag, str):
            continue
        tag = child.tag
        if tag in _NON_FACT_TAGS:
            continue
        try:
            concept_qname = _tag_to_qname(tag)
        except ValueError as exc:
            raise InstanceParseError(
                path_str,
                f"QName parse error for element '{tag}': {exc}",
            ) from exc

        if (
            taxonomy is not None
            and concept_qname in known_concepts
            and _concept_substitution_chain_reaches(concept_qname, taxonomy, _XBRLI_TUPLE_QNAME)
        ):
            _reject_xbrl_defined_attrs_on_tuple_fact(
                child,
                concept_qname,
                taxonomy,
                path_str,
            )
            if "contextRef" in child.attrib:
                raise InstanceParseError(
                    path_str,
                    f"Tuple '{concept_qname}' must not carry contextRef.",
                )
            tuple_facts.append(
                Fact(
                    concept=concept_qname,
                    context_ref="",
                    unit_ref=None,
                    value="",
                    is_tuple=True,
                    tuple_path=tuple_path,
                    tuple_ancestor_concepts=tuple_ancestor_concepts,
                    position_path=tuple_path + (idx,),
                    source_element_xml=_source_element_xml(child),
                )
            )
            _collect_facts_under_element(
                child,
                tuple_path=tuple_path + (idx,),
                tuple_ancestor_concepts=tuple_ancestor_concepts + (concept_qname,),
                path_str=path_str,
                known_concepts=known_concepts,
                taxonomy=taxonomy,
                facts=facts,
                tuple_facts=tuple_facts,
                orphaned=orphaned,
            )
            continue

        if "contextRef" not in child.attrib:
            continue

        if concept_qname in known_concepts and taxonomy is not None:
            _reject_xbrl_defined_attrs_on_tuple_fact(
                child,
                concept_qname,
                taxonomy,
                path_str,
            )

        context_ref = child.get("contextRef", "")
        unit_ref = child.get("unitRef")
        decimals = child.get("decimals")
        precision = child.get("precision")
        is_nil = (child.get(_XSI_NIL, "") or "").strip().lower() in {"true", "1"}
        value = (child.text or "").strip()

        if concept_qname in known_concepts:
            facts.append(
                Fact(
                    concept=concept_qname,
                    context_ref=context_ref,
                    unit_ref=unit_ref,
                    value=value,
                    decimals=decimals,
                    precision=precision,
                    is_nil=is_nil,
                    tuple_path=tuple_path,
                    tuple_ancestor_concepts=tuple_ancestor_concepts,
                    position_path=tuple_path + (idx,),
                    source_element_xml=_source_element_xml(child),
                )
            )
        else:
            raw_xml = _source_element_xml(child)
            orphaned.append(
                OrphanedFact(
                    concept_qname_str=tag,
                    context_ref=context_ref,
                    unit_ref=unit_ref,
                    value=value,
                    decimals=decimals,
                    raw_element_xml=raw_xml,
                    tuple_path=tuple_path,
                    position_path=tuple_path + (idx,),
                )
            )


def _merge_taxonomies(
    primary: TaxonomyStructure,
    additional: TaxonomyStructure,
) -> TaxonomyStructure:
    presentation = dict(primary.presentation)
    presentation.update(additional.presentation)

    calculation = {elr: list(arcs) for elr, arcs in primary.calculation.items()}
    for elr, arcs in additional.calculation.items():
        calculation.setdefault(elr, []).extend(arcs)

    definition = {elr: list(arcs) for elr, arcs in primary.definition.items()}
    for elr, arcs in additional.definition.items():
        definition.setdefault(elr, []).extend(arcs)

    return replace(
        primary,
        concepts={**primary.concepts, **additional.concepts},
        presentation=presentation,
        calculation=calculation,
        definition=definition,
        hypercubes=tuple(primary.hypercubes) + tuple(additional.hypercubes),
        dimensions={**primary.dimensions, **additional.dimensions},
        tables=tuple(primary.tables) + tuple(additional.tables),
        schema_files=tuple(sorted(set(primary.schema_files) | set(additional.schema_files))),
        linkbase_files=tuple(sorted(set(primary.linkbase_files) | set(additional.linkbase_files))),
        deferred_linkbases={**primary.deferred_linkbases, **additional.deferred_linkbases},
        schema_substitution_groups={
            **primary.schema_substitution_groups,
            **additional.schema_substitution_groups,
        },
    )


class InstanceParser:
    """Parses an XBRL 2.1 XML file into a populated XbrlInstance."""

    def __init__(
        self,
        taxonomy_loader: TaxonomyLoader,
        manual_taxonomy_resolver: Callable[[str], Path | None] | None = None,
    ) -> None:
        self._loader = taxonomy_loader
        self._resolver = manual_taxonomy_resolver

    def load(
        self,
        path: str | Path,
        progress_callback: Callable[[str, int, int], None] | None = None,
        taxonomy_resolved_callback: Callable[[TaxonomyStructure], None] | None = None,
        preloaded_taxonomy: TaxonomyStructure | None = None,
    ) -> tuple[XbrlInstance, list[OrphanedFact]]:
        """Parse the XBRL instance at path and return (XbrlInstance, orphaned_facts).

        Raises:
            InstanceParseError: XML not well-formed or missing mandatory elements.
            TaxonomyResolutionError: schemaRef cannot be resolved.
        """
        path = Path(path)
        path_str = str(path)

        def progress(message: str, current: int, total: int = 100) -> None:
            if progress_callback is not None:
                progress_callback(message, current, total)

        # Stage 1: Parse XML and validate root
        progress("Parsing instance XML…", 5)
        source_xml = path.read_bytes()
        base_url = str(path.resolve())
        try:
            try:
                tree = parse_xml_bytes(source_xml, base_url=base_url)
            except etree.XMLSyntaxError:
                tree = parse_xml_bytes(
                    source_xml, repair_malformed_prefixed_tags=True, base_url=base_url
                )
                source_xml = etree.tostring(tree, encoding="UTF-8", xml_declaration=True)
            root = tree.getroot()
        except etree.XMLSyntaxError as exc:
            raise InstanceParseError(path_str, f"XML syntax error: {exc}") from exc

        if root.tag != _XBRLI_XBRL:
            raise InstanceParseError(
                path_str,
                f"Root element must be xbrli:xbrl, got '{root.tag}'",
            )
        _reject_duplicate_instance_refs(root, path_str)

        # Stage 2: Extract schemaRef and load taxonomy
        schema_ref_els = root.findall(_LINK_SCHEMA_REF)
        if not schema_ref_els:
            raise InstanceParseError(path_str, "Missing link:schemaRef element")
        schema_ref_el = schema_ref_els[0]
        schema_href = schema_ref_el.get(_XLINK_HREF, "")
        if not schema_href:
            raise InstanceParseError(path_str, "link:schemaRef missing xlink:href")

        progress("Resolving instance taxonomy…", 12)
        instance_linkbase_refs = _resolve_instance_linkbase_refs(path, root)

        def taxonomy_progress(message: str, current: int, total: int) -> None:
            if total <= 0:
                progress(f"Loading taxonomy… {message}", 45)
                return
            # Map taxonomy loader progress into the middle of the instance load lifecycle.
            mapped = 12 + int((current / total) * 58)
            progress(f"Loading taxonomy… {message}", min(mapped, 70))

        resolved_taxonomy_path = self._resolve_taxonomy_path(path, schema_href, schema_ref_el)
        additional_schema_refs = [
            (
                el.get(_XLINK_HREF, ""),
                self._resolve_taxonomy_path(path, el.get(_XLINK_HREF, ""), el),
            )
            for el in schema_ref_els[1:]
            if el.get(_XLINK_HREF, "")
        ]
        instance_dts_roots = tuple(
            sorted(
                set(instance_linkbase_refs)
                | {resolved for _, resolved in additional_schema_refs if resolved is not None}
            )
        )
        if (
            preloaded_taxonomy is not None
            and resolved_taxonomy_path is not None
            and resolved_taxonomy_path == preloaded_taxonomy.metadata.entry_point_path.resolve()
            and getattr(preloaded_taxonomy, "instance_dts_roots", ()) == instance_dts_roots
            and all(resolved is not None for _, resolved in additional_schema_refs)
        ):
            progress("Reusing loaded taxonomy…", 22)
            taxonomy = (
                preloaded_taxonomy
                if hasattr(preloaded_taxonomy, "instance_dts_roots")
                else replace(preloaded_taxonomy, instance_dts_roots=())
            )
        else:
            taxonomy = self._resolve_taxonomy(
                path,
                schema_href,
                path_str,
                progress_callback=taxonomy_progress,
                resolved_taxonomy_path=resolved_taxonomy_path,
                instance_linkbase_seeds=instance_linkbase_refs or None,
            )
            for extra_href, extra_resolved_path in additional_schema_refs:
                try:
                    extra_taxonomy = self._resolve_taxonomy(
                        path,
                        extra_href,
                        path_str,
                        progress_callback=taxonomy_progress,
                        resolved_taxonomy_path=extra_resolved_path,
                    )
                except TaxonomyResolutionError:
                    if _is_official_secondary_schema_ref(extra_href):
                        continue
                    raise
                taxonomy = _merge_taxonomies(taxonomy, extra_taxonomy)
            if getattr(taxonomy, "instance_dts_roots", ()) != instance_dts_roots:
                taxonomy = replace(taxonomy, instance_dts_roots=instance_dts_roots)
        if taxonomy_resolved_callback is not None:
            taxonomy_resolved_callback(taxonomy)
        progress(
            f"Taxonomy ready — {len(taxonomy.tables)} tables, {len(taxonomy.concepts)} concepts",
            72,
        )

        # Stage 3: Parse contexts
        progress("Reading contexts…", 78)
        contexts: dict[ContextId, XbrlContext] = {}
        for ctx_el in root.findall(_XBRLI_CONTEXT):
            try:
                ctx = _parse_context(ctx_el)
                contexts[ctx.context_id] = ctx
            except Exception as exc:  # noqa: BLE001
                raise InstanceParseError(path_str, f"Context parse error: {exc}") from exc
        progress(f"Contexts loaded — {len(contexts)} available", 82)

        # Extract entity/period from first context (or default)
        if contexts:
            first_ctx = next(iter(contexts.values()))
            instance_entity = first_ctx.entity
            instance_period = first_ctx.period
        else:
            # Fallback: minimal entity/period — will be overridden if contexts exist
            instance_entity = ReportingEntity(identifier="unknown", scheme="http://unknown")
            instance_period = ReportingPeriod(period_type="instant", instant_date=date.today())

        # Stage 4: Parse units
        progress("Reading units…", 84)
        units: dict[UnitId, XbrlUnit] = {}
        for unit_el in root.findall(_XBRLI_UNIT):
            unit = _parse_unit(unit_el)
            units[unit.unit_id] = unit
        progress(f"Units loaded — {len(units)} available", 87)

        # Stage 4b: Validate footnote link references and arc from/to constraints
        footnote_errors: list[str] = []
        all_context_ids = set(contexts.keys())
        all_unit_ids = set(units.keys())
        for footnote_link in root.findall(_LINK_FOOTNOTE_LINK):
            link_role = footnote_link.get(_XLINK_ROLE, "")
            if link_role == _ROLE_FOOTNOTE:
                footnote_errors.append(
                    "link:footnoteLink must not use the standard footnote resource role"
                )
            loc_labels: dict[str, str] = {}
            footnote_resources: set[str] = set()
            for child_el in footnote_link:
                if not isinstance(child_el.tag, str):
                    continue
                if (
                    child_el.tag not in _FOOTNOTE_LINK_ALLOWED_CHILD
                    and child_el.get(_XLINK_TYPE, "") == "locator"
                ):
                    footnote_errors.append(
                        "Invalid locator in footnote extended link: only link:loc may "
                        f"be used as an xlink:type='locator' child (found '{child_el.tag}')"
                    )
            for loc_el in footnote_link.findall(_LINK_LOC):
                label = loc_el.get(_XLINK_LABEL, "")
                href = loc_el.get(_XLINK_HREF, "")
                if label and href:
                    loc_labels[label] = href
                if href.startswith("#"):
                    target_id = href[1:]
                    if target_id in all_context_ids:
                        footnote_errors.append(
                            f"link:loc xlink:href='{href}' references context element (not allowed)"
                        )
                    elif target_id in all_unit_ids:
                        footnote_errors.append(
                            f"link:loc xlink:href='{href}' references unit element (not allowed)"
                        )
                elif href and "#" in href:
                    doc_part, _ = href.split("#", 1)
                    instance_filename = path.name
                    if doc_part and doc_part != instance_filename:
                        footnote_errors.append(
                            f"link:loc xlink:href='{doc_part}#...' references external document (not allowed)"
                        )
            for fn_el in footnote_link.findall(_LINK_FOOTNOTE):
                label = fn_el.get(_XLINK_LABEL, "")
                if label:
                    footnote_resources.add(label)
                footnote_role = fn_el.get(_XLINK_ROLE, "")
                if (
                    footnote_role.startswith(_STANDARD_ROLE_PREFIX)
                    and footnote_role != _ROLE_FOOTNOTE
                ):
                    footnote_errors.append(
                        f"link:footnote uses an invalid standard xlink:role '{footnote_role}'"
                    )
                if not _has_inherited_xml_lang(fn_el):
                    footnote_errors.append("link:footnote is missing required xml:lang attribute")
            endpoint_labels = set(loc_labels) | footnote_resources
            for arc_el in footnote_link.findall(_LINK_FOOTNOTE_ARC):
                arcrole = arc_el.get(_XLINK_ARCROLE, "")
                arc_from = arc_el.get(_XLINK_FROM, "")
                arc_to = arc_el.get(_XLINK_TO, "")
                if arcrole == _ARCROLE_FACT_FOOTNOTE:
                    if arc_from and arc_from not in loc_labels:
                        footnote_errors.append(
                            f"link:footnoteArc xlink:from='{arc_from}' does not match any loc xlink:label in the same extended link"
                        )
                    if arc_to and arc_to not in footnote_resources:
                        footnote_errors.append(
                            f"link:footnoteArc xlink:to='{arc_to}' does not match any footnote xlink:label in the same extended link"
                        )
                else:
                    if arc_from and arc_from not in endpoint_labels:
                        footnote_errors.append(
                            f"link:footnoteArc xlink:from='{arc_from}' does not match any "
                            "loc or footnote xlink:label in the same extended link"
                        )
                    if arc_to and arc_to not in endpoint_labels:
                        footnote_errors.append(
                            f"link:footnoteArc xlink:to='{arc_to}' does not match any "
                            "loc or footnote xlink:label in the same extended link"
                        )
        if footnote_errors:
            raise InstanceParseError(
                path_str, "xbrli:InvalidFootnoteLinkReference: " + "; ".join(footnote_errors)
            )

        # Stage 5: Scan top-level children without materialising a second list of
        # elements. Large filings can have many fact elements under the root.
        total_root_children = sum(1 for child in root if isinstance(child.tag, str))
        if total_root_children:
            progress(f"Reading filing metadata… 0/{total_root_children}", 88)
        else:
            progress("Reading filing metadata… none found", 88)

        entidad = ""
        tipo_envio = ""
        estados: list[BdeEstadoReportado] = []
        preambulo_context_ref = ""
        found_preambulo = False
        filing_indicators: list[FilingIndicator] = []
        facts: list[Fact] = []
        tuple_facts: list[Fact] = []
        orphaned: list[OrphanedFact] = []
        known_concepts = taxonomy.concepts if taxonomy else {}
        facts_seen = 0

        metadata_progress_every = max(total_root_children // 20, 1) if total_root_children else 1
        blanco_attr = f"{{{BDE_PBLO_NS}}}blanco"

        index = 0
        for root_idx, child in enumerate(root):
            if not isinstance(child.tag, str):
                continue
            index += 1
            tag = child.tag

            if tag == _BDE_ENTIDAD:
                found_preambulo = True
                entidad = (child.text or "").strip()
                preambulo_context_ref = preambulo_context_ref or child.get("contextRef", "")
            elif tag == _BDE_TIPO_ENVIO:
                found_preambulo = True
                tipo_envio = (child.text or "").strip()
                preambulo_context_ref = preambulo_context_ref or child.get("contextRef", "")
            elif tag == _BDE_ESTADOS_REPORTADOS:
                found_preambulo = True
                for estado_el in child:
                    if not isinstance(estado_el.tag, str) or estado_el.tag != _BDE_CODIGO_ESTADO:
                        continue
                    codigo = (estado_el.text or "").strip()
                    if not codigo:
                        continue
                    blanco_val = estado_el.get(blanco_attr, "false").lower()
                    estado_ctx = estado_el.get("contextRef", "") or preambulo_context_ref
                    estados.append(
                        BdeEstadoReportado(
                            codigo=codigo,
                            blanco=blanco_val in ("true", "1", "yes"),
                            context_ref=estado_ctx,
                        )
                    )
            else:
                local = tag.split("}")[-1] if "}" in tag else tag
                ns = tag.split("}")[0][1:] if "}" in tag else ""
                if ns == FILING_IND_NS and local == "fIndicators":
                    for fi_el in child:
                        _parse_filing_indicator(fi_el, filing_indicators)
                elif tag == _FILING_IND:
                    _parse_filing_indicator(child, filing_indicators)

                if (
                    tag not in _NON_FACT_TAGS
                    and ns not in (FILING_IND_NS, BDE_PBLO_NS)
                    and tag != _LINK_SCHEMA_REF
                ):
                    try:
                        concept_qname = _tag_to_qname(tag)
                    except ValueError as exc:
                        raise InstanceParseError(
                            path_str,
                            f"QName parse error for element '{tag}': {exc}",
                        ) from exc

                    if (
                        taxonomy is not None
                        and concept_qname in known_concepts
                        and _concept_substitution_chain_reaches(
                            concept_qname, taxonomy, _XBRLI_TUPLE_QNAME
                        )
                    ):
                        _reject_xbrl_defined_attrs_on_tuple_fact(
                            child,
                            concept_qname,
                            taxonomy,
                            path_str,
                        )
                        if "contextRef" in child.attrib:
                            raise InstanceParseError(
                                path_str,
                                f"Tuple '{concept_qname}' must not carry contextRef.",
                            )
                        tuple_facts.append(
                            Fact(
                                concept=concept_qname,
                                context_ref="",
                                unit_ref=None,
                                value="",
                                is_tuple=True,
                                tuple_path=(),
                                tuple_ancestor_concepts=(),
                                position_path=(root_idx,),
                                source_element_xml=_source_element_xml(child),
                            )
                        )
                        facts_seen += 1
                        _collect_facts_under_element(
                            child,
                            tuple_path=(root_idx,),
                            tuple_ancestor_concepts=(concept_qname,),
                            path_str=path_str,
                            known_concepts=known_concepts,
                            taxonomy=taxonomy,
                            facts=facts,
                            tuple_facts=tuple_facts,
                            orphaned=orphaned,
                        )
                        continue

                    if concept_qname in known_concepts and taxonomy is not None:
                        _reject_xbrl_defined_attrs_on_tuple_fact(
                            child,
                            concept_qname,
                            taxonomy,
                            path_str,
                        )

                    if "contextRef" not in child.attrib:
                        continue

                    facts_seen += 1
                    context_ref = child.get("contextRef", "")
                    unit_ref = child.get("unitRef")
                    decimals = child.get("decimals")
                    precision = child.get("precision")
                    is_nil = (child.get(_XSI_NIL, "") or "").strip().lower() in {
                        "true",
                        "1",
                    }
                    value = (child.text or "").strip()

                    if concept_qname in known_concepts:
                        facts.append(
                            Fact(
                                concept=concept_qname,
                                context_ref=context_ref,
                                unit_ref=unit_ref,
                                value=value,
                                decimals=decimals,
                                precision=precision,
                                is_nil=is_nil,
                                tuple_path=(),
                                position_path=(root_idx,),
                                source_element_xml=_source_element_xml(child),
                            )
                        )
                    else:
                        raw_xml = _source_element_xml(child)
                        orphaned.append(
                            OrphanedFact(
                                concept_qname_str=tag,
                                context_ref=context_ref,
                                unit_ref=unit_ref,
                                value=value,
                                decimals=decimals,
                                raw_element_xml=raw_xml,
                                position_path=(root_idx,),
                            )
                        )

            if total_root_children and (
                index == total_root_children or index == 1 or index % metadata_progress_every == 0
            ):
                mapped_progress = 88 + int((index / total_root_children) * 11)
                if facts_seen > 0:
                    message = f"Reading facts… {facts_seen} parsed"
                else:
                    message = f"Reading filing metadata… {index}/{total_root_children}"
                progress(
                    message,
                    min(mapped_progress, 99),
                )

        bde_preambulo = None
        if found_preambulo:
            bde_preambulo = BdePreambulo(
                entidad_presentadora=entidad,
                tipo_envio=tipo_envio,
                estados_reportados=estados,
                context_ref=preambulo_context_ref,
            )

        # BDE instances encode filing-indicator semantics with CodigoEstado
        # values, so prefer those and only fall back to Eurofiling wrappers.
        if bde_preambulo is not None and bde_preambulo.estados_reportados:
            filing_indicators = _parse_bde_filing_indicators(bde_preambulo)
        progress(
            f"Filing indicators ready — {len(filing_indicators)} found",
            99 if total_root_children else 92,
        )
        progress(
            f"Facts indexed — {len(facts)} resolved, {len(orphaned)} orphaned",
            99,
        )

        # Build the XbrlInstance
        instance = XbrlInstance(
            taxonomy_entry_point=taxonomy.metadata.entry_point_path if taxonomy else path,
            schema_ref_href=schema_href,
            entity=instance_entity,
            period=instance_period,
            filing_indicators=filing_indicators,
            included_table_ids=[fi.template_id for fi in filing_indicators if fi.filed],
            contexts=contexts,
            units=units,
            facts=facts,
            tuple_facts=tuple_facts,
            orphaned_facts=orphaned,
            bde_preambulo=bde_preambulo,
            source_path=path,
            instance_linkbase_refs=tuple(instance_linkbase_refs),
            _dirty=False,
            _source=InstanceSource(
                xml=source_xml,
                contexts=deepcopy(contexts),
                units=deepcopy(units),
                fact_positions=frozenset(
                    fact.position_path for fact in (*facts, *tuple_facts, *orphaned)
                ),
                orphaned_xml={fact.position_path: fact.raw_element_xml for fact in orphaned},
                filing_indicators=deepcopy(filing_indicators),
                bde_preambulo=deepcopy(bde_preambulo),
            ),
        )

        progress("Instance parsed successfully", 99)
        return instance, orphaned

    def _resolve_taxonomy_path(
        self,
        instance_path: Path,
        schema_href: str,
        schema_ref_el: etree._Element | None = None,
    ) -> Path | None:
        """Resolve schemaRef href to a local taxonomy path when possible."""
        is_remote = schema_href.startswith(("http://", "https://"))
        base_dir = instance_path.parent
        if schema_ref_el is not None:
            xml_base = (schema_ref_el.get(_XML_BASE) or "").strip()
            if xml_base and not xml_base.startswith(("http://", "https://")):
                base_dir = (base_dir / xml_base).resolve()

        if not is_remote and not schema_href.startswith("/"):
            candidate = (base_dir / schema_href).resolve()
            if candidate.exists():
                return candidate

        if not is_remote:
            abs_candidate = Path(schema_href).resolve()
            if abs_candidate.exists():
                return abs_candidate

        if is_remote:
            settings = self._loader.settings
            use_zip = getattr(settings, "cache_mode", "folders") == "zip"
            candidate = resolve_mapped_url(schema_href, settings.local_catalog, use_zip=use_zip)
            if candidate is not None:
                return candidate
            default_cache_path = _resolve_default_xbrl_org_cache_path(schema_href)
            if default_cache_path is not None:
                return default_cache_path
            if not schema_href.startswith(_XBRL_ORG_REMOTE_PREFIXES):
                candidate = resolve_mapped_url(schema_href, cache_roots=tuple(iter_existing_cache_roots()), use_zip=use_zip)
                if candidate is not None:
                    return candidate

        if self._resolver is not None:
            resolved = self._resolver(schema_href)
            if resolved is not None and resolved.exists():
                return resolved.resolve()

        return None

    def _resolve_taxonomy(
        self,
        instance_path: Path,
        schema_href: str,
        path_str: str,
        progress_callback: Callable[[str, int, int], None] | None = None,
        resolved_taxonomy_path: Path | None = None,
        instance_linkbase_seeds: list[Path] | tuple[Path, ...] | None = None,
    ) -> TaxonomyStructure:
        """Resolve the schemaRef href to a taxonomy path and load it."""
        if resolved_taxonomy_path is None:
            resolved_taxonomy_path = self._resolve_taxonomy_path(instance_path, schema_href)
        if resolved_taxonomy_path is not None:
            return self._loader.load(
                resolved_taxonomy_path,
                progress_callback=progress_callback,
                instance_linkbase_seeds=instance_linkbase_seeds,
            )

        raise TaxonomyResolutionError(
            schema_href,
            f"Could not find taxonomy at '{schema_href}' relative to '{instance_path.parent}'",
        )


def _parse_filing_indicator(el: etree._Element, out: list[FilingIndicator]) -> None:
    if el.tag != _FILING_IND:
        return
    context_ref = el.get("contextRef", "")
    filed_str = el.get("filed", "true").lower()
    filed = filed_str in ("true", "1", "yes")
    template_id = (el.text or "").strip()
    if template_id:
        out.append(
            FilingIndicator(
                template_id=template_id,
                filed=filed,
                context_ref=context_ref,
            )
        )


def _parse_bde_filing_indicators(
    preambulo: BdePreambulo | None,
) -> list[FilingIndicator]:
    """Build filing indicators from BDE EstadosReportados when present.

    BDE instances encode filing-indicator semantics with 4-digit CodigoEstado
    values. ``blanco="true"`` marks the table as empty/not filed; the default is
    ``false`` which means the table contains data.
    """
    if preambulo is None or not preambulo.estados_reportados:
        return []

    return [
        FilingIndicator(
            template_id=estado.codigo,
            filed=not estado.blanco,
            context_ref=estado.context_ref or preambulo.context_ref,
        )
        for estado in preambulo.estados_reportados
        if estado.codigo
    ]


def _parse_bde_preambulo(root: etree._Element) -> BdePreambulo | None:
    """Extract BDE IE_2008_02 preamble elements from the document root.

    BDE instances carry three types of preamble data as direct children of
    ``<xbrli:xbrl>`` in the ``es-be-cm-pblo`` namespace:

    * ``EntidadPresentadora`` — 4-digit entity code (no "ES" prefix).
    * ``TipoEnvio`` — submission type (Ordinario / Complementario / Sustitutivo).
    * ``EstadosReportados`` — wrapper containing one or more ``CodigoEstado``
      elements, each optionally carrying ``es-be-cm-pblo:blanco="true"`` to
      signal a clearing submission for that estado.

    The Agrupacion consolidation group is NOT a preamble element — it is a
    proper XBRL explicit dimension declared in the ``es-be-cm-dim`` namespace
    and encoded as ``<xbrldi:explicitMember>`` inside ``<xbrli:segment>``.
    It is therefore parsed as a regular dimension by ``_parse_context()``.

    Returns ``None`` when no preamble elements are present (non-BDE instance).
    """
    entidad = ""
    tipo_envio = ""
    estados: list[BdeEstadoReportado] = []
    context_ref = ""
    found_any = False

    for child in root:
        if not isinstance(child.tag, str):
            continue
        tag = child.tag

        if tag == _BDE_ENTIDAD:
            found_any = True
            entidad = (child.text or "").strip()
            context_ref = context_ref or child.get("contextRef", "")

        elif tag == _BDE_TIPO_ENVIO:
            found_any = True
            tipo_envio = (child.text or "").strip()
            context_ref = context_ref or child.get("contextRef", "")

        elif tag == _BDE_ESTADOS_REPORTADOS:
            found_any = True
            # CodigoEstado children: each declares one estado code.
            # blanco="true" signals that the estado is being cleared.
            blanco_attr = f"{{{BDE_PBLO_NS}}}blanco"
            for estado_el in child:
                if not isinstance(estado_el.tag, str):
                    continue
                if estado_el.tag != _BDE_CODIGO_ESTADO:
                    continue
                codigo = (estado_el.text or "").strip()
                if not codigo:
                    continue
                blanco_val = estado_el.get(blanco_attr, "false").lower()
                blanco = blanco_val in ("true", "1", "yes")
                estado_ctx = estado_el.get("contextRef", "") or context_ref
                estados.append(
                    BdeEstadoReportado(
                        codigo=codigo,
                        blanco=blanco,
                        context_ref=estado_ctx,
                    )
                )

    if not found_any:
        return None

    return BdePreambulo(
        entidad_presentadora=entidad,
        tipo_envio=tipo_envio,
        estados_reportados=estados,
        context_ref=context_ref,
    )
