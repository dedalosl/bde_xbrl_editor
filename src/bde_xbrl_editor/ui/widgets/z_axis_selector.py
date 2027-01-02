"""ZAxisSelector — per-dimension Z-axis assignment widget."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QComboBox, QFormLayout, QSizePolicy, QWidget

from bde_xbrl_editor.ui import theme
from bde_xbrl_editor.ui.widgets.compact_label import CompactLabel

if TYPE_CHECKING:
    from bde_xbrl_editor.taxonomy.models import QName


@dataclass(frozen=True)
class ZAxisOption:
    """One selectable member for a Z-axis dimension."""

    member_qname: QName
    label: str
    is_used: bool = False
    tooltip: str = ""


@dataclass(frozen=True)
class ZAxisDimension:
    """UI-ready dimension selector definition."""

    dimension_qname: QName
    label: str
    options: tuple[ZAxisOption, ...] = field(default_factory=tuple)
    selected_member: QName | None = None


_MUTED_OPTION_COLOR = QColor(theme.TEXT_SUBTLE)
_USED_OPTION_COLOR = QColor(theme.TEXT_MAIN)


def _qname_tooltip(qname: QName) -> str:
    expanded = f"{{{qname.namespace}}}{qname.local_name}" if qname.namespace else qname.local_name
    return f"{qname}\n{expanded}" if qname.prefix else expanded


class ZAxisSelector(QWidget):
    """Cascading dropdowns in axis order; earlier dimensions constrain later ones."""

    z_selection_changed = Signal(object)

    def __init__(
        self,
        dimensions: list[ZAxisDimension],
        valid_combinations: list[dict[QName, QName]] | None = None,
        parent: QWidget | None = None,
        *,
        populated_combinations: list[dict[QName, QName]] | None = None,
    ) -> None:
        super().__init__(parent)
        self._dimensions = dimensions
        self._valid_combinations = valid_combinations or []
        self._combo_by_dimension: dict[QName, QComboBox] = {}
        self._label_by_dimension: dict[QName, CompactLabel] = {}
        self._selected: dict[QName, QName] = {}
        self._populated_combinations = populated_combinations
        self._syncing = False

        layout = QFormLayout(self)
        layout.setContentsMargins(16, 8, 16, 8)
        layout.setHorizontalSpacing(12)
        layout.setVerticalSpacing(6)

        if not dimensions:
            self.hide()
            return

        layout.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        for dimension in dimensions:
            label = CompactLabel(dimension.label, self)
            label.setStyleSheet(f"color: {theme.TEXT_MUTED}; font-size: 11px; font-weight: 600;")
            combo = QComboBox(self)
            combo.setSizeAdjustPolicy(
                QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
            )
            combo.setMinimumContentsLength(16)
            combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            combo.setStyleSheet(
                f"""
                QComboBox {{
                    min-width: 112px;
                    background: {theme.INPUT_BG};
                    color: {theme.TEXT_MAIN};
                    border: 1px solid {theme.BORDER};
                    border-radius: 4px;
                    padding: 4px 8px;
                }}
                """
            )
            combo.currentIndexChanged.connect(
                lambda _idx, dim=dimension.dimension_qname: self._on_combo_changed(dim)
            )
            self._label_by_dimension[dimension.dimension_qname] = label
            self._combo_by_dimension[dimension.dimension_qname] = combo
            layout.addRow(label, combo)

        self._initialise_selection()
        self._refresh_combos()

    @property
    def selected_assignments(self) -> dict[QName, QName]:
        return dict(self._selected)

    def set_dimensions(
        self,
        dimensions: list[ZAxisDimension],
        valid_combinations: list[dict[QName, QName]] | None = None,
    ) -> None:
        """Replace selector definitions and rebuild combo contents."""
        self._dimensions = dimensions
        self._valid_combinations = valid_combinations or []
        self._selected.clear()
        self._initialise_selection()
        self._refresh_combos()
        self.setVisible(bool(dimensions))

    def _initialise_selection(self) -> None:
        for dimension in self._dimensions:
            if dimension.selected_member is not None:
                self._selected[dimension.dimension_qname] = dimension.selected_member
            elif dimension.options:
                self._selected[dimension.dimension_qname] = dimension.options[0].member_qname

    def _refresh_combos(self) -> None:
        # Narrow the available slices in order. A dependent choice can never
        # disable its parent: switching the parent repairs the suffix first.
        compatible = self._valid_combinations
        populated = self._populated_combinations
        constrained = {key for combination in compatible for key in combination}
        self._syncing = True
        try:
            for dimension in self._dimensions:
                qname = dimension.dimension_qname
                options = dimension.options
                if qname in constrained:
                    allowed = {
                        combination[qname] for combination in compatible if qname in combination
                    }
                    options = tuple(option for option in options if option.member_qname in allowed)

                selection = self._selected.get(qname)
                if selection not in {option.member_qname for option in options}:
                    selection = options[0].member_qname if options else None
                if selection is None:
                    self._selected.pop(qname, None)
                    if qname in constrained:
                        compatible = [
                            combination for combination in compatible if qname not in combination
                        ]
                else:
                    self._selected[qname] = selection
                    if qname in constrained:
                        compatible = [
                            combination
                            for combination in compatible
                            if combination.get(qname) == selection
                        ]

                combo = self._combo_by_dimension[qname]
                populated_members = None if populated is None else {
                    combination[qname] for combination in populated if qname in combination
                }
                if populated is not None:
                    populated = [c for c in populated if c.get(qname) == selection]
                previous_block = combo.blockSignals(True)
                try:
                    combo.clear()
                    base_font = combo.font()
                    base_font.setBold(False)
                    combo.setFont(base_font)
                    for option in options:
                        combo.addItem(option.label, option.member_qname)
                        index = combo.count() - 1
                        has_data = (option.is_used if populated_members is None
                                    else option.member_qname in populated_members)
                        # The popup can inherit the selected slice's bold font.
                        font = combo.font()
                        font.setBold(has_data)
                        combo.setItemData(index, font, Qt.ItemDataRole.FontRole)
                        combo.setItemData(
                            index,
                            _USED_OPTION_COLOR if has_data else _MUTED_OPTION_COLOR,
                            Qt.ItemDataRole.ForegroundRole,
                        )
                        option_tooltip = option.tooltip or (
                            _qname_tooltip(option.member_qname) if qname.namespace else ""
                        )
                        if option_tooltip:
                            combo.setItemData(index, option_tooltip, Qt.ItemDataRole.ToolTipRole)
                    if selection is not None:
                        combo.setCurrentIndex(next(
                            i for i, option in enumerate(options) if option.member_qname == selection
                        ))
                        if (font := combo.currentData(Qt.ItemDataRole.FontRole)) is not None:
                            combo.setFont(font)
                    tooltip = dimension.label
                    if qname.namespace:
                        tooltip += "\n" + _qname_tooltip(qname)
                    if selection is not None:
                        tooltip += "\n→ " + combo.currentText()
                        if selected_tooltip := combo.currentData(Qt.ItemDataRole.ToolTipRole):
                            tooltip += "\n" + selected_tooltip
                    combo.setToolTip(tooltip)
                    self._label_by_dimension[qname].setToolTip(tooltip)
                    combo.setEnabled(combo.count() > 1)
                finally:
                    combo.blockSignals(previous_block)
        finally:
            self._syncing = False

    def _on_combo_changed(self, dimension_qname: QName) -> None:
        if self._syncing:
            return
        combo = self._combo_by_dimension.get(dimension_qname)
        if combo is None:
            return
        member_qname = combo.currentData()
        if member_qname is None:
            return
        self._selected[dimension_qname] = member_qname
        self._refresh_combos()
        self.z_selection_changed.emit(self.selected_assignments)
