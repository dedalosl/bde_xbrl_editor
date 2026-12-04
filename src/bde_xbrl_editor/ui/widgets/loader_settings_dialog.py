"""LoaderSettingsDialog — allows users to view and edit LoaderSettings.

Persists settings to ~/.bde_xbrl_editor/settings.json and loads them at
startup.
"""

from __future__ import annotations

import json
import math
import os
from pathlib import Path

from PySide6.QtCore import QSize, Qt, Slot
from PySide6.QtGui import QTextDocument, QTextOption
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from bde_xbrl_editor.taxonomy import LoaderSettings
from bde_xbrl_editor.taxonomy.zip_cache import managed_zip_dir
from bde_xbrl_editor.taxonomy_catalog.models import LoaderPageMode
from bde_xbrl_editor.taxonomy_catalog.scraper import default_generated_catalog_path
from bde_xbrl_editor.ui import theme

_SETTINGS_FILE = Path.home() / ".bde_xbrl_editor" / "settings.json"
_MAX_RECENT = 5
_CACHE_DIR_VARS = {
    "zip_cache_dir": "BDE_XBRL_ZIP_CACHE_DIR",
    "parsed_cache_dir": "BDE_XBRL_PARSED_CACHE_DIR",
}
_cache_dirs_from_settings: set[str] = set()
_cache_dirs_initialized = False


def _read_raw() -> dict:
    if not _SETTINGS_FILE.exists():
        return {}
    try:
        return json.loads(_SETTINGS_FILE.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}


def _write_raw(data: dict) -> None:
    _SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
    _SETTINGS_FILE.write_text(json.dumps(data, indent=2), encoding="utf-8")


def load_cache_directories() -> dict[str, str]:
    data = _read_raw()
    return {
        key: value.strip()
        for key in _CACHE_DIR_VARS
        if isinstance(value := data.get(key), str) and value.strip()
    }


def initialize_cache_directories() -> None:
    """Apply saved overrides once at app start, before creating any workers.

    Keep the environment interface used by archive/SQLite code and inherit
    the same paths in spawned workers, even if Settings changes mid-session.
    """
    global _cache_dirs_initialized
    if _cache_dirs_initialized:
        return
    _cache_dirs_initialized = True
    for key, path in load_cache_directories().items():
        variable = _CACHE_DIR_VARS[key]
        if not os.environ.get(variable):
            os.environ[variable] = path
            _cache_dirs_from_settings.add(variable)


def save_cache_directories(directories: dict[str, str]) -> None:
    data = _read_raw()
    for key in _CACHE_DIR_VARS:
        if directories.get(key):
            data[key] = directories[key]
        else:
            data.pop(key, None)
    _write_raw(data)


def load_saved_settings() -> LoaderSettings:
    """Load persisted LoaderSettings from disk, or return defaults."""
    data = _read_raw()
    try:
        catalog_raw = data.get("local_catalog")
        catalog = {k: Path(v) for k, v in catalog_raw.items()} if catalog_raw else None
        return LoaderSettings(
            allow_network=bool(data.get("allow_network", False)),
            language_preference=list(data.get("language_preference", ["es", "en"])),
            local_catalog=catalog,
            cache_mode="zip" if data.get("cache_mode") == "zip" else "folders",
            check_bde_packages_on_startup=data.get("check_bde_packages_on_startup") is True,
        )
    except Exception:  # noqa: BLE001
        return LoaderSettings()


def load_decimal_separator() -> str:
    """Load the UI-only decimal separator; missing/invalid preferences use dot."""
    value = _read_raw().get("decimal_separator", ".")
    return value if value in (".", ",") else "."


def save_decimal_separator(separator: str) -> None:
    """Persist presentation preferences without changing loader settings."""
    if separator not in (".", ","):
        raise ValueError("Decimal separator must be '.' or ','")
    data = _read_raw()
    data["decimal_separator"] = separator
    _write_raw(data)


def load_recent_files() -> list[str]:
    """Return up to _MAX_RECENT recently opened taxonomy paths."""
    return list(_read_raw().get("recent_files", []))[:_MAX_RECENT]


