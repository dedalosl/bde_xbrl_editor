"""Single-line labels that elide instead of growing the workspace."""

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QPainter, QPaintEvent
from PySide6.QtWidgets import QLabel


class CompactLabel(QLabel):
    """Keep the original plain text accessible and show it on hover."""

    def __init__(self, text: str = "", parent=None) -> None:
        super().__init__(text, parent)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setToolTip(text)

    def setText(self, text: str) -> None:
        super().setText(text)
        self.setToolTip(text)

    def sizeHint(self) -> QSize:
        hint = super().sizeHint()
        return QSize(min(320, hint.width()), hint.height())

    def minimumSizeHint(self) -> QSize:
        return QSize(0, super().minimumSizeHint().height())

    def paintEvent(self, event: QPaintEvent) -> None:
        rect = self.contentsRect()
        text = self.text()
        display = self.fontMetrics().elidedText(text, Qt.TextElideMode.ElideRight, rect.width())
        if display == text:
            super().paintEvent(event)
            return
        painter = QPainter(self)
        self.style().drawItemText(
            painter, rect, int(self.alignment()) | int(Qt.TextFlag.TextSingleLine),
            self.palette(), self.isEnabled(), display, self.foregroundRole(),
        )
        painter.end()
