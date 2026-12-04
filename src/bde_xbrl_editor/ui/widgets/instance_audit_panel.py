"""Virtualised instance audit reports for the shared validation dock."""

from threading import Event

from PySide6.QtCore import (
    QAbstractTableModel,
    QModelIndex,
    QObject,
    QRunnable,
    Qt,
    QThreadPool,
    Signal,
    Slot,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from bde_xbrl_editor.ui.instance_audit import audit_snapshot


class _AuditModel(QAbstractTableModel):
    HEADERS = ("Resultado", "Concepto / casilla", "Contexto / vista", "Encontrado", "Esperado")

    def __init__(self, parent):
        super().__init__(parent)
        self.rows = ()

    def rowCount(self, parent=QModelIndex()):  # noqa: B008
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):  # noqa: B008
        return 0 if parent.isValid() else len(self.HEADERS)

    def headerData(self, section, orientation, role):
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return self.HEADERS[section]
        return None

    def data(self, index, role):
        if not index.isValid():
            return None
        row = self.rows[index.row()]
        if role == Qt.ItemDataRole.DisplayRole:
            return (row.status, row.item, row.location, row.actual, row.expected)[index.column()]
        if role == Qt.ItemDataRole.ToolTipRole:
            return row.detail
        return None

    def set_rows(self, rows):
        self.beginResetModel()
        self.rows = rows
        self.endResetModel()


class InstanceAuditPanel(QWidget):
    navigate = Signal(object)
    cancel = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("InstanceAuditPanel")
        layout = QVBoxLayout(self)
        self.header = QLabel()
        self.header.setTextFormat(Qt.TextFormat.PlainText)
        self.header.setWordWrap(True)
        toolbar = QHBoxLayout()
        self.validate_button = QPushButton("Validate")
        toolbar.addWidget(self.validate_button)
        toolbar.addWidget(self.header, stretch=1)
        layout.addLayout(toolbar)
        self.table = QTableView()
        self.model = _AuditModel(self.table)
        self.table.setModel(self.model)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setColumnWidth(0, 170)
        self.table.setColumnWidth(1, 260)
        self.table.setColumnWidth(2, 175)
        self.table.selectionModel().currentRowChanged.connect(self._selection)
        self.table.doubleClicked.connect(lambda _index: self._navigate())
        layout.addWidget(self.table, stretch=1)
        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        self.details.setMaximumHeight(96)
        layout.addWidget(self.details)
        self.go = QPushButton("Ir a la tabla")
        self.go.clicked.connect(self._navigate)
        layout.addWidget(self.go, alignment=Qt.AlignmentFlag.AlignLeft)
        self.stop = QPushButton("Cancelar")
        self.stop.clicked.connect(self.cancel.emit)
        layout.addWidget(self.stop, alignment=Qt.AlignmentFlag.AlignLeft)
        self.reset("")

    def reset(self, message, *, running=False):
        self.header.setText(message)
        self.header.setToolTip("")
        self.model.set_rows(())
        self.details.clear()
        self.go.setEnabled(False)
        self.validate_button.setEnabled(not running)
        self.stop.setVisible(running)

    def display_report(self, report, *, silver=False):
        self.reset(report.summary + (
            f" · Revisión parcial: {len(report.incomplete)} avisos." if report.incomplete else ""
        ))
        self.header.setToolTip("\n".join(report.incomplete))
        self.table.setColumnHidden(4, not silver)
        self.model.set_rows(report.rows)
        if report.rows:
            self.table.selectRow(0)
            self.table.setCurrentIndex(self.model.index(0, 0))

    def _selection(self, current, previous):
        if not current.isValid():
            self.go.setEnabled(False)
            self.details.clear()
            return
        row = self.model.rows[current.row()]
        self.details.setPlainText("\n\n".join(filter(None, (row.detail, row.xml))))
        self.go.setEnabled(row.target is not None)
        self.go.setText("Ir a la casilla" if row.target and row.target.row is not None else "Ir a la tabla")

    def _navigate(self):
        current = self.table.currentIndex()
        if current.isValid() and (target := self.model.rows[current.row()].target) is not None:
            self.navigate.emit(target)


