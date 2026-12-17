"""Unit tests for taxonomy loader helper behavior."""

from __future__ import annotations

from pathlib import Path, PurePosixPath, PureWindowsPath

import pytest

from bde_xbrl_editor.taxonomy import LoaderSettings, TaxonomyCache
from bde_xbrl_editor.taxonomy import loader as loader_module
from bde_xbrl_editor.taxonomy.linkbases.formula import (
    linkbase_contains_formula_assertions,
    parse_assertion_table_mappings,
    parse_formula_linkbase,
    parse_formula_linkbase_bundle,
)
from bde_xbrl_editor.taxonomy.linkbases.presentation import PresentationLinkbaseParseResult
from bde_xbrl_editor.taxonomy.loader import (
    TaxonomyLoader,
    _build_group_table_order,
    _classify_linkbases,
    _discover_custom_function_linkbases,
    _find_companion_tab_presentation_linkbases,
    _infer_local_catalog_from_cache,
    _preferred_group_table_results,
    _run_path_jobs,
    _schema_parse_workers,
    _sniff_linkbase_type,
)
from bde_xbrl_editor.taxonomy.models import QName, TaxonomyParseError


def test_sniff_linkbase_calculation_stem_does_not_use_formula_bucket() -> None:
    """Filename heuristics no longer expose a ``formula`` bucket — only structural detection."""
    assert _sniff_linkbase_type(Path("/dts/my-formula-calculation.xml")) == "calc"


def test_sniff_linkbase_pre_stem_is_treated_as_presentation() -> None:
    assert _sniff_linkbase_type(Path("/dts/tab-pre.xml")) == "pres"
    assert _sniff_linkbase_type(Path("/dts/mod-pre.xml")) == "pres"


def test_linkbase_contains_formula_assertions_detects_validation_assertion_set(
    tmp_path: Path,
) -> None:
    """Generic linkbase with ``validation:assertionSet`` (XBRL Formula / Validation packaging)."""
    lb = tmp_path / "arbitrary-name.xml"
    lb.write_text(
        """<?xml version="1.0" encoding="UTF-8"?>
<link:linkbase xmlns:link="http://www.xbrl.org/2003/linkbase"
  xmlns:gen="http://xbrl.org/2008/generic"
  xmlns:validation="http://xbrl.org/2008/validation"
  xmlns:xlink="http://www.w3.org/1999/xlink">
  <gen:link xlink:type="extended" xlink:role="http://www.xbrl.org/2008/role/link">
    <validation:assertionSet xlink:type="resource" xlink:label="aset" id="set1"/>
  </gen:link>
</link:linkbase>
""",
        encoding="utf-8",
    )
    assert linkbase_contains_formula_assertions(lb) is True


def test_linkbase_contains_formula_assertions_detects_assertion_sets_2_0_pwd(
    tmp_path: Path,
) -> None:
    """Assertion Sets 2.0 PWD — Table 1 ``as`` namespace (assertionSet resource)."""
    lb = tmp_path / "assertion-sets-packaging.xml"
    lb.write_text(
        """<?xml version="1.0" encoding="UTF-8"?>
<link:linkbase xmlns:link="http://www.xbrl.org/2003/linkbase"
  xmlns:gen="http://xbrl.org/2008/generic"
  xmlns:as="http://xbrl.org/PWD/2017-05-04/assertion-sets-2.0"
  xmlns:xlink="http://www.w3.org/1999/xlink">
  <gen:link xlink:type="extended" xlink:role="http://www.xbrl.org/2008/role/link">
    <as:assertionSet name="eg:Example" xlink:type="resource" xlink:label="s1"/>
  </gen:link>
</link:linkbase>
""",
        encoding="utf-8",
    )
    assert linkbase_contains_formula_assertions(lb) is True


def test_linkbase_contains_formula_assertions_finds_assertion_after_many_nodes(
    tmp_path: Path,
) -> None:
    """Tag-filtered iterparse must not miss assertions buried after many other elements."""
    lb = tmp_path / "heavy-preamble.xml"
    locs = "\n".join(f'  <link:loc xlink:type="locator" xlink:href="x.xsd#c{i}" xlink:label="l{i}"/>' for i in range(4000))
    lb.write_text(
        f'''<?xml version="1.0" encoding="UTF-8"?>
<link:linkbase xmlns:link="http://www.xbrl.org/2003/linkbase"
  xmlns:gen="http://xbrl.org/2008/generic"
  xmlns:va="http://xbrl.org/2008/assertion/value"
  xmlns:xlink="http://www.w3.org/1999/xlink">
  <gen:link xlink:type="extended" xlink:role="http://www.xbrl.org/2008/role/link">
{locs}
    <va:valueAssertion xlink:type="resource" xlink:label="a1" id="a1" test="true()"/>
  </gen:link>
</link:linkbase>
''',
        encoding="utf-8",
    )
    assert linkbase_contains_formula_assertions(lb) is True


def test_discover_custom_function_linkbases_includes_function_only_files(
    tmp_path: Path,
) -> None:
    assertion_linkbase = tmp_path / "vr-rule.xml"
    function_linkbase = tmp_path / "func" / "interval-arithmetics.xml"
    function_linkbase.parent.mkdir()
    assertion_linkbase.write_text(
        """<?xml version="1.0" encoding="UTF-8"?>
<link:linkbase xmlns:link="http://www.xbrl.org/2003/linkbase"
  xmlns:gen="http://xbrl.org/2008/generic"
  xmlns:va="http://xbrl.org/2008/assertion/value"
  xmlns:xlink="http://www.w3.org/1999/xlink">
  <gen:link xlink:type="extended" xlink:role="http://www.xbrl.org/2008/role/link">
    <va:valueAssertion xlink:type="resource" xlink:label="a1" id="a1" test="true()"/>
  </gen:link>
</link:linkbase>
""",
        encoding="utf-8",
    )
    function_linkbase.write_text(
        """<?xml version="1.0" encoding="UTF-8"?>
<link:linkbase xmlns:link="http://www.xbrl.org/2003/linkbase"
  xmlns:gen="http://xbrl.org/2008/generic"
  xmlns:variable="http://xbrl.org/2008/variable"
  xmlns:iaf="http://www.eurofiling.info/xbrl/func/interval-arithmetics"
  xmlns:xlink="http://www.w3.org/1999/xlink">
  <gen:link xlink:type="extended" xlink:role="http://www.xbrl.org/2003/role/link">
    <variable:function xlink:type="resource" xlink:label="subtract"
      name="iaf:numeric-subtract" output="item()">
      <variable:input type="item()"/>
      <variable:input type="item()"/>
    </variable:function>
  </gen:link>
</link:linkbase>
""",
        encoding="utf-8",
    )

    assert _discover_custom_function_linkbases(
        [assertion_linkbase, function_linkbase],
        [assertion_linkbase],
    ) == [function_linkbase]


@pytest.mark.parametrize("path_type", [PureWindowsPath, PurePosixPath])
def test_large_dts_finds_function_only_linkbase_on_both_path_flavors(
    path_type, monkeypatch: pytest.MonkeyPatch,
) -> None:
    margin = path_type("cache", "www.eurofiling.info", "eu", "fr", "xbrl", "func", "custom-margin.xml")
    unrelated = path_type("cache", "tab", "table.xml")
    monkeypatch.setattr(loader_module, "_LARGE_LINKBASE_SEQUENTIAL_THRESHOLD", 1)
    monkeypatch.setattr(loader_module, "linkbase_contains_custom_functions", lambda p: p == margin)

    assert _discover_custom_function_linkbases([unrelated, margin]) == [margin]


