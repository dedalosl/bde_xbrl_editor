"""Taxonomy domain models — all immutable dataclasses.

All entities are frozen dataclasses constructed during taxonomy loading and
stored in TaxonomyStructure. None are modified after construction.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

if TYPE_CHECKING:
    from bde_xbrl_editor.taxonomy.zip_cache import ArchiveSource

# ---------------------------------------------------------------------------
# QName — fundamental identifier
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class QName:
    """Qualified XML name. Identity is (namespace, local_name); prefix is display-only."""

    namespace: str
    local_name: str
    prefix: str | None = field(default=None, compare=False, hash=False)

    def __str__(self) -> str:
        if self.prefix:
            return f"{self.prefix}:{self.local_name}"
        return f"{{{self.namespace}}}{self.local_name}"

    @classmethod
    def from_clark(cls, clark: str, prefix: str | None = None) -> QName:
        """Parse a Clark-notation string ``{namespace}local_name`` into a QName."""
        if clark.startswith("{"):
            end = clark.index("}")
            return cls(namespace=clark[1:end], local_name=clark[end + 1 :], prefix=prefix)
        # No namespace (e.g., built-in XSD types without namespace)
        return cls(namespace="", local_name=clark, prefix=prefix)


# ---------------------------------------------------------------------------
# Error hierarchy
# ---------------------------------------------------------------------------


class TaxonomyLoadError(Exception):
    """Base class for all taxonomy load failures."""


@dataclass
class UnsupportedTaxonomyFormatError(TaxonomyLoadError):
    """Entry point does not appear to be a valid XBRL taxonomy."""

    entry_point: str
    reason: str

    def __str__(self) -> str:
        return (
            f"Unsupported taxonomy format at '{self.entry_point}': {self.reason}. "
            "Ensure the file is a valid XBRL 2.1 entry-point schema (.xsd)."
        )


@dataclass
class TaxonomyDiscoveryError(TaxonomyLoadError):
    """One or more DTS references could not be resolved."""

    entry_point: str
    failing_uris: list[tuple[str, str]]  # (uri, reason) pairs

    def __str__(self) -> str:
        details = "; ".join(f"'{u}': {r}" for u, r in self.failing_uris[:5])
        suffix = f" (and {len(self.failing_uris) - 5} more)" if len(self.failing_uris) > 5 else ""
        return (
            f"DTS discovery failed for '{self.entry_point}'. "
            f"Could not resolve: {details}{suffix}. "
            "Check that all referenced schema and linkbase files are present locally."
        )


@dataclass
class TaxonomyParseError(TaxonomyLoadError):
    """Structural parse error in a schema or linkbase file."""

    file_path: str
    message: str
    line: int | None = None
    column: int | None = None

    def __str__(self) -> str:
        loc = ""
        if self.line is not None:
            loc = f" at line {self.line}"
            if self.column is not None:
                loc += f", column {self.column}"
        return (
            f"Parse error in '{self.file_path}'{loc}: {self.message}. "
            "The file may be malformed or use an unsupported XBRL extension."
        )


# ---------------------------------------------------------------------------
# Concept model
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SchemaElementDefaults:
    """XSD default values for an element declaration (instance S-equal / infer-calc)."""

    value: str | None = None
    attributes: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class Concept:
    """An XBRL element declaration (concept)."""

    qname: QName
    data_type: QName
    period_type: Literal["instant", "duration"]
    balance: Literal["debit", "credit"] | None = None
    abstract: bool = False
    nillable: bool = True
    substitution_group: QName | None = None
    xml_id: str | None = None  # @id attribute from the XSD element declaration
    typed_domain_ref: str | None = None
    typed_domain_element: QName | None = None
    schema_path: str | None = None
    # True when the item type is xbrli:monetaryItemType or a restriction/extension
    # thereof (used for ISO 4217 unit validation).
    monetary_item_type: bool = False
    # Lexical values from XSD enumeration facets (e.g. QNameItemType restrictions)
    # and/or Extensible Enumerations 1.0/2.0 (expanded-name URI "ns#local" per EE2).
    enumeration_values: tuple[str, ...] = field(default_factory=tuple)
    # EE 1.0 / EE 2.0 — domain members come from definition linkbase (not XSD facets).
    enumeration_domain: QName | None = None
    enumeration_linkrole: str | None = None
    enumeration_head_usable: bool = False
    default_decimals: str | None = None
    default_precision: str | None = None
    schema_default_value: str | None = None
    # Ordered direct-to-root base types retained for Formula conceptDataType filters.
    data_type_ancestry: tuple[QName, ...] = field(default_factory=tuple)
    # Expanded QName and lexical value of non-standard attributes on the XSD declaration.
    custom_attributes: tuple[tuple[QName, str], ...] = field(default_factory=tuple)


# ---------------------------------------------------------------------------
# Label model
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Label:
    """A single label string for a concept in a specific language and role."""

    text: str
    language: str
    role: str
    source: Literal["standard", "generic"] = "standard"
    priority: int = 0


@dataclass(frozen=True)
class AssertionTextResource:
    """A label or message resource attached to a formula assertion."""

    text: str
    language: str
    role: str
    arcrole: str
    priority: int = 0
    namespaces: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class CustomFunctionStep:
    """A single XPath step in a linkbase-defined custom function implementation."""

    expression: str
    name: str | None = None
    is_output: bool = False


@dataclass(frozen=True)
class CustomFunctionDefinition:
    """A custom function declared via variable:function + cfi:implementation."""

    name: str
    namespace: str
    local_name: str
    prefix: str | None
    input_names: tuple[str, ...]
    input_types: tuple[str, ...] = field(default_factory=tuple)
    output_type: str | None = None
    steps: tuple[CustomFunctionStep, ...] = field(default_factory=tuple)
    namespaces: dict[str, str] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Linkbase models — presentation
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class PresentationArc:
    """A single arc in a presentation linkbase."""

    parent: QName
    child: QName
    order: float
    extended_link_role: str
    preferred_label: str | None = None


@dataclass
class PresentationNetwork:
    """Presentation arcs for a single extended link role."""

    extended_link_role: str
    arcs: list[PresentationArc] = field(default_factory=list)

    @property
    def roots(self) -> list[QName]:
        """Return concepts that appear as parent but never as child in this ELR."""
        children = {a.child for a in self.arcs}
        parents = {a.parent for a in self.arcs}
        return sorted(parents - children, key=str)

    def children_of(self, qname: QName) -> list[QName]:
        """Return ordered children of a concept within this ELR."""
        children = [(a.order, a.child) for a in self.arcs if a.parent == qname]
        return [c for _, c in sorted(children)]


# ---------------------------------------------------------------------------
# Linkbase models — calculation
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CalculationArc:
    """A single arc in a calculation linkbase."""

    parent: QName
    child: QName
    order: float
    weight: Decimal | float  # Exact parsed decimal; float supports legacy in-memory arcs.
    extended_link_role: str
    use: str = "optional"
    priority: int = 0
    equivalence_key: tuple = field(default_factory=tuple)


# ---------------------------------------------------------------------------
# Linkbase models — definition / dimensional
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class DefinitionArc:
    """A single arc in a definition linkbase."""

    arcrole: str
    source: QName
    target: QName
    order: float
    extended_link_role: str
    closed: bool | None = None
    context_element: Literal["segment", "scenario"] | None = None
    usable: bool | None = None
    target_role: str | None = None  # xbrldt:targetRole — points to ELR containing dim members


@dataclass(frozen=True)
class DomainMember:
    """A member in a dimension's domain hierarchy."""

    qname: QName
    parent: QName | None
    order: float
    usable: bool = True


