from __future__ import annotations

"""矢量图标：以 SVG 片段即时渲染并按主题着色（无需图片资源）。"""

from PySide6.QtCore import QByteArray, Qt
from PySide6.QtGui import QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

_SVG_TEMPLATE = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" '
    'stroke="{color}" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round">{body}</svg>'
)

_FILLED_TEMPLATE = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="{color}" '
    'stroke="none">{body}</svg>'
)

ICONS: dict[str, str] = {
    "workbench": '<rect x="3" y="4.5" width="18" height="15" rx="1.5"/><path d="M3 8.5h18"/><path d="M7 12l2.5 2L7 16"/><path d="M12.5 16h4"/>',
    "automation": '<path d="M4 6h8M4 12h6M4 18h5"/><path d="M14.5 8.5l6 3.5-6 3.5z"/>',
    "history": '<circle cx="12" cy="12" r="8.5"/><path d="M12 7.5V12l3 2"/>',
    "diagnostics": '<path d="M3 12h3.5l2 6 4-13 2.2 7H21"/>',
    "settings": '<path d="M4 7h16M4 12h16M4 17h16"/><circle cx="9" cy="7" r="2.2" fill="{color}"/><circle cx="15" cy="12" r="2.2" fill="{color}"/><circle cx="8" cy="17" r="2.2" fill="{color}"/>',
    "search": '<circle cx="10.5" cy="10.5" r="6.5"/><path d="M15.5 15.5L20 20"/>',
    "refresh": '<path d="M20 11.5A8 8 0 1 0 17.6 17"/><path d="M20 5v7h-7"/>',
    "plus": '<path d="M12 5v14M5 12h14"/>',
    "minus": '<path d="M5 12h14"/>',
    "close": '<path d="M6.5 6.5l11 11M17.5 6.5l-11 11"/>',
    "pause": '<path d="M9.5 5.5v13M14.5 5.5v13"/>',
    "play": '<path d="M7.5 4.8l11.5 7.2-11.5 7.2z"/>',
    "send": '<path d="M21 3L10 14"/><path d="M21 3l-7 18-4-7-7-4z"/>',
    "stop": '<rect x="6" y="6" width="12" height="12" rx="1"/>',
    "record": '<circle cx="12" cy="12" r="5" fill="{color}" stroke="none"/>',
    "dot": '<circle cx="12" cy="12" r="4" fill="{color}" stroke="none"/>',
    "chevron-down": '<path d="M6.5 9.5l5.5 5.5 5.5-5.5"/>',
    "chevron-right": '<path d="M9.5 6.5L15 12l-5.5 5.5"/>',
    "chevron-left": '<path d="M14.5 6.5L9 12l5.5 5.5"/>',
    "arrow-down": '<path d="M12 4v15M6 13.5l6 6 6-6"/>',
    "arrow-up": '<path d="M12 20V5M6 10.5l6-6 6 6"/>',
    "plug": '<path d="M9 3v5M15 3v5"/><path d="M6 8h12v3.5a6 6 0 0 1-12 0z"/><path d="M12 17.5V21"/>',
    "check": '<path d="M4 12.5l5 5L20 6.5"/>',
    "warning": '<path d="M12 3.5L21 20H3z"/><path d="M12 9.5v4.5M12 17.2v.4"/>',
    "info": '<circle cx="12" cy="12" r="8.5"/><path d="M12 11v5"/><path d="M12 7.8v.4"/>',
    "folder": '<path d="M3.5 6.5h6l2 2h9v11h-17z"/>',
    "file": '<path d="M6 3.5h8l4 4v13H6z"/><path d="M14 3.5V8h4"/>',
    "trash": '<path d="M4 7h16M9.5 7V4h5v3M6.5 7l1 14h9l1-14"/>',
    "save": '<path d="M4.5 4.5h11l4 4v11h-15z"/><path d="M8 4.5V9h7V4.5M8 19.5v-6h8v6"/>',
    "terminal": '<rect x="3" y="4.5" width="18" height="15" rx="1.5"/><path d="M7 10l3 2-3 2M13 14h4"/>',
    "filter": '<path d="M3.5 5.5h17l-6.8 7.6V19l-3.4-1.8v-4.1z"/>',
    "more": '<path d="M6 12h.01M12 12h.01M18 12h.01" stroke-width="2.6"/>',
    "download": '<path d="M12 3.5v12M7 10.5l5 5 5-5M4 20.5h16"/>',
    "external": '<path d="M14 4h6v6M20 4l-9 9M19 14v6H4V5h6"/>',
    "copy": '<rect x="9" y="9" width="11" height="12" rx="1"/><path d="M5 15H4V3h11v1"/>',
    "book": '<path d="M4 4.5h6.5v15H4zM13.5 4.5H20v15h-6.5z"/>',
    "usb": '<path d="M12 21V5"/><path d="M9 8L12 4l3 4"/><path d="M12 15l4.5-2.5V9.5M12 12.5L7.5 10V7"/>',
    "bluetooth": '<path d="M8 7l8 10-4 4V3l4 4L8 17"/>',
    "keyboard": '<rect x="2.5" y="6.5" width="19" height="11" rx="1.5"/><path d="M6 10h.01M9.5 10h.01M13 10h.01M16.5 10h.01M6 13.5h.01M18 13.5h.01M9 14h6"/>',
    "link": '<path d="M10 14a4.5 4.5 0 0 0 6.4 0l2.6-2.6a4.5 4.5 0 0 0-6.4-6.4L11 6.6"/><path d="M14 10a4.5 4.5 0 0 0-6.4 0L5 12.6a4.5 4.5 0 0 0 6.4 6.4l1.6-1.6"/>',
    "shield": '<path d="M12 3l7.5 3v6c0 4.5-3 7.5-7.5 9-4.5-1.5-7.5-4.5-7.5-9V6z"/><path d="M9 12l2 2 4-4"/>',
    "list": '<path d="M8 6h13M8 12h13M8 18h13M3.5 6h.01M3.5 12h.01M3.5 18h.01" stroke-width="2"/>',
    "clock": '<circle cx="12" cy="12" r="8.5"/><path d="M12 7.5V12l3.5 2"/>',
    "sun": '<circle cx="12" cy="12" r="4"/><path d="M12 2.5v2M12 19.5v2M4.2 4.2l1.4 1.4M18.4 18.4l1.4 1.4M2.5 12h2M19.5 12h2M4.2 19.8l1.4-1.4M18.4 5.6l1.4-1.4"/>',
    "moon": '<path d="M20 14.5A8.5 8.5 0 0 1 9.5 4 8.5 8.5 0 1 0 20 14.5z"/>',
}


