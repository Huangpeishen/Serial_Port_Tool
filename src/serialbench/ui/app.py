from __future__ import annotations

"""GUI 入口。"""

import sys

from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication

from ..infra.config import Config
from ..infra.db import Database
from . import icons, theme
from .context import AppContext
from .main_window import MainWindow


def main(argv: list[str] | None = None) -> int:
    app = QApplication(argv if argv is not None else sys.argv)
    app.setApplicationName("SerialBench")
    app.setOrganizationName("SerialBench")
    app.setApplicationDisplayName("SerialBench 串口测试工作台")
    config = Config.load()
    theme.apply_theme(app, str(config.get("general.theme", "dark")))
    db = Database()
    context = AppContext(config, db)
    window = MainWindow(context)
    window.setWindowIcon(QIcon(icons.pixmap("terminal", theme.current().hex("accent"), 64)))
    window.show()
    return app.exec()


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