@dataclass(frozen=True)
class DimensionModel:
    """A single dimension axis within a hypercube."""

    qname: QName
    dimension_type: Literal["explicit", "typed"]
    default_member: QName | None = None
    domain: QName | None = None
    members: tuple[DomainMember, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class HypercubeModel:
    """A dimensional hypercube definition."""

    qname: QName
    arcrole: Literal["all", "notAll"]
    closed: bool
    context_element: Literal["segment", "scenario"]
    primary_items: tuple[QName, ...]
    dimensions: tuple[QName, ...]
    extended_link_role: str
    dimension_link_role: str | None = None
    direct_primary_items: tuple[QName, ...] = field(default_factory=tuple)


# ---------------------------------------------------------------------------
# PWD Table Linkbase model
# ---------------------------------------------------------------------------


@dataclass
class BreakdownNode:
    """A node in the table's hierarchical breakdown structure."""

    node_type: Literal["rule", "aspect", "conceptRelationship", "dimensionRelationship"]
    label: str | None = None
    label_variants: tuple[tuple[str, str], ...] = field(default_factory=tuple)
    rc_code: str | None = None
    fin_code: str | None = (
        None  # http://www.bde.es/xbrl/role/fin-code label for cell-code computation
    )
    is_abstract: bool = False
    merge: bool = False
    span: int | None = None
    children: list[BreakdownNode] = field(default_factory=list)
    aspect_constraints: dict[str, Any] = field(default_factory=dict)
    # Roll-up ordering: "parent-first" (default) puts the roll-up node before its children;
    # "children-first" puts it after.  Inherited from table > breakdown > parent node.
    parent_child_order: str = "parent-first"


@dataclass(frozen=True)
class TableDefinitionPWD:
    """A complete report table defined in the PWD Table Linkbase."""

    table_id: str
    label: str
    extended_link_role: str
    x_breakdown: BreakdownNode
    y_breakdown: BreakdownNode
    label_variants: tuple[tuple[str, str], ...] = field(default_factory=tuple)
    table_code: str | None = None
    z_breakdowns: tuple[BreakdownNode, ...] = field(default_factory=tuple)

    @property
    def display_code(self) -> str:
        """Return the compact BDE identity shown in the UI."""
        parts = [part for part in (self.table_code, self.table_id) if part]
        return "  |  ".join(parts)


# ---------------------------------------------------------------------------
# Taxonomy metadata
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class TaxonomyMetadata:
    """Descriptive metadata extracted from the entry-point schema."""

    name: str
    version: str
    publisher: str
    entry_point_path: Path
    loaded_at: datetime
    declared_languages: tuple[str, ...]
    period_type: str | None = None  # e.g. "annual", "quarterly" — BDE-specific


# ---------------------------------------------------------------------------
# Formula linkbase domain types (Feature 005 — parsed during taxonomy loading)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class DimensionFilter:
    """Filter that restricts a fact variable to facts with a specific dimension value."""

    dimension_qname: QName
    member_qnames: tuple[QName, ...] = field(default_factory=tuple)
    exclude: bool = False
    member_linkrole: str | None = None
    member_arcrole: str | None = None
    member_axis: str | None = None


@dataclass(frozen=True)
class TypedDimensionFilter:
    """Filter that restricts a fact variable by typed dimension presence."""

    dimension_qname: QName
    exclude: bool = False


@dataclass(frozen=True)
class XPathFilterDefinition:
    """An XPath-expression-based filter (gf:general, pf:period test=, etc.)."""

    xpath_expr: str
    namespaces: dict[str, str] = field(default_factory=dict)
    filter_type: str = "general"
    complement: bool = False


@dataclass(frozen=True)
class BooleanFilterDefinition:
    """Recursive boolean combination of filters (bf:andFilter / bf:orFilter).

    Children may be DimensionFilter, TypedDimensionFilter, XPathFilterDefinition, or nested
    BooleanFilterDefinition instances.  When *complement* is True the result
    of the whole subtree is negated (i.e. the arc had complement="true").
    """

    filter_type: Literal["and", "or"]
    children: tuple[
        Any, ...
    ]  # DimensionFilter | TypedDimensionFilter | XPathFilterDefinition | BooleanFilterDefinition
    complement: bool = False


@dataclass(frozen=True)
class FormulaFilterResource:
    """Formula filter resource metadata retained for static analysis and later execution."""

    label: str
    namespace: str
    local_name: str
    attributes: dict[str, str] = field(default_factory=dict)
    test_xpath: str | None = None
    variable: str | None = None
    match_any: bool | None = None
    cover: bool | None = None
    complement: bool = False
    aspects: tuple[str, ...] = field(default_factory=tuple)
    qnames: tuple[QName, ...] = field(default_factory=tuple)
    qname_expressions: tuple[str, ...] = field(default_factory=tuple)
    namespaces: dict[str, str] = field(default_factory=dict)
    referenced_names: tuple[str, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class FactVariableDefinition:
    """A bound fact variable in a formula assertion."""

    variable_name: str
    bind_as_sequence: bool = False
    matches: bool = False
    nils: bool = False
    concept_filter: QName | None = None
    period_filter: Literal["instant", "duration"] | None = None
    dimension_filters: tuple[DimensionFilter, ...] = field(default_factory=tuple)
    typed_dimension_filters: tuple[TypedDimensionFilter, ...] = field(default_factory=tuple)
    unit_filter: QName | None = None
    unit_filter_exclude: bool = False
    fallback_value: str | None = None
    xpath_filters: tuple[XPathFilterDefinition, ...] = field(default_factory=tuple)
    boolean_filters: tuple[BooleanFilterDefinition, ...] = field(default_factory=tuple)
    filter_resources: tuple[FormulaFilterResource, ...] = field(default_factory=tuple)
    arc_name: str | None = None
    referenced_names: tuple[str, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class GeneralVariableDefinition:
    """A variable:generalVariable resource bound through variable-set arcs."""

    variable_name: str
    select_xpath: str = "."
    bind_as_sequence: bool = False
    fallback_value: str | None = None
    arc_name: str | None = None
    namespaces: dict[str, str] = field(default_factory=dict)
    referenced_names: tuple[str, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class ParameterDefinition:
    """A variable:parameter resource (global or local)."""

    parameter_name: str
    resource_name: str | None = None
    select_xpath: str | None = None
    as_type: str | None = None
    required: bool = False
    arc_name: str | None = None
    scope: Literal["global", "local"] = "global"
    namespaces: dict[str, str] = field(default_factory=dict)
    referenced_names: tuple[str, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class PreconditionDefinition:
    """A variable:precondition resource attached to a variable set."""

    precondition_id: str
    test_xpath: str
    namespaces: dict[str, str] = field(default_factory=dict)
    referenced_names: tuple[str, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class FormulaArc:
    """Formula linkbase relationship metadata used for effective graph resolution."""

    from_label: str
    to_label: str
    arcrole: str
    name: str | None = None
    order: float | None = None
    priority: int | None = None
    use: str = "optional"
    namespaces: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class FormulaCustomRelationship:
    """A non-standard relationship used by Formula relationship functions."""

    from_fragment: str
    to_fragment: str
    link_role: str
    arcrole: str
    attributes: Mapping[QName, str] = field(default_factory=dict)


@dataclass(frozen=True)
class FormulaAssertion:
    """Base for all formula assertion types."""

    assertion_id: str
    label: str | None
    severity: Any  # ValidationSeverity — late-bound to avoid circular import
    abstract: bool
    variables: tuple[FactVariableDefinition, ...]
    aspect_model: str | None = None
    implicit_filtering: bool = True
    general_variables: tuple[GeneralVariableDefinition, ...] = field(default_factory=tuple)
    parameters: tuple[ParameterDefinition, ...] = field(default_factory=tuple)
    preconditions: tuple[PreconditionDefinition, ...] = field(default_factory=tuple)
    precondition_xpath: str | None = None
    variable_arcs: tuple[FormulaArc, ...] = field(default_factory=tuple)
    parameter_arcs: tuple[FormulaArc, ...] = field(default_factory=tuple)
    precondition_arcs: tuple[FormulaArc, ...] = field(default_factory=tuple)
    variable_set_filters: tuple[FormulaFilterResource, ...] = field(default_factory=tuple)
    referenced_names: tuple[str, ...] = field(default_factory=tuple)
    table_id: str | None = None
    table_label: str | None = None
    label_resources: tuple[AssertionTextResource, ...] = field(default_factory=tuple)
    message_resources: tuple[AssertionTextResource, ...] = field(default_factory=tuple)
    namespaces: dict[str, str] = field(default_factory=dict)
    typed_dimension_equality_tests: tuple[str, ...] = field(default_factory=tuple)
    custom_relationships: tuple[FormulaCustomRelationship, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class ValueAssertionDefinition(FormulaAssertion):
    """formula:valueAssertion — @test XPath must be true for each binding."""

    test_xpath: str = ""


@dataclass(frozen=True)
class ExistenceAssertionDefinition(FormulaAssertion):
    """formula:existenceAssertion — at least one binding must have a non-empty fact set."""

    test_xpath: str | None = None


@dataclass(frozen=True)
class ConsistencyAssertionDefinition(FormulaAssertion):
    """formula:consistencyAssertion — formula result must match fact value within radius."""

    formula_xpath: str = ""
    formula_ids: tuple[str, ...] = field(default_factory=tuple)
    strict: bool = False
    absolute_radius: Decimal | None = None
    relative_radius: Decimal | None = None
    absolute_radius_xpath: str | None = None
    relative_radius_xpath: str | None = None


@dataclass(frozen=True)
class FormulaAspectRule:
    """Static output-aspect rule on a Formula 1.0 formula resource."""

    aspect: str
    source: str | None = None
    qname: QName | None = None
    dimension: QName | None = None
    has_child_rules: bool = False
    has_scheme: bool = False
    has_value: bool = False
    period_kind: Literal["instant", "duration", "forever"] | None = None
    inherited_source: str | None = None
    # Keep the detached rule subtree so the output processor can evaluate
    # expression-bearing child rules (qnameExpression, instant, multiplyBy,
    # typed-dimension XPath, OCC fragments, ...).  The summary fields above
    # remain useful to static validation and indexing.
    raw_xml: bytes | None = None
    namespaces: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class FormulaOutputDefinition:
    """formula:formula output-producing resource parsed from a formula linkbase."""

    formula_id: str
    label: str | None
    value_xpath: str
    source: str | None
    aspect_model: str | None
    implicit_filtering: bool
    variables: tuple[FactVariableDefinition, ...] = field(default_factory=tuple)
    general_variables: tuple[GeneralVariableDefinition, ...] = field(default_factory=tuple)
    parameters: tuple[ParameterDefinition, ...] = field(default_factory=tuple)
    preconditions: tuple[PreconditionDefinition, ...] = field(default_factory=tuple)
    aspect_rules: tuple[FormulaAspectRule, ...] = field(default_factory=tuple)
    variable_arcs: tuple[FormulaArc, ...] = field(default_factory=tuple)
    parameter_arcs: tuple[FormulaArc, ...] = field(default_factory=tuple)
    precondition_arcs: tuple[FormulaArc, ...] = field(default_factory=tuple)
    variable_set_filters: tuple[FormulaFilterResource, ...] = field(default_factory=tuple)
    referenced_names: tuple[str, ...] = field(default_factory=tuple)
    namespaces: dict[str, str] = field(default_factory=dict)
    source_path: str | None = None
    xpath_base_uri: str | None = None
    decimals_xpath: str | None = None
    precision_xpath: str | None = None


@dataclass(frozen=True)
class FormulaAssertionSet:
    """Complete set of formula assertions parsed from a formula linkbase."""

    assertions: tuple[FormulaAssertion, ...] = field(default_factory=tuple)
    output_formulas: tuple[FormulaOutputDefinition, ...] = field(default_factory=tuple)
    global_parameters: tuple[ParameterDefinition, ...] = field(default_factory=tuple)
    abstract_count: int = 0


# ---------------------------------------------------------------------------
# TaxonomyStructure — the complete immutable taxonomy
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class DeferredFormulaPlan:
    """Inputs for the same formula parse after the workspace has opened."""

    formula_paths: tuple[Path, ...]
    message_paths: tuple[Path, ...]
    namespace_map: dict[str, str]
    declared_languages: tuple[str, ...]


@dataclass(frozen=True)
class TaxonomyStructure:
    """Complete, immutable in-memory representation of a loaded XBRL taxonomy."""

    metadata: TaxonomyMetadata
    concepts: Mapping[QName, Concept]
    labels: Any  # LabelResolver — imported at runtime to avoid circular import
    presentation: Mapping[str, PresentationNetwork]
    calculation: Mapping[str, Sequence[CalculationArc]]
    definition: Mapping[str, Sequence[DefinitionArc]]
    hypercubes: Sequence[HypercubeModel]
    dimensions: Mapping[QName, DimensionModel]
    tables: Sequence[TableDefinitionPWD]
    formula_linkbase_path: Path | None = None
    formula_assertion_set: FormulaAssertionSet = field(default_factory=FormulaAssertionSet)
    custom_functions: tuple[CustomFunctionDefinition, ...] = field(default_factory=tuple)
    # Files discovered during DTS traversal (populated by TaxonomyLoader)
    schema_files: tuple[Path, ...] = field(default_factory=tuple)
    linkbase_files: tuple[Path, ...] = field(default_factory=tuple)
    # Raw schema substitution-group declarations collected during taxonomy load.
    # Validation can reuse this instead of reparsing schema XML.
    schema_substitution_groups: Mapping[QName, QName] = field(default_factory=dict)
    element_defaults: Mapping[QName, SchemaElementDefaults] = field(default_factory=dict)
    # Supplementary instance discovery roots; not part of the primary schema DTS.
    # Keep provenance when replacing/hydrating structures so warm opens remain isolated.
    instance_dts_roots: tuple[Path, ...] = field(default_factory=tuple)
    deferred_formula_plan: DeferredFormulaPlan | None = None

    # Runtime-only sources for linkbase XML omitted on interactive snapshot hits.
    deferred_linkbases: Mapping[Path, ArchiveSource] = field(default_factory=dict, repr=False, compare=False)

    def get_table(self, table_id: str) -> TableDefinitionPWD | None:
        """Return the table with the given ID, or None if not found."""
        for t in self.tables:
            if t.table_id == table_id:
                return t
        return None


# ---------------------------------------------------------------------------
# Cache entry
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class TaxonomyCacheEntry:
    """A cache slot holding a parsed TaxonomyStructure."""

    entry_point_key: str
    structure: TaxonomyStructure
    cached_at: datetime
    source_path: Path
