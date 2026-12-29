from __future__ import annotations

"""设计令牌与全局样式（深/浅色），所有控件统一从这里取色。"""

import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from PySide6.QtCore import QStandardPaths
from PySide6.QtGui import QColor, QFont, QPalette
from PySide6.QtWidgets import QApplication


@dataclass
class Theme:
    name: str
    tokens: dict[str, str] = field(default_factory=dict)

    def color(self, key: str) -> QColor:
        return QColor(self.tokens.get(key, "#FF00FF"))

    def hex(self, key: str) -> str:
        return self.tokens.get(key, "#FF00FF")

    @property
    def dark(self) -> bool:
        return self.name == "dark"


DARK = Theme(
    "dark",
    {
        "canvas": "#12181B",
        "surface": "#1A2327",
        "surface.muted": "#202C31",
        "surface.raised": "#223036",
        "border": "#35464E",
        "border.strong": "#465A63",
        "text.primary": "#E3ECEF",
        "text.secondary": "#9CB0B8",
        "text.tertiary": "#6E838C",
        "accent": "#54C1D1",
        "accent.hover": "#6ACEDC",
        "accent.pressed": "#3FA9B8",
        "accent.on": "#0B1A1E",
        "accent.soft": "#173D46",
        "rx": "#54C9B4",
        "tx": "#B5A0EB",
        "success": "#72C589",
        "success.soft": "#183024",
        "warning": "#E3B35C",
        "warning.soft": "#302914",
        "danger": "#F08578",
        "danger.soft": "#33201D",
        "focus": "#8BD8E5",
        "selection": "#1C4651",
        "shadow": "#000000",
        "nav.bg": "#0C1214",
        "nav.active": "#16262B",
        "scrollbar": "#3A4A51",
        "scrollbar.hover": "#4C5F67",
    },
)

LIGHT = Theme(
    "light",
    {
        "canvas": "#F4F6F7",
        "surface": "#FFFFFF",
        "surface.muted": "#EDF2F4",
        "surface.raised": "#F7FAFB",
        "border": "#D6DEE2",
        "border.strong": "#B9C7CD",
        "text.primary": "#15252B",
        "text.secondary": "#52666F",
        "text.tertiary": "#7C9099",
        "accent": "#0C7285",
        "accent.hover": "#0E8399",
        "accent.pressed": "#095D6D",
        "accent.on": "#FFFFFF",
        "accent.soft": "#D9EEF2",
        "rx": "#087A6D",
        "tx": "#6950A1",
        "success": "#257A3E",
        "success.soft": "#E3F3E8",
        "warning": "#9A6200",
        "warning.soft": "#FBF0DA",
        "danger": "#B9382C",
        "danger.soft": "#FBE9E7",
        "focus": "#005F73",
        "selection": "#D9EEF2",
        "shadow": "#00000022",
        "nav.bg": "#E9EFF1",
        "nav.active": "#D9EEF2",
        "scrollbar": "#C4D0D5",
        "scrollbar.hover": "#A9B9C0",
    },
)

THEMES = {"dark": DARK, "light": LIGHT}

UI_FONT_FAMILY = '"Microsoft YaHei UI", "Source Han Sans SC", "Segoe UI", "PingFang SC", sans-serif'
MONO_FONT_FAMILY = '"Cascadia Mono", "Consolas", "JetBrains Mono", "IBM Plex Mono", monospace'


def _asset_dir() -> Path:
    base = QStandardPaths.writableLocation(QStandardPaths.CacheLocation) or tempfile.gettempdir()
    d = Path(base) / "serialbench-ui"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _write_assets(t: Theme) -> dict[str, str]:
    d = _asset_dir()
    chevron = (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16" fill="none" '
        f'stroke="{t.hex("text.secondary")}" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round">'
        f'<path d="M4 6l4 4 4-4"/></svg>'
    )
    check = (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16" fill="none" '
        f'stroke="{t.hex("accent.on")}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">'
        f'<path d="M3.5 8.5l3 3 6-7"/></svg>'
    )
    out: dict[str, str] = {}
    for name, content in (("chevron", chevron), ("check", check)):
        path = d / f"{name}-{t.name}.svg"
        if not path.exists():
            path.write_text(content, encoding="utf-8")
        out[name] = str(path).replace("\\", "/")
    return out


