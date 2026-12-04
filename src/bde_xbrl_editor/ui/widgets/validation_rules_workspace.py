"""Full-width taxonomy rule catalogue, separate from instance validation results."""

from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QSortFilterProxyModel, Qt, Signal
from PySide6.QtGui import QFontDatabase
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSplitter,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from bde_xbrl_editor.taxonomy.models import FormulaAssertion, TaxonomyStructure
from bde_xbrl_editor.ui import theme
from bde_xbrl_editor.ui.widgets.compact_label import CompactLabel
from bde_xbrl_editor.ui.widgets.validation_operands import ValidationOperands
from bde_xbrl_editor.validation.formula.details import (
    build_operand_summaries,
    format_assertion_expression,
    format_assertion_type,
)

_COLUMNS = ("Código", "Regla", "Tabla", "Severidad")


@dataclass(frozen=True)
class _RuleRow:
    assertion: FormulaAssertion
    description: str
    table_id: str | None
    table_label: str
    severity: str
    searchable: str


class _RuleModel(QAbstractTableModel):
    def __init__(self, parent):
        super().__init__(parent)
        self.rows: list[_RuleRow] = []

    def rowCount(self, parent=QModelIndex()):  # noqa: B008
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):  # noqa: B008
        return 0 if parent.isValid() else len(_COLUMNS)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if role == Qt.ItemDataRole.DisplayRole and orientation == Qt.Orientation.Horizontal:
            return _COLUMNS[section]
        return None

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        row = self.rows[index.row()]
        if role == Qt.ItemDataRole.DisplayRole:
            return (row.assertion.assertion_id, row.description, row.table_label, row.severity)[index.column()]
        if role == Qt.ItemDataRole.ToolTipRole:
            return (row.table_id or "Sin tabla asociada") if index.column() == 2 else row.description
        return None

    def set_taxonomy(self, taxonomy: TaxonomyStructure):
        aliases: dict[str, set[str]] = {}
        # Prefer exact IDs. Only use display codes when they identify a single table.
        tables = {table.table_id: table for table in taxonomy.tables}
        for table in tables.values():
            for value in (table.table_id, table.table_code, table.display_code):
                if value:
                    aliases.setdefault(value.casefold(), set()).add(table.table_id)

        rows = []
        for assertion in taxonomy.formula_assertion_set.assertions:
            table_id = assertion.table_id
            if table_id not in tables:
                candidates = aliases.get((table_id or "").casefold(), set())
                if not candidates:
                    candidates = aliases.get((assertion.table_label or "").casefold(), set())
                table_id = next(iter(candidates)) if len(candidates) == 1 else None
            table = tables.get(table_id)
            table_label = (table.table_code or table.table_id) if table else "—"
            description = (assertion.label or "").strip()
            if not description or description.casefold() == assertion.assertion_id.casefold():
                description = next(
                    (resource.text.strip() for resource in assertion.message_resources if resource.text.strip()),
                    "Sin descripción",
                )
            severity = str(getattr(assertion.severity, "value", assertion.severity) or "—")
            severity = {"error": "Error", "warning": "Aviso", "info": "Información"}.get(
                severity.casefold(), severity,
            )
            terms = f"{assertion.assertion_id} {description} {table_label} {table_id or ''}"
            rows.append(_RuleRow(assertion, description, table_id, table_label, severity, terms.casefold()))
        self.beginResetModel()
        self.rows = rows
        self.endResetModel()


class _RuleFilter(QSortFilterProxyModel):
    def __init__(self, parent):
        super().__init__(parent)
        self.terms: list[str] = []
        self.scope = "all"
        self.table_id: str | None = None

    def filterAcceptsRow(self, row, parent):
        item = self.sourceModel().rows[row]
        if self.scope == "current" and (self.table_id is None or item.table_id != self.table_id):
            return False
        if self.scope == "unmapped" and item.table_id is not None:
            return False
        return all(term in item.searchable for term in self.terms)