@pytest.mark.parametrize("path_type", [PureWindowsPath, PurePosixPath])
def test_large_dts_keeps_validation_directory_linkbases_on_both_path_flavors(
    path_type, monkeypatch: pytest.MonkeyPatch,
) -> None:
    assertion_set = path_type("cache", "val", "aset-main.xml")
    unrelated = path_type("cache", "tab", "table-pre.xml")
    monkeypatch.setattr(loader_module, "_LARGE_LINKBASE_SEQUENTIAL_THRESHOLD", 1)
    monkeypatch.setattr(loader_module, "linkbase_contains_formula_assertions", lambda p: False)
    monkeypatch.setattr(
        loader_module, "_include_formula_locator_targets",
        lambda paths, candidates, catalog: paths,
    )

    assert loader_module._discover_formula_linkbases([unrelated, assertion_set]) == [assertion_set]


def test_loader_skips_eager_formula_parse_for_large_formula_sets(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entry = tmp_path / "entry.xsd"
    formula_a = tmp_path / "formula-a.xml"
    formula_b = tmp_path / "formula-b.xml"
    entry.write_text(
        """<?xml version="1.0" encoding="UTF-8"?>
<xs:schema xmlns:xs="http://www.w3.org/2001/XMLSchema"
           xmlns:xbrli="http://www.xbrl.org/2003/instance"
           xmlns:link="http://www.xbrl.org/2003/linkbase"
           xmlns:xlink="http://www.w3.org/1999/xlink"
           targetNamespace="http://example.com/taxonomy"
           elementFormDefault="qualified">
  <xs:annotation>
    <xs:appinfo>
      <link:linkbaseRef xlink:type="simple" xlink:href="formula-a.xml"/>
      <link:linkbaseRef xlink:type="simple" xlink:href="formula-b.xml"/>
    </xs:appinfo>
  </xs:annotation>
  <xs:element name="Amount" id="ex_Amount" substitutionGroup="xbrli:item"
              type="xbrli:stringItemType" xbrli:periodType="duration"/>
</xs:schema>
""",
        encoding="utf-8",
    )
    for path, assertion_id in ((formula_a, "a1"), (formula_b, "a2")):
        path.write_text(
            f"""<?xml version="1.0" encoding="UTF-8"?>
<link:linkbase xmlns:link="http://www.xbrl.org/2003/linkbase"
  xmlns:gen="http://xbrl.org/2008/generic"
  xmlns:va="http://xbrl.org/2008/assertion/value"
  xmlns:xlink="http://www.w3.org/1999/xlink">
  <gen:link xlink:type="extended" xlink:role="http://www.xbrl.org/2008/role/link">
    <va:valueAssertion xlink:type="resource" xlink:label="{assertion_id}"
                       id="{assertion_id}" test="true()"/>
  </gen:link>
</link:linkbase>
""",
            encoding="utf-8",
        )

    def fail_parse_bundle(_paths):
        raise AssertionError("large formula sets must not be eagerly parsed")

    monkeypatch.setattr(loader_module, "_SKIP_EAGER_FORMULA_PARSE_THRESHOLD", 1)
    monkeypatch.setattr(loader_module, "parse_formula_linkbase_bundle", fail_parse_bundle)

    progress_messages: list[str] = []
    taxonomy = TaxonomyLoader(
        cache=TaxonomyCache(),
        settings=LoaderSettings(allow_network=False),
    ).load(
        entry,
        progress_callback=lambda msg, _current, _total: progress_messages.append(msg),
    )

    assert len(taxonomy.concepts) == 1
    assert taxonomy.formula_assertion_set.assertions == ()
    assert any("Skipping eager formula assertion parse" in msg for msg in progress_messages)


def test_loader_hydrates_deferred_formula_assertions_in_chunks(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entry = tmp_path / "entry.xsd"
    formula_a = tmp_path / "formula-a.xml"
    formula_b = tmp_path / "formula-b.xml"
    entry.write_text(
        """<?xml version="1.0" encoding="UTF-8"?>
<xs:schema xmlns:xs="http://www.w3.org/2001/XMLSchema"
           xmlns:xbrli="http://www.xbrl.org/2003/instance"
           xmlns:link="http://www.xbrl.org/2003/linkbase"
           xmlns:xlink="http://www.w3.org/1999/xlink"
           targetNamespace="http://example.com/taxonomy"
           elementFormDefault="qualified">
  <xs:annotation>
    <xs:appinfo>
      <link:linkbaseRef xlink:type="simple" xlink:href="formula-a.xml"/>
      <link:linkbaseRef xlink:type="simple" xlink:href="formula-b.xml"/>
    </xs:appinfo>
  </xs:annotation>
  <xs:element name="Amount" id="ex_Amount" substitutionGroup="xbrli:item"
              type="xbrli:stringItemType" xbrli:periodType="duration"/>
</xs:schema>
""",
        encoding="utf-8",
    )
    for path, assertion_id in ((formula_a, "a1"), (formula_b, "a2")):
        path.write_text(
            f"""<?xml version="1.0" encoding="UTF-8"?>
<link:linkbase xmlns:link="http://www.xbrl.org/2003/linkbase"
  xmlns:gen="http://xbrl.org/2008/generic"
  xmlns:va="http://xbrl.org/2008/assertion/value"
  xmlns:xlink="http://www.w3.org/1999/xlink">
  <gen:link xlink:type="extended" xlink:role="http://www.xbrl.org/2008/role/link">
    <va:valueAssertion xlink:type="resource" xlink:label="{assertion_id}"
                       id="{assertion_id}" test="true()"/>
  </gen:link>
</link:linkbase>
""",
            encoding="utf-8",
        )

    monkeypatch.setattr(loader_module, "_SKIP_EAGER_FORMULA_PARSE_THRESHOLD", 1)
    loader = TaxonomyLoader(cache=TaxonomyCache(), settings=LoaderSettings(allow_network=False))
    taxonomy = loader.load(entry)

    progress_messages: list[str] = []
    chunks: list[int] = []
    hydrated = loader.hydrate_deferred_formula_assertions(
        taxonomy,
        progress_callback=lambda msg, _current, _total: progress_messages.append(msg),
        chunk_callback=lambda assertion_set: chunks.append(len(assertion_set.assertions)),
    )

    assert taxonomy.formula_assertion_set.assertions == ()
    assert [a.assertion_id for a in hydrated.formula_assertion_set.assertions] == ["a1", "a2"]
    assert chunks[-1] == 2
    assert any("Loaded 2 validation assertion" in msg for msg in progress_messages)


def test_parse_value_assertion_uses_xlink_label_when_id_absent(tmp_path: Path) -> None:
    lb = tmp_path / "label-only-assertion.xml"
    lb.write_text(
        """<?xml version="1.0" encoding="UTF-8"?>
<link:linkbase xmlns:link="http://www.xbrl.org/2003/linkbase"
  xmlns:gen="http://xbrl.org/2008/generic"
  xmlns:va="http://xbrl.org/2008/assertion/value"
  xmlns:xlink="http://www.w3.org/1999/xlink">
  <gen:link xlink:type="extended" xlink:role="http://www.xbrl.org/2008/role/link">
    <va:valueAssertion xlink:type="resource" xlink:label="rule-A" test="true()"/>
  </gen:link>
</link:linkbase>
""",
        encoding="utf-8",
    )
    fas = parse_formula_linkbase(lb)
    assert len(fas.assertions) == 1
    assert fas.assertions[0].assertion_id == "rule-A"


def test_parse_value_assertion_keeps_variable_set_concept_and_typed_dimension_filters(
    tmp_path: Path,
) -> None:
    lb = tmp_path / "bde-open-row-rule.xml"
    lb.write_text(
        """<?xml version="1.0" encoding="UTF-8"?>
<link:linkbase xmlns:link="http://www.xbrl.org/2003/linkbase"
  xmlns:gen="http://xbrl.org/2008/generic"
  xmlns:va="http://xbrl.org/2008/assertion/value"
  xmlns:cf="http://xbrl.org/2008/filter/concept"
  xmlns:df="http://xbrl.org/2008/filter/dimension"
  xmlns:variable="http://xbrl.org/2008/variable"
  xmlns:xlink="http://www.w3.org/1999/xlink"
  xmlns:met="http://example.com/met"
  xmlns:dim="http://example.com/dim">
  <gen:link xlink:type="extended" xlink:role="http://www.xbrl.org/2003/role/link">
    <va:valueAssertion xlink:type="resource" xlink:label="es_b0299" id="es_b0299" test="$a != xs:QName('dom:bad')"/>
    <cf:conceptName xlink:type="resource" xlink:label="es_b0299.metric">
      <cf:concept>
        <cf:qname>met:qBVQ</cf:qname>
      </cf:concept>
    </cf:conceptName>
    <variable:variableSetFilterArc xlink:type="arc"
      xlink:arcrole="http://xbrl.org/arcrole/2008/variable-set-filter"
      xlink:from="es_b0299" xlink:to="es_b0299.metric"/>
    <variable:factVariable xlink:type="resource" xlink:label="es_b0299.a"/>
    <df:typedDimension xlink:type="resource" xlink:label="es_b0299.a.typed">
      <df:dimension>
        <df:qname>dim:qLIN</df:qname>
      </df:dimension>
    </df:typedDimension>
    <variable:variableFilterArc xlink:type="arc"
      xlink:arcrole="http://xbrl.org/arcrole/2008/variable-filter"
      xlink:from="es_b0299.a" xlink:to="es_b0299.a.typed"/>
    <variable:variableArc xlink:type="arc"
      xlink:arcrole="http://xbrl.org/arcrole/2008/variable-set"
      xlink:from="es_b0299" xlink:to="es_b0299.a" name="a"/>
  </gen:link>
</link:linkbase>
""",
        encoding="utf-8",
    )

    fas = parse_formula_linkbase(lb)

    assertion = fas.assertions[0]
    variable = assertion.variables[0]
    assert variable.concept_filter is not None
    assert variable.concept_filter.local_name == "qBVQ"
    assert len(variable.typed_dimension_filters) == 1
    assert variable.typed_dimension_filters[0].dimension_qname.local_name == "qLIN"


def test_parse_formula_linkbase_resolves_taxonomy_namespace_prefixes(
    tmp_path: Path,
) -> None:
    lb = tmp_path / "formula-prefix-fallback.xml"
    lb.write_text(
        """<?xml version="1.0" encoding="UTF-8"?>
<link:linkbase xmlns:link="http://www.xbrl.org/2003/linkbase"
  xmlns:gen="http://xbrl.org/2008/generic"
  xmlns:va="http://xbrl.org/2008/assertion/value"
  xmlns:df="http://xbrl.org/2008/filter/dimension"
  xmlns:variable="http://xbrl.org/2008/variable"
  xmlns:xlink="http://www.w3.org/1999/xlink">
  <gen:link xlink:type="extended" xlink:role="http://www.xbrl.org/2003/role/link">
    <va:valueAssertion xlink:type="resource" xlink:label="a1" id="a1" test="$a"/>
    <variable:factVariable xlink:type="resource" xlink:label="varA"/>
    <df:explicitDimension xlink:type="resource" xlink:label="axisFilter">
      <df:dimension><df:qname>dim:Axis</df:qname></df:dimension>
      <df:member><df:qname>dom:Member</df:qname></df:member>
    </df:explicitDimension>
    <variable:variableFilterArc xlink:type="arc"
      xlink:arcrole="http://xbrl.org/arcrole/2008/variable-filter"
      xlink:from="varA" xlink:to="axisFilter"/>
    <variable:variableArc xlink:type="arc"
      xlink:arcrole="http://xbrl.org/arcrole/2008/variable-set"
      xlink:from="a1" xlink:to="varA" name="a"/>
  </gen:link>
</link:linkbase>
""",
        encoding="utf-8",
    )

    fas = parse_formula_linkbase(
        lb,
        namespace_map={
            "dim": "http://example.com/dim",
            "dom": "http://example.com/dom",
        },
    )

    dimension_filter = fas.assertions[0].variables[0].dimension_filters[0]
    assert dimension_filter.dimension_qname == QName("http://example.com/dim", "Axis")
    assert dimension_filter.member_qnames == (QName("http://example.com/dom", "Member"),)


def test_parse_variable_set_resources_includes_general_variable_parameter_and_precondition(
    tmp_path: Path,
) -> None:
    lb = tmp_path / "variable-set-resources.xml"
    lb.write_text(
        """<?xml version="1.0" encoding="UTF-8"?>
<link:linkbase xmlns:link="http://www.xbrl.org/2003/linkbase"
  xmlns:gen="http://xbrl.org/2008/generic"
  xmlns:va="http://xbrl.org/2008/assertion/value"
  xmlns:variable="http://xbrl.org/2008/variable"
  xmlns:xlink="http://www.w3.org/1999/xlink">
  <gen:link xlink:type="extended" xlink:role="http://www.xbrl.org/2003/role/link">
    <va:valueAssertion xlink:type="resource" xlink:label="a1" id="a1" test="$g gt $threshold"/>
    <variable:generalVariable xlink:type="resource" xlink:label="gvar" select="$threshold + 1" fallbackValue="0"/>
    <variable:parameter xlink:type="resource" xlink:label="thresholdParam" name="threshold" select="10" as="xs:decimal"/>
    <variable:precondition xlink:type="resource" xlink:label="pre1" test="$threshold gt 0"/>
    <variable:variableArc xlink:type="arc" xlink:from="a1" xlink:to="gvar" name="g" order="2" priority="3"/>
    <variable:parameterArc xlink:type="arc" xlink:from="a1" xlink:to="thresholdParam" name="threshold"/>
    <variable:preconditionArc xlink:type="arc"
      xlink:arcrole="http://xbrl.org/arcrole/2008/variable-set-precondition"
      xlink:from="a1" xlink:to="pre1"/>
  </gen:link>
</link:linkbase>
""",
        encoding="utf-8",
    )

    fas = parse_formula_linkbase(lb)
    assert len(fas.assertions) == 1
    assertion = fas.assertions[0]
    assert len(assertion.general_variables) == 1
    assert assertion.general_variables[0].variable_name == "g"
    assert assertion.general_variables[0].select_xpath == "$threshold + 1"
    assert "threshold" in assertion.general_variables[0].referenced_names
    assert len(assertion.parameters) == 1
    assert assertion.parameters[0].parameter_name == "threshold"
    assert assertion.parameters[0].scope == "local"
    assert len(assertion.preconditions) == 1
    assert assertion.precondition_xpath == "$threshold gt 0"
    assert assertion.preconditions[0].test_xpath == "$threshold gt 0"
    assert assertion.referenced_names == ("g", "threshold")
    assert len(assertion.variable_arcs) == 1
    assert assertion.variable_arcs[0].order == 2.0
    assert assertion.variable_arcs[0].priority == 3
    assert len(assertion.parameter_arcs) == 1
    assert len(assertion.precondition_arcs) == 1


def test_parse_variable_set_graph_preserves_extended_filter_resources(tmp_path: Path) -> None:
    lb = tmp_path / "extended-filter-resources.xml"
    lb.write_text(
        """<?xml version="1.0" encoding="UTF-8"?>
<link:linkbase xmlns:link="http://www.xbrl.org/2003/linkbase"
  xmlns:gen="http://xbrl.org/2008/generic"
  xmlns:va="http://xbrl.org/2008/assertion/value"
  xmlns:variable="http://xbrl.org/2008/variable"
  xmlns:uf="http://xbrl.org/2008/filter/unit"
  xmlns:mf="http://xbrl.org/2008/filter/match"
  xmlns:tf="http://xbrl.org/2008/filter/tuple"
  xmlns:acf="http://xbrl.org/2010/filter/aspect-cover"
  xmlns:crf="http://xbrl.org/2010/filter/concept-relation"
  xmlns:xlink="http://www.w3.org/1999/xlink"
  xmlns:eg="http://example.com/eg"
  xmlns:v="http://example.com/vars">
  <gen:link xlink:type="extended" xlink:role="http://www.xbrl.org/2003/role/link">
    <va:valueAssertion xlink:type="resource" xlink:label="a1" id="a1" test="$a gt 0"/>
    <variable:factVariable xlink:type="resource" xlink:label="fv1"/>
    <uf:generalMeasures xlink:type="resource" xlink:label="unitFilter" test="$a/unitRef"/>
    <mf:matchUnit xlink:type="resource" xlink:label="matchUnit" variable="v:other" matchAny="true"/>
    <tf:parentFilter xlink:type="resource" xlink:label="parentFilter" variable="v:parent"/>
    <acf:aspectCover xlink:type="resource" xlink:label="coverFilter">
      <acf:aspect>unit</acf:aspect>
      <acf:dimension><acf:qname>eg:Dimension</acf:qname></acf:dimension>
    </acf:aspectCover>
    <crf:conceptRelation xlink:type="resource" xlink:label="relationFilter"
      variable="v:source" axis="child">
      <crf:qnameExpression>$conceptName</crf:qnameExpression>
    </crf:conceptRelation>
    <variable:variableFilterArc xlink:type="arc" xlink:from="fv1" xlink:to="unitFilter"/>
    <variable:variableFilterArc xlink:type="arc" xlink:from="fv1" xlink:to="matchUnit"/>
    <variable:variableFilterArc xlink:type="arc" xlink:from="fv1" xlink:to="parentFilter"/>
    <variable:variableSetFilterArc xlink:type="arc" xlink:from="a1" xlink:to="coverFilter"/>
    <variable:variableSetFilterArc xlink:type="arc" xlink:from="a1" xlink:to="relationFilter"/>
    <variable:variableArc xlink:type="arc" xlink:from="a1" xlink:to="fv1" name="a"/>
  </gen:link>
</link:linkbase>
""",
        encoding="utf-8",
    )

    fas = parse_formula_linkbase(lb)
    assertion = fas.assertions[0]
    variable = assertion.variables[0]

    assert {resource.local_name for resource in variable.filter_resources} == {
        "generalMeasures",
        "matchUnit",
        "parentFilter",
    }
    match_filter = next(
        resource for resource in variable.filter_resources if resource.local_name == "matchUnit"
    )
    assert match_filter.variable == "v:other"
    assert match_filter.match_any is True
    unit_filter = next(
        resource
        for resource in variable.filter_resources
        if resource.local_name == "generalMeasures"
    )
    assert "a" in unit_filter.referenced_names
    assert {resource.local_name for resource in assertion.variable_set_filters} == {
        "aspectCover",
        "conceptRelation",
    }
    cover_filter = next(
        resource
        for resource in assertion.variable_set_filters
        if resource.local_name == "aspectCover"
    )
    assert cover_filter.aspects == ("unit",)
    assert cover_filter.qnames[0].local_name == "Dimension"
    relation_filter = next(
        resource
        for resource in assertion.variable_set_filters
        if resource.local_name == "conceptRelation"
    )
    assert "conceptName" in relation_filter.referenced_names


def test_parse_variable_set_graph_resolves_locator_labels_to_resource_ids(
    tmp_path: Path,
) -> None:
    lb = tmp_path / "locator-backed-formula.xml"
    lb.write_text(
        """<?xml version="1.0" encoding="UTF-8"?>
<link:linkbase xmlns:link="http://www.xbrl.org/2003/linkbase"
  xmlns:gen="http://xbrl.org/2008/generic"
  xmlns:formula="http://xbrl.org/2008/formula"
  xmlns:variable="http://xbrl.org/2008/variable"
  xmlns:cf="http://xbrl.org/2008/filter/concept"
  xmlns:xlink="http://www.w3.org/1999/xlink"
  xmlns:eg="http://example.com/eg">
  <gen:link xlink:type="extended" xlink:role="http://www.xbrl.org/2003/role/link">
    <formula:formula xlink:type="resource" xlink:label="dummyFormula"
      id="formulaInnerPlanetId" value="concat('hello ', $c1i)"/>
    <variable:factVariable xlink:type="resource" xlink:label="dummyFact" id="factvarId"/>
    <cf:conceptName xlink:type="resource" xlink:label="dummyFilter" id="namefilterId">
      <cf:concept><cf:qname>eg:c1</cf:qname></cf:concept>
    </cf:conceptName>
    <variable:precondition xlink:type="resource" xlink:label="dummyPrecondition"
      id="preconditionIdI" test="$c1i eq 'venus'"/>

    <link:loc xlink:type="locator" xlink:href="locator-backed-formula.xml#formulaInnerPlanetId"
      xlink:label="formulaInnerPlanet"/>
    <link:loc xlink:type="locator" xlink:href="locator-backed-formula.xml#factvarId"
      xlink:label="factvar1"/>
    <link:loc xlink:type="locator" xlink:href="locator-backed-formula.xml#namefilterId"
      xlink:label="namefilter1"/>
    <link:loc xlink:type="locator" xlink:href="locator-backed-formula.xml#preconditionIdI"
      xlink:label="preconditionI"/>

    <variable:variableArc xlink:type="arc" xlink:from="formulaInnerPlanet"
      xlink:to="factvar1" name="c1i"/>
    <variable:variableFilterArc xlink:type="arc" xlink:from="factvar1"
      xlink:to="namefilter1"/>
    <variable:preconditionArc xlink:type="arc" xlink:from="formulaInnerPlanet"
      xlink:to="preconditionI"/>
  </gen:link>
</link:linkbase>
""",
        encoding="utf-8",
    )

    fas = parse_formula_linkbase(lb)
    formula = fas.output_formulas[0]

    assert formula.formula_id == "formulaInnerPlanetId"
    assert [variable.variable_name for variable in formula.variables] == ["c1i"]
    assert formula.variables[0].concept_filter is not None
    assert formula.variables[0].concept_filter.local_name == "c1"
    assert [precondition.test_xpath for precondition in formula.preconditions] == [
        "$c1i eq 'venus'"
    ]
    assert "c1i" in formula.referenced_names


def test_parse_formula_linkbase_bundle_resolves_relationships_across_files(
    tmp_path: Path,
) -> None:
    resources = tmp_path / "resources.xml"
    resources.write_text(
        """<?xml version="1.0" encoding="UTF-8"?>
<link:linkbase xmlns:link="http://www.xbrl.org/2003/linkbase"
  xmlns:gen="http://xbrl.org/2008/generic"
  xmlns:formula="http://xbrl.org/2008/formula"
  xmlns:variable="http://xbrl.org/2008/variable"
  xmlns:cf="http://xbrl.org/2008/filter/concept"
  xmlns:xlink="http://www.w3.org/1999/xlink"
  xmlns:eg="http://example.com/eg">
  <gen:link xlink:type="extended">
    <formula:formula xlink:type="resource" xlink:label="dummyFormula"
      id="formulaId" value="$c1"/>
    <variable:factVariable xlink:type="resource" xlink:label="dummyFact" id="factvarId"/>
    <cf:conceptName xlink:type="resource" xlink:label="dummyFilter" id="filterId">
      <cf:concept><cf:qname>eg:c1</cf:qname></cf:concept>
    </cf:conceptName>
  </gen:link>
</link:linkbase>
""",
        encoding="utf-8",
    )
    arcs = tmp_path / "arcs.xml"
    arcs.write_text(
        """<?xml version="1.0" encoding="UTF-8"?>
<link:linkbase xmlns:link="http://www.xbrl.org/2003/linkbase"
  xmlns:gen="http://xbrl.org/2008/generic"
  xmlns:variable="http://xbrl.org/2008/variable"
  xmlns:va="http://xbrl.org/2008/assertion/value"
  xmlns:xlink="http://www.w3.org/1999/xlink">
  <gen:link xlink:type="extended">
    <va:valueAssertion xlink:type="resource" xlink:label="validation"
                       id="cross-file-validation" test="true()"/>
    <variable:variableArc xlink:type="arc" xlink:from="formulaLoc"
      xlink:to="factLoc" name="c1"/>
    <variable:variableFilterArc xlink:type="arc" xlink:from="factLoc"
      xlink:to="filterLoc"/>
    <link:loc xlink:type="locator" xlink:href="resources.xml#formulaId"
      xlink:label="formulaLoc"/>
    <link:loc xlink:type="locator" xlink:href="resources.xml#factvarId"
      xlink:label="factLoc"/>
    <link:loc xlink:type="locator" xlink:href="resources.xml#filterId"
      xlink:label="filterLoc"/>
  </gen:link>
</link:linkbase>
""",
        encoding="utf-8",
    )

    fas = parse_formula_linkbase_bundle((resources, arcs))
    formula = fas.output_formulas[0]

    assert [variable.variable_name for variable in formula.variables] == ["c1"]
    assert formula.variables[0].concept_filter is not None
    assert formula.variables[0].concept_filter.local_name == "c1"


    entry = tmp_path / "entry.xsd"
    entry.write_text(
        """<xs:schema xmlns:xs="http://www.w3.org/2001/XMLSchema"
          xmlns:xbrli="http://www.xbrl.org/2003/instance"
          xmlns:link="http://www.xbrl.org/2003/linkbase"
          xmlns:xlink="http://www.w3.org/1999/xlink"
          targetNamespace="http://example.com/eg">
          <xs:annotation><xs:appinfo>
            <link:linkbaseRef xlink:type="simple" xlink:href="resources.xml"/>
            <link:linkbaseRef xlink:type="simple" xlink:href="arcs.xml"/>
          </xs:appinfo></xs:annotation>
          <xs:element name="c1" substitutionGroup="xbrli:item"
                    type="xbrli:stringItemType" xbrli:periodType="duration"/>
        </xs:schema>""",
        encoding="utf-8",
    )
    cache = TaxonomyCache()
    interactive = TaxonomyLoader(cache, LoaderSettings(defer_formula_assertions=True))
    pending = interactive.load(entry)
    assert interactive.has_deferred_formula_assertions(pending)
    assert pending.formula_assertion_set.output_formulas == ()
    assert interactive.hydrate_deferred_formula_assertions(pending, cancel_callback=lambda: True) is pending

    eager = TaxonomyLoader(cache, LoaderSettings()).load(entry)
    hydrated = interactive.hydrate_deferred_formula_assertions(pending)
    assert hydrated.formula_assertion_set == eager.formula_assertion_set
    assert hydrated.formula_assertion_set.output_formulas[0].variables[0].concept_filter.local_name == "c1"
    assert not interactive.has_deferred_formula_assertions(hydrated)
    interactive.remember_hydrated_taxonomy(hydrated)
    assert interactive.load(entry) is hydrated


def test_parse_formula_linkbase_bundle_preserves_root_xpath_namespaces(
    tmp_path: Path,
) -> None:
    resources = tmp_path / "resources.xml"
    resources.write_text(
        """<?xml version="1.0" encoding="UTF-8"?>
<link:linkbase xmlns:link="http://www.xbrl.org/2003/linkbase"
  xmlns:gen="http://xbrl.org/2008/generic"
  xmlns:va="http://xbrl.org/2008/assertion/value"
  xmlns:variable="http://xbrl.org/2008/variable"
  xmlns:xbrli="http://www.xbrl.org/2003/instance"
  xmlns:xlink="http://www.w3.org/1999/xlink">
  <gen:link xlink:type="extended">
    <va:valueAssertion xlink:type="resource" xlink:label="assertion" id="a1" test="$p"/>
    <variable:parameter xlink:type="resource" xlink:label="p1"
      name="p" select="//xbrli:period/link:schemaRef"/>
  </gen:link>
</link:linkbase>
""",
        encoding="utf-8",
    )
    arcs = tmp_path / "arcs.xml"
    arcs.write_text(
        """<?xml version="1.0" encoding="UTF-8"?>
<link:linkbase xmlns:link="http://www.xbrl.org/2003/linkbase"
  xmlns:gen="http://xbrl.org/2008/generic"
  xmlns:variable="http://xbrl.org/2008/variable"
  xmlns:xlink="http://www.w3.org/1999/xlink">
  <gen:link xlink:type="extended">
    <variable:parameterArc xlink:type="arc" xlink:from="assertion"
      xlink:to="p1" name="p"/>
  </gen:link>
</link:linkbase>
""",
        encoding="utf-8",
    )

    fas = parse_formula_linkbase_bundle((resources, arcs))

    parameter = fas.assertions[0].parameters[0]
    assert parameter.namespaces["link"] == "http://www.xbrl.org/2003/linkbase"
    assert parameter.namespaces["xbrli"] == "http://www.xbrl.org/2003/instance"


def test_parse_global_parameters_when_not_bound_locally(tmp_path: Path) -> None:
    lb = tmp_path / "global-parameter.xml"
    lb.write_text(
        """<?xml version="1.0" encoding="UTF-8"?>
<link:linkbase xmlns:link="http://www.xbrl.org/2003/linkbase"
  xmlns:gen="http://xbrl.org/2008/generic"
  xmlns:va="http://xbrl.org/2008/assertion/value"
  xmlns:variable="http://xbrl.org/2008/variable"
  xmlns:xlink="http://www.w3.org/1999/xlink">
  <gen:link xlink:type="extended" xlink:role="http://www.xbrl.org/2003/role/link">
    <va:valueAssertion xlink:type="resource" xlink:label="a1" id="a1" test="true()"/>
    <variable:parameter xlink:type="resource" xlink:label="p_global" name="globalP" select="42"/>
  </gen:link>
</link:linkbase>
""",
        encoding="utf-8",
    )

    fas = parse_formula_linkbase(lb)
    assert len(fas.global_parameters) == 1
    assert fas.global_parameters[0].parameter_name == "globalP"
    assert fas.global_parameters[0].scope == "global"
    assert len(fas.assertions[0].parameters) == 1
    assert fas.assertions[0].parameters[0].parameter_name == "globalP"
    assert fas.assertions[0].parameters[0].scope == "global"


def test_parse_assertion_table_mappings_resolves_applies_to_table(tmp_path: Path) -> None:
    lb = tmp_path / "assertion-set.xml"
    lb.write_text(
        """<?xml version="1.0" encoding="UTF-8"?>
<link:linkbase xmlns:link="http://www.xbrl.org/2003/linkbase"
  xmlns:gen="http://xbrl.org/2008/generic"
  xmlns:validation="http://xbrl.org/2008/validation"
  xmlns:xlink="http://www.w3.org/1999/xlink">
  <gen:link xlink:type="extended" xlink:role="http://www.xbrl.org/2003/role/link">
    <validation:assertionSet xlink:type="resource" xlink:label="assertionSet" id="assertionSet1"/>
    <link:loc xlink:type="locator" xlink:href="../../tab/fi_40-1-rend.xml#es_tFI_40-1" xlink:label="table_loc"/>
    <link:loc xlink:type="locator" xlink:href="vr-v4019_a.xml#es_v4019_a" xlink:label="assertion_loc"/>
    <gen:arc xlink:type="arc"
      xlink:arcrole="http://www.eurofiling.info/xbrl/arcrole/applies-to-table"
      xlink:from="assertionSet"
      xlink:to="table_loc"/>
    <gen:arc xlink:type="arc"
      xlink:arcrole="http://xbrl.org/arcrole/2008/assertion-set"
      xlink:from="assertionSet"
      xlink:to="assertion_loc"/>
  </gen:link>
</link:linkbase>
""",
        encoding="utf-8",
    )

    assert parse_assertion_table_mappings(lb) == {"es_v4019_a": "es_tFI_40-1"}


def test_linkbase_contains_formula_assertions_detects_value_assertion(tmp_path: Path) -> None:
    lb = tmp_path / "nested-packaging.xml"
    lb.write_text(
        """<?xml version="1.0" encoding="UTF-8"?>
<link:linkbase xmlns:link="http://www.xbrl.org/2003/linkbase"
  xmlns:gen="http://xbrl.org/2008/generic"
  xmlns:va="http://xbrl.org/2008/assertion/value"
  xmlns:xlink="http://www.w3.org/1999/xlink">
  <gen:link xlink:type="extended" xlink:role="http://www.xbrl.org/2008/role/link">
    <va:valueAssertion xlink:type="resource" xlink:label="v1" id="a1" test="true()"/>
  </gen:link>
</link:linkbase>
""",
        encoding="utf-8",
    )
    assert linkbase_contains_formula_assertions(lb) is True


def test_classify_linkbases_preserves_order_within_each_type() -> None:
    linkbases = [
        Path("/tmp/labels.xml"),
        Path("/tmp/presentation.xml"),
        Path("/tmp/calc.xml"),
        Path("/tmp/definition.xml"),
        Path("/tmp/labels-gen.xml"),
        Path("/tmp/rendering-rend.xml"),
        Path("/tmp/formula/value-assertions.xml"),
    ]

    classified = _classify_linkbases(linkbases)

    assert classified["label"] == [Path("/tmp/labels.xml")]
    assert classified["pres"] == [Path("/tmp/presentation.xml")]
    assert classified["calc"] == [Path("/tmp/calc.xml")]
    assert classified["def"] == [Path("/tmp/definition.xml")]
    assert classified["generic"] == [Path("/tmp/labels-gen.xml")]
    assert classified["table"] == [Path("/tmp/rendering-rend.xml")]
    assert classified["unknown"] == [Path("/tmp/formula/value-assertions.xml")]


def test_build_group_table_order_uses_arc_order_depth_first() -> None:
    result = PresentationLinkbaseParseResult(
        networks={},
        group_table_children={
            "group-root": [(2.0, "table_b"), (1.0, "table_a"), (3.0, "table_c")],
            "table_b": [(1.0, "table_b_child")],
        },
        group_table_rend_fragments={"table_a", "table_b", "table_b_child", "table_c"},
        group_table_root_fragment="group-root",
    )

    assert _build_group_table_order([result]) == {
        "table_a": 0,
        "table_b": 1,
        "table_b_child": 2,
        "table_c": 3,
    }


def test_build_group_table_order_traverses_multiple_roots_in_discovery_order() -> None:
    first = PresentationLinkbaseParseResult(
        networks={},
        group_table_children={"group-a": [(2.0, "table_a2"), (1.0, "table_a1")]},
        group_table_rend_fragments={"table_a1", "table_a2"},
        group_table_root_fragment="group-a",
    )
    second = PresentationLinkbaseParseResult(
        networks={},
        group_table_children={"group-b": [(1.0, "table_b1")]},
        group_table_rend_fragments={"table_b1"},
        group_table_root_fragment="group-b",
    )

    assert _build_group_table_order([first, second]) == {
        "table_a1": 0,
        "table_a2": 1,
        "table_b1": 2,
    }


def test_preferred_group_table_results_prefers_tab_directory() -> None:
    mod_result = PresentationLinkbaseParseResult(
        networks={},
        group_table_children={"mod-root": [(1.0, "mod-table")]},
        group_table_rend_fragments={"mod-table"},
        group_table_root_fragment="mod-root",
    )
    tab_result = PresentationLinkbaseParseResult(
        networks={},
        group_table_children={"tab-root": [(1.0, "tab-table")]},
        group_table_rend_fragments={"tab-table"},
        group_table_root_fragment="tab-root",
    )

    selected = _preferred_group_table_results([
        (Path("/tmp/mod/finrep_ind-pre.xml"), mod_result),
        (Path("/tmp/tab/tab-pre.xml"), tab_result),
    ])

    assert selected == [tab_result]


def test_find_companion_tab_presentation_linkbases_detects_tab_pre(tmp_path: Path) -> None:
    mod_dir = tmp_path / "mod"
    tab_dir = tmp_path / "tab"
    mod_dir.mkdir()
    tab_dir.mkdir()
    entry = mod_dir / "finrep_ind.xsd"
    entry.write_text("<xs:schema xmlns:xs='http://www.w3.org/2001/XMLSchema'/>", encoding="utf-8")
    tab_pre = tab_dir / "tab-pre.xml"
    tab_pre.write_text(
        "<link:linkbase xmlns:link='http://www.xbrl.org/2003/linkbase'/>",
        encoding="utf-8",
    )

    found = _find_companion_tab_presentation_linkbases(entry, known_linkbases=[])

    assert found == [tab_pre]


def test_schema_parse_workers_is_bounded() -> None:
    assert _schema_parse_workers(0) == 1
    assert _schema_parse_workers(1) == 1
    assert 1 <= _schema_parse_workers(50) <= 8


def test_infer_local_catalog_from_cache_maps_entry_point_host(tmp_path: Path) -> None:
    cache_root = tmp_path / "cache"
    entry = cache_root / "www.bde.es" / "es" / "xbrl" / "fws" / "test" / "entry.xsd"
    entry.parent.mkdir(parents=True, exist_ok=True)
    entry.write_text("<xs:schema xmlns:xs='http://www.w3.org/2001/XMLSchema'/>", encoding="utf-8")
    (cache_root / "www.eba.europa.eu").mkdir(parents=True)
    (cache_root / "www.eurofiling.info").mkdir(parents=True)

    catalog = _infer_local_catalog_from_cache(entry)

    host_dir = cache_root / "www.bde.es"
    assert catalog == {
        "http://www.bde.es/": host_dir,
        "https://www.bde.es/": host_dir,
        "ftp://www.bde.es/": host_dir,
    }


def test_loader_uses_inferred_cache_catalog_for_remote_imports(tmp_path: Path) -> None:
    cache_root = tmp_path / "cache"
    entry = cache_root / "www.bde.es" / "es" / "xbrl" / "fws" / "test" / "entry.xsd"
    entry.parent.mkdir(parents=True, exist_ok=True)
    entry.write_text(
        """<?xml version="1.0" encoding="UTF-8"?>
<xs:schema xmlns:xs="http://www.w3.org/2001/XMLSchema"
           xmlns:xbrli="http://www.xbrl.org/2003/instance"
           targetNamespace="http://www.bde.es/xbrl/fws/test"
           elementFormDefault="qualified">
  <xs:import namespace="http://external.example/shared"
             schemaLocation="http://external.example/shared/schema.xsd"/>
  <xs:element name="TestConcept"
              id="test_TestConcept"
              substitutionGroup="xbrli:item"
              type="xbrli:stringItemType"
              nillable="true"
              xbrli:periodType="duration"/>
</xs:schema>
""",
        encoding="utf-8",
    )
    remote_schema = cache_root / "external.example" / "shared" / "schema.xsd"
    remote_schema.parent.mkdir(parents=True, exist_ok=True)
    remote_schema.write_text(
        """<?xml version="1.0" encoding="UTF-8"?>
<xs:schema xmlns:xs="http://www.w3.org/2001/XMLSchema"
           targetNamespace="http://external.example/shared"/>
""",
        encoding="utf-8",
    )

    loader = TaxonomyLoader(cache=TaxonomyCache(), settings=LoaderSettings(allow_network=False))

    taxonomy = loader.load(entry)

    assert remote_schema.resolve() in taxonomy.schema_files
    assert not any("http://external.example/shared/schema.xsd" in url for url in loader.last_skipped_urls)


def test_typed_domain_ref_uses_inferred_cache_catalog_for_absolute_urls(
    tmp_path: Path,
) -> None:
    cache_root = tmp_path / "cache"
    entry = cache_root / "www.bde.es" / "fr" / "xbrl" / "dict" / "dim.xsd"
    entry.parent.mkdir(parents=True, exist_ok=True)
    entry.write_text(
        """<?xml version="1.0" encoding="UTF-8"?>
<xs:schema xmlns:xs="http://www.w3.org/2001/XMLSchema"
           xmlns:xbrli="http://www.xbrl.org/2003/instance"
           xmlns:xbrldt="http://xbrl.org/2005/xbrldt"
           targetNamespace="http://www.bde.es/xbrl/dict/dim"
           elementFormDefault="qualified">
  <xs:import namespace="http://www.eba.europa.eu/xbrl/crr/dict/typ"
             schemaLocation="http://www.eba.europa.eu/eu/fr/xbrl/crr/dict/dom/typ.xsd"/>
  <xs:element name="DIM"
              id="bde_DIM"
              substitutionGroup="xbrldt:dimensionItem"
              type="xbrli:stringItemType"
              abstract="true"
              nillable="true"
              xbrli:periodType="instant"
              xbrldt:typedDomainRef="http://www.eba.europa.eu/eu/fr/xbrl/crr/dict/dom/typ.xsd#eba_IS"/>
</xs:schema>
""",
        encoding="utf-8",
    )
    typ_schema = (
        cache_root
        / "www.eba.europa.eu"
        / "eu"
        / "fr"
        / "xbrl"
        / "crr"
        / "dict"
        / "dom"
        / "typ.xsd"
    )
    typ_schema.parent.mkdir(parents=True, exist_ok=True)
    typ_schema.write_text(
        """<?xml version="1.0" encoding="UTF-8"?>
<xs:schema xmlns:xs="http://www.w3.org/2001/XMLSchema"
           targetNamespace="http://www.eba.europa.eu/xbrl/crr/dict/typ"
           elementFormDefault="qualified">
  <xs:element name="IS" type="xs:string" id="eba_IS"/>
</xs:schema>
""",
        encoding="utf-8",
    )

    loader = TaxonomyLoader(cache=TaxonomyCache(), settings=LoaderSettings(allow_network=False))

    taxonomy = loader.load(entry)

    dim = QName("http://www.bde.es/xbrl/dict/dim", "DIM")
    assert taxonomy.concepts[dim].typed_domain_element == QName(
        "http://www.eba.europa.eu/xbrl/crr/dict/typ",
        "IS",
    )


def test_run_path_jobs_preserves_input_order_when_parallel() -> None:
    paths = [Path("/tmp/b"), Path("/tmp/a"), Path("/tmp/c")]

    results = _run_path_jobs(
        paths,
        lambda path: path.name.upper(),
        workers=3,
    )

    assert results == [
        (Path("/tmp/b"), "B"),
        (Path("/tmp/a"), "A"),
        (Path("/tmp/c"), "C"),
    ]


def test_run_path_jobs_wraps_unexpected_exceptions(tmp_path: Path) -> None:
    path = tmp_path / "fail.xml"
    with pytest.raises(TaxonomyParseError, match="boom") as exc_info:
        _run_path_jobs(
            [path],
            lambda _path: (_ for _ in ()).throw(RuntimeError("boom")),
            workers=1,
        )

    assert exc_info.value.file_path == str(path)


def _formula_document(links: str) -> str:
    return f"""<link:linkbase xmlns:link="http://www.xbrl.org/2003/linkbase"
  xmlns:gen="http://xbrl.org/2008/generic"
  xmlns:va="http://xbrl.org/2008/assertion/value"
  xmlns:variable="http://xbrl.org/2008/variable"
  xmlns:cf="http://xbrl.org/2008/filter/concept"
  xmlns:xlink="http://www.w3.org/1999/xlink"
  xmlns:eg="http://example.test/tax">{links}</link:linkbase>"""


def _formula_link(assertion_id: str, concept: str) -> str:
    return f"""<gen:link xlink:type="extended">
      <va:valueAssertion id="{assertion_id}" xlink:type="resource" xlink:label="r" test="$a"/>
      <variable:factVariable xlink:type="resource" xlink:label="a_0"/>
      <cf:conceptName xlink:type="resource" xlink:label="f">
        <cf:concept><cf:qname>eg:{concept}</cf:qname></cf:concept>
      </cf:conceptName>
      <variable:variableArc xlink:type="arc" xlink:from="r" xlink:to="a_0" name="a"/>
      <variable:variableFilterArc xlink:type="arc" xlink:from="a_0" xlink:to="f"/>
    </gen:link>"""


@pytest.mark.parametrize("padding", [0, 33])
def test_formula_bundle_keeps_labels_local_to_each_extended_link(tmp_path, padding) -> None:
    first = tmp_path / "first.xml"
    first.write_text(_formula_document(_formula_link("R1", "One") + _formula_link("R2", "Two")))
    second = tmp_path / "second.xml"
    second.write_text(_formula_document(_formula_link("R3", "Three")))
    fillers = [tmp_path / f"extra-{i}.xml" for i in range(padding)]
    for path in fillers:
        path.write_text(_formula_document(""))
    for paths in ((first, second, *fillers), (second, *fillers, first)):
        rules = parse_formula_linkbase_bundle(paths).assertions
        assert {rule.assertion_id: rule.variables[0].concept_filter.local_name for rule in rules} == {
            "R1": "One", "R2": "Two", "R3": "Three",
        }
        assert all(len(rule.variables[0].filter_resources) == 1 for rule in rules)


@pytest.mark.parametrize("mode", ["relative", "absolute", "across-caches"])
def test_formula_locator_uses_document_and_id_not_just_fragment(tmp_path, mode) -> None:
    cache = tmp_path / "cache" / "example.test"
    other_cache = tmp_path / "other" / "cache" / "example.test" if mode == "across-caches" else cache
    cache.mkdir(parents=True)
    directory = other_cache / "resources"
    directory.mkdir(parents=True)
    target = directory / "target.xml"
    distractor = directory / "distractor.xml"
    for path, concept in ((target, "Correct"), (distractor, "Wrong")):
        path.write_text(_formula_document(f"""<gen:link xlink:type="extended">
          <variable:factVariable id="v" xlink:type="resource" xlink:label="a_0"/>
          <cf:conceptName id="f" xlink:type="resource" xlink:label="filter">
            <cf:concept><cf:qname>eg:{concept}</cf:qname></cf:concept>
          </cf:conceptName>
        </gen:link>"""))
    href = "https://example.test/resources/target.xml" if mode == "absolute" else "target.xml"
    arcs = cache / "arcs.xml"
    arcs.write_text(_formula_document(f"""<gen:link xlink:type="extended" xml:base="resources/">
      <va:valueAssertion id="R" xlink:type="resource" xlink:label="r" test="$a"/>
      <link:loc xlink:type="locator" xlink:label="v" xlink:href="{href}#v"/>
      <link:loc xlink:type="locator" xlink:label="f" xlink:href="{href}#f"/>
      <link:loc xlink:type="locator" xlink:label="missing" xlink:href="absent.xml#v"/>
      <variable:variableArc xlink:type="arc" xlink:from="r" xlink:to="v" name="a"/>
      <variable:variableArc xlink:type="arc" xlink:from="r" xlink:to="missing" name="bad"/>
      <variable:variableFilterArc xlink:type="arc" xlink:from="v" xlink:to="f"/>
    </gen:link>"""))
    selected = loader_module._discover_formula_linkbases([arcs, target, distractor])
    assert selected == [arcs, target]
    rules = parse_formula_linkbase_bundle([arcs, target, distractor]).assertions
    assert len(rules) == 1
    assert [v.variable_name for v in rules[0].variables] == ["a"]
    assert rules[0].variables[0].concept_filter.local_name == "Correct"



def test_variable_arc_preserves_parameter_under_its_global_name(tmp_path: Path) -> None:
    linkbase = tmp_path / "parameter-alias.xml"
    linkbase.write_text(_formula_document("""<gen:link xlink:type="extended">
      <variable:parameter xlink:type="resource" xlink:label="p" name="shared" select="3"/>
      <va:valueAssertion id="uses-alias" xlink:type="resource" xlink:label="a" test="$local eq 3"/>
      <va:valueAssertion id="uses-name" xlink:type="resource" xlink:label="b" test="$shared eq 3"/>
      <variable:variableArc xlink:type="arc" xlink:from="a" xlink:to="p" name="local"/>
    </gen:link>"""), encoding="utf-8")
    bundle = parse_formula_linkbase_bundle([linkbase])
    assert [parameter.parameter_name for parameter in bundle.global_parameters] == ["shared"]
    by_id = {a.assertion_id: a for a in bundle.assertions}
    assert [p.parameter_name for p in by_id["uses-alias"].parameters] == ["local", "shared"]
    assert [p.parameter_name for p in by_id["uses-name"].parameters] == ["shared"]


@pytest.mark.parametrize(
    ("base_type", "accepted"),
    [("monetaryItemType", True), ("decimalItemType", False), ("missingType", False)],
)
def test_balance_requires_monetary_ancestry_across_imports(tmp_path, base_type, accepted):
    xsd = "http://www.w3.org/2001/XMLSchema"
    xbrli = "http://www.xbrl.org/2003/instance"
    (tmp_path / "base.xsd").write_text(f'''
      <xs:schema xmlns:xs="{xsd}" xmlns:xbrli="{xbrli}" targetNamespace="urn:base">
        <xs:complexType name="Amount">
          <xs:simpleContent><xs:restriction base="xbrli:{base_type}"/></xs:simpleContent>
        </xs:complexType>
      </xs:schema>''')
    (tmp_path / "custom.xsd").write_text(f'''
      <xs:schema xmlns:xs="{xsd}" xmlns:base="urn:base" targetNamespace="urn:custom">
        <xs:import namespace="urn:base" schemaLocation="base.xsd"/>
        <xs:complexType name="PositiveAmount">
          <xs:simpleContent><xs:extension base="base:Amount"/></xs:simpleContent>
        </xs:complexType>
      </xs:schema>''')
    entry = tmp_path / "entry.xsd"
    entry.write_text(f'''
      <xs:schema xmlns:xs="{xsd}" xmlns:xbrli="{xbrli}" xmlns:c="urn:custom"
                 targetNamespace="urn:test">
        <xs:import namespace="urn:custom" schemaLocation="custom.xsd"/>
        <xs:element name="Assets" type="c:PositiveAmount" substitutionGroup="xbrli:item"
                    xbrli:balance="debit" xbrli:periodType="instant"/>
      </xs:schema>''')
    loader = TaxonomyLoader(TaxonomyCache(), LoaderSettings(allow_network=False))
    if not accepted:
        with pytest.raises(TaxonomyParseError, match="not monetaryItemType-derived"):
            loader.load(entry)
        return
    concept = loader.load(entry).concepts[QName("urn:test", "Assets")]
    assert concept.balance == "debit"
    assert concept.monetary_item_type
    assert concept.data_type_ancestry == (
        QName("urn:base", "Amount"),
        QName(xbrli, "monetaryItemType"),
    )


def test_schema_xml_is_read_once_per_load_and_reloaded_on_change(tmp_path, monkeypatch):
    entry = tmp_path / "entry.xsd"
    schema = """<xs:schema xmlns:xs="http://www.w3.org/2001/XMLSchema"
        targetNamespace="urn:example" xmlns:xbrli="http://www.xbrl.org/2003/instance">
        <xs:element name="Amount" substitutionGroup="xbrli:item"
                    type="xbrli:monetaryItemType" xbrli:periodType="instant"/>
    </xs:schema>"""
    entry.write_text(schema, encoding="utf-8")
    reads = []
    read = Path.read_bytes

    def counted(path):
        if path == entry.resolve():
            reads.append(path)
        return read(path)

    monkeypatch.setattr(Path, "read_bytes", counted)
    loader = TaxonomyLoader(cache=TaxonomyCache(), settings=LoaderSettings())
    first = loader.load(entry)
    assert first.concepts[QName("urn:example", "Amount")].monetary_item_type
    assert len(reads) == 1
    entry.write_text(schema.replace("Amount", "Balance"), encoding="utf-8")
    second = loader.reload(entry)
    assert set(second.concepts) == {QName("urn:example", "Balance")}
    assert len(reads) == 2


def test_formula_namespace_sharing_respects_arc_bindings_and_parse_scope(tmp_path: Path):
    path = tmp_path / "bindings.xml"
    path.write_text(
        """<link:linkbase xmlns:link="http://www.xbrl.org/2003/linkbase"
          xmlns:gen="http://xbrl.org/2008/generic"
          xmlns:va="http://xbrl.org/2008/assertion/value"
          xmlns:variable="http://xbrl.org/2008/variable"
          xmlns:xlink="http://www.w3.org/1999/xlink">
          <gen:link xlink:type="extended">
            <va:valueAssertion xlink:type="resource" id="a" xlink:label="a" test="true()"/>
            <va:valueAssertion xlink:type="resource" id="b" xlink:label="b" test="$v"/>
            <va:valueAssertion xlink:type="resource" id="c" xlink:label="c" test="true()"/>
            <variable:factVariable xlink:type="resource" xlink:label="f"/>
            <variable:variableArc xmlns:local="urn:arc" xlink:type="arc"
                xlink:from="b" xlink:to="f" name="v"/>
          </gen:link>
        </link:linkbase>""",
        encoding="utf-8",
    )
    bundle = parse_formula_linkbase_bundle([path], namespace_map={"base": "urn:first"})
    rules = {rule.assertion_id: rule.namespaces for rule in bundle.assertions}
    assert rules["a"] is rules["c"]
    assert "local" not in rules["a"]
    assert rules["b"]["local"] == "urn:arc"
    other = parse_formula_linkbase(path, namespace_map={"base": "urn:second"})
    assert all(rule.namespaces["base"] == "urn:second" for rule in other.assertions)
    assert rules["a"]["base"] == "urn:first"
