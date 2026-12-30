"""Reusable Qt widgets and small layout helpers."""

from __future__ import annotations

from PySide6.QtCore import QRect, QSize, Qt
from PySide6.QtGui import QFontDatabase
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSizePolicy,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)


def label(text: str = "", cls: str | None = None, wrap: bool = False, selectable: bool = False) -> QLabel:
    widget = QLabel(text)
    widget.setTextFormat(Qt.TextFormat.PlainText)
    widget.setWordWrap(wrap)
    if selectable:
        widget.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    if cls:
        widget.setObjectName(cls)
    return widget


def dim(text: str = "", wrap: bool = False, selectable: bool = False) -> QLabel:
    return label(text, "dim", wrap=wrap, selectable=selectable)


def heading(text: str) -> QLabel:
    return label(text, "heading")


def card_title(text: str) -> QLabel:
    return label(text, "cardTitle")


def pill(text: str, kind: str = "neutral") -> QLabel:
    widget = QLabel(text)
    widget.setProperty("pill", kind)
    widget.setAlignment(Qt.AlignmentFlag.AlignCenter)
    widget.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
    return widget


def card(spacing: int = 10) -> QFrame:
    frame = QFrame()
    frame.setObjectName("card")
    layout = QVBoxLayout(frame)
    layout.setContentsMargins(14, 14, 14, 14)
    layout.setSpacing(spacing)
    return frame


def hbox(spacing: int = 8, margins: tuple[int, int, int, int] = (0, 0, 0, 0)) -> QWidget:
    widget = QWidget()
    layout = QHBoxLayout(widget)
    layout.setContentsMargins(*margins)
    layout.setSpacing(spacing)
    return widget


def vbox(spacing: int = 8, margins: tuple[int, int, int, int] = (0, 0, 0, 0)) -> QWidget:
    widget = QWidget()
    layout = QVBoxLayout(widget)
    layout.setContentsMargins(*margins)
    layout.setSpacing(spacing)
    return widget


def hbox_layout(*widgets, spacing: int = 8, margins=(0, 0, 0, 0)) -> QHBoxLayout:
    layout = QHBoxLayout()
    layout.setContentsMargins(*margins)
    layout.setSpacing(spacing)
    for widget in widgets:
        if widget is None:
            layout.addStretch(1)
        elif isinstance(widget, int):
            layout.addSpacing(widget)
        else:
            layout.addWidget(widget)
    return layout


def vbox_layout(*widgets, spacing: int = 8, margins=(0, 0, 0, 0)) -> QVBoxLayout:
    layout = QVBoxLayout()
    layout.setContentsMargins(*margins)
    layout.setSpacing(spacing)
    for widget in widgets:
        if widget is None:
            layout.addStretch(1)
        elif isinstance(widget, int):
            layout.addSpacing(widget)
        else:
            layout.addWidget(widget)
    return layout


def spacer() -> QWidget:
    widget = QWidget()
    widget.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
    return widget


def hline() -> QFrame:
    line = QFrame()
    line.setObjectName("hline")
    line.setFrameShape(QFrame.Shape.HLine)
    line.setFixedHeight(1)
    return line


def page_header(title: str, subtitle: str = "", actions: list | None = None) -> QWidget:
    widget = QWidget()
    layout = QHBoxLayout(widget)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(8)
    text_layout = QVBoxLayout()
    text_layout.setContentsMargins(0, 0, 0, 0)
    text_layout.setSpacing(2)
    text_layout.addWidget(label(title, "pageTitle"))
    if subtitle:
        text_layout.addWidget(dim(subtitle))
    layout.addLayout(text_layout, 1)
    for action in actions or []:
        layout.addWidget(action, 0, Qt.AlignmentFlag.AlignVCenter)
    return widget


def empty_state(title: str, description: str, button: QPushButton | None = None) -> QWidget:
    widget = QWidget()
    layout = QVBoxLayout(widget)
    layout.setContentsMargins(0, 60, 0, 0)
    layout.setSpacing(8)
    layout.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)
    title_label = label(title, "pageTitle")
    title_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
    layout.addWidget(title_label)
    desc = dim(description, wrap=True)
    desc.setAlignment(Qt.AlignmentFlag.AlignCenter)
    desc.setFixedWidth(500)
    # QLabel word-wrap height is unreliable inside centered layouts; reserve the wrapped height.
    metrics = desc.fontMetrics()
    wrapped = metrics.boundingRect(QRect(0, 0, 500, 2000), int(Qt.TextFlag.TextWordWrap), description)
    desc.setFixedHeight(wrapped.height() + 6)
    layout.addWidget(desc, 0, Qt.AlignmentFlag.AlignHCenter)
    if button is not None:
        layout.addWidget(button, 0, Qt.AlignmentFlag.AlignHCenter)
    return widget