class _AuditSignals(QObject):
    progress = Signal(int, str)
    finished = Signal(int, object, str)


class _AuditJob(QRunnable):
    def __init__(self, token, operation, instance, taxonomy, language, cancelled):
        super().__init__()
        self.token = token
        self.operation = operation
        self.instance = instance
        self.taxonomy = taxonomy
        self.language = language
        self.cancelled = cancelled
        self.signals = _AuditSignals()

    def run(self):
        try:
            result = self.operation(
                self.instance, self.taxonomy, self.cancelled.is_set,
                lambda progress: self.signals.progress.emit(self.token, progress), self.language,
            )
        except Exception as exc:  # noqa: BLE001
            self.signals.finished.emit(self.token, None, str(exc))
            return
        self.signals.finished.emit(self.token, result, "")


class InstanceAuditController(QObject):
    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self._pages = {}
        self.panel = None
        self.pending = None
        self._token = 0
        self._cancelled = Event()
        self._silver = False
        self._running = False

    def add_page(self, tabs, label, action, *, silver=False):
        panel = InstanceAuditPanel(tabs)
        panel.reset("Pulsa Validate para ejecutar esta comprobación.")
        panel.validate_button.setToolTip(action.text().rstrip('…'))
        panel.validate_button.clicked.connect(action.trigger)
        panel.cancel.connect(self._cancel_run)
        panel.navigate.connect(self.navigate)
        tabs.addTab(panel, label)
        self._pages[silver] = panel

    def _cancel_run(self):
        self._token += 1
        self._cancelled.set()
        self.pending = None
        if self._running:
            self.panel.reset("Comprobación cancelada.")
        self._running = False

    def stop_run(self):
        self._cancel_run()
        for page in self._pages.values():
            page.reset("Pulsa Validate para ejecutar esta comprobación.")

    def open(self, operation, *, silver=False):
        window = self.window
        if window._current_instance is None or window._current_taxonomy is None:
            return
        window._ensure_validation_panel()
        if self._running and self._silver == silver:
            window._validation_tabs.setCurrentWidget(self.panel)
            window._show_validation_panel()
            return
        self._cancel_run()
        self._silver = silver
        self.panel = self._pages[silver]
        self.panel.reset("Preparando comprobación…", running=True)
        window._validation_tabs.setCurrentWidget(self.panel)
        window._show_validation_panel()
        self._running = True
        self._cancelled = Event()
        job = _AuditJob(self._token, operation, audit_snapshot(window._current_instance),
                        window._current_taxonomy, window._current_language_preference(), self._cancelled)
        job.signals.progress.connect(self._progress)
        job.signals.finished.connect(self._complete)
        QThreadPool.globalInstance().start(job)

    @Slot(int, str)
    def _progress(self, token, message):
        if token == self._token:
            self.panel.header.setText(message)

    @Slot(int, object, str)
    def _complete(self, token, result, error):
        if token != self._token:
            return
        self._running = False
        if error or result is None:
            self.panel.reset(f"No se pudo completar la comprobación: {error}" if error else "Comprobación cancelada.")
        else:
            self.panel.display_report(result, silver=self._silver)

    @Slot(object)
    def navigate(self, target):
        window = self.window
        if window._current_instance is None or window._table_view is None or window._sidebar is None:
            return
        table = window._sidebar.select_table_by_id(target.table_id)
        if table is None:
            window.statusBar().showMessage("El estado indicado no está en el visor.")
            return
        if target.row is None:
            return
        self.pending = target
        window._table_view.request_table(
            table, window._current_taxonomy, window._current_instance, audit_target=target,
        )

    def layout_ready(self, layout):
        target = self.pending
        if target is None or target.table_id != layout.table_id:
            return
        self.pending = None
        if not self.window._table_view.select_audit_cell(target):
            self.window.statusBar().showMessage("La casilla no coincide con la vista actual; vuelve a comprobar.")
