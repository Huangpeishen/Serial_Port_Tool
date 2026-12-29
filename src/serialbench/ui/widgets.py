from __future__ import annotations

"""通用组件：导航按钮、徽标、提示条、空态、分段控件等。"""

from PySide6.QtCore import QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import (
    QAbstractButton,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from . import icons, theme


def repolish(widget: QWidget) -> None:
    widget.style().unpolish(widget)
    widget.style().polish(widget)
    widget.update()


class Badge(QLabel):
    def __init__(self, text: str = "", tone: str = "muted", parent=None) -> None:
        super().__init__(text, parent)
        self.setObjectName("Badge")
        self.setProperty("tone", tone)
        self.setAlignment(Qt.AlignCenter)
        self.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
        self.ensurePolished()

    def set_tone(self, tone: str) -> None:
        self.setProperty("tone", tone)
        repolish(self)

    def set_state(self, text: str, tone: str) -> None:
        self.setText(text)
        self.set_tone(tone)


class IconButton(QPushButton):
    def __init__(self, name: str, tooltip: str = "", size: int = 28, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("IconButton")
        self._name = name
        self.setFixedSize(size, size)
        self.setIconSize(QSize(16, 16))
        self.setCursor(Qt.PointingHandCursor)
        self.set_tooltip(tooltip)
        self.refresh_icon()

    def set_tooltip(self, text: str) -> None:
        self.setToolTip(text)
        self.setAccessibleName(text)

    def refresh_icon(self) -> None:
        t = theme.current()
        self.setIcon(icons.icon(self._name, t.hex("text.secondary"), 16))

    def set_name(self, name: str) -> None:
        self._name = name
        self.refresh_icon()


class NavButton(QAbstractButton):
    """52px 侧栏按钮：图标 + 文字，激活时左侧 3px 标记。"""

    def __init__(self, name: str, label: str, tip: str = "", parent=None) -> None:
        super().__init__(parent)
        self._name = name
        self._label = label
        self.setCheckable(True)
        self.setFixedSize(52, 58)
        self.setCursor(Qt.PointingHandCursor)
        self.setToolTip(tip or label)
        self.setAccessibleName(label)
        self.setFocusPolicy(Qt.StrongFocus)

    def sizeHint(self) -> QSize:  # pragma: no cover
        return QSize(52, 58)

    def paintEvent(self, event) -> None:
        t = theme.current()
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        active = self.isChecked()
        hover = self.underMouse()
        if active:
            p.fillRect(self.rect(), QColor(t.hex("nav.active")))
            p.fillRect(0, 8, 3, self.height() - 16, QColor(t.hex("accent")))
        elif hover:
            p.fillRect(self.rect(), QColor(t.hex("surface.muted")))
        color = t.hex("accent") if active else t.hex("text.secondary")
        icon_pm = icons.pixmap(self._name, color, 20)
        x = (self.width() - 20) // 2
        p.drawPixmap(x, 11, icon_pm)
        f = QFont("Microsoft YaHei UI")
        f.setPixelSize(10)
        f.setWeight(QFont.Medium if active else QFont.Normal)
        p.setFont(f)
        p.setPen(QColor(color))
        p.drawText(self.rect().adjusted(0, 0, 0, -8), Qt.AlignHCenter | Qt.AlignBottom, self._label)
        if self.hasFocus():
            pen = QPen(QColor(t.hex("focus")))
            pen.setWidth(2)
            p.setPen(pen)
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(3, 3, self.width() - 6, self.height() - 6, 4, 4)

    def enterEvent(self, event) -> None:
        super().enterEvent(event)
        self.update()

    def leaveEvent(self, event) -> None:
        super().leaveEvent(event)
        self.update()


class SectionHeader(QWidget):
    def __init__(self, title: str, count: int | None = None, parent=None) -> None:
        super().__init__(parent)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)
        self.title = QLabel(title)
        self.title.setObjectName("SectionTitle")
        row.addWidget(self.title)
        self.count = QLabel("" if count is None else str(count))
        self.count.setObjectName("Tiny")
        row.addWidget(self.count)
        row.addStretch(1)

    def set_count(self, n: int | None) -> None:
        self.count.setText("" if n is None else str(n))

    def add_action(self, widget: QWidget) -> None:
        self.layout().addWidget(widget)


class Segmented(QWidget):
    changed = Signal(str)

    def __init__(self, items: list[tuple[str, str]], current: str | None = None, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("Segmented")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(2)
        self._buttons: dict[str, QPushButton] = {}
        for key, label in items:
            b = QPushButton(label)
            b.setCheckable(True)
            b.setCursor(Qt.PointingHandCursor)
            b.setMinimumHeight(26)
            b.setMaximumHeight(26)
            b.setProperty("kind", "subtle")
            b.setStyleSheet("QPushButton { padding: 0 10px; border-radius: 3px; font-size: 12px; }")
            b.clicked.connect(lambda _=False, k=key: self.select(k))
            lay.addWidget(b)
            self._buttons[key] = b
        self._current = current or (items[0][0] if items else "")
        self.setMinimumWidth(sum(b.sizeHint().width() for b in self._buttons.values()) + 2 * max(0, len(items) - 1))
        self.select(self._current, emit=False)

    def select(self, key: str, emit: bool = True) -> None:
        if key not in self._buttons:
            return
        self._current = key
        for k, b in self._buttons.items():
            b.setChecked(k == key)
            b.setProperty("active", "true" if k == key else "false")
            repolish(b)
        if emit:
            self.changed.emit(key)

    @property
    def value(self) -> str:
        return self._current


class Banner(QFrame):
    action_clicked = Signal()

    def __init__(self, text: str = "", level: str = "info", action: str | None = None, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("Banner")
        self.setProperty("level", level)
        self.setFrameShape(QFrame.NoFrame)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 6, 8, 6)
        lay.setSpacing(8)
        self._icon = QLabel()
        self._icon.setFixedSize(16, 16)
        lay.addWidget(self._icon)
        self._text = QLabel(text)
        self._text.setWordWrap(True)
        lay.addWidget(self._text, 1)
        self._action = QPushButton(action) if action else None
        if self._action:
            self._action.setProperty("kind", "subtle")
            self._action.setCursor(Qt.PointingHandCursor)
            self._action.setStyleSheet("QPushButton { min-height: 22px; padding: 0 8px; font-size: 12px; }")
            self._action.clicked.connect(self.action_clicked)
            lay.addWidget(self._action)
        self._level = level
        self._apply_icon()

    def _apply_icon(self) -> None:
        t = theme.current()
        name = {"info": "info", "warning": "warning", "danger": "warning", "success": "check"}.get(self._level, "info")
        color = {"info": t.hex("accent"), "warning": t.hex("warning"), "danger": t.hex("danger"), "success": t.hex("success")}.get(
            self._level, t.hex("accent")
        )
        self._icon.setPixmap(icons.pixmap(name, color, 15))
        self._text.setStyleSheet(f"color: {color};")

    def set_text(self, text: str) -> None:
        self._text.setText(text)

    def set_level(self, level: str) -> None:
        self._level = level
        self.setProperty("level", level)
        repolish(self)
        self._apply_icon()


class EmptyState(QWidget):
    def __init__(self, icon_name: str, title: str, description: str = "", parent=None) -> None:
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 40, 24, 40)
        lay.setSpacing(10)
        lay.setAlignment(Qt.AlignCenter)
        self._icon = QLabel()
        self._icon.setAlignment(Qt.AlignCenter)
        self._icon.setFixedHeight(44)
        lay.addWidget(self._icon)
        self._title = QLabel(title)
        f = QFont()
        f.setPixelSize(15)
        f.setWeight(QFont.DemiBold)
        self._title.setFont(f)
        self._title.setAlignment(Qt.AlignCenter)
        lay.addWidget(self._title)
        self._desc = QLabel(description)
        self._desc.setObjectName("Muted")
        self._desc.setAlignment(Qt.AlignCenter)
        self._desc.setWordWrap(True)
        self._desc.setMinimumWidth(0)
        self._desc.setMaximumWidth(420)
        self._desc.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        lay.addWidget(self._desc)
        self._actions = QHBoxLayout()
        self._actions.setAlignment(Qt.AlignCenter)
        lay.addLayout(self._actions)
        self._icon_name = icon_name
        self.refresh()

    def refresh(self) -> None:
        t = theme.current()
        self._icon.setPixmap(icons.pixmap(self._icon_name, t.hex("text.tertiary"), 40))

    def add_action(self, button: QPushButton) -> None:
        self._actions.addWidget(button)

    def set_description(self, text: str) -> None:
        self._desc.setText(text)

    def set_title(self, text: str) -> None:
        self._title.setText(text)


class InfoRow(QWidget):
    def __init__(self, key: str, value: str = "", mono: bool = False, parent=None) -> None:
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 2, 0, 2)
        lay.setSpacing(8)
        self.key = QLabel(key)
        self.key.setObjectName("Muted")
        self.key.setMinimumWidth(72)
        self.value = QLabel(value)
        self.value.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.value.setWordWrap(False)
        if mono:
            self.value.setObjectName("Mono")
        lay.addWidget(self.key)
        lay.addStretch(1)
        lay.addWidget(self.value)

    def set_value(self, text: str) -> None:
        self.value.setText(text)
        self.value.setToolTip(text)


