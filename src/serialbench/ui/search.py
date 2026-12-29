from __future__ import annotations

"""全局搜索（Ctrl+K）：端口、指令与动作。"""

from typing import Callable

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QVBoxLayout,
)

from . import icons, theme
from .widgets import Divider


class GlobalSearchDialog(QDialog):
    def __init__(self, context, actions: list[tuple[str, str, str, Callable]], parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("搜索")
        self.setWindowFlag(Qt.FramelessWindowHint, True)
        self.setModal(True)
        self.resize(620, 420)
        self.context = context
        self.actions = actions
        self._build()
        self._apply("")

    def _build(self) -> None:
        t = theme.current()
        self.setStyleSheet(
            f"QDialog {{ background: {t.hex('surface')}; border: 1px solid {t.hex('border.strong')}; border-radius: 6px; }}"
        )
        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 12, 12, 10)
        lay.setSpacing(8)
        row = QHBoxLayout()
        search_icon = QLabel()
        search_icon.setPixmap(icons.pixmap("search", t.hex("text.secondary"), 16))
        row.addWidget(search_icon)
        self.input = QLineEdit()
        self.input.setPlaceholderText("搜索端口、指令或动作…")
        self.input.setStyleSheet("border: none; background: transparent; font-size: 15px;")
        self.input.textChanged.connect(self._apply)
        self.input.returnPressed.connect(self._activate_current)
        row.addWidget(self.input, 1)
        esc = QLabel("Esc 关闭")
        esc.setObjectName("Tiny")
        row.addWidget(esc)
        lay.addLayout(row)
        lay.addWidget(Divider())
        self.list = QListWidget()
        self.list.itemActivated.connect(lambda _i: self._activate_current())
        lay.addWidget(self.list, 1)
        self.list.setFocusPolicy(Qt.NoFocus)
        self.input.setFocus()

    def keyPressEvent(self, event) -> None:
        if event.key() in (Qt.Key_Down, Qt.Key_Up):
            self._move(event.key())
            return
        if event.key() == Qt.Key_Escape:
            self.reject()
            return
        super().keyPressEvent(event)

    def _move(self, key) -> None:
        cur = self.list.currentRow()
        if key == Qt.Key_Down:
            cur = min(self.list.count() - 1, cur + 1)
        else:
            cur = max(0, cur - 1)
        if cur >= 0:
            self.list.setCurrentRow(cur)

    def _apply(self, text: str) -> None:
        t = theme.current()
        self.list.clear()
        query = text.strip().lower()
        for kind, title, subtitle, callback in self.actions:
            hay = f"{title} {subtitle} {kind}".lower()
            if query and query not in hay:
                continue
            icon_name = {"port": "usb", "command": "terminal", "action": "workbench", "nav": "workbench"}.get(kind, "dot")
            item = QListWidgetItem(icons.icon(icon_name, t.hex("accent" if kind != "action" else "text.secondary"), 16), title)
            item.setToolTip(subtitle)
            item.setData(Qt.UserRole, callback)
            if subtitle:
                item.setText(f"{title}    {subtitle}")
            self.list.addItem(item)
        if self.list.count():
            self.list.setCurrentRow(0)
        elif query:
            item = QListWidgetItem(f"没有匹配 “{text}”")
            item.setFlags(Qt.NoItemFlags)
            self.list.addItem(item)

    def _activate_current(self) -> None:
        item = self.list.currentItem()
        if not item:
            return
        callback = item.data(Qt.UserRole)
        self.accept()
        if callable(callback):
            callback()