def qss(t: Theme) -> str:
    assets = _write_assets(t)
    chevron = assets["chevron"]
    check = assets["check"]
    c = t.hex
    return f"""
* {{
    outline: none;
}}
QWidget {{
    background: transparent;
    color: {c('text.primary')};
    font-family: {UI_FONT_FAMILY};
    font-size: 13px;
}}
QMainWindow, QDialog {{ background: {c('canvas')}; }}
QWidget#Page {{ background: {c('canvas')}; }}
QWidget#NavRail {{ background: {c('nav.bg')}; border-right: 1px solid {c('border')}; }}
QWidget#Header {{ background: {c('surface')}; border-bottom: 1px solid {c('border')}; }}
QWidget#StatusBar {{ background: {c('surface.muted')}; border-top: 1px solid {c('border')}; }}
QWidget#Panel {{ background: {c('surface')}; border-right: 1px solid {c('border')}; }}
QWidget#PanelRight {{ background: {c('surface')}; border-left: 1px solid {c('border')}; }}
QWidget#PanelHeader {{ background: transparent; }}
QLabel {{ background: transparent; }}
QLabel#AppName {{ font-size: 14px; font-weight: 600; }}
QLabel#SectionTitle {{ font-size: 13px; font-weight: 600; }}
QLabel#Muted {{ color: {c('text.secondary')}; }}
QLabel#Tiny {{ color: {c('text.secondary')}; font-size: 12px; }}
QLabel#Mono {{ font-family: {MONO_FONT_FAMILY}; font-size: 12.5px; }}
QLabel#PageTitle {{ font-size: 20px; font-weight: 600; }}
QLabel#StatBig {{ font-size: 22px; font-weight: 600; }}
QFrame#Divider {{ background: {c('border')}; max-height: 1px; border: none; }}
QFrame#VDivider {{ background: {c('border')}; max-width: 1px; border: none; }}

QPushButton {{
    background: transparent;
    border: 1px solid {c('border')};
    border-radius: 4px;
    min-height: 30px;
    padding: 0 12px;
    color: {c('text.primary')};
}}
QPushButton:hover {{ background: {c('surface.muted')}; border-color: {c('border.strong')}; }}
QPushButton:pressed {{ background: {c('accent.soft')}; }}
QPushButton:disabled {{ color: {c('text.tertiary')}; border-color: {c('border')}; background: transparent; }}
QPushButton:focus {{ border: 1px solid {c('focus')}; }}
QPushButton[kind="primary"] {{
    background: {c('accent')};
    color: {c('accent.on')};
    border: 1px solid {c('accent')};
    font-weight: 600;
}}
QPushButton[kind="primary"]:hover {{ background: {c('accent.hover')}; border-color: {c('accent.hover')}; }}
QPushButton[kind="primary"]:pressed {{ background: {c('accent.pressed')}; }}
QPushButton[kind="primary"]:disabled {{ background: {c('surface.muted')}; color: {c('text.tertiary')}; border-color: {c('border')}; }}
QPushButton[kind="ghost"] {{ border: 1px solid transparent; background: transparent; }}
QPushButton[kind="ghost"]:hover {{ background: {c('surface.muted')}; border-color: {c('border')}; }}
QPushButton[kind="danger"] {{ color: {c('danger')}; border-color: {c('danger')}; }}
QPushButton[kind="danger"]:hover {{ background: {c('danger.soft')}; }}
QPushButton[kind="subtle"] {{ border-color: transparent; color: {c('text.secondary')}; }}
QPushButton[kind="subtle"]:hover {{ color: {c('text.primary')}; background: {c('surface.muted')}; }}
QPushButton[active="true"] {{ background: {c('accent.soft')}; color: {c('accent')}; border-color: {c('accent')}; }}
QPushButton#IconButton {{ min-width: 28px; min-height: 28px; padding: 0; }}
QPushButton::menu-indicator {{ image: none; }}

QToolButton {{
    background: transparent; border: 1px solid transparent; border-radius: 4px;
    min-width: 28px; min-height: 28px; padding: 0;
}}
QToolButton:hover {{ background: {c('surface.muted')}; border-color: {c('border')}; }}
QToolButton:pressed {{ background: {c('accent.soft')}; }}

QLineEdit, QPlainTextEdit, QTextEdit, QSpinBox, QDoubleSpinBox, QComboBox {{
    background: {c('surface.muted')};
    border: 1px solid {c('border')};
    border-radius: 4px;
    padding: 4px 8px;
    color: {c('text.primary')};
    selection-background-color: {c('selection')};
    selection-color: {c('text.primary')};
}}
QLineEdit {{ min-height: 22px; }}
QLineEdit:focus, QPlainTextEdit:focus, QTextEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus {{
    border: 1px solid {c('accent')};
}}
QLineEdit:disabled, QPlainTextEdit:disabled, QComboBox:disabled {{ color: {c('text.tertiary')}; }}
QLineEdit[error="true"], QPlainTextEdit[error="true"] {{ border: 1px solid {c('danger')}; }}
QComboBox {{ min-height: 22px; padding-right: 22px; }}
QComboBox::drop-down {{ border: none; width: 22px; }}
QComboBox::down-arrow {{ image: url("{chevron}"); width: 12px; height: 12px; }}
QComboBox QAbstractItemView {{
    background: {c('surface')};
    border: 1px solid {c('border')};
    selection-background-color: {c('accent.soft')};
    selection-color: {c('text.primary')};
    padding: 4px;
    outline: none;
}}
QSpinBox::up-button, QSpinBox::down-button {{ width: 16px; background: transparent; border: none; }}

QCheckBox {{ spacing: 8px; color: {c('text.primary')}; }}
QCheckBox::indicator {{
    width: 15px; height: 15px; border-radius: 3px;
    border: 1px solid {c('border.strong')}; background: {c('surface.muted')};
}}
QCheckBox::indicator:checked {{ background: {c('accent')}; border-color: {c('accent')}; image: url("{check}"); }}
QRadioButton::indicator {{ width: 14px; height: 14px; border-radius: 7px; border: 1px solid {c('border.strong')}; }}
QRadioButton::indicator:checked {{ background: {c('accent')}; border-color: {c('accent')}; }}

QTableView, QTreeView, QListView {{
    background: {c('surface')};
    border: none;
    gridline-color: transparent;
    selection-background-color: {c('accent.soft')};
    selection-color: {c('text.primary')};
    alternate-background-color: {c('surface')};
    outline: none;
}}
QTableView::item {{ padding: 0 8px; border: none; }}
QListView::item {{ padding: 4px 6px; border-radius: 4px; }}
QListView::item:hover {{ background: {c('surface.muted')}; }}
QListView::item:selected {{ background: {c('accent.soft')}; color: {c('text.primary')}; }}
QHeaderView {{ background: {c('surface.muted')}; border: none; }}
QHeaderView::section {{
    background: {c('surface.muted')};
    color: {c('text.secondary')};
    border: none;
    border-bottom: 1px solid {c('border')};
    padding: 6px 8px;
    font-size: 12px;
    font-weight: 500;
}}
QHeaderView::section:hover {{ color: {c('text.primary')}; }}
QTableCornerButton::section {{ background: {c('surface.muted')}; border: none; }}

QScrollBar:vertical {{ background: transparent; width: 10px; margin: 0; }}
QScrollBar::handle:vertical {{ background: {c('scrollbar')}; border-radius: 3px; min-height: 28px; margin: 1px 2px; }}
QScrollBar::handle:vertical:hover {{ background: {c('scrollbar.hover')}; }}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: transparent; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 0; }}
QScrollBar::handle:horizontal {{ background: {c('scrollbar')}; border-radius: 3px; min-width: 28px; margin: 2px 1px; }}
QScrollBar::handle:horizontal:hover {{ background: {c('scrollbar.hover')}; }}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{ width: 0; }}
QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {{ background: transparent; }}

QSplitter::handle {{ background: {c('border')}; }}
QSplitter::handle:horizontal {{ width: 1px; }}
QSplitter::handle:vertical {{ height: 1px; }}
QSplitter::handle:hover {{ background: {c('accent')}; }}

QTabWidget::pane {{ border: none; background: {c('surface')}; }}
QTabBar {{ background: {c('surface')}; }}
QTabBar::tab {{
    background: transparent;
    color: {c('text.secondary')};
    border: none;
    border-bottom: 2px solid transparent;
    padding: 7px 14px;
    min-height: 20px;
}}
QTabBar::tab:hover {{ color: {c('text.primary')}; background: {c('surface.muted')}; }}
QTabBar::tab:selected {{ color: {c('text.primary')}; border-bottom: 2px solid {c('accent')}; background: {c('surface')}; }}
QTabBar::close-button {{ image: none; }}
QTabBar::scroller {{ width: 18px; }}

QMenu {{
    background: {c('surface')};
    border: 1px solid {c('border')};
    padding: 5px;
}}
QMenu::item {{ padding: 6px 22px 6px 12px; border-radius: 4px; }}
QMenu::item:selected {{ background: {c('accent.soft')}; color: {c('text.primary')}; }}
QMenu::separator {{ height: 1px; background: {c('border')}; margin: 4px 6px; }}

QToolTip {{
    background: {c('surface.raised')};
    color: {c('text.primary')};
    border: 1px solid {c('border.strong')};
    padding: 4px 7px;
}}
QProgressBar {{
    background: {c('surface.muted')}; border: 1px solid {c('border')}; border-radius: 3px;
    height: 8px; text-align: center; color: transparent;
}}
QProgressBar::chunk {{ background: {c('accent')}; border-radius: 2px; }}
QGroupBox {{ border: 1px solid {c('border')}; border-radius: 4px; margin-top: 14px; padding-top: 8px; }}
QGroupBox::title {{ subcontrol-origin: margin; left: 10px; padding: 0 4px; color: {c('text.secondary')}; }}
QListWidget, QTableWidget {{ background: {c('surface')}; border: none; }}
QStackedWidget {{ background: {c('canvas')}; }}
QScrollArea {{ border: none; background: transparent; }}
QScrollArea > QWidget > QWidget {{ background: transparent; }}
QFrame#Card {{ background: {c('surface')}; border: 1px solid {c('border')}; border-radius: 6px; }}
QFrame#SoftCard {{ background: {c('surface.muted')}; border: 1px solid {c('border')}; border-radius: 6px; }}
QFrame#Banner {{ border-radius: 4px; }}
QFrame#Banner[level="info"] {{ background: {c('accent.soft')}; border: 1px solid {c('accent')}; }}
QFrame#Banner[level="warning"] {{ background: {c('warning.soft')}; border: 1px solid {c('warning')}; }}
QFrame#Banner[level="danger"] {{ background: {c('danger.soft')}; border: 1px solid {c('danger')}; }}
QFrame#Banner[level="success"] {{ background: {c('success.soft')}; border: 1px solid {c('success')}; }}
QFrame#InspectorBlock {{ background: {c('surface.muted')}; border: 1px solid {c('border')}; border-radius: 4px; }}
QLabel#Badge {{ border-radius: 10px; padding: 2px 9px; font-size: 12px; }}
QLabel#Badge[tone="accent"] {{ background: {c('accent.soft')}; color: {c('accent')}; }}
QLabel#Badge[tone="success"] {{ background: {c('success.soft')}; color: {c('success')}; }}
QLabel#Badge[tone="warning"] {{ background: {c('warning.soft')}; color: {c('warning')}; }}
QLabel#Badge[tone="danger"] {{ background: {c('danger.soft')}; color: {c('danger')}; }}
QLabel#Badge[tone="muted"] {{ background: {c('surface.muted')}; color: {c('text.secondary')}; }}
QMenuBar {{ background: {c('surface')}; }}
QStatusBar {{ background: {c('surface.muted')}; color: {c('text.secondary')}; }}
"""


