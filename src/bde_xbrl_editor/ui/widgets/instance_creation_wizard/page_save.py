"""Wizard page 4 — Save location picker and final instance assembly."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import (
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWizardPage,
)

from bde_xbrl_editor.instance.models import InstanceSaveError
from bde_xbrl_editor.instance.serializer import InstanceSerializer
from bde_xbrl_editor.instance.silver import SilverReport, save_silver_pair, silver_csv_path


class SavePage(QWizardPage):
    """Wizard page 4: choose save location and write the XBRL instance."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setTitle("Save Instance")
        self.setSubTitle("Choose where to save the new XBRL instance file.")

        layout = QVBoxLayout(self)

        path_layout = QHBoxLayout()
        self._path_edit = QLineEdit()
        self._path_edit.setPlaceholderText("Select save location…")
        self._browse_btn = QPushButton("Browse…")
        self._browse_btn.clicked.connect(self._browse)
        path_layout.addWidget(self._path_edit)
        path_layout.addWidget(self._browse_btn)
        layout.addLayout(path_layout)

        self._silver_pending = False
        self._instance_ready = False
        self._silver_report: SilverReport | None = None
        self._silver_label = QLabel()
        self._silver_label.setWordWrap(True)
        self._silver_label.hide()
        layout.addWidget(self._silver_label)

        self._error_label = QLabel()
        self._error_label.setStyleSheet("color: red;")
        self._error_label.setWordWrap(True)
        layout.addWidget(self._error_label)
        layout.addStretch()

        self.registerField("save_path*", self._path_edit)

    def _browse(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self,
            "Save XBRL Instance",
            self._path_edit.text() or ("instance_silver.xbrl" if self._silver_report is not None else ""),
            "XBRL files (*.xbrl *.xml);;All files (*)",
        )
        if path:
            self._path_edit.setText(path)
            self._error_label.setText("")

    def update_generation(
        self, *, ready: bool, pending: bool = False, message: str = "", report: SilverReport | None = None,
    ) -> None:
        self._instance_ready = ready
        self._silver_pending = pending
        self._silver_report = report
        self._silver_label.setText(message)
        self._silver_label.setVisible(bool(message))
        self._error_label.clear()
        self.completeChanged.emit()

    def isComplete(self) -> bool:
        return self._instance_ready and not self._silver_pending and super().isComplete()

    def validatePage(self) -> bool:
        self._error_label.setText("")
        path = self._path_edit.text().strip()
        if not path:
            self._error_label.setText("Please select a save location.")
            return False

        dest = Path(path)
        outputs = (dest, silver_csv_path(dest)) if self._silver_report is not None else (dest,)
        if any(output.is_dir() for output in outputs):
            self._error_label.setText("The output must be a file, not a folder.")
            return False
        existing = ", ".join(output.name for output in outputs if output.exists())
        if existing:
            reply = QMessageBox.question(
                self,
                "Overwrite existing files?",
                f"The following files already exist: {existing}. Overwrite?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return False

        # Build and save the instance
        wizard = self.wizard()
        instance = wizard.property("assembled_instance")
        if instance is None:
            self._error_label.setText("Internal error: instance not assembled.")
            return False

        try:
            if self._silver_report is None:
                InstanceSerializer().save(instance, dest)
            else:
                save_silver_pair(instance, self._silver_report, dest)
        except (InstanceSaveError, OSError, ValueError) as exc:
            self._error_label.setText(str(exc))
            return False

        return True
