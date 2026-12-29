from __future__ import annotations

"""工作台：设备面板、连接参数、终端标签、事件检查器。"""

from pathlib import Path

from PySide6.QtCore import QSize, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QColor, QGuiApplication, QPainter, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSplitter,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ..core.command import RISK_LABELS, CommandSpec
from ..core.errors import SerialBenchError, make_error
from ..core.payload import LINE_ENDING_LABELS
from ..core.ports import PortInfo
from ..infra.files import atomic_write_text
from ..core.session import PortSession, SessionConfig
from ..infra import paths
from . import icons, theme
from .context import AppContext
from .log_model import LogRow
from .terminal import TerminalWidget
from .widgets import Badge, Banner, Divider, ElidedLabel, EmptyState, IconButton, InfoRow, Segmented, repolish, toast


BAUD_RATES = ["9600", "19200", "38400", "57600", "115200", "230400", "460800", "921600", "1500000", "2000000", "3000000"]


def state_color(state: str) -> str:
    t = theme.current()
    return {
        "open": t.hex("success"),
        "opening": t.hex("warning"),
        "disconnected": t.hex("danger"),
        "closed": t.hex("text.tertiary"),
        "disconnecting": t.hex("warning"),
    }.get(state, t.hex("text.tertiary"))


def dot_icon(state: str, size: int = 8) -> QPixmap:
    color = QColor(state_color(state))
    pm = QPixmap(size, size)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.setBrush(color)
    p.setPen(Qt.NoPen)
    p.drawEllipse(0, 0, size, size)
    p.end()
    return pm


class _TaskWorker(QThread):
    """在后台线程执行阻塞的会话打开/重连/关闭操作。"""

    succeeded = Signal(object)
    failed = Signal(object)

    def __init__(self, fn, parent=None) -> None:
        super().__init__(parent)
        self._fn = fn

    def run(self) -> None:
        try:
            result = self._fn()
        except Exception as exc:
            self.failed.emit(exc)
        else:
            self.succeeded.emit(result)


class DeviceRow(QFrame):
    selected = Signal()
    activated = Signal()
    connect_clicked = Signal()

    def __init__(self, info: PortInfo, profile_name: str = "", parent=None) -> None:
        super().__init__(parent)
        self.info = info
        self.profile_name = profile_name
        self._selected = False
        self.setObjectName("DeviceRow")
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedHeight(56)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setAccessibleName(f"{profile_name or info.description or info.device} {info.device}")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 7, 8, 7)
        lay.setSpacing(9)
        self.dot = QLabel()
        self.dot.setFixedSize(8, 8)
        self.dot.setPixmap(dot_icon("closed"))
        lay.addWidget(self.dot, 0, Qt.AlignTop)
        col = QVBoxLayout()
        col.setSpacing(2)
        top = QHBoxLayout()
        top.setSpacing(6)
        self.name = ElidedLabel(profile_name or info.description or info.device)
        self.name.setStyleSheet("font-weight: 500;")
        self.name.setMinimumWidth(30)
        top.addWidget(self.name, 1)
        self.port = QLabel(info.device)
        self.port.setObjectName("Mono")
        self.port.setStyleSheet(f"color: {theme.current().hex('text.secondary')}; font-size: 11.5px;")
        self.port.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.port.setFixedWidth(46)
        top.addWidget(self.port)
        col.addLayout(top)
        bottom = QHBoxLayout()
        bottom.setSpacing(6)
        sub = ElidedLabel(self._subtitle())
        sub.setObjectName("Tiny")
        sub.setStyleSheet(f"color: {theme.current().hex('text.tertiary')}; font-size: 11.5px;")
        bottom.addWidget(sub, 1)
        self.status = QLabel("未连接")
        self.status.setStyleSheet(f"color: {theme.current().hex('text.tertiary')}; font-size: 11.5px;")
        bottom.addWidget(self.status, 0, Qt.AlignRight)
        col.addLayout(bottom)
        lay.addLayout(col, 1)
        self._refresh_style()

    def _subtitle(self) -> str:
        parts = []
        if self.info.manufacturer:
            parts.append(self.info.manufacturer)
        if self.info.identity_short:
            parts.append(self.info.identity_short)
        return " · ".join(parts) or self.info.kind_label

    def set_state(self, state: str) -> None:
        self.dot.setPixmap(dot_icon(state))
        labels = {"open": "已连接", "opening": "连接中", "closed": "未连接", "disconnected": "已断开"}
        self.status.setText(labels.get(state, state))
        self.status.setStyleSheet(f"color: {state_color(state)}; font-size: 11.5px;")

    def set_selected(self, value: bool) -> None:
        self._selected = value
        self._refresh_style()

    def _refresh_style(self) -> None:
        t = theme.current()
        bg = t.hex("accent.soft") if self._selected else "transparent"
        border = t.hex("accent") if self._selected else "transparent"
        left = t.hex("accent") if self._selected else "transparent"
        self.setStyleSheet(
            f"QFrame#DeviceRow {{ background: {bg}; border: 1px solid {border}; border-left: 3px solid {left};"
            f"border-radius: 4px; }}"
        )

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.LeftButton:
            self.setFocus(Qt.MouseFocusReason)
            self.selected.emit()
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:
        self.activated.emit()
        super().mouseDoubleClickEvent(event)

    def keyPressEvent(self, event) -> None:
        if event.key() in (Qt.Key_Return, Qt.Key_Enter):
            self.activated.emit()
        elif event.key() == Qt.Key_Space:
            self.selected.emit()
        else:
            super().keyPressEvent(event)

    def focusInEvent(self, event) -> None:
        super().focusInEvent(event)
        t = theme.current()
        self.setStyleSheet(
            f"QFrame#DeviceRow {{ background: {t.hex('surface.muted')}; border: 1px solid {t.hex('focus')};"
            f"border-left: 3px solid {t.hex('focus')}; border-radius: 4px; }}"
        )

    def focusOutEvent(self, event) -> None:
        super().focusOutEvent(event)
        self._refresh_style()


