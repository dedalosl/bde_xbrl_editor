"""TableBodyModel — QAbstractTableModel for the table body."""

from __future__ import annotations

import contextlib
from html import escape
from typing import Any
from urllib.parse import quote, unquote

from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt
from PySide6.QtGui import QColor, QGuiApplication

from bde_xbrl_editor.table_renderer.models import ComputedTableLayout
from bde_xbrl_editor.ui import theme

_COLOR_HAS_FACT = QColor(theme.CELL_BG)
_COLOR_DUPLICATE = QColor(theme.CELL_BG_DUPLICATE)
_COLOR_NOT_APPLICABLE = QColor(theme.CELL_BG_MUTED)
_COLOR_EXCLUDED = QColor(theme.CELL_BG_DISABLED)  # dark grey for dimensionally-excluded cells

# Cell-code badge; the underlying code remains available for diagnostics and CSV.
CELL_CODE_ROLE = Qt.ItemDataRole.UserRole + 2
OPEN_KEY_ROLE = Qt.ItemDataRole.UserRole + 3
FACT_OPTIONS_ROLE = Qt.ItemDataRole.UserRole + 4

_TOOLTIP_LANG_PREF = ["es", "en"]
_MAX_TOOLTIP_OPTIONS = 24

# XBRL numeric type local names (used for right-alignment)
_NUMERIC_TYPE_LOCALS = frozenset({
    "monetaryItemType",
    "decimalItemType",
    "floatItemType",
    "doubleItemType",
    "integerItemType",
    "nonNegativeIntegerItemType",
    "positiveIntegerItemType",
    "nonPositiveIntegerItemType",
    "negativeIntegerItemType",
    "longItemType",
    "intItemType",
    "shortItemType",
    "byteItemType",
    "unsignedLongItemType",
    "unsignedIntItemType",
    "unsignedShortItemType",
    "unsignedByteItemType",
    "pureItemType",
    "sharesItemType",
    "percentItemType",
})


def _qname_to_clark(qname: Any) -> str:
    namespace = getattr(qname, "namespace", "")
    local_name = getattr(qname, "local_name", "")
    if namespace or local_name:
        return f"{{{namespace}}}{local_name}"
    return str(qname)


def _build_prefix_to_namespace(taxonomy: Any) -> dict[str, str]:
    out: dict[str, str] = {}
    for concept in getattr(taxonomy, "concepts", {}).values():
        qname = getattr(concept, "qname", None)
        prefix = getattr(qname, "prefix", None)
        namespace = getattr(qname, "namespace", None)
        if prefix and namespace and prefix not in out:
            out[prefix] = namespace
    return out


def _parse_option_qname(raw_value: str, taxonomy: Any) -> Any | None:
    """Best-effort parser for enumeration option values used in taxonomy metadata."""
    from bde_xbrl_editor.taxonomy.models import QName  # noqa: PLC0415

    value = raw_value.strip()
    if not value:
        return None
    if value.startswith("{") and "}" in value:
        with contextlib.suppress(Exception):
            return QName.from_clark(value)
        return None
    if value.startswith(("http://", "https://")) and "#" in value:
        namespace, _, local_name = value.partition("#")
        if namespace and local_name:
            return QName(namespace=namespace, local_name=local_name)
    if ":" in value and not value.startswith(("http://", "https://")):
        prefix, _, local_name = value.partition(":")
        namespace = _build_prefix_to_namespace(taxonomy).get(prefix)
        if namespace:
            return QName(namespace=namespace, local_name=local_name, prefix=prefix)
    return None


def _display_raw_option(raw_value: str) -> str:
    if raw_value.startswith(("http://", "https://")) and "#" in raw_value:
        return raw_value.rsplit("#", 1)[-1]
    if raw_value.startswith("{") and "}" in raw_value:
        return raw_value.split("}", 1)[1]
    if ":" in raw_value:
        return raw_value.split(":", 1)[1]
    return raw_value