def icon(name: str, color: str, size: int = 18) -> QIcon:
    return _render(name, color, size, 1.0)


def icon_checked(name: str, color_normal: str, color_checked: str, size: int = 18) -> QIcon:
    ic = QIcon()
    ic.addPixmap(_pixmap(name, color_normal, size, 1.0), QIcon.Normal, QIcon.Off)
    ic.addPixmap(_pixmap(name, color_checked, size, 1.0), QIcon.Normal, QIcon.On)
    return ic


_CACHE: dict[tuple, QPixmap] = {}


def _pixmap(name: str, color: str, size: int, ratio: float) -> QPixmap:
    key = (name, color, size, ratio)
    if key in _CACHE:
        return _CACHE[key]
    body = ICONS.get(name, ICONS["dot"])
    if "{color}" in body:
        svg = _FILLED_TEMPLATE.format(color=color, body=body.replace("{color}", "#ffffff"))
        # 用真实颜色重新生成（模板里的 fill 由 body 提供时统一覆盖）
        svg = (
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="{color}" stroke="none">'
            + body.replace("{color}", color)
            + "</svg>"
        )
    else:
        svg = _SVG_TEMPLATE.format(color=color, body=body)
    renderer = QSvgRenderer(QByteArray(svg.encode("utf-8")))
    px_size = max(8, int(size * ratio))
    pm = QPixmap(px_size, px_size)
    pm.fill(Qt.transparent)
    painter = QPainter(pm)
    painter.setRenderHint(QPainter.Antialiasing, True)
    renderer.render(painter)
    painter.end()
    pm.setDevicePixelRatio(ratio)
    _CACHE[key] = pm
    return pm


def _render(name: str, color: str, size: int, ratio: float) -> QIcon:
    return QIcon(_pixmap(name, color, size, ratio))


def pixmap(name: str, color: str, size: int = 18) -> QPixmap:
    return _pixmap(name, color, size, 1.0)
