"""Regression coverage for independent dimension relationship breakdowns on Z."""

from dataclasses import replace
from unittest.mock import MagicMock

import pytest

from bde_xbrl_editor.table_renderer import TableLayoutEngine
from bde_xbrl_editor.table_renderer.errors import TableLayoutError
from bde_xbrl_editor.taxonomy.constants import ARCROLE_DOMAIN_MEMBER
from bde_xbrl_editor.taxonomy.linkbases.table_pwd import parse_table_linkbase
from bde_xbrl_editor.taxonomy.models import BreakdownNode, DefinitionArc, DimensionModel, QName

NS = "urn:fixture:z"


def _q(local):
    return QName(NS, local)


def _arc(role, source, target, order=1, **kwargs):
    return DefinitionArc(ARCROLE_DOMAIN_MEMBER, _q(source), _q(target), order, role, **kwargs)


def _table(tmp_path, *, axis="descendant-or-self", generations=0):
    def dimension(name, root):
        return f"""
        <table:breakdown xlink:type="resource" xlink:label="{name}-axis"/>
        <table:dimensionRelationshipNode xlink:type="resource" xlink:label="{name}-node">
          <table:relationshipSource>d:{root}</table:relationshipSource>
          <table:linkrole>urn:role:{name}</table:linkrole>
          <table:dimension>d:{name}</table:dimension>
          <table:formulaAxis>{axis}</table:formulaAxis>
          <table:generations>{generations}</table:generations>
        </table:dimensionRelationshipNode>
        <table:tableBreakdownArc xlink:type="arc" xlink:arcrole="http://xbrl.org/arcrole/PWD/2013-05-17/table-breakdown"
                   xlink:from="t" xlink:to="{name}-axis" axis="z" order="{1 if name == 'CUE' else 2}"/>
        <table:breakdownTreeArc xlink:type="arc" xlink:arcrole="http://xbrl.org/arcrole/PWD/2013-05-17/breakdown-tree"
                   xlink:from="{name}-axis" xlink:to="{name}-node"/>
        """

    p = tmp_path / "table-rend.xml"
    p.write_text(f"""
    <link:linkbase xmlns:link="http://www.xbrl.org/2003/linkbase" xmlns:d="{NS}"
                   xmlns:xlink="http://www.w3.org/1999/xlink"
                   xmlns:table="http://xbrl.org/PWD/2013-05-17/table">
      <link:definitionLink xlink:type="extended" xlink:role="urn:table">
        <table:table id="t" xlink:type="resource" xlink:label="t"/>
        {dimension("CUE", "AllCurrency")}
        {dimension("RCP", "AllCountry")}
      </link:definitionLink>
    </link:linkbase>
    """)
    [table] = parse_table_linkbase(p)
    return table


def _taxonomy():
    t = MagicMock()
    t.concepts = {}
    t.hypercubes = []
    t.labels.resolve.side_effect = lambda qn, **_: qn.local_name
    t.dimensions = {
        _q("CUE"): DimensionModel(_q("CUE"), "explicit", default_member=_q("AllCurrency")),
        _q("RCP"): DimensionModel(_q("RCP"), "explicit", default_member=_q("AllCountry")),
    }
    t.definition = {
        "urn:role:CUE": [
            _arc("urn:role:CUE", "AllCurrency", "USD", 2),
            _arc("urn:role:CUE", "AllCurrency", "EUR", 1),
        ],
        "urn:role:RCP": [
            _arc("urn:role:RCP", "AllCountry", "Grouping", usable=False, target_role="urn:role:child"),
        ],
        "urn:role:child": [
            _arc("urn:role:child", "Grouping", "AT"),
            _arc("urn:role:child", "AT", "Grouping", usable=False),
        ],
        "urn:role:unrelated": [_arc("urn:role:unrelated", "AllCountry", "OutOfScope")],
    }
    return t


def test_independent_breakdowns_keep_both_dimension_constraints(tmp_path):
    table = _table(tmp_path)
    assert len(table.z_breakdowns) == 2
    table = replace(
        table,
        x_breakdown=BreakdownNode(node_type="rule", label="Column",
                                  aspect_constraints={"concept": str(_q("Metric"))}),
        y_breakdown=BreakdownNode(node_type="rule", label="Row"),
    )
    engine = TableLayoutEngine(_taxonomy())
    first = engine.compute(table)
    expected = [
        {"CUE": currency, "RCP": country}
        for currency in ("AllCurrency", "EUR", "USD")
        for country in ("AllCountry", "AT")
    ]
    assert [
        {d.local_name: m.local_name for d, m in option.dimension_constraints.items()}
        for option in first.z_members
    ] == expected
    assert first.active_z_constraints == {_q("CUE"): _q("AllCurrency"), _q("RCP"): _q("AllCountry")}
    chosen = {_q("CUE"): _q("USD"), _q("RCP"): _q("AT")}
    assert engine.compute(table, z_index=5).active_z_constraints == chosen
    selected = engine.compute(table, z_constraints=chosen)
    assert selected.active_z_index == 5
    assert selected.active_z_constraints == chosen
    assert selected.body[0][0].coordinate.explicit_dimensions == chosen
    assert first.body[0][0].coordinate.explicit_dimensions == {}
    partial = engine.compute(table, z_constraints={_q("CUE"): _q("USD")})
    assert partial.active_z_index == 4
    assert partial.active_z_constraints == {_q("CUE"): _q("USD"), _q("RCP"): _q("AllCountry")}
    with pytest.raises(TableLayoutError, match="not in the Z-axis hierarchy"):
        engine.compute(table, z_constraints={_q("RCP"): _q("OutOfScope")})


def test_generations_does_not_promote_deeper_unusable_branch(tmp_path):
    table = _table(tmp_path, axis="descendant-or-self", generations=1)
    first = TableLayoutEngine(_taxonomy()).compute(table)
    assert len(first.z_members) == 3
    assert all(o.dimension_constraints[_q("RCP")] == _q("AllCountry") for o in first.z_members)


def test_missing_hierarchy_does_not_render_an_unfiltered_view(tmp_path):
    table = _table(tmp_path)
    tax = _taxonomy()
    tax.definition.pop("urn:role:RCP")
    with pytest.raises(TableLayoutError, match="No matching members"):
        TableLayoutEngine(tax).compute(table)