def _resolve_label(taxonomy: Any, qname: Any, language_preference: list[str] | None = None) -> str:
    if taxonomy is not None:
        with contextlib.suppress(Exception):
            resolved = taxonomy.labels.resolve(
                qname,
                language_preference=language_preference or _TOOLTIP_LANG_PREF,
            )
            if resolved and resolved != str(qname):
                return str(resolved)
    return getattr(qname, "local_name", None) or str(qname)


def _html_row(label: str, value: str) -> str:
    return (
        "<tr>"
        f"<td style='color:{theme.TEXT_MUTED}; padding:2px 12px 2px 0; white-space:nowrap;'>"
        f"{escape(label)}</td>"
        f"<td style='color:{theme.TEXT_MAIN}; padding:2px 0;'>{value}</td>"
        "</tr>"
    )


def _html_section(title: str, rows: list[str]) -> str:
    if not rows:
        return ""
    return (
        f"<div style='font-size:12px; font-weight:700; color:{theme.TEXT_MAIN}; "
        "margin:8px 0 3px;'>"
        f"{escape(title)}</div>"
        "<table cellspacing='0' cellpadding='0' style='border-collapse:collapse;'>"
        f"{''.join(rows)}"
        "</table>"
    )


def _copy_link(text: str, label: str = "⧉") -> str:
    return (
        f"<a href='bde-copy:{quote(text, safe='')}' "
        f"style='color:{theme.ACCENT}; text-decoration:none;'>"
        f"{escape(label)}</a>"
    )


def copy_cell_metadata(url: Any) -> None:
    """Handle only our clipboard links; never open links from rich text."""
    if url.scheme() != "bde-copy":
        return
    encoded = bytes(url.toEncoded()).decode("ascii").removeprefix("bde-copy:")
    QGuiApplication.clipboard().setText(unquote(encoded))


def cell_metadata_mode(url: Any) -> bool | None:
    if url.scheme() != "bde-mode":
        return None
    if url.path() == "qname":
        return True
    if url.path() == "label":
        return False
    return None


def _mode_switch(show_qnames: bool, spanish: bool) -> str:
    controls = []
    for mode, title, active in (
        ("label", "Etiquetas" if spanish else "Labels", not show_qnames),
        ("qname", "QName", show_qnames),
    ):
        if active:
            controls.append(f"<b style='color:{theme.ACCENT};'>{title}</b>")
        else:
            controls.append(f"<a href='bde-mode:{mode}' style='color:{theme.TEXT_MUTED};'>{title}</a>")
    return "<p style='margin:5px 0 7px;'>" + " &nbsp;|&nbsp; ".join(controls) + "</p>"


def _technical_qname(qname: Any, *, full: bool = False) -> str:
    local = getattr(qname, "local_name", None) or str(qname)
    prefix = getattr(qname, "prefix", None)
    if full:
        namespace, marker, name = _qname_to_clark(qname).rpartition("}")
        markup = f"{escape(namespace + marker)}<b>{escape(name)}</b>"
    else:
        markup = escape(f"{prefix}:{local}" if prefix else local)
    return (
        f"<span style='color:{theme.TEXT_SUBTLE}; font-size:11px; font-family:monospace;'>"
        f"{markup}</span>"
    )


def _display_name(label: str, qname: Any, show_qnames: bool, *, bold: bool = False) -> str:
    if show_qnames:
        value = _technical_qname(qname, full=True)
    else:
        text = escape(label)
        value = f"<b>{text}</b>" if bold else text
    return f"{value} &nbsp;{_copy_link(_qname_to_clark(qname))}"


def _html_dimension_item(dimension_html: str, member_html: str) -> str:
    return (
        f"<p style='margin:5px 0 1px; color:{theme.TEXT_MAIN};'>{dimension_html}</p>"
        f"<p style='margin:0 0 6px 12px; color:{theme.TEXT_MAIN};'>"
        f"<span style='color:{theme.TEXT_MUTED};'>↳</span> {member_html}</p>"
    )


