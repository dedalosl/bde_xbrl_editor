"""Unit tests for the per-dimension ZAxisSelector widget."""

from __future__ import annotations

import pytest

pytest.importorskip("PySide6", reason="PySide6 not available - selector tests skipped")

from PySide6.QtCore import Qt

from bde_xbrl_editor.taxonomy.models import QName
from bde_xbrl_editor.ui.widgets.z_axis_selector import (
    ZAxisDimension,
    ZAxisOption,
    ZAxisSelector,
)


def _qname(local_name: str) -> QName:
    return QName(namespace="http://example.com", local_name=local_name, prefix="ex")


@pytest.mark.qt
class TestZAxisSelector:
    def test_hidden_for_no_dimensions(self, qtbot) -> None:
        widget = ZAxisSelector([])
        qtbot.addWidget(widget)
        assert not widget.isVisible()

    def test_emits_dimension_assignments_on_change(self, qtbot) -> None:
        dim = _qname("DimZ")
        member_a = _qname("MemberA")
        member_b = _qname("MemberB")

        widget = ZAxisSelector(
            [
                ZAxisDimension(
                    dimension_qname=dim,
                    label="Dim Z",
                    options=(
                        ZAxisOption(member_qname=member_a, label="Member A", is_used=True),
                        ZAxisOption(member_qname=member_b, label="Member B"),
                    ),
                    selected_member=member_a,
                )
            ]
        )
        qtbot.addWidget(widget)
        widget.show()

        combo = widget._combo_by_dimension[dim]
        with qtbot.waitSignal(widget.z_selection_changed, timeout=1000) as blocker:
            combo.setCurrentIndex(1)

        assert blocker.args[0] == {dim: member_b}

    def test_valid_combinations_filter_other_dimension_options(self, qtbot) -> None:
        dim_country = _qname("Country")
        dim_currency = _qname("Currency")
        es = _qname("ES")
        pt = _qname("PT")
        eur = _qname("EUR")
        usd = _qname("USD")

        widget = ZAxisSelector(
            [
                ZAxisDimension(
                    dimension_qname=dim_country,
                    label="Country",
                    options=(
                        ZAxisOption(member_qname=es, label="Spain", is_used=True),
                        ZAxisOption(member_qname=pt, label="Portugal"),
                    ),
                    selected_member=es,
                ),
                ZAxisDimension(
                    dimension_qname=dim_currency,
                    label="Currency",
                    options=(
                        ZAxisOption(member_qname=eur, label="Euro", is_used=True),
                        ZAxisOption(member_qname=usd, label="US Dollar"),
                    ),
                    selected_member=eur,
                ),
            ],
            valid_combinations=[
                {dim_country: es, dim_currency: eur},
                {dim_country: pt, dim_currency: eur},
                {dim_country: pt, dim_currency: usd},
            ],
        )
        qtbot.addWidget(widget)
        widget.show()

        country_combo = widget._combo_by_dimension[dim_country]
        currency_combo = widget._combo_by_dimension[dim_currency]

        assert currency_combo.count() == 1
        assert currency_combo.itemData(0) == eur

        country_combo.setCurrentIndex(1)
        qtbot.waitUntil(lambda: currency_combo.count() == 2, timeout=1000)
        assert currency_combo.itemData(0) == eur
        assert currency_combo.itemData(1) == usd

    def test_unused_options_are_dimmed(self, qtbot) -> None:
        dim = _qname("DimZ")
        used = _qname("Used")
        unused = _qname("Unused")

        widget = ZAxisSelector(
            [
                ZAxisDimension(
                    dimension_qname=dim,
                    label="Dim Z",
                    options=(
                        ZAxisOption(member_qname=used, label="Used", is_used=True),
                        ZAxisOption(member_qname=unused, label="Unused", is_used=False),
                    ),
                    selected_member=used,
                )
            ]
        )
        qtbot.addWidget(widget)
        widget.show()

        combo = widget._combo_by_dimension[dim]
        used_color = combo.itemData(0, Qt.ItemDataRole.ForegroundRole)
        unused_color = combo.itemData(1, Qt.ItemDataRole.ForegroundRole)

        assert used_color != unused_color

    def test_all_fi_130_2_z_slices_are_reachable_in_both_directions(self, qtbot) -> None:
        sector, size = _qname("CPS"), _qname("CPZ")
        total, business, individual = map(_qname, ("x10", "x20", "x3"))
        not_applicable, micro, small, medium, large = map(_qname, ("x0", "x15", "x14", "x13", "x4"))
        widget = ZAxisSelector(
            [
                ZAxisDimension(
                    sector,
                    "Sector",
                    tuple(ZAxisOption(m, str(m)) for m in (total, business, individual)),
                    total,
                ),
                ZAxisDimension(
                    size,
                    "Tamaño",
                    tuple(
                        ZAxisOption(m, str(m))
                        for m in (not_applicable, micro, small, medium, large)
                    ),
                    not_applicable,
                ),
            ],
            [
                {sector: total, size: not_applicable},
                *({sector: business, size: m} for m in (micro, small, medium, large)),
                {sector: individual, size: not_applicable},
            ],
        )
        qtbot.addWidget(widget)
        sector_combo = widget._combo_by_dimension[sector]
        size_combo = widget._combo_by_dimension[size]
        assert sector_combo.isEnabled()
        assert not size_combo.isEnabled()

        def select(combo, member, expected):
            with qtbot.waitSignal(widget.z_selection_changed, timeout=1000) as blocker:
                combo.setCurrentIndex(combo.findData(member))
            assert blocker.args[0] == expected
            assert widget.selected_assignments == expected

        select(sector_combo, business, {sector: business, size: micro})
        assert size_combo.isEnabled()
        for member in (small, medium, large):
            select(size_combo, member, {sector: business, size: member})
        select(sector_combo, individual, {sector: individual, size: not_applicable})
        assert not size_combo.isEnabled()
        select(sector_combo, total, {sector: total, size: not_applicable})

    def test_qname_tooltip_keeps_friendly_labels_and_updates_with_selection(self, qtbot) -> None:
        dim = _qname("CPZ")
        total, micro = _qname("x0"), _qname("x15")
        widget = ZAxisSelector(
            [
                ZAxisDimension(
                    dim,
                    "Tamaño",
                    (ZAxisOption(total, "Total"), ZAxisOption(micro, "Microempresas")),
                ),
            ]
        )
        qtbot.addWidget(widget)
        combo = widget._combo_by_dimension[dim]
        assert combo.currentText() == "Total"
        assert "{http://example.com}CPZ" in combo.toolTip()
        assert "{http://example.com}x0" in combo.toolTip()
        assert combo.itemData(1, Qt.ItemDataRole.ToolTipRole) == "ex:x15\n{http://example.com}x15"

        combo.setCurrentIndex(1)
        assert combo.currentText() == "Microempresas"
        assert "{http://example.com}x15" in combo.toolTip()
        assert "{http://example.com}x0" not in combo.toolTip()
        assert widget._label_by_dimension[dim].toolTip() == combo.toolTip()