def apply_theme(app: QApplication, mode: str = "dark") -> Theme:
    global _CURRENT
    theme = THEMES.get(mode, DARK)
    _CURRENT = theme
    app.setStyle("Fusion")
    pal = QPalette()
    pal.setColor(QPalette.Window, theme.color("canvas"))
    pal.setColor(QPalette.WindowText, theme.color("text.primary"))
    pal.setColor(QPalette.Base, theme.color("surface"))
    pal.setColor(QPalette.AlternateBase, theme.color("surface.muted"))
    pal.setColor(QPalette.Text, theme.color("text.primary"))
    pal.setColor(QPalette.Button, theme.color("surface"))
    pal.setColor(QPalette.ButtonText, theme.color("text.primary"))
    pal.setColor(QPalette.Highlight, theme.color("accent"))
    pal.setColor(QPalette.HighlightedText, theme.color("accent.on"))
    pal.setColor(QPalette.ToolTipBase, theme.color("surface.raised"))
    pal.setColor(QPalette.ToolTipText, theme.color("text.primary"))
    pal.setColor(QPalette.PlaceholderText, theme.color("text.tertiary"))
    pal.setColor(QPalette.Disabled, QPalette.Text, theme.color("text.tertiary"))
    pal.setColor(QPalette.Disabled, QPalette.ButtonText, theme.color("text.tertiary"))
    app.setPalette(pal)
    app.setStyleSheet(qss(theme))
    font = QFont("Microsoft YaHei UI")
    font.setPixelSize(13)
    app.setFont(font)
    return theme