def add_recent_file(path: str) -> None:
    """Prepend path to the recent-files list and persist (deduped, max _MAX_RECENT)."""
    data = _read_raw()
    recent: list[str] = data.get("recent_files", [])
    recent = [p for p in recent if p != path]
    recent.insert(0, path)
    data["recent_files"] = recent[:_MAX_RECENT]
    _write_raw(data)


def load_recent_instances() -> list[str]:
    """Return up to _MAX_RECENT recently opened instance paths."""
    return list(_read_raw().get("recent_instances", []))[:_MAX_RECENT]


def add_recent_instance(path: str) -> None:
    """Prepend path to the recent-instances list and persist (deduped, max _MAX_RECENT)."""
    data = _read_raw()
    recent: list[str] = data.get("recent_instances", [])
    recent = [p for p in recent if p != path]
    recent.insert(0, path)
    data["recent_instances"] = recent[:_MAX_RECENT]
    _write_raw(data)


def save_settings(settings: LoaderSettings) -> None:
    """Persist LoaderSettings to disk (preserves other keys like recent_files)."""
    data = _read_raw()
    catalog = (
        {k: str(v) for k, v in settings.local_catalog.items()}
        if settings.local_catalog
        else None
    )
    data.update({
        "allow_network": settings.allow_network,
        "language_preference": list(settings.language_preference),
        "local_catalog": catalog,
        "cache_mode": settings.cache_mode,
        "check_bde_packages_on_startup": settings.check_bde_packages_on_startup,
    })
    _write_raw(data)


def load_loader_page_mode() -> LoaderPageMode:
    """Return persisted welcome-screen mode (classic file picker or taxonomy catalog)."""
    mode = _read_raw().get("loader_page_mode", "classic")
    return "catalog" if mode == "catalog" else "classic"


def save_loader_page_mode(mode: LoaderPageMode) -> None:
    data = _read_raw()
    data["loader_page_mode"] = mode
    _write_raw(data)


def load_taxonomy_catalog_path() -> str | None:
    path = _read_raw().get("taxonomy_catalog_json_path")
    if isinstance(path, str) and path.strip():
        return path.strip()
    return None


def save_taxonomy_catalog_path(path: str | None) -> None:
    data = _read_raw()
    if path:
        data["taxonomy_catalog_json_path"] = path
    else:
        data.pop("taxonomy_catalog_json_path", None)
    _write_raw(data)


def load_catalog_last_seen() -> tuple[str | None, dict[str, dict[str, str]] | None]:
    """Return (last_run, file_snapshot) from the last acknowledged catalog check."""
    raw = _read_raw().get("taxonomy_catalog_last_seen")
    if not isinstance(raw, dict):
        return None, None
    last_run = raw.get("last_run")
    snapshot = raw.get("file_snapshot")
    if not isinstance(last_run, str):
        last_run = None
    if not isinstance(snapshot, dict):
        snapshot = None
    return last_run, snapshot


def save_catalog_last_seen(
    last_run: str,
    file_snapshot: dict[str, dict[str, str]],
) -> None:
    data = _read_raw()
    data["taxonomy_catalog_last_seen"] = {
        "last_run": last_run,
        "file_snapshot": file_snapshot,
    }
    _write_raw(data)


def load_catalog_web_check() -> tuple[str | None, str | None]:
    """Return (checked_at, catalog_path) for the last BDE website catalog check."""
    raw = _read_raw().get("taxonomy_catalog_web_check")
    if not isinstance(raw, dict):
        return None, None
    checked_at = raw.get("checked_at")
    catalog_path = raw.get("catalog_path")
    if not isinstance(checked_at, str):
        checked_at = None
    if not isinstance(catalog_path, str):
        catalog_path = None
    return checked_at, catalog_path


def save_catalog_web_check(checked_at: str, catalog_path: str | None = None) -> None:
    data = _read_raw()
    data["taxonomy_catalog_web_check"] = {
        "checked_at": checked_at,
        "catalog_path": catalog_path,
    }
    _write_raw(data)