def _html_block_section(title: str, blocks: list[str]) -> str:
    if not blocks:
        return ""
    return (
        f"<div style='font-size:12px; font-weight:700; color:{theme.TEXT_MAIN}; "
        "margin:8px 0 3px;'>"
        f"{escape(title)}</div>"
        f"{''.join(blocks)}"
    )


def _html_open_dimension_item(
    taxonomy: Any, item: Any, languages: list[str], show_qnames: bool,
) -> str:
    if not isinstance(item, dict):
        return ""
    dim = item.get("dimension")
    if dim is None:
        return ""
    dim = _display_name(_resolve_label(taxonomy, dim, languages), dim, show_qnames, bold=True)
    options = tuple(item.get("options") or ())
    if item.get("typed"):
        return _html_dimension_item(
            dim,
            escape("Valor tipado sin asignar" if languages[0] == "es" else "Unassigned typed value"),
        )
    if not options:
        return _html_dimension_item(
            dim,
            escape("Sin valores disponibles" if languages[0] == "es" else "No available values"),
        )
    option_lines = []
    for option in options[:_MAX_TOOLTIP_OPTIONS]:
        option_lines.append(
            "<div style='margin:1px 0;'>"
            f"{_display_name(_resolve_label(taxonomy, option, languages), option, show_qnames)}"
            "</div>"
        )
    remaining = len(options) - len(option_lines)
    if remaining > 0:
        option_lines.append(
            f"<div style='color:{theme.TEXT_MUTED}; margin-top:3px;'>+ {remaining} more values</div>"
        )
    return _html_dimension_item(dim, "".join(option_lines))