class DevicePanel(QWidget):
    connect_requested = Signal(object, dict)  # PortInfo, params
    disconnect_requested = Signal(object)
    command_open = Signal(object)
    command_send = Signal(object)
    new_command = Signal()
    commands_changed = Signal()
    scan_requested = Signal()
    diagnostics_requested = Signal()
    save_profile_requested = Signal(object)

    def __init__(self, context: AppContext, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("Panel")
        self.context = context
        self.setMinimumWidth(200)
        self.setMaximumWidth(380)
        self.rows: list[DeviceRow] = []
        self.selected: PortInfo | None = None
        self._states: dict[str, str] = {}
        self._build()
        context.ports_changed.connect(self.refresh_ports)

    def _build(self) -> None:
        t = theme.current()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        head = QWidget()
        head_lay = QHBoxLayout(head)
        head_lay.setContentsMargins(12, 10, 8, 8)
        head_lay.setSpacing(6)
        self.tabs = Segmented([("devices", "设备"), ("commands", "指令库")], current="devices")
        self.tabs.changed.connect(self._switch_tab)
        head_lay.addWidget(self.tabs)
        head_lay.addStretch(1)
        self.scan_btn = IconButton("refresh", "重新扫描端口")
        self.scan_btn.clicked.connect(self.scan_requested)
        head_lay.addWidget(self.scan_btn)
        self.add_btn = IconButton("plus", "打开端口")
        self.add_btn.clicked.connect(self._open_selected)
        head_lay.addWidget(self.add_btn)
        lay.addWidget(head)
        lay.addWidget(Divider())

        self.pages = QWidget()
        pages_lay = QVBoxLayout(self.pages)
        pages_lay.setContentsMargins(0, 0, 0, 0)
        pages_lay.setSpacing(0)
        lay.addWidget(self.pages, 1)

        self.device_page = QWidget()
        dlay = QVBoxLayout(self.device_page)
        dlay.setContentsMargins(0, 0, 0, 0)
        dlay.setSpacing(0)
        filter_wrap = QWidget()
        fl = QHBoxLayout(filter_wrap)
        fl.setContentsMargins(12, 8, 12, 6)
        self.filter = QLineEdit()
        self.filter.setPlaceholderText("筛选端口或设备…")
        self.filter.setClearButtonEnabled(True)
        self.filter.textChanged.connect(self._apply_filter)
        fl.addWidget(self.filter)
        dlay.addWidget(filter_wrap)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.list_host = QWidget()
        self.list_lay = QVBoxLayout(self.list_host)
        self.list_lay.setContentsMargins(8, 2, 8, 8)
        self.list_lay.setSpacing(6)
        self.scroll.setWidget(self.list_host)
        dlay.addWidget(self.scroll, 1)

        self.empty = EmptyState(
            "usb",
            "未检测到串口",
            "插入 USB 转串口设备后会自动出现；未识别时请检查驱动。",
        )
        scan2 = QPushButton("重新扫描")
        scan2.clicked.connect(self.scan_requested)
        self.empty.add_action(scan2)
        diag2 = QPushButton("环境诊断")
        diag2.clicked.connect(self.diagnostics_requested)
        self.empty.add_action(diag2)
        self.empty.setVisible(False)
        dlay.addWidget(self.empty, 1)

        # 连接参数
        self.conn_card = QFrame()
        self.conn_card.setObjectName("ConnCard")
        cl = QVBoxLayout(self.conn_card)
        cl.setContentsMargins(12, 10, 12, 10)
        cl.setSpacing(7)
        cl.addWidget(Divider())
        title_row = QHBoxLayout()
        self.conn_title = QLabel("连接参数")
        self.conn_title.setObjectName("SectionTitle")
        title_row.addWidget(self.conn_title)
        title_row.addStretch(1)
        self.conn_badge = Badge("未连接", "muted")
        title_row.addWidget(self.conn_badge)
        cl.addLayout(title_row)
        row1 = QHBoxLayout()
        row1.setSpacing(6)
        self.baud = QComboBox()
        self.baud.setEditable(True)
        self.baud.addItems(BAUD_RATES)
        self.baud.setCurrentText("115200")
        self.baud.setToolTip("波特率（300–4000000，可自定义）")
        row1.addWidget(self.baud, 1)
        self.frame_combo = QComboBox()
        self.frame_combo.addItems(["8N1", "8E1", "8O1", "7E1", "7N1", "8N2", "8N1.5"])
        self.frame_combo.setFixedWidth(84)
        row1.addWidget(self.frame_combo)
        cl.addLayout(row1)
        adv_row = QHBoxLayout()
        self.adv_btn = QPushButton("高级参数")
        self.adv_btn.setProperty("kind", "subtle")
        self.adv_btn.setCheckable(True)
        self.adv_btn.clicked.connect(self._toggle_advanced)
        adv_row.addWidget(self.adv_btn)
        adv_row.addStretch(1)
        self.encode = QComboBox()
        self.encode.addItems(["UTF-8", "GBK", "Latin-1", "ASCII"])
        default_enc = str(self.context.config.get("terminal.default_encoding", "utf-8"))
        self.encode.setCurrentText({"utf-8": "UTF-8", "gbk": "GBK", "latin-1": "Latin-1", "ascii": "ASCII"}.get(default_enc, "UTF-8"))
        self.encode.setFixedWidth(88)
        adv_row.addWidget(QLabel("编码"))
        adv_row.addWidget(self.encode)
        cl.addLayout(adv_row)
        self.advanced = QWidget()
        al = QVBoxLayout(self.advanced)
        al.setContentsMargins(0, 2, 0, 2)
        al.setSpacing(6)
        flow_row = QHBoxLayout()
        flow_row.addWidget(QLabel("流控"))
        self.flow = QComboBox()
        self.flow.addItems(["none", "rtscts", "xonxoff", "dsrdtr"])
        flow_row.addWidget(self.flow, 1)
        al.addLayout(flow_row)
        dtr_row = QHBoxLayout()
        self.dtr = QComboBox()
        self.dtr.addItems(["DTR 置位", "DTR 悬空", "DTR 清零"])
        self.dtr.setToolTip("DTR 置位可能复位 Arduino/ESP32；若连接后设备重启或立即断开，改为「悬空」后重连")
        self.rts = QComboBox()
        self.rts.addItems(["RTS 置位", "RTS 悬空", "RTS 清零"])
        self.rts.setToolTip("RTS 置位可能影响部分开发板的复位/BOOT 引脚；异常时改为「悬空」")
        dtr_row.addWidget(self.dtr, 1)
        dtr_row.addWidget(self.rts, 1)
        al.addLayout(dtr_row)
        self.auto_reconnect = QComboBox()
        self.auto_reconnect.addItems(["不自动重连", "自动重连（最多 5 次）"])
        al.addWidget(self.auto_reconnect)
        self.advanced.setVisible(False)
        cl.addWidget(self.advanced)
        self.conn_error = Banner("", "danger")
        self.conn_error.setVisible(False)
        cl.addWidget(self.conn_error)
        self.connect_btn = QPushButton("连接")
        self.connect_btn.setProperty("kind", "primary")
        self.connect_btn.setIcon(icons.icon("plug", t.hex("accent.on"), 15))
        self.connect_btn.setCursor(Qt.PointingHandCursor)
        self.connect_btn.clicked.connect(self._connect)
        cl.addWidget(self.connect_btn)
        self.profile_btn = QPushButton("+ 保存为设备档案")
        self.profile_btn.setProperty("kind", "subtle")
        self.profile_btn.clicked.connect(lambda: self.selected and self.save_profile_requested.emit(self.selected))
        cl.addWidget(self.profile_btn)
        self.conn_card.setVisible(False)
        dlay.addWidget(self.conn_card)
        pages_lay.addWidget(self.device_page)

        # 指令库
        self.cmd_page = QWidget()
        cml = QVBoxLayout(self.cmd_page)
        cml.setContentsMargins(0, 0, 0, 0)
        cml.setSpacing(0)
        search_wrap = QWidget()
        sl = QVBoxLayout(search_wrap)
        sl.setContentsMargins(12, 8, 12, 6)
        sl.setSpacing(6)
        top_row = QHBoxLayout()
        top_row.setSpacing(6)
        self.cmd_group = QComboBox()
        self.cmd_group.setToolTip("按分组快速筛选指令")
        self.cmd_group.currentIndexChanged.connect(self._filter_commands)
        top_row.addWidget(self.cmd_group, 1)
        self.cmd_count = QLabel("")
        self.cmd_count.setObjectName("Tiny")
        top_row.addWidget(self.cmd_count)
        sl.addLayout(top_row)
        self.cmd_filter = QLineEdit()
        self.cmd_filter.setPlaceholderText("搜索指令…")
        self.cmd_filter.setClearButtonEnabled(True)
        self.cmd_filter.textChanged.connect(self._filter_commands)
        sl.addWidget(self.cmd_filter)
        cml.addWidget(search_wrap)
        self.cmd_scroll = QScrollArea()
        self.cmd_scroll.setWidgetResizable(True)
        self.cmd_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.cmd_host = QWidget()
        self.cmd_lay = QVBoxLayout(self.cmd_host)
        self.cmd_lay.setContentsMargins(8, 2, 8, 8)
        self.cmd_lay.setSpacing(2)
        self.cmd_scroll.setWidget(self.cmd_host)
        cml.addWidget(self.cmd_scroll, 1)
        self.cmd_empty = EmptyState(
            "book",
            "指令库为空",
            "创建常用指令后，可单击编辑、双击发送；指令也会出现在终端宏区。",
        )
        empty_new = QPushButton("+ 新建指令")
        empty_new.setProperty("kind", "primary")
        empty_new.clicked.connect(lambda: self.new_command.emit())
        self.cmd_empty.add_action(empty_new)
        empty_import = QPushButton("导入 YAML")
        empty_import.setProperty("kind", "subtle")
        empty_import.clicked.connect(self._import_commands)
        self.cmd_empty.add_action(empty_import)
        cml.addWidget(self.cmd_empty, 1)
        new_wrap = QWidget()
        nwl = QHBoxLayout(new_wrap)
        nwl.setContentsMargins(12, 6, 12, 10)
        new_btn = QPushButton("+ 新建指令")
        new_btn.setProperty("kind", "ghost")
        new_btn.clicked.connect(lambda: self.new_command.emit())
        nwl.addWidget(new_btn)
        nwl.addStretch(1)
        import_btn = QPushButton("导入")
        import_btn.setProperty("kind", "subtle")
        import_btn.clicked.connect(self._import_commands)
        nwl.addWidget(import_btn)
        export_btn = QPushButton("导出")
        export_btn.setProperty("kind", "subtle")
        export_btn.clicked.connect(self._export_commands)
        nwl.addWidget(export_btn)
        self.key_btn = QPushButton("Key 文件生成")
        self.key_btn.setProperty("kind", "subtle")
        self.key_btn.setToolTip("根据 9603 Key 文件生成完整烧录指令列表（仅生成，不自动发送）")
        self.key_btn.clicked.connect(self._open_key_generator)
        nwl.addWidget(self.key_btn)
        cml.addWidget(new_wrap)
        pages_lay.addWidget(self.cmd_page)
        self.cmd_page.setVisible(False)
        self._cmd_rows: list[QWidget] = []

        bottom = QWidget()
        bl = QHBoxLayout(bottom)
        bl.setContentsMargins(12, 8, 12, 10)
        self.bottom_hint = QLabel("端口每 0.5s 自动刷新")
        self.bottom_hint.setObjectName("Tiny")
        bl.addWidget(self.bottom_hint)
        bl.addStretch(1)
        lay.addWidget(bottom)

        self.refresh_ports()
        self.reload_commands()

    # -- 设备 -------------------------------------------------------------
    def _switch_tab(self, key: str) -> None:
        self.device_page.setVisible(key == "devices")
        self.cmd_page.setVisible(key == "commands")
        self.add_btn.setVisible(key == "devices")
        self.scan_btn.setVisible(key == "devices")
        self.bottom_hint.setText("单击编辑 · 双击或行内「发送」直接发送" if key == "commands" else "端口每 0.5s 自动刷新")
        if key == "commands":
            self.reload_commands()

    def refresh_ports(self) -> None:
        ports = list(self.context.ports)
        selected_device = self.selected.device if self.selected else None
        profiles = self.context.db.list_device_profiles()
        for row in self.rows:
            row.deleteLater()
        self.rows.clear()
        while self.list_lay.count():
            item = self.list_lay.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        groups: dict[str, list[PortInfo]] = {"usb": [], "other": [], "bluetooth": [], "virtual": []}
        for p in ports:
            groups.setdefault(p.kind, []).append(p)
        order = [("usb", "USB 设备"), ("other", "其他串口"), ("bluetooth", "蓝牙串口"), ("virtual", "虚拟串口")]
        shown = 0
        for kind, label in order:
            items = [p for p in groups.get(kind, []) if self._matches_filter(p)]
            if not items:
                continue
            header = QWidget()
            hl = QHBoxLayout(header)
            hl.setContentsMargins(4, 8, 4, 2)
            title = QLabel(label)
            title.setObjectName("Tiny")
            title.setStyleSheet(f"color: {theme.current().hex('text.secondary')}; font-weight: 600;")
            hl.addWidget(title)
            count = QLabel(str(len(items)))
            count.setObjectName("Tiny")
            hl.addWidget(count)
            hl.addStretch(1)
            self.list_lay.addWidget(header)
            for info in items:
                prof = self._match_profile(info, profiles)
                row = DeviceRow(info, prof["name"] if prof else "")
                row.set_state(self._states.get(info.device, "closed"))
                row.set_selected(selected_device == info.device)
                row.selected.connect(lambda r=row: self._select_row(r))
                row.activated.connect(lambda r=row: self._connect_row(r))
                self.list_lay.addWidget(row)
                self.rows.append(row)
                shown += 1
        self.list_lay.addStretch(1)
        has_ports = bool(ports)
        self.empty.setVisible(not has_ports and not self.filter.text())
        self.scroll.setVisible(has_ports or bool(self.filter.text()))
        if selected_device:
            for row in self.rows:
                if row.info.device == selected_device:
                    self.selected = row.info
                    self.conn_card.setVisible(True)
                    break
            else:
                self.selected = None
                self.conn_card.setVisible(False)
        self._update_conn_card()

    def _matches_filter(self, info: PortInfo) -> bool:
        text = self.filter.text().strip().lower()
        if not text:
            return True
        hay = f"{info.device} {info.description} {info.manufacturer} {info.identity}".lower()
        return text in hay

    def _apply_filter(self) -> None:
        self.refresh_ports()

    @staticmethod
    def _match_profile(info: PortInfo, profiles: list[dict]) -> dict | None:
        for p in profiles:
            if p.get("serial_number") and info.serial_number and p["serial_number"].lower() == info.serial_number.lower():
                return p
            if p.get("vid") and p.get("pid") and info.vid and info.pid:
                if p["vid"].lower() == info.vid.lower() and p["pid"].lower() == info.pid.lower():
                    return p
        return None

    def _select_row(self, row: DeviceRow) -> None:
        self.selected = row.info
        for r in self.rows:
            r.set_selected(r is row)
        self.conn_card.setVisible(True)
        self._update_conn_card()
        self.conn_error.setVisible(False)

    def _update_conn_card(self) -> None:
        if not self.selected:
            return
        device = self.selected.device
        state = self._states.get(device, "closed")
        self.conn_title.setText(f"连接参数 · {device}")
        labels = {
            "open": ("已连接", "success"),
            "opening": ("连接中", "warning"),
            "disconnected": ("已断开", "danger"),
            "closed": ("未连接", "muted"),
        }
        text, tone = labels.get(state, labels["closed"])
        self.conn_badge.set_state(text, tone)
        editable = state not in ("open", "opening")
        for widget in (self.baud, self.frame_combo, self.adv_btn, self.flow, self.dtr, self.rts, self.auto_reconnect, self.encode):
            widget.setEnabled(editable)
        t = theme.current()
        if state == "open":
            self.connect_btn.setText("断开连接")
            self.connect_btn.setProperty("kind", "danger")
            self.connect_btn.setIcon(icons.icon("close", t.hex("danger"), 15))
            self.connect_btn.setEnabled(True)
            self.connect_btn.setToolTip("关闭当前串口会话，保留终端日志")
        elif state == "opening":
            self.connect_btn.setText("连接中…")
            self.connect_btn.setProperty("kind", "primary")
            self.connect_btn.setIcon(icons.icon("plug", t.hex("accent.on"), 15))
            self.connect_btn.setEnabled(False)
            self.connect_btn.setToolTip("正在打开端口")
        elif state == "disconnected":
            self.connect_btn.setText("重新连接")
            self.connect_btn.setProperty("kind", "primary")
            self.connect_btn.setIcon(icons.icon("refresh", t.hex("accent.on"), 15))
            self.connect_btn.setEnabled(True)
            self.connect_btn.setToolTip("端口已断开，点击重新打开")
        else:
            self.connect_btn.setText("连接")
            self.connect_btn.setProperty("kind", "primary")
            self.connect_btn.setIcon(icons.icon("plug", t.hex("accent.on"), 15))
            self.connect_btn.setEnabled(True)
            self.connect_btn.setToolTip("打开串口并创建终端")
        repolish(self.connect_btn)
        self.profile_btn.setEnabled(True)
        profiles = self.context.db.list_device_profiles()
        prof = self._match_profile(self.selected, profiles)
        if prof:
            if editable:
                self.baud.setCurrentText(str(prof.get("default_baud", 115200)))
            self.profile_btn.setText(f"已保存档案：{prof['name']}")
        else:
            self.profile_btn.setText("+ 保存为设备档案")

    def _toggle_advanced(self) -> None:
        self.advanced.setVisible(self.adv_btn.isChecked())
        self.adv_btn.setText("收起高级参数" if self.adv_btn.isChecked() else "高级参数")

    def _open_selected(self) -> None:
        if self.selected:
            self._connect()
        else:
            toast(self.window(), "请先在列表中选择一个端口", "info")

    def _connect(self) -> None:
        if not self.selected:
            return
        state = self._states.get(self.selected.device, "closed")
        if state == "open":
            self.disconnect_requested.emit(self.selected)
            return
        if state == "opening":
            return
        self.conn_error.setVisible(False)
        self.connect_btn.setText("连接中…")
        self.connect_btn.setEnabled(False)
        self.set_port_state(self.selected.device, "opening")
        params = self._params()
        QTimer.singleShot(0, lambda: self.connect_requested.emit(self.selected, params))

    def _connect_row(self, row: DeviceRow) -> None:
        self._select_row(row)
        self._connect()

    def _params(self) -> dict:
        frame = self.frame_combo.currentText()
        data_bits = int(frame[0])
        parity = {"N": "none", "E": "even", "O": "odd"}.get(frame[1], "none")
        stop_text = frame[2:] or "1"
        stop = 1.5 if stop_text == "1.5" else float(stop_text)
        dtr = {"DTR 置位": True, "DTR 悬空": None, "DTR 清零": False}[self.dtr.currentText()]
        rts = {"RTS 置位": True, "RTS 悬空": None, "RTS 清零": False}[self.rts.currentText()]
        try:
            baud = int(self.baud.currentText())
        except ValueError:
            baud = 115200
        return {
            "baud": baud,
            "data_bits": data_bits,
            "parity": parity,
            "stop_bits": stop,
            "flow": self.flow.currentText(),
            "dtr": dtr,
            "rts": rts,
            "encoding": {"UTF-8": "utf-8", "GBK": "gbk", "Latin-1": "latin-1", "ASCII": "ascii"}[self.encode.currentText()],
            "auto_reconnect": self.auto_reconnect.currentIndex() == 1,
            "line_ending": self.context.config.get("terminal.default_line_ending", "cr"),
        }

    def show_connect_error(self, message: str) -> None:
        if self.selected:
            self._states[self.selected.device] = "closed"
        self.conn_error.set_text(message)
        self.conn_error.setVisible(True)
        self._update_conn_card()

    def reset_connect_button(self) -> None:
        self._update_conn_card()

    def set_port_state(self, device: str, state: str) -> None:
        self._states[device] = state
        for row in self.rows:
            if row.info.device == device:
                row.set_state(state)
        if self.selected and self.selected.device == device:
            self._update_conn_card()

    # -- 指令库 -----------------------------------------------------------
    def reload_commands(self) -> None:
        try:
            commands = self.context.db.list_commands()
        except Exception:
            commands = []
        self._all_commands = [CommandSpec.from_dict(d, d["id"]) for d in commands]
        self._refresh_group_combo()
        self._filter_commands()
        self.commands_changed.emit()

    def _refresh_group_combo(self) -> None:
        current = self.cmd_group.currentData() or ""
        counts: dict[str, int] = {}
        for cmd in getattr(self, "_all_commands", []):
            counts[cmd.group] = counts.get(cmd.group, 0) + 1
        self.cmd_group.blockSignals(True)
        self.cmd_group.clear()
        self.cmd_group.addItem(f"全部分组 ({len(getattr(self, '_all_commands', []))})", "")
        for group in sorted(counts):
            self.cmd_group.addItem(f"{group} ({counts[group]})", group)
        idx = self.cmd_group.findData(current)
        self.cmd_group.setCurrentIndex(max(0, idx))
        self.cmd_group.blockSignals(False)

    def _filter_commands(self) -> None:
        for w in self._cmd_rows:
            w.deleteLater()
        self._cmd_rows.clear()
        while self.cmd_lay.count():
            item = self.cmd_lay.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        text = self.cmd_filter.text().strip().lower()
        group_filter = self.cmd_group.currentData() or ""
        all_commands = getattr(self, "_all_commands", [])
        groups: dict[str, list[CommandSpec]] = {}
        for cmd in all_commands:
            if group_filter and cmd.group != group_filter:
                continue
            if text and text not in f"{cmd.name} {cmd.group} {cmd.tags} {cmd.payload}".lower():
                continue
            groups.setdefault(cmd.group, []).append(cmd)
        visible = sum(len(items) for items in groups.values())
        filtered = bool(text or group_filter)
        self.cmd_count.setText(f"{visible}/{len(all_commands)}" if filtered else f"{len(all_commands)} 条")
        if not groups:
            self.cmd_scroll.setVisible(False)
            self.cmd_empty.setVisible(True)
            if all_commands:
                self.cmd_empty.set_title("没有匹配的指令")
                parts = []
                if group_filter:
                    parts.append(f"分组「{group_filter}」")
                if text:
                    parts.append(f"关键字「{self.cmd_filter.text().strip()}」")
                self.cmd_empty.set_description("没有找到" + "、".join(parts) + "匹配的指令，试试其他筛选条件。")
            else:
                self.cmd_empty.set_title("指令库为空")
                self.cmd_empty.set_description("创建常用指令后，可单击编辑、双击或点「发送」直接发送；指令也会出现在终端宏区。")
        else:
            self.cmd_scroll.setVisible(True)
            self.cmd_empty.setVisible(False)
        t = theme.current()
        for group, items in groups.items():
            header = QWidget()
            hl = QHBoxLayout(header)
            hl.setContentsMargins(4, 8, 4, 2)
            title = QLabel(group)
            title.setObjectName("Tiny")
            title.setStyleSheet(f"color: {t.hex('text.secondary')}; font-weight: 600;")
            hl.addWidget(title)
            cnt = QLabel(str(len(items)))
            cnt.setObjectName("Tiny")
            hl.addWidget(cnt)
            hl.addStretch(1)
            self.cmd_lay.addWidget(header)
            self._cmd_rows.append(header)
            for cmd in items:
                row = CommandListRow(cmd)
                row.clicked.connect(lambda c=cmd: self.command_open.emit(c))
                row.double_clicked.connect(lambda c=cmd: self.command_send.emit(c))
                row.send_clicked.connect(lambda c=cmd: self.command_send.emit(c))
                self.cmd_lay.addWidget(row)
                self._cmd_rows.append(row)
        self.cmd_lay.addStretch(1)

    def _export_commands(self) -> None:
        import yaml
        from PySide6.QtWidgets import QFileDialog

        path, _ = QFileDialog.getSaveFileName(self, "导出指令库", "commands.yaml", "YAML (*.yaml)")
        if not path:
            return
        rows = self.context.db.list_commands()
        data = {"commands": [{k: r[k] for k in ("group", "name", "payload_type", "payload", "encoding", "line_ending", "expect", "timeout_ms", "retries", "retry_delay_ms", "drain_before_send", "risk_level", "tags", "checksum", "protocol")} for r in rows]}
        try:
            atomic_write_text(path, yaml.safe_dump(data, allow_unicode=True, sort_keys=False))
        except OSError as exc:
            toast(self.window(), f"导出失败：{exc}", "danger")
            return
        toast(self.window(), f"已导出 {len(rows)} 条指令", "success")

    def _import_commands(self) -> None:
        import yaml
        from PySide6.QtWidgets import QFileDialog, QMessageBox

        path, _ = QFileDialog.getOpenFileName(self, "导入指令库", "", "YAML (*.yaml *.yml)")
        if not path:
            return
        try:
            raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
        except Exception as exc:
            toast(self.window(), f"YAML 读取失败：{exc}", "danger")
            return
        items = raw.get("commands") if isinstance(raw, dict) else raw
        if not isinstance(items, list):
            toast(self.window(), "文件格式应为 {commands: [...]} 或数组", "danger")
            return
        existing = {(c["group"], c["name"]): c for c in self.context.db.list_commands()}
        prepared: list[tuple[CommandSpec, str | None]] = []
        seen: set[tuple[str, str]] = set()
        new_count = overwrite = 0
        for index, item in enumerate(items, 1):
            if not isinstance(item, dict) or not item.get("name"):
                toast(self.window(), f"第 {index} 条指令无效：必须是包含名称的对象；未导入任何指令", "danger")
                return
            try:
                cmd = CommandSpec.from_dict(item)
            except Exception as exc:
                toast(self.window(), f"第 {index} 条指令无效：{exc}；未导入任何指令", "danger")
                return
            key = (cmd.group, cmd.name)
            if key in seen:
                toast(self.window(), f"文件内存在重复指令：{cmd.group}/{cmd.name}；未导入任何指令", "danger")
                return
            seen.add(key)
            cid = existing.get(key, {}).get("id")
            prepared.append((cmd, cid or None))
            if key in existing:
                overwrite += 1
            else:
                new_count += 1
        ret = QMessageBox.question(
            self,
            "导入预览",
            f"共 {len(items)} 条：新增 {new_count} 条，覆盖 {overwrite} 条。" + chr(10) + chr(10) + "覆盖将替换同名分组下的现有指令，是否继续？",
        )
        if ret != QMessageBox.Yes:
            return
        try:
            self.context.db.save_commands(prepared)
        except Exception as exc:
            toast(self.window(), f"导入失败，指令库未修改：{exc}", "danger")
            return
        self.reload_commands()
        toast(self.window(), f"已导入 {len(prepared)} 条指令", "success")

    def _open_key_generator(self) -> None:
        from .key_generator import KeyFileDialog

        dlg = KeyFileDialog(self.window(), db=self.context.db)
        dlg.commands_saved.connect(lambda *_args: self.reload_commands())
        dlg.exec()

    def refresh_theme(self) -> None:
        for row in self.rows:
            row._refresh_style()
            row.dot.setPixmap(dot_icon(self._states.get(row.info.device, "closed")))
            row.status.setStyleSheet(f"color: {state_color(self._states.get(row.info.device, 'closed'))}; font-size: 11.5px;")
        self.reload_commands()


class CommandListRow(QFrame):
    clicked = Signal()
    double_clicked = Signal()
    send_clicked = Signal()

    def __init__(self, cmd: CommandSpec, parent=None) -> None:
        super().__init__(parent)
        self.cmd = cmd
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedHeight(46)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setAccessibleName(f"指令 {cmd.name}")
        self._single_click_timer = QTimer(self)
        self._single_click_timer.setSingleShot(True)
        self._single_click_timer.setInterval(QApplication.doubleClickInterval())
        self._single_click_timer.timeout.connect(self.clicked.emit)
        t = theme.current()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 4, 10, 4)
        lay.setSpacing(1)
        top = QHBoxLayout()
        top.setSpacing(6)
        name = ElidedLabel(cmd.name)
        name.setStyleSheet("font-size: 12.5px;")
        top.addWidget(name, 1)
        if cmd.risk_level == "destructive":
            warn = QLabel()
            warn.setPixmap(icons.pixmap("warning", t.hex("danger"), 13))
            warn.setToolTip("高危指令，发送前需要确认")
            top.addWidget(warn)
        elif cmd.risk_level == "read":
            badge = QLabel("R")
            badge.setStyleSheet(f"color: {t.hex('text.tertiary')}; font-size: 10px;")
            badge.setToolTip("只读")
            top.addWidget(badge)
        self.send_btn = QPushButton("发送")
        self.send_btn.setProperty("kind", "subtle")
        self.send_btn.setFixedHeight(20)
        self.send_btn.setStyleSheet("font-size: 11px; padding: 0 6px;")
        self.send_btn.setIcon(icons.icon("send", t.hex("accent"), 12))
        self.send_btn.setIconSize(QSize(12, 12))
        self.send_btn.setToolTip("发送到当前已连接终端")
        self.send_btn.clicked.connect(self._emit_send)
        top.addWidget(self.send_btn)
        lay.addLayout(top)
        detail = QHBoxLayout()
        detail.setSpacing(6)
        preview = ElidedLabel(self._payload_preview())
        preview.setObjectName("Tiny")
        preview.setStyleSheet(f"color: {t.hex('text.tertiary')}; font-size: 11px;")
        detail.addWidget(preview, 1)
        ending = QLabel(f"行尾 {LINE_ENDING_LABELS.get(cmd.line_ending, cmd.line_ending.upper())}")
        ending.setStyleSheet(f"color: {t.hex('text.tertiary')}; font-size: 10.5px;")
        detail.addWidget(ending)
        lay.addLayout(detail)
        self.setToolTip(
            f"{cmd.group} / {cmd.name}\n{self._payload_preview()}\n"
            f"行尾 {LINE_ENDING_LABELS.get(cmd.line_ending, cmd.line_ending)} · {RISK_LABELS.get(cmd.risk_level, cmd.risk_level)}"
        )
        self.setStyleSheet(
            f"QFrame {{ border-radius: 4px; }} QFrame:hover {{ background: {t.hex('surface.muted')}; }}"
        )

    def _payload_preview(self) -> str:
        if self.cmd.payload_type == "file":
            return f"文件 · {Path(self.cmd.payload).name}" if self.cmd.payload else "文件 · 未选择"
        text = self.cmd.payload.replace("\r", "\\r").replace("\n", "\\n").replace("\t", "\\t")
        label = {"text": "文本", "hex": "HEX"}.get(self.cmd.payload_type, self.cmd.payload_type)
        return f"{label} · {text or '（空）'}"

    def _emit_send(self) -> None:
        # 避免单击行后紧接着点「发送」又触发延迟的编辑动作
        self._single_click_timer.stop()
        self.send_clicked.emit()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.LeftButton:
            self._single_click_timer.start()

    def mouseDoubleClickEvent(self, event) -> None:
        self._single_click_timer.stop()
        self.double_clicked.emit()

    def keyPressEvent(self, event) -> None:
        if event.key() in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space):
            self._single_click_timer.stop()
            self.clicked.emit()
        else:
            super().keyPressEvent(event)