def button(
    text: str | None = None,
    kind: str | None = None,
    on_click=None,
    tooltip: str | None = None,
    enabled: bool = True,
) -> QPushButton:
    widget = QPushButton(text or "")
    if kind:
        widget.setProperty("kind", kind)
    if tooltip:
        widget.setToolTip(tooltip)
    if on_click is not None:
        widget.clicked.connect(lambda *_: on_click())
    widget.setEnabled(enabled)
    widget.setCursor(Qt.CursorShape.PointingHandCursor)
    return widget


def clear_layout(layout) -> None:
    while layout.count():
        item = layout.takeAt(0)
        widget = item.widget()
        if widget is not None:
            widget.setParent(None)
            widget.deleteLater()
            continue
        child = item.layout()
        if child is not None:
            clear_layout(child)


def row(title: str, subtitle: str = "", right=None, right_widgets: list | None = None) -> QWidget:
    """Settings-style row: title + subtitle on the left, control(s) on the right."""
    widget = QWidget()
    layout = QHBoxLayout(widget)
    layout.setContentsMargins(0, 4, 0, 4)
    layout.setSpacing(12)
    left = QVBoxLayout()
    left.setContentsMargins(0, 0, 0, 0)
    left.setSpacing(2)
    title_label = label(title, "rowTitle", wrap=True)
    title_label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
    left.addWidget(title_label)
    if subtitle:
        subtitle_label = dim(subtitle, wrap=True)
        subtitle_label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        left.addWidget(subtitle_label)
    layout.addLayout(left, 1)
    if right is not None:
        layout.addWidget(right, 0, Qt.AlignmentFlag.AlignVCenter)
    for item in right_widgets or []:
        layout.addWidget(item, 0, Qt.AlignmentFlag.AlignVCenter)
    return widget


def switch_row(title: str, subtitle: str, value: bool, on_change=None) -> tuple[QWidget, QCheckBox]:
    control = QCheckBox()
    control.setChecked(bool(value))
    if on_change:
        control.toggled.connect(lambda state: on_change(bool(state)))
    return row(title, subtitle, right=control), control


def entry_row(
    title: str,
    subtitle: str,
    value: str,
    on_change=None,
    placeholder: str = "",
    password: bool = False,
    width: int = 260,
) -> tuple[QWidget, QLineEdit]:
    control = QLineEdit(value or "")
    control.setPlaceholderText(placeholder)
    control.setMinimumWidth(width)
    control.setMaximumWidth(420)
    if password:
        control.setEchoMode(QLineEdit.EchoMode.Password)
    if on_change:
        control.textChanged.connect(lambda text: on_change(text))
    return row(title, subtitle, right=control), control


def spin_row(
    title: str,
    subtitle: str,
    value: float,
    lower: float,
    upper: float,
    step: float = 1,
    digits: int = 0,
    on_change=None,
) -> tuple[QWidget, QSpinBox | QDoubleSpinBox]:
    if digits > 0:
        control = QDoubleSpinBox()
        control.setDecimals(digits)
        control.setSingleStep(step)
    else:
        control = QSpinBox()
        control.setSingleStep(int(step) if step >= 1 else 1)
    control.setRange(lower, upper)
    control.setValue(value)
    control.setMinimumWidth(110)
    if on_change:
        control.valueChanged.connect(lambda new_value: on_change(new_value))
    return row(title, subtitle, right=control), control


def combo_row(
    title: str,
    subtitle: str,
    options: list[str],
    index: int,
    on_change=None,
    width: int = 240,
    enabled: bool = True,
) -> tuple[QWidget, QComboBox]:
    control = QComboBox()
    control.addItems(options)
    if options:
        control.setCurrentIndex(max(0, min(index, len(options) - 1)))
    control.setMinimumWidth(width)
    control.setEnabled(enabled)
    if on_change:
        control.currentIndexChanged.connect(lambda new_index: on_change(new_index))
    return row(title, subtitle, right=control), control


def repolish(widget) -> None:
    style = widget.style()
    style.unpolish(widget)
    style.polish(widget)
    widget.update()


def mono_font():
    font = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
    return font


class TwoLineItem(QWidget):
    """Row widget for a QListWidget: bold title + dim subtitle, transparent for mouse events."""

    def __init__(self, title: str, subtitle: str, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 6, 8, 6)
        layout.setSpacing(1)
        self.title_label = label(title, "rowTitle")
        layout.addWidget(self.title_label)
        self.subtitle_label = dim(subtitle, wrap=True)
        layout.addWidget(self.subtitle_label)

    def set_texts(self, title: str, subtitle: str) -> None:
        self.title_label.setText(title)
        self.subtitle_label.setText(subtitle)

    def sizeHint(self) -> QSize:
        metrics = self.subtitle_label.fontMetrics()
        rect = metrics.boundingRect(
            QRect(0, 0, 224, 400), int(Qt.TextFlag.TextWordWrap), self.subtitle_label.text()
        )
        title_height = self.title_label.sizeHint().height()
        subtitle_height = max(metrics.height(), rect.height())
        height = 12 + title_height + 2 + subtitle_height
        return QSize(230, height)