class ValidationRulesWorkspace(QWidget):
    """Master/detail view over reusable model rows, with inspectable XPath."""

    table_requested = Signal(str)

    def __init__(self, taxonomy: TaxonomyStructure, *, missing=(), parent=None):
        super().__init__(parent)
        self.setObjectName("RulesWorkspace")
        self.setStyleSheet(
            f"QWidget#RulesWorkspace {{ background: {theme.WINDOW_BG}; }}"
            f"QFrame#RulesCard {{ background: {theme.SURFACE_BG}; "
            f"border: 1px solid {theme.BORDER}; border-radius: 8px; }}"
            f"QTableView {{ border: 0; background: {theme.SURFACE_BG}; "
            f"alternate-background-color: {theme.SURFACE_ALT_BG}; "
            f"selection-background-color: {theme.ACCENT_SOFT}; selection-color: {theme.TEXT_MAIN}; }}"
            f"QHeaderView::section {{ background: {theme.SURFACE_ALT_BG}; "
            f"border: 0; padding: 7px; color: {theme.TEXT_MUTED}; }}"
            f"QWidget#RulesDetailBody {{ background: {theme.SURFACE_BG}; }}"
            f"QPlainTextEdit {{ background: {theme.INPUT_BG}; "
            f"border: 1px solid {theme.BORDER}; border-radius: 5px; padding: 5px; }}"
        )
        self._selected_key: str | None = None
        self._updating = False
        self._pending = False
        self._progress = ""
        self._failure = ""

        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 14, 16, 14)
        outer.setSpacing(9)
        top = QHBoxLayout()
        heading = QLabel("Reglas de validación")
        heading.setStyleSheet(f"font-size: 19px; font-weight: 700; color: {theme.TEXT_MAIN};")
        top.addWidget(heading, stretch=1)
        self._count = CompactLabel()
        self._count.setStyleSheet(f"color: {theme.TEXT_MUTED};")
        top.addWidget(self._count)
        outer.addLayout(top)
        self._status = CompactLabel()
        self._status.setStyleSheet(f"color: {theme.TEXT_MUTED};")
        outer.addWidget(self._status)

        if missing:
            warning = QHBoxLayout()
            note = CompactLabel(f"{len(missing)} referencia(s) de validación no disponibles")
            note.setStyleSheet(f"color: {theme.WARNING_FG}; font-weight: 600;")
            warning.addWidget(note, stretch=1)
            toggle = QPushButton("Ver referencias")
            toggle.setCheckable(True)
            warning.addWidget(toggle)
            outer.addLayout(warning)
            urls = QPlainTextEdit("\n".join(missing))
            urls.setReadOnly(True)
            urls.setMaximumHeight(90)
            urls.hide()
            toggle.toggled.connect(urls.setVisible)
            outer.addWidget(urls)

        self._model = _RuleModel(self)
        self._filter = _RuleFilter(self)
        self._filter.setSourceModel(self._model)
        left = QFrame()
        left.setObjectName("RulesCard")
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(9, 9, 9, 9)
        filters = QHBoxLayout()
        self._query = QLineEdit()
        self._query.setClearButtonEnabled(True)
        self._query.setPlaceholderText("Buscar por código, descripción o tabla")
        self._query.setAccessibleName("Buscar reglas")
        self._scope = QComboBox()
        self._scope.setAccessibleName("Ámbito de las reglas")
        self._scope.addItem("Todas", "all")
        self._scope.addItem("De esta tabla", "current")
        self._scope.addItem("Sin tabla asociada", "unmapped")
        filters.addWidget(self._query, stretch=1)
        filters.addWidget(self._scope)
        left_layout.addLayout(filters)
        self._table = QTableView()
        self._table.setAccessibleName("Catálogo de reglas")
        self._table.setModel(self._filter)
        self._table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self._table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._table.setAlternatingRowColors(True)
        self._table.setShowGrid(False)
        self._table.verticalHeader().hide()
        self._table.verticalHeader().setDefaultSectionSize(27)
        header = self._table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        for column, width in ((0, 100), (2, 70), (3, 73)):
            self._table.setColumnWidth(column, width)
        left_layout.addWidget(self._table, stretch=1)

        right = QFrame()
        right.setObjectName("RulesCard")
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(12, 12, 12, 12)
        detail_top = QHBoxLayout()
        self._id = CompactLabel("Detalle de la regla")
        self._id.setStyleSheet(f"font-size: 15px; font-weight: 700; color: {theme.TEXT_MAIN};")
        detail_top.addWidget(self._id, stretch=1)
        self._go = QPushButton("Ir a la tabla")
        self._go.clicked.connect(self._go_to_table)
        detail_top.addWidget(self._go)
        right_layout.addLayout(detail_top)

        scroll = QScrollArea()
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        detail = QWidget()
        detail.setObjectName("RulesDetailBody")
        body = QVBoxLayout(detail)
        body.setContentsMargins(0, 0, 4, 0)
        self._description = QLabel()
        self._description.setTextFormat(Qt.TextFormat.PlainText)
        self._description.setWordWrap(True)
        self._description.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        body.addWidget(self._description)
        self._meta = CompactLabel()
        self._meta.setStyleSheet(f"color: {theme.TEXT_MUTED};")
        body.addWidget(self._meta)
        formula_bar = QHBoxLayout()
        formula_bar.addWidget(QLabel("Fórmula / XPath"), stretch=1)
        self._copy = QPushButton("Copiar")
        self._copy.clicked.connect(lambda: QApplication.clipboard().setText(self._expression.toPlainText()))
        formula_bar.addWidget(self._copy)
        body.addLayout(formula_bar)
        self._expression = self._code_box(68)
        body.addWidget(self._expression)
        self._operands_title = QLabel("Operandos")
        body.addWidget(self._operands_title)
        self._operands = ValidationOperands()
        self._operands.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        body.addWidget(self._operands, stretch=1)
        self._precondition_title = QLabel("Precondición")
        body.addWidget(self._precondition_title)
        self._precondition = self._code_box(75)
        body.addWidget(self._precondition)
        scroll.setWidget(detail)
        right_layout.addWidget(scroll, stretch=1)

        split = QSplitter(Qt.Orientation.Horizontal)
        split.setChildrenCollapsible(False)
        split.addWidget(left)
        split.addWidget(right)
        split.setStretchFactor(0, 6)
        split.setStretchFactor(1, 4)
        split.setSizes([590, 400])
        outer.addWidget(split, stretch=1)

        self._table.selectionModel().currentRowChanged.connect(self._selection_changed)
        self._query.textChanged.connect(self._apply_filters)
        self._scope.currentIndexChanged.connect(self._apply_filters)
        self.set_taxonomy(taxonomy)

    @staticmethod
    def _code_box(height: int | None = None) -> QPlainTextEdit:
        box = QPlainTextEdit()
        box.setReadOnly(True)
        box.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
        if height is not None:
            box.setFixedHeight(height)
        return box

    def set_taxonomy(self, taxonomy: TaxonomyStructure) -> None:
        self._labels = taxonomy.labels
        self._pending = getattr(taxonomy, "deferred_formula_plan", None) is not None
        if not self._pending:
            self._progress = ""
            self._failure = ""
        self._updating = True
        self._model.set_taxonomy(taxonomy)
        self._updating = False
        self._restore_selection()
        self._update_status()

    def set_progress(self, message: str) -> None:
        self._pending = True
        self._failure = ""
        self._progress = message
        self._update_status()

    def set_failure(self, message: str) -> None:
        self._failure = message
        self._update_status()

    def set_current_table(self, table_id: str) -> None:
        self._filter.table_id = table_id
        if self._filter.scope == "current":
            self._apply_filters()

    def _apply_filters(self) -> None:
        self._updating = True
        self._filter.terms = self._query.text().casefold().split()
        self._filter.scope = self._scope.currentData()
        self._filter.invalidate()
        self._updating = False
        self._restore_selection()
        self._update_status()

    def _selected(self) -> _RuleRow | None:
        index = self._filter.mapToSource(self._table.currentIndex())
        return self._model.rows[index.row()] if index.isValid() else None

    def _restore_selection(self) -> None:
        index = QModelIndex()
        if self._selected_key:
            for i, row in enumerate(self._model.rows):
                if row.assertion.assertion_id == self._selected_key:
                    index = self._filter.mapFromSource(self._model.index(i, 0))
                    break
        if not index.isValid() and self._filter.rowCount():
            index = self._filter.index(0, 0)
        self._updating = True
        self._table.setCurrentIndex(index)
        self._updating = False
        self._show_detail(self._selected())

    def _selection_changed(self, current, previous) -> None:
        if self._updating:
            return
        row = self._selected()
        if row is not None:
            self._selected_key = row.assertion.assertion_id
        self._show_detail(row)

    def _show_detail(self, row: _RuleRow | None) -> None:
        self._go.setEnabled(row is not None and row.table_id is not None)
        if row is None:
            self._id.setText("Detalle de la regla")
            self._description.setText("Selecciona una regla para inspeccionarla.")
            self._meta.clear()
            for box in (self._expression, self._precondition):
                box.clear()
            self._operands_title.setText("Operandos")
            self._operands.set_operands(None)
            self._copy.setEnabled(False)
            self._precondition_title.hide()
            self._precondition.hide()
            return
        assertion = row.assertion
        expression = format_assertion_expression(assertion)
        precondition = assertion.precondition_xpath or "—"
        self._id.setText(assertion.assertion_id)
        self._description.setText(row.description)
        self._meta.setText(f"{format_assertion_type(assertion)}  ·  {row.severity}  ·  Tabla: {row.table_label}")
        self._expression.setPlainText(expression)
        operands = build_operand_summaries(assertion, self._labels)
        self._operands_title.setText(f"Operandos ({len(operands)})")
        self._operands.set_operands(assertion.assertion_id, operands)
        self._precondition.setPlainText(precondition)
        has_precondition = precondition != "—"
        self._precondition_title.setVisible(has_precondition)
        self._precondition.setVisible(has_precondition)
        self._copy.setEnabled(expression != "—")

    def _go_to_table(self) -> None:
        row = self._selected()
        if row is not None and row.table_id:
            self.table_requested.emit(row.table_id)

    def _update_status(self) -> None:
        count = len(self._model.rows)
        shown = self._filter.rowCount()
        count_label = f"{shown} de {count} reglas" if shown != count else f"{count} reglas"
        self._count.setText("Preparando catálogo…" if self._pending and not count and not self._failure else count_label)
        if self._failure:
            status = f"No se pudieron cargar todas las reglas: {self._failure}"
        elif self._pending:
            status = self._progress or "Cargando reglas en segundo plano…"
        elif not count:
            status = "Esta taxonomía no tiene reglas de validación."
        elif self._filter.scope == "current" and self._filter.table_id is None:
            status = "Selecciona primero una tabla."
        elif not shown:
            status = "No hay reglas que coincidan con el filtro."
        else:
            status = "Reglas de la taxonomía. Para comprobar un fichero, abre una instancia."
        self._status.setText(status)
