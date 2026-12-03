"""Non-modal notice for unavailable validation documents."""

from urllib.parse import urlsplit

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QMessageBox, QWidget


def only_validation_references(urls: list[str]) -> bool:
    try:
        paths = (urlsplit(url).path.lower() for url in urls)
        return bool(urls) and all("/val/" in path and path.endswith(".xml") for path in paths)
    except ValueError:
        return False


def show_validation_reference_warning(window: QWidget, urls: list[str]) -> None:
    details = "\n".join(f"  • {url}" for url in urls[:20])
    if len(urls) > 20:
        details += f"\n  … and {len(urls) - 20} more"
    notice = QMessageBox(
        QMessageBox.Icon.Warning,
        "Validation references unavailable",
        "You can browse the tables, but some validation rules could not be loaded.\n\n" + details,
        QMessageBox.StandardButton.Ok,
        window,
    )
    notice.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
    notice.setWindowModality(Qt.WindowModality.NonModal)
    notice.show()