class TableBodyModel(QAbstractTableModel):
    """Qt model backing the body QTableView."""

    def __init__(
        self,
        layout: ComputedTableLayout,
        parent: Any = None,
        language_preference: list[str] | None = None,
    ) -> None:
        super().__init__(parent)
        self._layout = layout
        self._language_preference = list(language_preference or _TOOLTIP_LANG_PREF)
        self._formatter: Any = None  # set by XbrlTableView when taxonomy is available
        self._taxonomy: Any = None
        self._open_key_handler: Any = None
        self.show_cell_qnames = False

    def set_formatter(self, formatter: Any, taxonomy: Any) -> None:
        """Inject FactFormatter for DisplayRole formatting."""
        self._formatter = formatter
        self._taxonomy = taxonomy
        if self.rowCount() and self.columnCount():
            self.dataChanged.emit(
                self.index(0, 0),
                self.index(self.rowCount() - 1, self.columnCount() - 1),
                [Qt.ItemDataRole.DisplayRole],
            )

    def set_open_key_handler(self, handler: Any) -> None:
        self._open_key_handler = handler

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:  # noqa: B008
        if parent.isValid():
            return 0
        return self._layout.row_header.leaf_count

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:  # noqa: B008
        if parent.isValid():
            return 0
        return self._layout.column_header.leaf_count

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if not index.isValid():
            return None
        row = index.row()
        col = index.column()
        if row >= len(self._layout.body) or col >= len(self._layout.body[row]):
            return None
        cell = self._layout.body[row][col]

        if role == Qt.ItemDataRole.DisplayRole:
            if cell.cell_kind == "open-key":
                if cell.open_key_text:
                    return cell.open_key_text
                if cell.open_key_member is None:
                    return ""
                if self._taxonomy is not None:
                    resolved = self._taxonomy.labels.resolve(cell.open_key_member)
                    if resolved != str(cell.open_key_member):
                        return resolved
                return getattr(cell.open_key_member, "local_name", str(cell.open_key_member))
            if cell.cell_kind == "placeholder":
                return ""
            if cell.fact_value is None:
                return ""
            if self._formatter is not None and cell.coordinate.concept is not None:
                return self._formatter.format(cell.fact_value, cell.coordinate.concept, cell.fact_decimals)
            return cell.fact_value

        if role == Qt.ItemDataRole.UserRole:
            if cell.cell_kind == "open-key":
                if cell.open_key_text:
                    return cell.open_key_text
                if cell.open_key_member is None:
                    return ""
                if self._taxonomy is not None:
                    resolved = self._taxonomy.labels.resolve(cell.open_key_member)
                    if resolved != str(cell.open_key_member):
                        return resolved
                return getattr(cell.open_key_member, "local_name", str(cell.open_key_member))
            return cell.fact_value

        if role == CELL_CODE_ROLE:
            if cell.cell_kind == "placeholder" and cell.coordinate.concept is not None and not cell.is_excluded:
                return cell.cell_code
            if cell.cell_kind == "fact" and cell.is_applicable and not cell.is_excluded:
                return cell.cell_code
            return None

        if role == OPEN_KEY_ROLE and cell.cell_kind == "open-key":
            return {
                "signature": cell.open_key_signature,
                "dimension": cell.open_key_dimension,
                "member": cell.open_key_member,
                "text": cell.open_key_text,
                "options": cell.open_key_options,
            }

        if role == FACT_OPTIONS_ROLE and cell.fact_options:
            return cell.fact_options

        if role == Qt.ItemDataRole.BackgroundRole:
            if cell.cell_kind == "open-key":
                return _COLOR_HAS_FACT
            if not cell.is_applicable:
                return _COLOR_NOT_APPLICABLE
            if cell.is_excluded:
                return _COLOR_EXCLUDED
            if cell.is_duplicate:
                return _COLOR_DUPLICATE
            return _COLOR_HAS_FACT

        if role == Qt.ItemDataRole.TextAlignmentRole:
            if cell.cell_kind == "open-key":
                return int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            if self._taxonomy is not None and cell.coordinate.concept is not None:
                concept_def = self._taxonomy.concepts.get(cell.coordinate.concept)
                if concept_def is not None:
                    type_qname = concept_def.data_type
                    local = str(type_qname).split("}")[-1].split(":")[-1] if type_qname else ""
                    if local in _NUMERIC_TYPE_LOCALS:
                        return int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            return int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)

        if role == Qt.ItemDataRole.ToolTipRole:
            spanish = self._language_preference[:1] == ["es"]
            show_qnames = self.show_cell_qnames

            def label_for(es: str, en: str) -> str:
                return es if spanish else en

            open_dimension_rows = [
                block
                for item in cell.open_dimension_info
                if isinstance(item, dict)
                and item.get("dimension") not in cell.coordinate.explicit_dimensions
                and item.get("dimension") not in cell.coordinate.typed_dimensions
                and (block := _html_open_dimension_item(self._taxonomy, item, self._language_preference, show_qnames))
            ]
            if cell.cell_kind == "open-key":
                rows = []
                if cell.open_key_dimension is not None:
                    dim_label = _resolve_label(self._taxonomy, cell.open_key_dimension, self._language_preference)
                    rows.append(
                        _html_row(
                            "Dimension",
                            (
                                _display_name(dim_label, cell.open_key_dimension, show_qnames, bold=True)
                            ),
                        )
                    )
                if cell.open_key_member is not None:
                    mem_label = _resolve_label(self._taxonomy, cell.open_key_member, self._language_preference)
                    rows.append(
                        _html_row(
                            "Selected member",
                            (
                                _display_name(mem_label, cell.open_key_member, show_qnames, bold=True)
                            ),
                        )
                    )
                elif cell.open_key_text:
                    rows.append(_html_row("Selected value", escape(cell.open_key_text)))
                if cell.open_key_options:
                    option_items = []
                    for option in cell.open_key_options[:_MAX_TOOLTIP_OPTIONS]:
                        option_items.append(
                            "<div style='margin:1px 0;'>"
                            f"<b>{escape(_resolve_label(self._taxonomy, option, self._language_preference))}</b>"
                            f"<span style='color:{theme.TEXT_SUBTLE};'> {escape(_qname_to_clark(option))}</span>"
                            "</div>"
                        )
                    remaining = len(cell.open_key_options) - len(option_items)
                    if remaining > 0:
                        option_items.append(
                            f"<div style='color:{theme.TEXT_MUTED}; margin-top:3px;'>"
                            f"+ {remaining} more values</div>"
                        )
                    rows.append(_html_row("Allowed values", "".join(option_items)))
                if not rows:
                    return None
                return (
                    "<qt>"
                    f"<div style='background:{theme.SURFACE_BG}; color:{theme.TEXT_MAIN}; "
                    f"border:1px solid {theme.BORDER}; padding:8px; min-width:280px;'>"
                    f"<div style='font-size:13px; font-weight:700; margin-bottom:4px;'>Open Row Key</div>"
                    f"{_mode_switch(show_qnames, spanish)}"
                    f"{_html_section(label_for('Selección', 'Selection'), rows)}"
                    f"{_html_block_section('Open Dimensions', open_dimension_rows)}"
                    "</div></qt>"
                )
            coord = cell.coordinate
            concept_rows = []
            copy_lines: list[str] = []
            metric_meta: list[str] = []
            if coord.concept is not None:
                label = ""
                if self._taxonomy is not None:
                    label = _resolve_label(self._taxonomy, coord.concept, self._language_preference)
                data_type = None
                period_type = None
                balance = None
                if self._taxonomy is not None:
                    concept_def = self._taxonomy.concepts.get(coord.concept)
                    if concept_def is not None:
                        data_type = getattr(concept_def, "data_type", None)
                        period_type = getattr(concept_def, "period_type", None)
                        balance = getattr(concept_def, "balance", None)
                copy_lines.append(f"{label_for('Métrica', 'Metric')}: {_qname_to_clark(coord.concept)}")
                concept_rows.append(
                    f"<p style='margin:2px 0 3px;'>"
                    f"{_display_name(label or str(coord.concept), coord.concept, show_qnames, bold=True)}</p>"
                )
                if data_type:
                    metric_meta.append(_technical_qname(data_type, full=show_qnames))
                if period_type:
                    metric_meta.append(escape({"instant": "Instante", "duration": "Duración"}.get(period_type, period_type) if spanish else period_type))
                if balance:
                    metric_meta.append(escape({"debit": "Debe", "credit": "Haber"}.get(balance, balance) if spanish else balance))

            dimension_rows = []
            if coord.explicit_dimensions:
                for dim, mem in coord.explicit_dimensions.items():
                    dim_label = _resolve_label(self._taxonomy, dim, self._language_preference)
                    mem_label = _resolve_label(self._taxonomy, mem, self._language_preference)
                    dimension_rows.append(
                        _html_dimension_item(
                            _display_name(dim_label, dim, show_qnames, bold=True),
                            _display_name(mem_label, mem, show_qnames),
                        )
                    )
                    copy_lines.append(f"{_qname_to_clark(dim)} = {_qname_to_clark(mem)}")
            if coord.typed_dimensions:
                for dim, value in coord.typed_dimensions.items():
                    dim_label = _resolve_label(self._taxonomy, dim, self._language_preference)
                    typed_element = (coord.typed_dimension_elements or {}).get(dim)
                    shown = f"<b>{escape(str(value))}</b> · {label_for('Valor tipado', 'Typed value')}"
                    copied = f"{_qname_to_clark(dim)} = {value}"
                    if typed_element is not None:
                        if show_qnames:
                            shown += f" &nbsp;{_technical_qname(typed_element, full=True)}"
                        copied += f" ({_qname_to_clark(typed_element)})"
                    dimension_rows.append(_html_dimension_item(
                        _display_name(dim_label, dim, show_qnames, bold=True), shown,
                    ))
                    copy_lines.append(copied)
            dimension_rows.extend(open_dimension_rows)

            allowed_rows = []
            if cell.fact_options:
                visible_options = cell.fact_options[:_MAX_TOOLTIP_OPTIONS]
                option_items = []
                for option in visible_options:
                    option_text = str(option)
                    qname = _parse_option_qname(option_text, self._taxonomy)
                    if qname is not None:
                        label = _resolve_label(self._taxonomy, qname, self._language_preference)
                        option_html = _display_name(label, qname, show_qnames)
                    else:
                        option_html = escape(option_text if show_qnames else _display_raw_option(option_text))
                    option_items.append(f"<div style='margin:1px 0;'>{option_html}</div>")
                remaining = len(cell.fact_options) - len(visible_options)
                if remaining > 0:
                    option_items.append(
                        f"<div style='color:{theme.TEXT_MUTED}; margin-top:3px;'>"
                        f"+ {remaining} more values</div>"
                    )
                allowed_rows.append(_html_row("Values", "".join(option_items)))

            context_rows = []
            if cell.dimensional_issue:
                context_rows.append(_html_row(label_for("No declarable", "Not reportable"), escape(cell.dimensional_issue)))
            if coord.period_override is not None:
                context_rows.append(_html_row(label_for("Periodo", "Period"), escape(str(coord.period_override))))

            sections = "".join(
                [
                    _html_block_section(label_for("Métrica", "Metric"), concept_rows),
                    (f"<p style='color:{theme.TEXT_SUBTLE}; font-size:11px;'>"
                     + " · ".join(metric_meta) + "</p>") if metric_meta else "",
                    _html_block_section(label_for("Dimensiones", "Dimensions"), dimension_rows),
                    _html_section(label_for("Valores admitidos", "Allowed Values"), allowed_rows),
                    _html_section(label_for("Contexto", "Context"), context_rows),
                ]
            )
            if not sections:
                return None
            row_levels = self._layout.row_header.levels
            col_levels = self._layout.column_header.ordered_leaves
            row_code = row_levels[row][0].rc_code if row < len(row_levels) and row_levels[row] else None
            col_code = col_levels[col].rc_code if col < len(col_levels) else None
            address = " · ".join(
                f"{name} {code}" for name, code in (
                    (label_for("Fila", "Row"), row_code), (label_for("Columna", "Column"), col_code),
                ) if code
            )
            heading = label_for("Casilla", "Cell") + f" {cell.cell_code}" if (
                cell.cell_code and cell.is_applicable and not cell.is_excluded
            ) else label_for("Detalle de casilla", "Cell details")
            copy_all = _copy_link("\n".join(copy_lines), label_for("⧉ Copiar", "⧉ Copy")) if copy_lines else ""
            return (
                "<qt>"
                f"<div style='background:{theme.SURFACE_BG}; color:{theme.TEXT_MAIN};'>"
                f"<p style='margin:0 0 3px; font-size:13px;'><b>{escape(heading)}</b> &nbsp;{copy_all}</p>"
                f"<p style='margin:0; color:{theme.TEXT_MUTED};'>{escape(address)}</p>"
                f"{_mode_switch(show_qnames, spanish)}{sections}"
                "</div></qt>"
            )

        return None

    def flags(self, index: QModelIndex) -> Qt.ItemFlag:
        if not index.isValid():
            return Qt.ItemFlag.NoItemFlags
        base = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
        row, col = index.row(), index.column()
        if row < len(self._layout.body) and col < len(self._layout.body[row]):
            cell = self._layout.body[row][col]
            if cell.cell_kind == "open-key" or cell.is_applicable and not cell.is_excluded:
                base |= Qt.ItemFlag.ItemIsEditable
        return base

    def setData(self, index: QModelIndex, value: Any, role: int = Qt.ItemDataRole.EditRole) -> bool:
        if role != Qt.ItemDataRole.EditRole or not index.isValid():
            return False
        row = index.row()
        col = index.column()
        if row >= len(self._layout.body) or col >= len(self._layout.body[row]):
            return False
        cell = self._layout.body[row][col]
        if cell.cell_kind != "open-key" or self._open_key_handler is None:
            return False
        if not isinstance(value, str):
            return False
        changed = bool(self._open_key_handler(row, col, value))
        if changed:
            self.dataChanged.emit(index, index, [Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.UserRole])
        return changed

    def headerData(self, section: int, orientation: Qt.Orientation, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if role == Qt.ItemDataRole.DisplayRole:
            return str(section + 1)
        return None