class Inspector(QWidget):
    def __init__(self, context: AppContext, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("PanelRight")
        self.context = context
        self.setMinimumWidth(240)
        self.setMaximumWidth(420)
        self._row: LogRow | None = None
        self._session: PortSession | None = None
        self._build()

    def _build(self) -> None:
        t = theme.current()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(10)
        head = QHBoxLayout()
        title = QLabel("事件详情")
        title.setObjectName("SectionTitle")
        head.addWidget(title)
        head.addStretch(1)
        self.collapse_btn = IconButton("chevron-right", "收起检查器")
        head.addWidget(self.collapse_btn)
        lay.addLayout(head)

        self.empty = QLabel("选择一条收发事件查看详情")
        self.empty.setObjectName("Muted")
        self.empty.setAlignment(Qt.AlignTop)
        lay.addWidget(self.empty)

        self.body = QWidget()
        bl = QVBoxLayout(self.body)
        bl.setContentsMargins(0, 0, 0, 0)
        bl.setSpacing(9)
        meta = QHBoxLayout()
        self.dir_badge = Badge("RX", "accent")
        meta.addWidget(self.dir_badge)
        self.len_label = QLabel("")
        self.len_label.setObjectName("Tiny")
        meta.addWidget(self.len_label)
        meta.addStretch(1)
        self.time_label = QLabel("")
        self.time_label.setObjectName("Mono")
        self.time_label.setStyleSheet(f"color: {t.hex('text.secondary')};")
        meta.addWidget(self.time_label)
        bl.addLayout(meta)

        self.preview = QLabel("")
        self.preview.setWordWrap(True)
        self.preview.setStyleSheet(
            f"background: {t.hex('accent.soft')}; color: {t.hex('accent')}; border-radius: 4px;"
            f"padding: 8px; font-family: Consolas, monospace; font-size: 12.5px;"
        )
        bl.addWidget(self.preview)

        self.info_block = QFrame()
        self.info_block.setObjectName("InspectorBlock")
        il = QVBoxLayout(self.info_block)
        il.setContentsMargins(10, 8, 10, 8)
        il.setSpacing(2)
        self.port_row = InfoRow("目标端口", "")
        self.gap_row = InfoRow("距上一条", "")
        self.pos_row = InfoRow("显示位置", "")
        il.addWidget(self.port_row)
        il.addWidget(self.gap_row)
        il.addWidget(self.pos_row)
        bl.addWidget(self.info_block)

        hex_label = QLabel("原始字节")
        hex_label.setObjectName("Tiny")
        bl.addWidget(hex_label)
        self.hex_view = QPlainTextEdit()
        self.hex_view.setReadOnly(True)
        self.hex_view.setFont(theme.mono_font(12))
        self.hex_view.setFixedHeight(112)
        self.hex_view.setStyleSheet(f"background: {t.hex('canvas')}; border: 1px solid {t.hex('border')};")
        bl.addWidget(self.hex_view)

        btn_row = QHBoxLayout()
        self.copy_btn = QPushButton("复制转义")
        self.copy_btn.setProperty("kind", "ghost")
        self.copy_btn.setToolTip("复制为转义字符串")
        self.copy_btn.setStyleSheet("QPushButton { font-size: 12px; padding: 0 8px; }")
        self.copy_btn.clicked.connect(self._copy_escaped)
        btn_row.addWidget(self.copy_btn)
        self.copy_hex_btn = QPushButton("复制 HEX")
        self.copy_hex_btn.setProperty("kind", "ghost")
        self.copy_hex_btn.setStyleSheet("QPushButton { font-size: 12px; padding: 0 8px; }")
        self.copy_hex_btn.clicked.connect(self._copy_hex)
        btn_row.addWidget(self.copy_hex_btn)
        bl.addLayout(btn_row)
        bl.addStretch(1)
        lay.addWidget(self.body, 1)
        self.body.setVisible(False)
        lay.addStretch(1)

    def show_row(self, row: LogRow, session: PortSession) -> None:
        self._row = row
        self._session = session
        if not row.is_data:
            self.empty.setVisible(True)
            self.body.setVisible(False)
            self.empty.setText(row.note or "提示事件")
            return
        self.empty.setVisible(False)
        self.body.setVisible(True)
        is_rx = row.direction == "rx"
        self.dir_badge.set_state("RX 接收" if is_rx else "TX 发送", "accent" if is_rx else "muted")
        self.dir_badge.setStyleSheet(
            f"background: {theme.current().hex('accent.soft')}; color: {theme.current().hex('rx' if is_rx else 'tx')};"
            f"border-radius: 10px; padding: 2px 9px; font-size: 12px;"
        )
        self.len_label.setText(f"{len(row.data)} B")
        self.time_label.setText(row.time_text())
        preview = row.text if len(row.text) <= 200 else row.text[:200] + "…"
        self.preview.setText(preview or "（空）")
        self.preview.setStyleSheet(
            f"background: {theme.current().hex('accent.soft')}; color: {theme.current().hex('accent')}; border-radius: 4px;"
            f"padding: 8px; font-family: Consolas, monospace; font-size: 12.5px;"
        )
        self.port_row.set_value(f"{session.device}")
        model = getattr(self, "_model", None)
        prev = model.previous_data_row(row) if model else None
        if prev:
            gap = (row.ts - prev.ts).total_seconds() * 1000
            self.gap_row.set_value(f"{gap:.1f} ms · {prev.direction.upper()}")
        else:
            self.gap_row.set_value("—")
        self.pos_row.set_value(f"# {row.seq}")
        if row.hex:
            max_chars = 512 * 3 - 1
            limit = min(len(row.hex), max_chars)
            lines = [row.hex[i : i + 23] for i in range(0, limit, 24)]
            hex_text = "\n".join(lines)
            if len(row.hex) > max_chars:
                hex_text += "\n…"
        else:
            hex_text = ""
        self.hex_view.setPlainText(hex_text)

    def _prev_data(self, row: LogRow) -> LogRow | None:
        for term in self.context.__dict__.get("terminals", []):
            pass
        model = getattr(self, "_model", None)
        if model is None:
            return None
        return model.previous_data_row(row)

    def clear(self) -> None:
        self._row = None
        self.body.setVisible(False)
        self.empty.setVisible(True)
        self.empty.setText("选择一条收发事件查看详情")

    def _copy_escaped(self) -> None:
        if self._row:
            QGuiApplication.clipboard().setText(_escape(self._row.data))
            toast(self.window(), "已复制为转义字符串", "info")

    def _copy_hex(self) -> None:
        if self._row:
            QGuiApplication.clipboard().setText(self._row.hex)
            toast(self.window(), "已复制 HEX", "info")

    def refresh_theme(self) -> None:
        t = theme.current()
        self.preview.setStyleSheet(
            f"background: {t.hex('accent.soft')}; color: {t.hex('accent')}; border-radius: 4px;"
            f"padding: 8px; font-family: Consolas, monospace; font-size: 12.5px;"
        )
        self.hex_view.setStyleSheet(f"background: {t.hex('canvas')}; border: 1px solid {t.hex('border')};")


def _escape(data: bytes) -> str:
    from ..core.payload import escape_bytes

    return escape_bytes(data)


class WorkbenchPage(QWidget):
    status_message = Signal(str)
    stats_message = Signal(object)
    open_command_editor = Signal(object)
    new_command = Signal(str, str)
    terminals_changed = Signal()
    active_terminal_changed = Signal()
    session_closing = Signal(object)

    def __init__(self, context: AppContext, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("Page")
        self.context = context
        self.terminals: dict[str, TerminalWidget] = {}
        self._auto_attempted: set[str] = set()
        self._workers: set[_TaskWorker] = set()
        self._closing = False
        self._build()
        context.ports_changed.connect(self._refresh_ports)

    def _build(self) -> None:
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        self.splitter = QSplitter(Qt.Horizontal)
        self.splitter.setHandleWidth(1)
        self.splitter.setChildrenCollapsible(False)
        lay.addWidget(self.splitter)

        self.devices = DevicePanel(self.context)
        self.devices.connect_requested.connect(self.connect_port)
        self.devices.disconnect_requested.connect(self._disconnect_device)
        self.devices.command_open.connect(self._open_command)
        self.devices.command_send.connect(self._send_command)
        self.devices.new_command.connect(self._new_command)
        self.devices.scan_requested.connect(self._scan)
        self.devices.save_profile_requested.connect(self._save_profile)
        self.devices.diagnostics_requested.connect(lambda: self.status_message.emit("open-diagnostics"))
        self.splitter.addWidget(self.devices)

        center = QWidget()
        cl = QVBoxLayout(center)
        cl.setContentsMargins(0, 0, 0, 0)
        cl.setSpacing(0)
        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        self.tabs.setTabsClosable(True)
        self.tabs.setMovable(True)
        self.tabs.setElideMode(Qt.ElideRight)
        self.tabs.tabCloseRequested.connect(self._close_tab)
        self.tabs.currentChanged.connect(self._tab_changed)
        cl.addWidget(self.tabs)
        self.empty = EmptyState(
            "terminal",
            "还没有打开的终端",
            "插入设备，在左侧选择端口并点击「连接」；连接成功后可收发、保存指令与录制。",
        )
        pick_btn = QPushButton("选择端口")
        pick_btn.setProperty("kind", "primary")
        pick_btn.clicked.connect(lambda: self.devices.filter.setFocus())
        self.empty.add_action(pick_btn)
        cl.addWidget(self.empty, 1)
        self.splitter.addWidget(center)

        self.inspector = Inspector(self.context)
        self.inspector.collapse_btn.clicked.connect(self._toggle_inspector)
        self.splitter.addWidget(self.inspector)
        self.splitter.setStretchFactor(0, 0)
        self.splitter.setStretchFactor(1, 1)
        self.splitter.setStretchFactor(2, 0)
        self.splitter.setSizes([248, 900, 288])
        self._refresh_ports()

    # -- 端口 -------------------------------------------------------------
    def _scan(self) -> None:
        self.context.refresh_ports()

    def _refresh_ports(self) -> None:
        self.devices.refresh_ports()
        from PySide6.QtCore import QTimer

        QTimer.singleShot(0, self._auto_connect_profiles)

    def _auto_connect_profiles(self) -> None:
        try:
            profiles = self.context.db.list_device_profiles()
        except Exception:
            return
        for prof in profiles:
            if not prof.get("auto_connect"):
                continue
            matches = []
            for p in self.context.ports:
                if prof.get("serial_number") and (p.serial_number or "").lower() != prof["serial_number"].lower():
                    continue
                if prof.get("vid") and (p.vid or "").lower() != prof["vid"].lower():
                    continue
                if prof.get("pid") and (p.pid or "").lower() != prof["pid"].lower():
                    continue
                if prof.get("vid") and not prof.get("serial_number") and not p.vid:
                    continue
                matches.append(p)
            if len(matches) != 1:
                continue
            info = matches[0]
            if info.device in self.terminals or info.device in self._auto_attempted:
                continue
            self._auto_attempted.add(info.device)
            params = {
                "baud": int(prof.get("default_baud", 115200)),
                "data_bits": int(prof.get("default_data_bits", 8)),
                "parity": prof.get("default_parity", "none"),
                "stop_bits": float(prof.get("default_stop_bits", 1)),
                "flow": prof.get("default_flow", "none"),
                "dtr": True,
                "rts": True,
                "encoding": self.context.config.get("terminal.default_encoding", "utf-8"),
                "line_ending": self.context.config.get("terminal.default_line_ending", "cr"),
                "auto_reconnect": False,
            }
            self.connect_port(info, params)

    def connect_port(self, info: PortInfo, params: dict) -> None:
        if info.device in self.terminals:
            term = self.terminals[info.device]
            if term.session.is_open:
                self.tabs.setCurrentWidget(term)
                self.devices.set_port_state(info.device, "open")
                self.status_message.emit(f"{info.device} 已连接")
                self.devices.reset_connect_button()
                return
            # 已断开：应用最新参数后重新打开同一会话（保留日志）
            cfg = term.session.config
            cfg.baud = params.get("baud", cfg.baud)
            cfg.data_bits = params.get("data_bits", cfg.data_bits)
            cfg.parity = params.get("parity", cfg.parity)
            cfg.stop_bits = params.get("stop_bits", cfg.stop_bits)
            cfg.flow = params.get("flow", cfg.flow)
            cfg.dtr = params.get("dtr", cfg.dtr)
            cfg.rts = params.get("rts", cfg.rts)
            cfg.encoding = params.get("encoding", cfg.encoding)
            cfg.line_ending = params.get("line_ending", cfg.line_ending)
            cfg.auto_reconnect = params.get("auto_reconnect", cfg.auto_reconnect)
            self.devices.set_port_state(info.device, "opening")

            def _reopen() -> None:
                term.session.reopen()

            self._start_task(
                _reopen,
                lambda _r, term=term, info=info: self._on_reopen_ok(term, info),
                lambda exc, info=info: self._on_reopen_failed(exc, info),
            )
            return
            toast(self.window(), f"已重新连接 {info.device}", "success")
            return
        config = SessionConfig(
            device=info.device,
            baud=params.get("baud", 115200),
            data_bits=params.get("data_bits", 8),
            parity=params.get("parity", "none"),
            stop_bits=params.get("stop_bits", 1),
            flow=params.get("flow", "none"),
            dtr=params.get("dtr", True),
            rts=params.get("rts", True),
            encoding=params.get("encoding", "utf-8"),
            line_ending=params.get("line_ending", "cr"),
            framing="raw",
            auto_reconnect=params.get("auto_reconnect", False),
            log_dir=self.context.config.get("paths.log_dir") or str(paths.logs_dir()),
        )
        self._open_session(info, config, base_name=info.description or info.device)

    def _reconnect_terminal(self, session: PortSession) -> None:
        info = next((p for p in self.context.ports if p.device == session.device), None)
        if info is None:
            info = PortInfo(device=session.device, description=session.device)
        cfg = session.config
        params = {
            "baud": cfg.baud,
            "data_bits": cfg.data_bits,
            "parity": cfg.parity,
            "stop_bits": cfg.stop_bits,
            "flow": cfg.flow,
            "dtr": cfg.dtr,
            "rts": cfg.rts,
            "encoding": cfg.encoding,
            "line_ending": cfg.line_ending,
            "auto_reconnect": cfg.auto_reconnect,
        }
        self.connect_port(info, params)

    def _start_task(self, fn, on_success, on_failure) -> None:
        worker = _TaskWorker(fn, self)
        self._workers.add(worker)
        worker.succeeded.connect(on_success)
        worker.failed.connect(on_failure)
        worker.finished.connect(lambda w=worker: self._finish_worker(w))
        worker.start()

    def _finish_worker(self, worker: _TaskWorker) -> None:
        self._workers.discard(worker)
        worker.deleteLater()

    def _close_session_async(self, session: PortSession) -> None:
        def _do() -> None:
            try:
                session.close(silent=True)
            except Exception:
                pass

        self._start_task(_do, lambda _r: None, lambda _e: None)

    def _on_reopen_ok(self, term: TerminalWidget, info: PortInfo) -> None:
        if self._closing:
            self._close_session_async(term.session)
            return
        self.tabs.setCurrentWidget(term)
        self.devices.set_port_state(info.device, "open")
        self.devices.reset_connect_button()
        term.focus_input()
        self.status_message.emit(f"已重新连接 {info.device}")

    def _on_reopen_failed(self, exc: Exception, info: PortInfo) -> None:
        if self._closing:
            return
        err = exc if isinstance(exc, SerialBenchError) else make_error(exc, info.device)
        self.devices.show_connect_error(f"{err.message}。{err.hint}")
        self.devices.set_port_state(info.device, "disconnected")
        self.devices.reset_connect_button()
        toast(self.window(), f"重新连接失败：{err.message}", "danger")

    def _disconnect_device(self, info: PortInfo) -> None:
        term = self.terminals.get(info.device)
        if term and term.session.is_open:

            def _do() -> None:
                try:
                    term.session.close()
                except Exception:
                    pass

            def _done(_r=None) -> None:
                if self._closing:
                    return
                self.status_message.emit(f"已断开 {info.device}")
                toast(self.window(), f"已断开 {info.device}（终端日志保留）", "info")

            self._start_task(_do, _done, _done)

    def _open_session(self, info: PortInfo, config: SessionConfig, base_name: str) -> None:
        def _open() -> PortSession:
            session = PortSession(config)
            try:
                session.open()
            except Exception:
                try:
                    session.close(silent=True)
                except Exception:
                    pass
                raise
            return session

        self._start_task(
            _open,
            lambda session, info=info, base_name=base_name: self._on_session_opened(session, info, base_name),
            lambda exc, info=info: self._on_session_open_failed(exc, info),
        )

    def _on_session_open_failed(self, exc: Exception, info: PortInfo) -> None:
        if self._closing:
            return
        err = exc if isinstance(exc, SerialBenchError) else make_error(exc, info.device)
        self.devices.reset_connect_button()
        self.devices.show_connect_error(f"{err.message}。{err.hint}")
        self.devices.set_port_state(info.device, "closed")
        toast(self.window(), f"连接失败：{err.message}", "danger")

    def _on_session_opened(self, session: PortSession, info: PortInfo, base_name: str) -> None:
        if self._closing:
            self._close_session_async(session)
            return
        terminal = TerminalWidget(session, self.context)
        terminal.event_selected.connect(self._on_event)
        terminal.state_changed.connect(self._on_session_state)
        terminal.close_requested.connect(lambda _s: self._close_session(session))
        terminal.reconnect_requested.connect(self._reconnect_terminal)
        terminal.save_command_requested.connect(self.new_command)
        terminal.stats_changed.connect(self.stats_message)
        self.terminals[info.device] = terminal
        idx = self.tabs.addTab(terminal, f"● {info.device}")
        self.tabs.setTabToolTip(idx, f"{base_name} · {info.device}")
        self.tabs.setCurrentIndex(idx)
        self._update_empty()
        self.devices.reset_connect_button()
        self.devices.set_port_state(info.device, "open")
        self.terminals_changed.emit()
        self.active_terminal_changed.emit()
        self.status_message.emit(f"已连接 {info.device}")
        terminal.focus_input()

    def _close_session(self, session: PortSession) -> None:
        device = session.device
        term = self.terminals.pop(device, None)
        if term:
            self.session_closing.emit(session)
            term.shutdown()
            idx = self.tabs.indexOf(term)
            if idx >= 0:
                self.tabs.removeTab(idx)
            term.deleteLater()
        self._close_session_async(session)
        self.devices.set_port_state(device, "closed")
        self.terminals_changed.emit()
        self.active_terminal_changed.emit()
        self._update_empty()
        self.inspector.clear()
        self.status_message.emit("端口已关闭")

    def _close_tab(self, idx: int) -> None:
        term = self.tabs.widget(idx)
        if isinstance(term, TerminalWidget):
            self._close_session(term.session)

    def _update_empty(self) -> None:
        self.empty.setVisible(self.tabs.count() == 0)
        self.tabs.setVisible(self.tabs.count() > 0)

    def _tab_changed(self, idx: int) -> None:
        term = self.tabs.widget(idx)
        if isinstance(term, TerminalWidget):
            self.inspector.clear()
            self.inspector._model = term.model
            term._emit_stats()
            if term.session.is_open:
                term.focus_input()
        self.active_terminal_changed.emit()

    def _on_event(self, row: LogRow, session: PortSession) -> None:
        term = self.terminals.get(session.device)
        if term:
            self.inspector._model = term.model
            self.inspector.show_row(row, session)

    def _on_session_state(self, session: PortSession) -> None:
        # 手动断开时标签页仍保留，对用户呈现为「已断开」而非全新「未连接」
        ui_state = session.state
        if ui_state == "closed" and session.device in self.terminals:
            ui_state = "disconnected"
        term = self.terminals.get(session.device)
        if term:
            idx = self.tabs.indexOf(term)
            if idx >= 0:
                label = {"open": "●", "opening": "◌", "disconnected": "○", "closed": "○"}.get(session.state, "○")
                suffix = " · 已断开" if ui_state == "disconnected" else ""
                self.tabs.setTabText(idx, f"{label} {session.device}{suffix}")
                self.tabs.setTabToolTip(idx, f"{session.device} · {session.state}")
        self.devices.set_port_state(session.device, ui_state)
        self.terminals_changed.emit()
        self.status_message.emit(session.state)

    def _open_command(self, cmd: CommandSpec) -> None:
        self.open_command_editor.emit(cmd)

    def _send_command(self, cmd: CommandSpec) -> None:
        term = self.active_terminal()
        if not term:
            toast(self.window(), "请先连接端口并打开终端", "info")
            return
        term._send_command(cmd)

    def _new_command(self, mode: str = "text", payload: str = "") -> None:
        self.new_command.emit(mode, payload)

    def _save_profile(self, info: PortInfo) -> None:
        from PySide6.QtWidgets import QCheckBox, QDialog, QDialogButtonBox, QFormLayout, QLineEdit

        dlg = QDialog(self)
        dlg.setWindowTitle("保存设备档案")
        dlg.setMinimumWidth(420)
        lay = QVBoxLayout(dlg)
        form = QFormLayout()
        name_edit = QLineEdit(info.description or info.device)
        auto = QCheckBox("插入时自动连接（仅唯一匹配时）")
        form.addRow("档案名称", name_edit)
        form.addRow("设备身份", QLabel(f"{info.vid or '-'}:{info.pid or '-'} · {info.serial_number or '无序列号'}"))
        form.addRow("默认参数", QLabel(f"{self.devices.baud.currentText()} · {self.devices.frame_combo.currentText()}"))
        form.addRow("", auto)
        lay.addLayout(form)
        box = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        box.accepted.connect(dlg.accept)
        box.rejected.connect(dlg.reject)
        lay.addWidget(box)
        if dlg.exec() != QDialog.Accepted:
            return
        name = name_edit.text().strip() or info.device
        self.context.db.save_device_profile(
            {
                "name": name,
                "vid": info.vid,
                "pid": info.pid,
                "serial_number": info.serial_number,
                "description_pattern": (info.description or "")[:24],
                "default_baud": int(self.devices.baud.currentText() or 115200),
                "auto_connect": 1 if auto.isChecked() else 0,
            }
        )
        self.devices.refresh_ports()
        toast(self.window(), f"已保存设备档案：{name}", "success")

    def active_terminal(self) -> TerminalWidget | None:
        w = self.tabs.currentWidget()
        return w if isinstance(w, TerminalWidget) else None

    def _toggle_inspector(self) -> None:
        visible = self.inspector.isVisible()
        self.inspector.setVisible(not visible)
        if visible:
            self.splitter.setSizes([self.devices.width(), self.splitter.width() - self.devices.width(), 0])
        else:
            self.splitter.setSizes([self.devices.width(), self.splitter.width() - self.devices.width() - 288, 288])

    def refresh_theme(self) -> None:
        self.devices.refresh_theme()
        self.inspector.refresh_theme()
        self.empty.refresh()
        for term in self.terminals.values():
            term.refresh_theme()

    def close_all(self) -> None:
        self._closing = True
        for term in list(self.terminals.values()):
            try:
                term.shutdown()
                term.session.close(silent=True)
                term.deleteLater()
            except Exception:
                pass
        self.terminals.clear()
        while self.tabs.count():
            self.tabs.removeTab(0)
        for worker in list(self._workers):
            if worker.isRunning():
                worker.wait(1500)
        self._workers.clear()
