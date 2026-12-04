"""InstanceCreationWizard — QWizard subclass for the 4-step instance creation flow."""

from __future__ import annotations

import logging
from queue import Empty, SimpleQueue
from threading import Event, Thread

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QWidget, QWizard

from bde_xbrl_editor.instance.factory import InstanceFactory
from bde_xbrl_editor.instance.models import XbrlInstance
from bde_xbrl_editor.instance.silver import populate_silver
from bde_xbrl_editor.taxonomy.models import TaxonomyStructure
from bde_xbrl_editor.ui.widgets.instance_creation_wizard.page_dimensional import (
    DimensionalPage,
)
from bde_xbrl_editor.ui.widgets.instance_creation_wizard.page_entity_period import (
    EntityPeriodPage,
)
from bde_xbrl_editor.ui.widgets.instance_creation_wizard.page_save import SavePage
from bde_xbrl_editor.ui.widgets.instance_creation_wizard.page_table_selection import (
    TableSelectionPage,
)

_LOG = logging.getLogger(__name__)

_PAGE_ENTITY = 0
_PAGE_TABLES = 1
_PAGE_DIMS = 2
_PAGE_SAVE = 3


class InstanceCreationWizard(QWizard):
    """4-step wizard for creating a new XBRL instance.

    Usage::

        wizard = InstanceCreationWizard(taxonomy=app.current_taxonomy, parent=window)
        if wizard.exec() == QDialog.Accepted:
            instance = wizard.created_instance
    """

    def __init__(
        self, taxonomy: TaxonomyStructure, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self._taxonomy = taxonomy
        self._created_instance: XbrlInstance | None = None
        self._silver_cancel: Event | None = None
        self._silver_events: SimpleQueue | None = None
        self._silver_timer = QTimer(self)
        self._silver_timer.setInterval(80)
        self._silver_timer.timeout.connect(self._receive_silver)

        self.setWindowTitle("New XBRL Instance")
        self.setWizardStyle(QWizard.WizardStyle.ModernStyle)

        self._page_entity = EntityPeriodPage(taxonomy, self)
        self._page_tables = TableSelectionPage(taxonomy, self)
        self._page_dims = DimensionalPage(taxonomy, self)
        self._page_save = SavePage(self)

        self.setPage(_PAGE_ENTITY, self._page_entity)
        self.setPage(_PAGE_TABLES, self._page_tables)
        self.setPage(_PAGE_DIMS, self._page_dims)
        self.setPage(_PAGE_SAVE, self._page_save)

        # Assemble the instance just before the save page becomes active
        self.currentIdChanged.connect(self._on_page_changed)

    def _on_page_changed(self, page_id: int) -> None:
        self._stop_silver()
        if page_id == _PAGE_SAVE:
            self._assemble_instance()

    def _stop_silver(self) -> None:
        self._silver_timer.stop()
        if self._silver_cancel is not None:
            self._silver_cancel.set()
        self._silver_cancel = None
        self._silver_events = None

    def done(self, result: int) -> None:
        self._stop_silver()
        super().done(result)

    def _use_instance(self, instance: XbrlInstance) -> None:
        self.setProperty("assembled_instance", instance)
        self._created_instance = instance

    def _generate_silver(self, instance: XbrlInstance) -> None:
        cancelled = Event()
        messages = SimpleQueue()
        taxonomy = self._taxonomy
        self._silver_events = messages
        self._silver_cancel = cancelled
        self._page_save.update_generation(ready=False, pending=True, message="Preparing silver test data…")

        def generate() -> None:
            try:
                report = populate_silver(
                    instance, taxonomy, cancel=cancelled.is_set,
                    progress=lambda index, total: messages.put(("progress", (index, total))),
                )
                messages.put(("done", (instance, report)))
            except InterruptedError:
                return
            except Exception as exc:  # noqa: BLE001
                _LOG.exception("Silver generation failed")
                messages.put(("error", str(exc)))

        Thread(target=generate, name="silver-instance-generator", daemon=True).start()
        self._silver_timer.start()

    def _receive_silver(self) -> None:
        if self._silver_events is None:
            return
        while True:
            try:
                event, received = self._silver_events.get_nowait()
            except Empty:
                return
            if event == "progress":
                current, total = received
                self._page_save.update_generation(
                    ready=False, pending=True, message=f"Preparing silver test data: table {current}/{total}…",
                )
            elif event == "done":
                instance, report = received
                self._stop_silver()
                self._use_instance(instance)
                counts = report.count()
                self._page_save.update_generation(
                    ready=True, report=report,
                    message=(
                        f"Silver: {counts['codigo']} cell IDs, {counts['alternativo']} alternate values, "
                        f"{counts['compartido']} shared facts, {counts['omitido']} skipped entries. "
                        "A review CSV will be saved next to the XBRL."
                    ),
                )
                return
            else:
                self._stop_silver()
                self._page_save.update_generation(ready=False, message=f"Silver generation failed: {received}")
                return

    def _assemble_instance(self) -> None:
        """Call InstanceFactory with data collected from earlier pages."""
        self._created_instance = None
        self.setProperty("assembled_instance", None)
        self._page_save.update_generation(ready=False)
        try:
            entity = self._page_entity.get_entity()
            period = self._page_entity.get_period()
            agrupacion_member = self._page_entity.get_agrupacion_member()
            table_ids = self._page_tables.get_selected_table_ids()
            dim_configs = self._page_dims.get_dimensional_configs()

            factory = InstanceFactory(self._taxonomy)
            instance = factory.create(
                entity,
                period,
                table_ids,
                dim_configs,
                agrupacion_member=agrupacion_member,
                presenter_code=self._page_entity.get_presenter_code(),
            )
            if self._page_entity.wants_silver():
                self._generate_silver(instance)
            else:
                self._use_instance(instance)
                self._page_save.update_generation(ready=True)
        except Exception as exc:  # noqa: BLE001
            _LOG.exception("Instance creation failed")
            self._page_save.update_generation(ready=False, message=f"Instance creation failed: {exc}")

    @property
    def created_instance(self) -> XbrlInstance | None:
        """The newly created and saved instance, or None if wizard was cancelled."""
        return self._created_instance