class _ActivePathDisplay(QTextEdit):
    """Selectable multiline text; even an unbroken Windows path can wrap."""

    def __init__(self, value: str) -> None:
        super().__init__()
        self.setReadOnly(True)
        self.setFrameShape(QTextEdit.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setWordWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        self.document().setDocumentMargin(0)
        self.setPlainText(value)
        self.setStyleSheet(f"QTextEdit {{ color: {theme.TEXT_MUTED}; background: transparent; padding: 0; }}")
        policy = QSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)

    def minimumSizeHint(self) -> QSize:
        return QSize(1, self.fontMetrics().height() + 2)

    def sizeHint(self) -> QSize:
        return self.minimumSizeHint()

    def heightForWidth(self, width: int) -> int:
        # Measure the same wrap mode as the viewport before its layout is updated.
        document = QTextDocument()
        document.setDefaultFont(self.font())
        document.setDefaultTextOption(self.document().defaultTextOption())
        document.setDocumentMargin(0)
        document.setPlainText(self.toPlainText())
        document.setTextWidth(max(1, width))
        return math.ceil(document.size().height()) + 2


class LoaderSettingsDialog(QDialog):
    """Dialog for viewing and editing LoaderSettings."""

    def __init__(self, current: LoaderSettings, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Loader Settings")
        self._settings = current
        self._setup_ui(current)
        screen = parent.screen() if parent is not None else self.screen()
        available = screen.availableGeometry().size() if screen is not None else QSize(1032, 1004)
        self._set_initial_size(available)

    def _set_initial_size(self, available: QSize) -> None:
        # Keep room for the native title bar and desktop edges, including on laptops.
        width = min(1000, max(1, available.width() - 32))
        height = min(940, max(1, available.height() - 64))
        self.setMinimumSize(min(540, width), min(420, height))
        self.resize(width, height)

    @staticmethod
    def _add_form_group(layout: QVBoxLayout, title: str) -> QFormLayout:
        group = QGroupBox(title)
        form = QFormLayout(group)
        form.setContentsMargins(14, 16, 14, 14)
        form.setHorizontalSpacing(18)
        form.setVerticalSpacing(8)
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        layout.addWidget(group)
        return form

    @staticmethod
    def _help_label(text: str) -> QLabel:
        label = QLabel(text)
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setWordWrap(True)
        policy = QSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Minimum)
        policy.setHeightForWidth(True)
        label.setSizePolicy(policy)
        label.setStyleSheet(f"color: {theme.TEXT_MUTED};")
        return label

    def _setup_ui(self, settings: LoaderSettings) -> None:
        self.setStyleSheet(
            f"""
            QDialog {{
                background: {theme.WINDOW_BG};
                color: {theme.TEXT_MAIN};
                font-family: "Inter", "SF Pro Text", "Helvetica Neue", Arial, sans-serif;
                font-size: 12px;
            }}
            QLabel {{
                color: {theme.TEXT_MAIN};
                background: transparent;
            }}
            QGroupBox {{
                background: {theme.SURFACE_BG};
                border: 1px solid {theme.BORDER};
                border-radius: 8px;
                margin-top: 18px;
                padding: 3px;
                font-weight: 700;
            }}
            QGroupBox::title {{
                subcontrol-origin: margin;
                left: 12px;
                padding: 0 4px;
                color: {theme.TEXT_MAIN};
            }}
            QLineEdit {{
                background: {theme.INPUT_BG};
                color: {theme.TEXT_MAIN};
                border: 1px solid {theme.BORDER};
                border-radius: 6px;
                padding: 6px 8px;
            }}
            QLineEdit:focus {{
                border-color: {theme.ACCENT};
            }}
            QPushButton {{
                background: {theme.SURFACE_BG};
                color: {theme.TEXT_MAIN};
                border: 1px solid {theme.BORDER};
                border-radius: 6px;
                padding: 6px 12px;
                font-weight: 600;
            }}
            QPushButton:hover {{
                background: {theme.HOVER_BG};
                border-color: {theme.ACCENT};
            }}
            QTableWidget {{
                background: {theme.SURFACE_BG};
                alternate-background-color: {theme.CELL_BG_MUTED};
                color: {theme.TEXT_MAIN};
                border: 1px solid {theme.BORDER};
                gridline-color: {theme.BORDER};
                selection-background-color: {theme.SELECTION_BG};
                selection-color: {theme.SELECTION_FG};
            }}
            QHeaderView::section {{
                background: {theme.HEADER_BG_LIGHT};
                color: {theme.TEXT_MAIN};
                border: none;
                border-right: 1px solid {theme.BORDER};
                border-bottom: 1px solid {theme.BORDER};
                padding: 7px 8px;
                font-weight: 700;
            }}
            """
        )
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 18, 18, 16)
        layout.setSpacing(12)

        title = QLabel("Loader settings")
        title.setStyleSheet(
            f"color: {theme.TEXT_MAIN}; font-size: 18px; font-weight: 750; background: transparent;"
        )
        layout.addWidget(title)

        subtitle = self._help_label("Configure how the editor opens taxonomies and finds their files.")
        subtitle.setStyleSheet(
            f"color: {theme.TEXT_MUTED}; font-size: 11px; background: transparent;"
        )
        layout.addWidget(subtitle)

        scroll = QScrollArea()
        scroll.setObjectName("settingsScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        content = QWidget()
        content.setObjectName("loaderSettingsContent")
        scroll.setStyleSheet(
            f"QScrollArea, QWidget#loaderSettingsContent {{ background: {theme.WINDOW_BG}; }}"
        )
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(0, 0, 8, 0)
        content_layout.setSpacing(12)
        scroll.setWidget(content)
        layout.addWidget(scroll, 1)

        form = self._add_form_group(content_layout, "General")

        self._loader_page_mode = QComboBox()
        self._loader_page_mode.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self._loader_page_mode.setMinimumContentsLength(12)
        self._loader_page_mode.addItem("Classic file picker", "classic")
        self._loader_page_mode.addItem(
            "BdE taxonomy catalog", "catalog"
        )
        saved_mode = load_loader_page_mode()
        mode_index = self._loader_page_mode.findData(saved_mode)
        if mode_index >= 0:
            self._loader_page_mode.setCurrentIndex(mode_index)
        self._loader_page_mode.setToolTip("Choose the file picker or the BdE taxonomy catalog at startup.")
        form.addRow("Welcome screen:", self._loader_page_mode)

        catalog_row = QHBoxLayout()
        catalog_row.setSpacing(8)
        self._catalog_path_edit = QLineEdit()
        self._catalog_path_edit.setPlaceholderText("Default catalog")
        self._catalog_path_edit.setToolTip(str(default_generated_catalog_path()))
        self._catalog_path_edit.textChanged.connect(self._update_catalog_path_tooltip)
        saved_catalog = load_taxonomy_catalog_path()
        if saved_catalog:
            self._catalog_path_edit.setText(saved_catalog)
        catalog_browse = QPushButton("Browse…")
        catalog_browse.clicked.connect(self._browse_catalog_json)
        catalog_row.addWidget(self._catalog_path_edit, stretch=1)
        catalog_row.addWidget(catalog_browse)
        form.addRow("Catalog JSON:", catalog_row)

        self._lang_edit = QLineEdit(", ".join(settings.language_preference))
        self._lang_edit.setPlaceholderText("Comma-separated, e.g. es, en")
        form.addRow("Preferred languages:", self._lang_edit)

        self._decimal_separator = QComboBox()
        self._decimal_separator.addItem("Dot (1234.56)", ".")
        self._decimal_separator.addItem("Comma (1234,56)", ",")
        self._decimal_separator.setCurrentIndex(
            self._decimal_separator.findData(load_decimal_separator())
        )
        self._decimal_separator.setAccessibleName("Decimal separator for display and input")
        form.addRow("Decimal separator:", self._decimal_separator)
        form.addRow(self._help_label(
            "Applies to display and input. Do not enter thousands separators; XBRL files always use a dot. "
            "Open editors keep their previous separator."
        ))

        form = self._add_form_group(content_layout, "Taxonomy cache")
        self._cache_mode = QComboBox()
        self._cache_mode.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self._cache_mode.setMinimumContentsLength(12)
        self._cache_mode.addItem("Local folders (standard)", "folders")
        self._cache_mode.addItem("ZIP / 7z archives + local folders", "zip")
        self._cache_mode.setCurrentIndex(max(0, self._cache_mode.findData(settings.cache_mode)))
        self._cache_mode.setAccessibleName("Taxonomy cache mode")
        form.addRow("Cache mode:", self._cache_mode)
        self._check_bde_packages = QCheckBox("Check BdE packages at startup")
        self._check_bde_packages.setChecked(settings.check_bde_packages_on_startup)
        self._check_bde_packages.setToolTip(
            "Checks only the official ZIP / 7z packages in the background. Downloads require confirmation."
        )
        form.addRow(self._check_bde_packages)
        self._cache_path_edits: dict[str, QLineEdit] = {}
        saved_directories = load_cache_directories()
        self._add_cache_directory_row(
            form, "zip_cache_dir", "ZIP / 7z folder", saved_directories,
            str(managed_zip_dir()), "Use default folder",
        )
        parsed = os.environ.get(_CACHE_DIR_VARS["parsed_cache_dir"])
        self._add_cache_directory_row(
            form, "parsed_cache_dir", "Persistent cache folder", saved_directories,
            str(Path(parsed).expanduser()) if parsed else "Disabled",
            "Disabled when blank",
        )
        form.addRow(self._help_label(
            "Folder changes take effect after restart. Files and mappings are not moved. "
            "The archive folder is used in ZIP / 7z mode. The persistent cache is offline-only."
        ))

        self._allow_network = QCheckBox("Allow network access")
        self._allow_network.setToolTip("Resolve remote schema references over the network.")
        self._allow_network.setChecked(settings.allow_network)
        form.addRow(self._allow_network)

        # --- Catalog group ---
        catalog_group = QGroupBox("URL-to-Path Catalog")
        catalog_layout = QVBoxLayout(catalog_group)
        catalog_layout.setContentsMargins(12, 16, 12, 12)
        catalog_layout.setSpacing(10)

        catalog_help = self._help_label(
            "Map remote URL prefixes to local directories or ZIP / 7z archives. "
            "The first source containing the file wins; use Move Up and Move Down to set priority."
        )
        catalog_help.setStyleSheet(
            f"color: {theme.TEXT_MUTED}; font-size: 11px; background: transparent;"
        )
        catalog_layout.addWidget(catalog_help)

        # Table showing existing mappings
        self._catalog_table = QTableWidget(0, 2)
        self._catalog_table.setHorizontalHeaderLabels(["URL Prefix", "Local Path"])
        self._catalog_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        self._catalog_table.setColumnWidth(0, 235)
        self._catalog_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self._catalog_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self._catalog_table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self._catalog_table.verticalHeader().setVisible(False)
        self._catalog_table.setAlternatingRowColors(True)
        self._catalog_table.setMinimumHeight(136)
        self._catalog_table.itemChanged.connect(self._update_mapping_tooltip)
        catalog_layout.addWidget(self._catalog_table)

        # Populate from existing settings
        if settings.local_catalog:
            for url_prefix, local_path in settings.local_catalog.items():
                self._append_catalog_row(url_prefix, str(local_path))

        # Table action buttons
        table_buttons = QHBoxLayout()
        move_up_btn = QPushButton("Move Up")
        move_up_btn.clicked.connect(self._move_up)
        move_down_btn = QPushButton("Move Down")
        move_down_btn.clicked.connect(self._move_down)
        delete_btn = QPushButton("Delete")
        delete_btn.clicked.connect(self._delete_selected)
        table_buttons.addWidget(move_up_btn)
        table_buttons.addWidget(move_down_btn)
        table_buttons.addStretch()
        table_buttons.addWidget(delete_btn)
        catalog_layout.addLayout(table_buttons)

        # Add-new-entry row
        add_group_layout = QHBoxLayout()
        self._new_url_edit = QLineEdit()
        self._new_url_edit.setPlaceholderText("URL prefix")
        self._new_url_edit.setToolTip("Example: https://www.xbrl.org/2003/")
        self._new_path_edit = QLineEdit()
        self._new_path_edit.setPlaceholderText("Local folder, ZIP or 7z")
        browse_btn = QPushButton("Folder…")
        browse_btn.clicked.connect(self._browse_path)
        zip_btn = QPushButton("Archive…")
        zip_btn.clicked.connect(self._browse_zip)
        add_btn = QPushButton("Add")
        add_btn.clicked.connect(self._add_entry)
        add_group_layout.addWidget(self._new_url_edit, 3)
        add_group_layout.addWidget(self._new_path_edit, 3)
        catalog_layout.addLayout(add_group_layout)
        add_buttons = QHBoxLayout()
        add_buttons.addStretch()
        add_buttons.addWidget(browse_btn)
        add_buttons.addWidget(zip_btn)
        add_buttons.addWidget(add_btn)
        catalog_layout.addLayout(add_buttons)

        content_layout.addWidget(catalog_group)

        saved_label = self._help_label("Settings are saved to ~/.bde_xbrl_editor/settings.json")
        saved_label.setStyleSheet(
            f"color: {theme.TEXT_MUTED}; font-size: 11px; background: transparent;"
        )
        layout.addWidget(saved_label)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self._on_accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    # ------------------------------------------------------------------
    # Catalog helpers
    # ------------------------------------------------------------------

    def _add_cache_directory_row(
        self, form: QFormLayout, key: str, title: str, saved: dict[str, str],
        active: str, hint: str,
    ) -> None:
        controls = QHBoxLayout()
        controls.setSpacing(8)
        field = QLineEdit(saved.get(key, ""))
        field.setAccessibleName(title)
        field.setPlaceholderText(hint)
        field.setToolTip(field.text() or hint)
        field.textChanged.connect(self._update_cache_path_tooltip)
        self._cache_path_edits[key] = field
        browse = QPushButton("Browse…")
        browse.setAccessibleName(f"Browse for {title.lower()}")
        browse.setProperty("cache_directory_key", key)
        browse.setProperty("cache_directory_active", active)
        browse.clicked.connect(self._browse_cache_directory_for_button)
        controls.addWidget(field, 1)
        controls.addWidget(browse)
        caption = QLabel(f"{title}:")
        caption.setBuddy(field)
        form.addRow(caption, controls)

        variable = _CACHE_DIR_VARS[key]
        environment_override = bool(os.environ.get(variable)) and variable not in _cache_dirs_from_settings
        suffix = f" ({variable} override)" if environment_override else ""
        active_label = _ActivePathDisplay(f"In use: {active}{suffix}")
        active_label.setAccessibleName(f"Active {title.lower()}")
        active_label.setObjectName(f"{key}ActivePath")
        active_label.setToolTip(f"{active}{suffix}")
        form.addRow(active_label)

    @Slot(str)
    def _update_catalog_path_tooltip(self, path: str) -> None:
        self._catalog_path_edit.setToolTip(path or str(default_generated_catalog_path()))

    @Slot(str)
    def _update_cache_path_tooltip(self, path: str) -> None:
        field = self.sender()
        if isinstance(field, QLineEdit):
            field.setToolTip(path or field.placeholderText())

    @Slot()
    def _browse_cache_directory_for_button(self) -> None:
        browse = self.sender()
        if isinstance(browse, QPushButton):
            field = self._cache_path_edits[browse.property("cache_directory_key")]
            self._browse_cache_directory(
                field, field.accessibleName(), browse.property("cache_directory_active"),
            )

    def _browse_cache_directory(self, field: QLineEdit, title: str, active: str) -> None:
        try:
            start = Path(field.text().strip() or active).expanduser()
            if not start.is_dir():
                start = Path.home()
        except (OSError, ValueError, RuntimeError):
            start = Path.home()
        directory = QFileDialog.getExistingDirectory(self, title, str(start))
        if directory:
            field.setText(directory)

    @staticmethod
    def _update_mapping_tooltip(item: QTableWidgetItem) -> None:
        if item.toolTip() != item.text():
            item.setToolTip(item.text())

    def _append_catalog_row(self, url_prefix: str, local_path: str) -> None:
        row = self._catalog_table.rowCount()
        self._catalog_table.insertRow(row)
        self._catalog_table.setItem(row, 0, QTableWidgetItem(url_prefix))
        self._catalog_table.setItem(row, 1, QTableWidgetItem(local_path))

    def _browse_path(self) -> None:
        directory = QFileDialog.getExistingDirectory(self, "Select Local Directory")
        if directory:
            self._new_path_edit.setText(directory)

    def _browse_zip(self) -> None:
        archive_dir = managed_zip_dir()
        path, _ = QFileDialog.getOpenFileName(
            self, "Select a taxonomy archive",
            str(archive_dir if archive_dir.is_dir() else Path.home()),
            "Taxonomy archives (*.zip *.7z)",
        )
        if path:
            self._new_path_edit.setText(path)

    def _browse_catalog_json(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Select taxonomies.json",
            str(Path.home()),
            "JSON Files (*.json);;All Files (*)",
        )
        if path:
            self._catalog_path_edit.setText(path)

    def _add_entry(self) -> None:
        url = self._new_url_edit.text().strip()
        path = self._new_path_edit.text().strip()
        if not url or not path:
            return
        self._append_catalog_row(url, path)
        self._new_url_edit.clear()
        self._new_path_edit.clear()

    def _delete_selected(self) -> None:
        rows = self._catalog_table.selectionModel().selectedRows()
        for index in sorted(rows, key=lambda i: i.row(), reverse=True):
            self._catalog_table.removeRow(index.row())

    def _move_up(self) -> None:
        row = self._catalog_table.currentRow()
        if row <= 0:
            return
        self._swap_rows(row, row - 1)
        self._catalog_table.setCurrentCell(row - 1, 0)

    def _move_down(self) -> None:
        row = self._catalog_table.currentRow()
        if row < 0 or row >= self._catalog_table.rowCount() - 1:
            return
        self._swap_rows(row, row + 1)
        self._catalog_table.setCurrentCell(row + 1, 0)

    def _swap_rows(self, a: int, b: int) -> None:
        for col in range(self._catalog_table.columnCount()):
            item_a = self._catalog_table.takeItem(a, col)
            item_b = self._catalog_table.takeItem(b, col)
            self._catalog_table.setItem(a, col, item_b)
            self._catalog_table.setItem(b, col, item_a)

    # ------------------------------------------------------------------
    # Accept / get_settings
    # ------------------------------------------------------------------

    def _on_accept(self) -> None:
        directories = {}
        for key, field in self._cache_path_edits.items():
            value = field.text().strip()
            if not value:
                continue
            try:
                path = Path(value).expanduser()
                if not path.is_absolute():
                    raise ValueError("Choose an absolute folder path.")
                if path.exists() and not path.is_dir():
                    raise ValueError("The path points to a file, not a folder.")
                directories[key] = str(path)
            except (OSError, ValueError, RuntimeError) as exc:
                QMessageBox.warning(self, field.accessibleName(), str(exc))
                field.setFocus()
                return
        settings = self.get_settings()
        save_settings(settings)
        save_cache_directories(directories)
        save_decimal_separator(self._decimal_separator.currentData())
        mode = self._loader_page_mode.currentData()
        if mode in ("classic", "catalog"):
            save_loader_page_mode(mode)  # type: ignore[arg-type]
        catalog_path = self._catalog_path_edit.text().strip()
        save_taxonomy_catalog_path(catalog_path or None)
        self.accept()

    def get_settings(self) -> LoaderSettings:
        """Return the LoaderSettings as currently configured in the dialog."""
        lang_pref = [
            lang.strip() for lang in self._lang_edit.text().split(",") if lang.strip()
        ] or ["es", "en"]

        catalog: dict[str, Path] | None = None
        rows = self._catalog_table.rowCount()
        if rows > 0:
            catalog = {}
            for row in range(rows):
                url_item = self._catalog_table.item(row, 0)
                path_item = self._catalog_table.item(row, 1)
                if url_item and path_item:
                    url = url_item.text().strip()
                    path_str = path_item.text().strip()
                    if url and path_str:
                        catalog[url] = Path(path_str)

        return LoaderSettings(
            allow_network=self._allow_network.isChecked(),
            language_preference=lang_pref,
            local_catalog=catalog or None,
            cache_mode="zip" if self._cache_mode.currentData() == "zip" else "folders",
            check_bde_packages_on_startup=self._check_bde_packages.isChecked(),
        )