class Toast(QLabel):
    """短暂成功/失败反馈（不替代持续状态）。"""

    def __init__(self, parent: QWidget, text: str, tone: str = "success") -> None:
        super().__init__(parent)
        t = theme.current()
        color = t.hex("success") if tone == "success" else t.hex("danger") if tone == "danger" else t.hex("accent")
        self.setStyleSheet(
            f"background: {t.hex('surface.raised')}; color: {color}; border: 1px solid {t.hex('border.strong')};"
            f"border-radius: 6px; padding: 8px 14px; font-size: 12.5px;"
        )
        self.setText(text)
        self.setAlignment(Qt.AlignCenter)
        self.adjustSize()
        parent_rect = parent.rect()
        self.move(parent_rect.width() - self.width() - 24, parent_rect.height() - self.height() - 40)
        self.show()
        self.raise_()
        QTimer.singleShot(3800, self.deleteLater)


def toast(parent: QWidget, text: str, tone: str = "success") -> None:
    Toast(parent, text, tone)


class Divider(QFrame):
    def __init__(self, vertical: bool = False, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("VDivider" if vertical else "Divider")
        if vertical:
            self.setFixedWidth(1)
            self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Expanding)
        else:
            self.setFixedHeight(1)
            self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)


class ClickableRow(QWidget):
    clicked = Signal()
    double_clicked = Signal()

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.LeftButton:
            self.clicked.emit()
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:
        self.double_clicked.emit()
        super().mouseDoubleClickEvent(event)


class ElidedLabel(QLabel):
    """按可用宽度省略的单行标签，完整值放入 tooltip。"""

    def __init__(self, text: str = "", mode=Qt.ElideRight, parent=None) -> None:
        super().__init__(parent)
        self._full = text or ""
        self._mode = mode
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.setMinimumWidth(0)
        self.setText(self._full)

    def setText(self, text: str) -> None:
        self._full = text or ""
        self.setToolTip(self._full)
        self._apply()

    def fullText(self) -> str:
        return self._full

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._apply()

    def _apply(self) -> None:
        fm = self.fontMetrics()
        width = max(0, self.width() - 2)
        super().setText(fm.elidedText(self._full, self._mode, width))