def mono_font(size: int = 13) -> QFont:
    f = QFont("Cascadia Mono")
    f.setStyleHint(QFont.Monospace)
    f.setFamilies(["Cascadia Mono", "Consolas", "JetBrains Mono", "IBM Plex Mono"])
    f.setPixelSize(size)
    return f


_CURRENT = DARK


def current() -> Theme:
    return _CURRENT


ANSI_PALETTES: dict[str, tuple[str, ...]] = {
    "dark": (
        "#1E1E1E", "#E06C75", "#98C379", "#E5C07B", "#61AFEF", "#C678DD", "#56B6C2", "#D7DAE0",
        "#5C6370", "#FF7B86", "#B5E890", "#FFD68A", "#82C5FF", "#DE9BFF", "#7AD4DD", "#FFFFFF",
    ),
    "light": (
        "#2B2B2B", "#C0392B", "#2E7D32", "#9A6700", "#1565C0", "#7B1FA2", "#00838F", "#D0D7DE",
        "#555555", "#E74C3C", "#43A047", "#B98300", "#1E88E5", "#9C27B0", "#00ACC1", "#F5F5F5",
    ),
}


def ansi_palette(name: str | None = None) -> tuple[str, ...]:
    key = name or current().name
    return ANSI_PALETTES.get(key, ANSI_PALETTES["dark"])


def ansi_qcolor(value, palette: tuple[str, ...], default: QColor) -> QColor:
    """将终端 SGR 颜色值转换为 QColor。"""
    if value is None:
        return default
    if isinstance(value, tuple) and len(value) == 3:
        return QColor(int(value[0]), int(value[1]), int(value[2]))
    if isinstance(value, int):
        if 0 <= value < 16:
            return QColor(palette[value])
        if 16 <= value < 232:
            idx = value - 16
            r, g, b = idx // 36, (idx % 36) // 6, idx % 6
            levels = (0, 95, 135, 175, 215, 255)
            return QColor(levels[r], levels[g], levels[b])
        if 232 <= value < 256:
            c = 8 + (value - 232) * 10
            return QColor(c, c, c)
    return default


def terminal_colors(name: str | None = None) -> dict:
    t = THEMES.get(name or current().name, DARK)
    return {
        "bg": QColor(t.hex("canvas")),
        "fg": QColor(t.hex("text.primary")),
        "cursor": QColor(t.hex("accent")),
        "cursor_text": QColor(t.hex("accent.on")),
        "selection": QColor(t.hex("selection")),
        "selection_fg": QColor(t.hex("text.primary")),
        "ansi": ansi_palette(name or t.name),
    }
