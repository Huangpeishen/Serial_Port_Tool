from __future__ import annotations

"""应用上下文：配置、数据库、端口枚举与全局信号。"""

from PySide6.QtCore import QObject, Signal

from ..core.ports import PortEnumerator, PortInfo
from ..infra.config import Config
from ..infra.db import Database
from . import theme


class AppContext(QObject):
    ports_changed = Signal()
    theme_changed = Signal(str)
    settings_changed = Signal()
    toast_requested = Signal(str, str)

    def __init__(self, config: Config, db: Database) -> None:
        super().__init__()
        self.config = config
        self.db = db
        self.enumerator = PortEnumerator(config.get("general.poll_interval_ms", 500))
        self.ports: list[PortInfo] = []
        self.theme = theme.THEMES.get(config.get("general.theme", "dark"), theme.DARK)
        self._watched = False

    def start_watching(self) -> None:
        if self._watched:
            return
        self._watched = True
        self.enumerator.watch(lambda p: self.refresh_ports(), lambda p: self.refresh_ports())

    def stop(self) -> None:
        self.enumerator.stop()

    def refresh_ports(self) -> list[PortInfo]:
        self.ports = self.enumerator.snapshot()
        self.ports_changed.emit()
        return self.ports

    def set_theme(self, name: str) -> None:
        self.theme = theme.THEMES.get(name, theme.DARK)
        self.config.set("general.theme", name)
        self.theme_changed.emit(name)

    def toast(self, text: str, tone: str = "success") -> None:
        self.toast_requested.emit(text, tone)
