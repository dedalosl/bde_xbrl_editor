"""The scrollable, keyboard-operable operand list in the VAL inspector."""

from __future__ import annotations

from itertools import groupby

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QScrollArea,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from bde_xbrl_editor.ui import theme
from bde_xbrl_editor.validation.formula.details import OperandSummary


def _text(value: str, *, muted: bool = False) -> QLabel:
    label = QLabel(value)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
    label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    if muted:
        label.setStyleSheet(f"color: {theme.TEXT_MUTED};")
    return label


class _OperandRow(QWidget):
    def __init__(self, value: OperandSummary) -> None:
        super().__init__()
        self.setObjectName("OperandRow")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(2, 4, 2, 4)
        outer.setSpacing(3)

        name = f"${value.name.lstrip('$')}"
        self.toggle = QToolButton()
        self.toggle.setObjectName("OperandToggle")
        self.toggle.setText(name if len(name) <= 38 else f"{name[:35]}…")
        self.toggle.setToolTip(name)
        self.toggle.setAccessibleName(f"Detalles de {name}")
        self.toggle.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.toggle.setCheckable(True)
        self.toggle.setArrowType(Qt.ArrowType.RightArrow)
        self.toggle.setStyleSheet(
            f"QToolButton {{ font-weight: 700; border: 1px solid transparent; padding: 3px; }}"
            f"QToolButton:hover {{ background: {theme.HOVER_BG}; }}"
            f"QToolButton:focus {{ border: 1px solid {theme.BORDER_STRONG}; }}"
        )
        self.caption = _text(value.caption, muted=True)
        head = QHBoxLayout()
        head.addWidget(self.toggle, alignment=Qt.AlignmentFlag.AlignTop)
        head.addWidget(self.caption, stretch=1)
        outer.addLayout(head)

        self.detail = QWidget()
        self.detail.setObjectName("OperandDetail")
        body = QVBoxLayout(self.detail)
        body.setContentsMargins(22, 2, 4, 6)
        body.setSpacing(4)
        for key, rows in groupby(value.rows, key=lambda row: row[0]):
            values = [text for _, text in rows]
            if len(values) == 1:
                body.addWidget(_text(f"{key} · {values[0]}"))
            else:
                body.addWidget(_text(key, muted=True))
                for text in values:
                    body.addWidget(_text(text))
        if not value.rows:
            body.addWidget(_text("Sin filtros adicionales mostrados", muted=True))
        if value.technical:
            technical = _text("\n".join(value.technical), muted=True)
            technical.setObjectName("OperandTechnicalDetails")
            technical.hide()
            inspect = QToolButton()
            inspect.setText("Ver detalles técnicos")
            inspect.setCheckable(True)
            inspect.toggled.connect(technical.setVisible)
            inspect.toggled.connect(
                lambda expanded: inspect.setText(
                    "Ocultar detalles técnicos" if expanded else "Ver detalles técnicos"
                ),
            )
            body.addWidget(inspect, alignment=Qt.AlignmentFlag.AlignLeft)
            body.addWidget(technical)
        self.toggle.toggled.connect(self._expand)
        self.detail.hide()
        outer.addWidget(self.detail)
        divider = QFrame()
        divider.setFrameShape(QFrame.Shape.HLine)
        divider.setStyleSheet(f"color: {theme.BORDER};")
        outer.addWidget(divider)

    def _expand(self, expanded: bool) -> None:
        self.toggle.setArrowType(Qt.ArrowType.DownArrow if expanded else Qt.ArrowType.RightArrow)
        self.detail.setVisible(expanded)


class ValidationOperands(QScrollArea):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("ValidationOperands")
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setMinimumHeight(100)
        self._selection: tuple[str | None, tuple[OperandSummary, ...]] | None = None
        self.set_operands(None)

    def set_operands(self, key: str | None, values: tuple[OperandSummary, ...] = ()) -> None:
        selection = (key, values)
        if selection == self._selection:
            return

        self._selection = selection
        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(0, 0, 4, 0)
        layout.setSpacing(0)
        for value in values:
            layout.addWidget(_OperandRow(value))
        if not values and key is not None:
            layout.addWidget(_text("Esta regla no declara operandos.", muted=True))
        layout.addStretch(1)
        self.setWidget(content)
