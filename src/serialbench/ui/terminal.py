from __future__ import annotations

"""终端标签页：多视图日志、过滤/暂停、窗口直接键入、录制与文件发送。"""

import os
import threading
import time
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QEvent, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QGuiApplication, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QCheckBox,
    QHeaderView,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QSpinBox,
    QStackedWidget,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from ..core.command import CommandResult, CommandSpec, RiskLimits, execute_command
from ..core.errors import ErrorCode, SerialBenchError
from ..core.payload import LINE_ENDINGS, LINE_ENDING_LABELS, build_payload, format_hex, parse_hex
from ..core.session import (
    STATE_CLOSED,
    STATE_DISCONNECTED,
    STATE_OPEN,
    PortSession,
)
from ..core.terminal_emulator import TerminalEmulator
from ..infra import paths
from . import icons, theme
from .context import AppContext
from .log_model import LogAssembler, LogFilterProxy, LogModel, LogRow
from .terminal_keys import APPLICATION_ARROW_KEYS, TERMINAL_KEY_SEQUENCES, TerminalKeyController
from .terminal_screen import TerminalScreenWidget
from .widgets import Banner, IconButton, Segmented, repolish, toast

VIEW_TERMINAL = "terminal"
VIEW_TEXT = "text"
VIEW_HEX = "hex"
VIEW_BOTH = "both"
HOLD_KEY_INTERVAL_MS = 50
HOLD_KEY_ARM_MS = 350


def fmt_bytes(n: int) -> str:
    if n < 1024:
        return f"{n} B"
    if n < 1024 * 1024:
        return f"{n / 1024:.1f} KB"
    return f"{n / (1024 * 1024):.2f} MB"


def fmt_rate(bps: float) -> str:
    if bps < 1024:
        return f"{bps:.0f} B/s"
    if bps < 1024 * 1024:
        return f"{bps / 1024:.1f} KB/s"
    return f"{bps / (1024 * 1024):.2f} MB/s"


class DirectInputTable(QTableView):
    """日志表格：获得焦点后按 SecureCRT/VT100 终端风格逐键发送。"""

    text_typed = Signal(str)
    alt_text_typed = Signal(str)
    bytes_typed = Signal(bytes)
    control_typed = Signal(int)
    special_pressed = Signal(int)
    special_released = Signal(int)
    focus_lost = Signal()
    enter_pressed = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.direct_enabled = False
        self.setAttribute(Qt.WA_InputMethodEnabled, True)
        self._keys = TerminalKeyController(self)
        self._keys.text_typed.connect(self.text_typed.emit)
        self._keys.alt_text_typed.connect(self.alt_text_typed.emit)
        self._keys.bytes_typed.connect(self.bytes_typed.emit)
        self._keys.control_typed.connect(self.control_typed.emit)
        self._keys.special_pressed.connect(self.special_pressed.emit)
        self._keys.special_released.connect(self.special_released.emit)
        self._keys.enter_pressed.connect(self.enter_pressed.emit)
        self._keys.copy_requested.connect(self._copy_selection)

    def set_direct_enabled(self, enabled: bool) -> None:
        self.direct_enabled = bool(enabled)
        self._keys.set_enabled(self.direct_enabled)

    def _handles_key(self, event) -> bool:
        return self._keys.handles_key(event)

    def event(self, event) -> bool:
        keys = getattr(self, "_keys", None)
        if keys is not None and keys.event_override(event):
            return True
        return super().event(event)

    def keyPressEvent(self, event) -> None:
        if not self._keys.handle_key_press(event):
            super().keyPressEvent(event)

    @staticmethod
    def _control_code(key: int) -> int | None:
        return TerminalKeyController.control_code(key)

    def _copy_selection(self) -> None:
        model = self.model()
        if model is None:
            return
        indexes = self.selectionModel().selectedRows()
        if not indexes:
            current = self.currentIndex()
            indexes = [current] if current.isValid() else []
        lines: list[str] = []
        for idx in indexes:
            values = []
            for col in range(model.columnCount()):
                value = model.index(idx.row(), col).data(Qt.DisplayRole)
                values.append("" if value is None else str(value))
            lines.append("\t".join(values))
        if lines:
            QGuiApplication.clipboard().setText("\n".join(lines))

    def keyReleaseEvent(self, event) -> None:
        if self._keys.handle_key_release(event):
            return
        super().keyReleaseEvent(event)

    def focusOutEvent(self, event) -> None:
        self.focus_lost.emit()
        super().focusOutEvent(event)

    def inputMethodEvent(self, event) -> None:
        if self._keys.handle_ime(event):
            return
        super().inputMethodEvent(event)


class CommandSendWorker(QThread):
    """在后台执行单条指令，避免等待响应时阻塞界面和日志刷新。"""

    result_ready = Signal(object, object)

    def __init__(self, session: PortSession, cmd: CommandSpec, limiter=None, parent=None) -> None:
        super().__init__(parent)
        self.session = session
        self.cmd = cmd
        self.limiter = limiter
        self.cancel = threading.Event()

    def run(self) -> None:
        try:
            result = execute_command(self.session, self.cmd, cancel=self.cancel, limiter=self.limiter)
        except SerialBenchError as exc:
            result = CommandResult(False, error=exc)
        except Exception as exc:  # pragma: no cover - 防御性兜底
            result = CommandResult(False, error=SerialBenchError(ErrorCode.INTERNAL_ERROR, str(exc)))
        self.result_ready.emit(self.cmd, result)


class FileSender(QThread):
    progress = Signal(int, int)
    finished_ok = Signal(bool, str)

    def __init__(self, session: PortSession, path: str, chunk: int = 4096, delay_ms: int = 0, parent=None) -> None:
        super().__init__(parent)
        self.session = session
        self.path = path
        self.chunk = max(1, chunk)
        self.delay_ms = max(0, delay_ms)
        self._cancelled = False

    def cancel(self) -> None:
        self._cancelled = True

    def run(self) -> None:
        try:
            size = os.path.getsize(self.path)
            sent = 0
            with open(self.path, "rb") as fh:
                while True:
                    if self._cancelled or not self.session.is_open:
                        self.finished_ok.emit(False, "发送已取消")
                        return
                    data = fh.read(self.chunk)
                    if not data:
                        break
                    self.session.send_bytes(data)
                    sent += len(data)
                    self.progress.emit(sent, size)
                    if self.delay_ms:
                        time.sleep(self.delay_ms / 1000.0)
            self.finished_ok.emit(True, f"文件发送完成：{fmt_bytes(size)}")
        except Exception as exc:
            self.finished_ok.emit(False, f"文件发送失败：{exc}")


class Composer(QFrame):
    send_requested = Signal(str, str, str)  # type, text, line ending
    encoding_changed = Signal(str)
    ending_changed = Signal(str)
    file_requested = Signal(str)
    save_command_requested = Signal(str, str)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("Composer")
        self.session: PortSession | None = None
        self._mode = "text"
        self._file_path = ""
        self._preview_timer = QTimer(self)
        self._preview_timer.setSingleShot(True)
        self._preview_timer.setInterval(120)
        self._preview_timer.timeout.connect(self._update_preview)
        self._build()

    def _build(self) -> None:
        t = theme.current()
        outer = QVBoxLayout(self)
        outer.setContentsMargins(12, 8, 12, 10)
        outer.setSpacing(6)

        top = QHBoxLayout()
        top.setSpacing(8)
        self.mode = Segmented([("text", "文本"), ("hex", "HEX"), ("file", "文件")], current="text")
        self.mode.setStyleSheet("QPushButton { min-height: 22px; }")
        self.mode.changed.connect(self._set_mode)
        top.addWidget(self.mode)
        self.ending = QComboBox()
        for key, label in LINE_ENDING_LABELS.items():
            self.ending.addItem(f"行尾 {label}", key)
        self.ending.setFixedWidth(118)
        self.ending.setCurrentIndex(max(0, self.ending.findData("cr")))
        self.ending.setToolTip("文本发送的行尾；与输入中的转义不重复叠加")
        self.ending.currentIndexChanged.connect(lambda: self.ending_changed.emit(self.ending.currentData() or "cr"))
        self.ending.currentIndexChanged.connect(lambda _i: self._update_preview())
        top.addWidget(self.ending)
        self.encoding = QComboBox()
        self.encoding.addItems(["UTF-8", "GBK", "Latin-1", "ASCII"])
        self.encoding.setFixedWidth(96)
        self.encoding.setToolTip("文本解码编码（不影响 HEX 与原始字节）")
        self.encoding.currentTextChanged.connect(
            lambda text: self.encoding_changed.emit({"UTF-8": "utf-8", "GBK": "gbk", "Latin-1": "latin-1", "ASCII": "ascii"}.get(text, "utf-8"))
        )
        self.encoding.currentTextChanged.connect(lambda _t: self._update_preview())
        top.addWidget(self.encoding)
        top.addStretch(1)
        self.hint = QLabel("先连接端口")
        self.hint.setObjectName("Tiny")
        top.addWidget(self.hint)
        outer.addLayout(top)

        self.editor = QPlainTextEdit()
        self.editor.setPlaceholderText("输入要发送的文本，支持 \\r \\n \\t \\xNN 转义")
        self.editor.setFixedHeight(52)
        self.editor.setFont(theme.mono_font(13))
        self.editor.textChanged.connect(self._on_text_changed)
        outer.addWidget(self.editor)

        self.file_row = QWidget()
        file_lay = QHBoxLayout(self.file_row)
        file_lay.setContentsMargins(0, 0, 0, 0)
        file_lay.setSpacing(8)
        self.file_btn = QPushButton("选择文件…")
        self.file_btn.setIcon(icons.icon("folder", t.hex("text.secondary"), 15))
        self.file_btn.clicked.connect(self._pick_file)
        file_lay.addWidget(self.file_btn)
        self.file_label = QLabel("未选择文件")
        self.file_label.setObjectName("Muted")
        file_lay.addWidget(self.file_label, 1)
        self.chunk_spin = QSpinBox()
        self.chunk_spin.setRange(256, 65536)
        self.chunk_spin.setSingleStep(1024)
        self.chunk_spin.setValue(4096)
        self.chunk_spin.setPrefix("块 ")
        self.chunk_spin.setSuffix(" B")
        self.chunk_spin.setFixedWidth(104)
        file_lay.addWidget(self.chunk_spin)
        self.file_row.setVisible(False)
        outer.addWidget(self.file_row)

        self.error_label = QLabel("")
        self.error_label.setStyleSheet(f"color: {t.hex('danger')}; font-size: 12px;")
        self.error_label.setVisible(False)
        outer.addWidget(self.error_label)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.preview = QLabel("")
        self.preview.setObjectName("Mono")
        self.preview.setStyleSheet(f"color: {t.hex('text.secondary')}; font-size: 12px;")
        self.preview.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        actions.addWidget(self.preview, 1)
        self.preview_meta = QLabel("")
        self.preview_meta.setObjectName("Tiny")
        actions.addWidget(self.preview_meta)
        self.save_btn = QPushButton("保存为指令")
        self.save_btn.setProperty("kind", "subtle")
        self.save_btn.setToolTip("把当前输入保存到指令库")
        self.save_btn.clicked.connect(self._save_command)
        actions.addWidget(self.save_btn)
        self.send_btn = QPushButton("发送  Ctrl+↵")
        self.send_btn.setProperty("kind", "primary")
        self.send_btn.setMinimumWidth(116)
        self.send_btn.setCursor(Qt.PointingHandCursor)
        self.send_btn.clicked.connect(self._on_send)
        actions.addWidget(self.send_btn)
        outer.addLayout(actions)

        self._send_shortcut = QShortcut(QKeySequence("Ctrl+Return"), self.editor)
        self._send_shortcut.activated.connect(self._on_send)
        self._send_shortcut2 = QShortcut(QKeySequence("Ctrl+Enter"), self.editor)
        self._send_shortcut2.activated.connect(self._on_send)
        self._update_preview()

    # -- 状态 -------------------------------------------------------------
    def set_encoding(self, enc: str) -> None:
        label = {"utf-8": "UTF-8", "gbk": "GBK", "latin-1": "Latin-1", "ascii": "ASCII"}.get(enc, "UTF-8")
        self.encoding.blockSignals(True)
        index = self.encoding.findText(label)
        if index >= 0:
            self.encoding.setCurrentIndex(index)
        self.encoding.blockSignals(False)
        self._update_preview()

    def set_ending(self, key: str) -> None:
        index = self.ending.findData(key)
        if index >= 0:
            self.ending.blockSignals(True)
            self.ending.setCurrentIndex(index)
            self.ending.blockSignals(False)
        self._update_preview()

    def set_session(self, session: PortSession | None) -> None:
        self.session = session
        connected = bool(session and session.is_open)
        self.send_btn.setEnabled(connected and (self._mode != "file" or bool(self._file_path)))
        self.hint.setText("" if connected else "先连接端口")
        self.send_btn.setToolTip("" if connected else "先连接端口后再发送")
        if session:
            self.set_ending(session.config.line_ending)
        self._update_preview()

    def refresh_theme(self) -> None:
        t = theme.current()
        self.file_btn.setIcon(icons.icon("folder", t.hex("text.secondary"), 15))
        self.error_label.setStyleSheet(f"color: {t.hex('danger')}; font-size: 12px;")
        self.preview.setStyleSheet(f"color: {t.hex('text.secondary')}; font-size: 12px;")

    def _set_mode(self, mode: str) -> None:
        self._mode = mode
        self.editor.setVisible(mode != "file")
        self.file_row.setVisible(mode == "file")
        self.editor.setPlaceholderText(
            "输入 HEX，如 01 03 00 0A 或 0103000A；非法字符会实时标红"
            if mode == "hex"
            else "输入要发送的文本，支持 \\r \\n \\t \\xNN 转义"
        )
        self._update_preview()
        self.set_session(self.session)

    def _on_text_changed(self) -> None:
        self._preview_timer.start()

    def _payload_text(self) -> str:
        return self.editor.toPlainText()

    def _update_preview(self) -> None:
        mode = self._mode
        text = self._payload_text()
        had_error = self.editor.property("error") == "true"
        self.editor.setProperty("error", "false")
        if had_error:
            repolish(self.editor)
        self.error_label.setVisible(False)
        try:
            if mode == "text":
                enc = self.session.config.encoding if self.session else "utf-8"
                data = build_payload("text", text, enc, self.ending.currentData() or "cr")
            elif mode == "hex":
                if not text.strip():
                    data = b""
                else:
                    data = parse_hex(text)
            else:
                data = b""
            if mode == "text":
                preview = format_hex(data[:30])[:88]
                enc_label = {"utf-8": "UTF-8", "gbk": "GBK", "latin-1": "Latin-1", "ascii": "ASCII"}.get(
                    self.session.config.encoding if self.session else "utf-8", "UTF-8"
                )
                meta = f"{len(data)} B · {enc_label} · {LINE_ENDING_LABELS.get(self.ending.currentData(), '')}"
            elif mode == "hex":
                preview = format_hex(data[:30])[:88]
                meta = f"{len(data)} B · HEX"
            else:
                size = os.path.getsize(self._file_path) if self._file_path and os.path.exists(self._file_path) else 0
                preview = self._file_path or ""
                meta = f"{fmt_bytes(size)} · 文件"
            self.preview.setText(("实际字节  " + preview) if preview else "实际字节 （空）")
            self.preview_meta.setText(meta)
            self.send_btn.setEnabled(bool(self.session and self.session.is_open) and (mode != "file" or bool(self._file_path)))
        except ValueError as exc:
            self.editor.setProperty("error", "true")
            repolish(self.editor)
            self.error_label.setText(str(exc))
            self.error_label.setVisible(True)
            self.preview.setText("实际字节  —")
            self.preview_meta.setText("")
            self.send_btn.setEnabled(False)

    def _on_send(self) -> None:
        if self._mode == "file":
            if self._file_path:
                self.file_requested.emit(self._file_path)
            return
        text = self._payload_text()
        if not text.strip() and self._mode == "text":
            return
        try:
            if self._mode == "hex":
                if not text.strip():
                    return
                parse_hex(text)
        except ValueError:
            return
        self.send_requested.emit(self._mode, text, self.ending.currentData() or "cr")

    def _pick_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "选择要发送的文件")
        if path:
            self._file_path = path
            self.file_label.setText(f"{Path(path).name} · {fmt_bytes(os.path.getsize(path))}")
            self._update_preview()

    def _save_command(self) -> None:
        if self._mode == "file":
            self.save_command_requested.emit("file", self._file_path)
        else:
            self.save_command_requested.emit(self._mode, self._payload_text())


class TerminalWidget(QWidget):
    """一个端口会话的可视终端。"""

    event_selected = Signal(object, object)  # LogRow, PortSession
    state_changed = Signal(object)  # PortSession
    _state_updates = Signal(str, str, object)  # 从 I/O 线程投递到 UI 线程
    _data_ready = Signal()  # 从读/写线程投递数据到达通知到 UI 线程
    close_requested = Signal(object)
    reconnect_requested = Signal(object)
    save_command_requested = Signal(str, str)
    stats_changed = Signal(object)

    def __init__(self, session: PortSession, context: AppContext, parent=None) -> None:
        super().__init__(parent)
        self.session = session
        self.context = context
        self.view_mode = VIEW_TERMINAL
        self._last_seq = 0
        self._auto_follow = True
        self._new_rows = 0
        self._terminal_pending = bytearray()
        self._terminal_pause_limit = 2 * 1024 * 1024
        self._syncing_scroll = False
        self._last_emitted_seq: int | None = None
        self._record_started: float | None = None
        self._file_sender: FileSender | None = None
        self._cmd_worker: CommandSendWorker | None = None
        self._assembler: LogAssembler | None = None
        self._auto_running = False
        self._data_lock = threading.Lock()
        self._data_pending = False
        self._flush_timer = QTimer(self)
        self._flush_timer.setSingleShot(True)
        self._flush_timer.setInterval(30)
        self._flush_timer.timeout.connect(self._flush_pending)
        self._encoding_timer = QTimer(self)
        self._encoding_timer.setSingleShot(True)
        self._encoding_timer.setInterval(0)
        self._encoding_timer.timeout.connect(self._decode_encoding_chunk)
        self._decode_pairs: list[tuple[int, LogRow]] = []
        self._decode_pos = 0
        self._decode_enc = "utf-8"
        self._special_key: int | None = None
        self._hold_arm_timer = QTimer(self)
        self._hold_arm_timer.setSingleShot(True)
        self._hold_arm_timer.setInterval(HOLD_KEY_ARM_MS)
        self._hold_arm_timer.timeout.connect(self._arm_hold)
        self._hold_data = b""
        self._hold_label = ""
        self._hold_timer = QTimer(self)
        self._hold_timer.setInterval(HOLD_KEY_INTERVAL_MS)
        self._hold_timer.timeout.connect(self._send_hold_key)
        self._build()
        self._refresh_timer = QTimer(self)
        self._refresh_timer.setInterval(int(context.config.get("terminal.ui_flush_ms", 50)))
        self._refresh_timer.timeout.connect(self._poll)
        self._refresh_timer.start()
        self._stats_timer = QTimer(self)
        self._stats_timer.setInterval(1000)
        self._stats_timer.timeout.connect(self._emit_stats)
        self._stats_timer.start()
        self._setup_shortcuts()
        self._state_updates.connect(self._apply_state)
        session.add_state_listener(self._on_state)
        self._data_ready.connect(self._on_data_ready)
        session.add_data_listener(self._on_session_data)

    # -- 构建 -------------------------------------------------------------
    def _build(self) -> None:
        t = theme.current()
        self.setObjectName("TerminalPage")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        toolbar = QWidget()
        toolbar.setObjectName("Toolbar")
        tb = QHBoxLayout(toolbar)
        tb.setContentsMargins(12, 6, 12, 6)
        tb.setSpacing(8)
        self.view_seg = Segmented(
            [
                (VIEW_TERMINAL, "终端"),
                (VIEW_TEXT, "文本"),
                (VIEW_HEX, "HEX"),
                (VIEW_BOTH, "对照"),
            ],
            current=VIEW_TERMINAL,
        )
        self.view_seg.changed.connect(self._set_view)
        tb.addWidget(self.view_seg)
        tb.addWidget(self._vdivider())
        self.ending = QComboBox()
        for key, label in LINE_ENDING_LABELS.items():
            self.ending.addItem(label, key)
        self.ending.setFixedWidth(88)
        self.ending.setToolTip("Enter/发送行尾；Android/Linux Shell 出现一次 Enter 两条提示符时，改用 LF 或 CR")
        self.ending.setCurrentIndex(max(0, self.ending.findData("cr")))
        self.ending.currentIndexChanged.connect(self._set_line_ending)
        tb.addWidget(self.ending)
        tb.addStretch(1)
        self.filter_btn = QPushButton("过滤")
        self.filter_btn.setProperty("kind", "ghost")
        self.filter_btn.setIcon(icons.icon("filter", t.hex("text.secondary"), 15))
        self.filter_btn.setCheckable(True)
        self.filter_btn.clicked.connect(self._toggle_filter)
        tb.addWidget(self.filter_btn)
        self.pause_btn = QPushButton("暂停")
        self.pause_btn.setProperty("kind", "ghost")
        self.pause_btn.setIcon(icons.icon("pause", t.hex("text.secondary"), 15))
        self.pause_btn.setCheckable(True)
        self.pause_btn.clicked.connect(self._toggle_pause)
        tb.addWidget(self.pause_btn)
        self.record_btn = QPushButton("录制")
        self.record_btn.setProperty("kind", "ghost")
        self.record_btn.setIcon(icons.icon("record", t.hex("text.secondary"), 13))
        self.record_btn.setCheckable(True)
        self.record_btn.clicked.connect(self._toggle_record)
        tb.addWidget(self.record_btn)
        self.clear_btn = IconButton("trash", "清空显示（不删除日志与捕获）")
        self.clear_btn.clicked.connect(self.clear_display)
        tb.addWidget(self.clear_btn)
        lay.addWidget(toolbar)
        lay.addWidget(self._hline())

        # 过滤条
        self.filter_bar = QWidget()
        fb = QHBoxLayout(self.filter_bar)
        fb.setContentsMargins(12, 6, 12, 6)
        fb.setSpacing(8)
        self.filter_edit = QLineEdit()
        self.filter_edit.setPlaceholderText("包含关键字或正则，回车应用")
        self.filter_edit.returnPressed.connect(self._apply_filter)
        fb.addWidget(self.filter_edit, 1)
        self.regex_check = QCheckBox("正则")
        fb.addWidget(self.regex_check)
        self.rx_check = QCheckBox("仅 RX")
        self.tx_check = QCheckBox("仅 TX")
        self.err_check = QCheckBox("仅错误")
        for c in (self.regex_check, self.rx_check, self.tx_check, self.err_check):
            c.stateChanged.connect(self._apply_filter)
            fb.addWidget(c)
        self.filter_bar.setVisible(False)
        lay.addWidget(self.filter_bar)

        # 日志
        self.model = LogModel(
            encoding=self.session.config.encoding,
            max_rows=int(self.context.config.get("terminal.max_display_lines", 20000)),
        )
        self.proxy = LogFilterProxy(self)
        self.proxy.setSourceModel(self.model)
        self.assembler = LogAssembler(self.model, self.session.config.framing)
        self._assembler = self.assembler
        self.emulator = TerminalEmulator(
            cols=80,
            rows=24,
            scrollback_lines=int(self.context.config.get("terminal.scrollback_lines", 5000)),
            encoding=self.session.config.encoding,
        )
        self.terminal_view = TerminalScreenWidget(self.emulator)
        self.terminal_view.setAccessibleName("终端视图；连接后可直接键入发送")
        self.terminal_view.setToolTip(
            "终端视图（SecureCRT/VT100 风格）：按键即发送，支持方向键/Tab/F1-F12、ANSI 颜色与光标控制；"
            "鼠标拖拽选择后 Ctrl+Shift+C 复制；滚轮查看回滚；Ctrl+C 发送 0x03；长按 ESC/空格进入 Boot 模式"
        )
        self.table = DirectInputTable()
        self.table.setModel(self.proxy)
        self.table.setSelectionBehavior(QTableView.SelectRows)
        self.table.setSelectionMode(QTableView.SingleSelection)
        self.table.setShowGrid(False)
        self.table.setWordWrap(False)
        self.table.setAlternatingRowColors(False)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(30)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.setHorizontalScrollMode(QTableView.ScrollPerPixel)
        self.table.setVerticalScrollMode(QTableView.ScrollPerPixel)
        self.table.setEditTriggers(QTableView.NoEditTriggers)
        self.table.setFocusPolicy(Qt.StrongFocus)
        self.table.setAccessibleName("调试日志表格；连接后可直接键入发送")
        self.table.setToolTip(
            "调试日志表格：时间戳/方向/字节数/文本/HEX；按键即发送，Enter 发当前行尾（默认 CR）；"
            "方向键/Tab/Home/End/PageUp/PageDown/Insert/F1-F12 发送 VT100 序列；"
            "Ctrl+C 发送 0x03，Ctrl+Shift+C 复制选中日志；长按 ESC/空格进入 Boot 模式"
        )
        header = self.table.horizontalHeader()
        header.setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self.table.setColumnWidth(0, 118)
        self.table.setColumnWidth(1, 56)
        self.table.setColumnWidth(2, 52)
        self.table.selectionModel().selectionChanged.connect(self._on_selection)
        self.table.verticalScrollBar().valueChanged.connect(self._on_scroll_changed)
        for widget in (self.table, self.terminal_view):
            widget.text_typed.connect(self._direct_typed)
            widget.alt_text_typed.connect(self._direct_alt_text)
            widget.bytes_typed.connect(self._direct_bytes)
            widget.control_typed.connect(self._direct_control)
            widget.special_pressed.connect(self._special_key_pressed)
            widget.special_released.connect(self._special_key_released)
            widget.focus_lost.connect(self._cancel_special_key)
            widget.enter_pressed.connect(self._direct_enter)
        self.terminal_view.follow_changed.connect(self._on_terminal_follow_changed)
        self.terminal_view.new_lines.connect(self._on_terminal_new_lines)
        self.display_stack = QStackedWidget()
        self.display_stack.addWidget(self.terminal_view)
        self.display_stack.addWidget(self.table)
        lay.addWidget(self.display_stack, 1)

        # 窗口直接输入提示条
        self.direct_bar = QFrame()
        self.direct_bar.setObjectName("DirectBar")
        dl = QHBoxLayout(self.direct_bar)
        dl.setContentsMargins(12, 4, 12, 4)
        dl.setSpacing(8)
        self.direct_prompt = QLabel()
        self.direct_prompt.setFixedSize(16, 16)
        self.direct_prompt.setToolTip("窗口直接输入")
        dl.addWidget(self.direct_prompt)
        self.direct_echo = QLabel("")
        self.direct_echo.setObjectName("Mono")
        self.direct_echo.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        dl.addWidget(self.direct_echo, 1)
        self.ctrl_c_btn = QPushButton("Ctrl+C")
        self.ctrl_c_btn.setProperty("kind", "subtle")
        self.ctrl_c_btn.setFixedHeight(22)
        self.ctrl_c_btn.setToolTip("向设备发送 0x03（ETX），可中断 logcat 等持续输出；复制日志请用 Ctrl+Shift+C")
        self.ctrl_c_btn.clicked.connect(lambda: self._direct_control(0x03))
        dl.addWidget(self.ctrl_c_btn)
        self.direct_hint = QLabel("")
        self.direct_hint.setObjectName("Tiny")
        dl.addWidget(self.direct_hint)
        lay.addWidget(self.direct_bar)

        # 新事件提示条
        self.newbar = QFrame()
        self.newbar.setObjectName("Banner")
        self.newbar.setProperty("level", "info")
        nl = QHBoxLayout(self.newbar)
        nl.setContentsMargins(12, 5, 8, 5)
        self.new_label = QLabel("")
        self.new_label.setStyleSheet(f"color: {t.hex('accent')}; font-size: 12px;")
        nl.addWidget(self.new_label, 1)
        self.new_btn = QPushButton("回到最新")
        self.new_btn.setProperty("kind", "subtle")
        self.new_btn.clicked.connect(self._scroll_to_bottom)
        nl.addWidget(self.new_btn)
        self.newbar.setVisible(False)
        lay.addWidget(self.newbar)

        # 暂停提示条
        self.pausebar = Banner("显示已暂停，后台仍在接收", "warning", "继续显示")
        self.pausebar.action_clicked.connect(self._resume)
        self.pausebar.setVisible(False)
        lay.addWidget(self.pausebar)

        self.hold_bar = Banner("", "warning", "停止")
        self.hold_bar.action_clicked.connect(self._stop_hold)
        self.hold_bar.setVisible(False)
        lay.addWidget(self.hold_bar)

        self.disconnect_bar = Banner("端口已断开（端口已释放，可重新连接）", "danger", "重新连接")
        self.disconnect_bar.action_clicked.connect(lambda: self.reconnect_requested.emit(self.session))
        self.disconnect_bar.setVisible(False)
        lay.addWidget(self.disconnect_bar)

        lay.addWidget(self._hline())
        self.composer = Composer()
        self.composer.set_session(self.session)
        self.composer.send_requested.connect(self.send_payload)
        self.composer.file_requested.connect(self._send_file)
        self.composer.save_command_requested.connect(self.save_command_requested)
        self.composer.ending_changed.connect(self._set_ending_from_composer)
        lay.addWidget(self.composer)

        # 文件发送进度（状态栏内显示进度）
        self.file_progress = QProgressBar()
        self.file_progress.setMaximumHeight(6)
        self.file_progress.setVisible(False)
        lay.addWidget(self.file_progress)

        self._apply_view_columns()
        self.display_stack.setCurrentWidget(self.terminal_view)
        self.filter_btn.setEnabled(False)
        self.filter_btn.setToolTip("过滤仅作用于日志表格调试视图")
        self.composer.encoding_changed.connect(self._set_encoding)
        self.composer.set_encoding(self.session.config.encoding)
        idx = self.ending.findData(self.session.config.line_ending)
        if idx >= 0:
            self.ending.setCurrentIndex(idx)
        self.model.rowsInserted.connect(self._on_rows_inserted)
        self._update_direct_ui()
        try:
            self.apply_settings(
                font_size=int(self.context.config.get("terminal.font_size", 13)),
                soft_wrap=bool(self.context.config.get("terminal.soft_wrap", False)),
            )
        except Exception:
            pass

    def _hline(self) -> QFrame:
        line = QFrame()
        line.setFixedHeight(1)
        line.setStyleSheet(f"background: {theme.current().hex('border')};")
        return line

    def _vdivider(self) -> QFrame:
        line = QFrame()
        line.setFixedWidth(1)
        line.setFixedHeight(18)
        line.setStyleSheet(f"background: {theme.current().hex('border')};")
        return line

    def _setup_shortcuts(self) -> None:
        QShortcut(QKeySequence("Ctrl+L"), self, activated=self.clear_display)

    def set_auto_running(self, running: bool) -> None:
        """自动化页开始/结束测试时暂停或恢复本终端的手动输入。"""
        self._auto_running = bool(running)
        self.composer.setEnabled(not self._auto_running)
        if self._auto_running:
            self._stop_hold(announce=False)
        self._update_direct_ui()

    # -- 数据 -------------------------------------------------------------
    def _poll(self, force_flush: bool = False) -> None:
        if not self.session:
            return
        events, self._last_seq = self.session.poll_events(self._last_seq)
        rows: list[LogRow] = []
        terminal_rx = bytearray()
        for ev in events:
            rows.extend(self.assembler.feed(ev))
            if ev.direction == "rx" and ev.data:
                if self.model.paused:
                    self._terminal_pending.extend(ev.data)
                    if len(self._terminal_pending) > self._terminal_pause_limit:
                        del self._terminal_pending[: len(self._terminal_pending) - self._terminal_pause_limit]
                else:
                    terminal_rx.extend(ev.data)
        if terminal_rx:
            self.terminal_view.feed(bytes(terminal_rx))
        rows.extend(self.assembler.flush_idle(0.0 if force_flush else 0.02))
        if rows:
            self.model.append_rows(rows)
        if self.model.paused:
            extra = f" · 终端缓存 {fmt_bytes(len(self._terminal_pending))}" if self._terminal_pending else ""
            self.pausebar.set_text(
                f"显示已暂停，后台仍在接收 · {self.model.pending_count} 条待显示{extra}"
            )

    def _on_terminal_follow_changed(self, following: bool) -> None:
        if self.view_mode != VIEW_TERMINAL:
            return
        self._auto_follow = following
        if following:
            self.newbar.setVisible(False)
            self._new_rows = 0

    def _on_terminal_new_lines(self, count: int) -> None:
        if self.view_mode != VIEW_TERMINAL or self._auto_follow:
            return
        self._new_rows += max(0, count)
        if self._new_rows:
            self.new_label.setText(f"有 {self._new_rows} 条新事件")
            self.new_btn.setText("回到最新")
            self.newbar.setVisible(True)

    def _on_scroll_changed(self, value: int) -> None:
        if self._syncing_scroll or self.view_mode == VIEW_TERMINAL:
            return
        sb = self.table.verticalScrollBar()
        self._auto_follow = value >= sb.maximum() - 1

    def _on_rows_inserted(self, parent, first, last) -> None:
        if self.view_mode == VIEW_TERMINAL:
            return
        if self._auto_follow and not self.model.paused:
            self._syncing_scroll = True
            try:
                self.table.scrollToBottom()
                if self.proxy.rowCount():
                    self.table.selectRow(self.proxy.rowCount() - 1)
            finally:
                self._syncing_scroll = False
            self.newbar.setVisible(False)
            self._new_rows = 0
        else:
            self._new_rows += max(0, last - first + 1)
            if self._new_rows and not self.model.paused:
                self.new_label.setText(f"有 {self._new_rows} 条新事件")
                self.new_btn.setText("回到最新")
                self.newbar.setVisible(True)
        self._update_selection_details()

    def _on_selection(self, *args) -> None:
        idx = self.table.currentIndex()
        if not idx.isValid():
            return
        row = idx.data(Qt.UserRole)
        if row is not None:
            if not self._syncing_scroll and self.table.selectionModel().selectedRows():
                last = self.proxy.rowCount() - 1
                if idx.row() < last:
                    self._auto_follow = False
            self._emit_selected_row(row)

    def _on_state(self, old: str, new: str, error: str | None) -> None:
        # 该回调在 I/O 线程触发：只投递信号，所有控件操作都回到 UI 线程
        self._state_updates.emit(old, new, error or "")

    def _on_session_data(self, direction: str, data: bytes) -> None:
        # I/O 线程收到/发出数据后唤醒界面刷新，不必等下一次定时轮询
        with self._data_lock:
            if self._data_pending:
                return
            self._data_pending = True
        self._data_ready.emit()

    def _on_data_ready(self) -> None:
        with self._data_lock:
            self._data_pending = False
        self._poll()
        # 30ms 内强制冲刷一次：无换行的二进制响应或连续数据流也能实时显示
        if not self._flush_timer.isActive():
            self._flush_timer.start()

    def _flush_pending(self) -> None:
        self._poll(force_flush=True)

    def _apply_state(self, old: str, new: str, error: str | None) -> None:
        self.composer.set_session(self.session)
        if new == STATE_DISCONNECTED:
            self.disconnect_bar.set_text(f"{error or '设备已断开'}（端口已释放，可重新连接）")
            self.disconnect_bar.setVisible(True)
            self.composer.hint.setText("已断开")
            self._stop_recording_ui()
        elif new == STATE_CLOSED:
            self.disconnect_bar.set_text("端口已断开，可重新连接")
            self.disconnect_bar.setVisible(True)
            self.composer.hint.setText("已断开")
            self._stop_recording_ui()
        elif new == STATE_OPEN:
            self.disconnect_bar.setVisible(False)
            self.composer.hint.setText("")
        if new != STATE_OPEN:
            if self._cmd_worker is not None and self._cmd_worker.isRunning():
                self._cmd_worker.cancel.set()
        self._update_direct_ui()
        self.state_changed.emit(self.session)

    def _stop_recording_ui(self) -> None:
        if self.record_btn.isChecked() or self._record_started is not None:
            self.record_btn.setChecked(False)
            self.record_btn.setIcon(icons.icon("record", theme.current().hex("text.secondary"), 13))
            self._record_started = None
            self._sync_toolbar_labels()

    def _emit_selected_row(self, row: LogRow) -> None:
        if self._last_emitted_seq == row.seq:
            return
        self._last_emitted_seq = row.seq
        self.event_selected.emit(row, self.session)

    def _update_selection_details(self) -> None:
        idx = self.table.currentIndex()
        if idx.isValid():
            row = idx.data(Qt.UserRole)
            if row is not None:
                self._emit_selected_row(row)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._sync_toolbar_labels()

    def _sync_toolbar_labels(self) -> None:
        self.ending.setVisible(self.width() >= 700)
        compact = self.width() < 620
        for btn, label in (
            (self.filter_btn, "过滤"),
            (self.pause_btn, "继续" if self.pause_btn.isChecked() else "暂停"),
            (self.record_btn, "录制中" if self.session.capturing else "录制"),
        ):
            btn.setText("" if compact else label)
            if compact:
                btn.setFixedWidth(30)
            else:
                btn.setMinimumWidth(0)
                btn.setMaximumWidth(16777215)

    # -- 视图 -------------------------------------------------------------
    def _set_view(self, mode: str) -> None:
        if mode not in (VIEW_TERMINAL, VIEW_TEXT, VIEW_HEX, VIEW_BOTH):
            return
        self.view_mode = mode
        terminal = mode == VIEW_TERMINAL
        self.display_stack.setCurrentWidget(self.terminal_view if terminal else self.table)
        self.filter_btn.setEnabled(not terminal)
        self.filter_btn.setToolTip("过滤仅作用于日志表格调试视图" if terminal else "过滤当前日志表格")
        if terminal:
            if self.filter_bar.isVisible():
                self.filter_bar.setVisible(False)
                self.filter_btn.setChecked(False)
            self.terminal_view.scroll_to_bottom()
        else:
            self._apply_view_columns()
            self._syncing_scroll = True
            try:
                self.table.scrollToBottom()
            finally:
                self._syncing_scroll = False
        self._auto_follow = True
        self._new_rows = 0
        self.newbar.setVisible(False)
        self._update_direct_ui()
        self.focus_input()

    def _apply_view_columns(self) -> None:
        mode = self.view_mode
        header = self.table.horizontalHeader()
        header.setStretchLastSection(False)
        self.table.setColumnHidden(3, mode == VIEW_HEX)
        self.table.setColumnHidden(4, mode == VIEW_TEXT)
        if mode == VIEW_TEXT:
            header.setSectionResizeMode(3, QHeaderView.Stretch)
            self.table.setColumnWidth(0, 118)
        elif mode == VIEW_HEX:
            header.setSectionResizeMode(4, QHeaderView.Stretch)
        else:
            header.setSectionResizeMode(3, QHeaderView.Stretch)
            header.setSectionResizeMode(4, QHeaderView.Stretch)
        for col in (0, 1, 2):
            header.setSectionResizeMode(col, QHeaderView.Fixed)

    def _toggle_filter(self) -> None:
        if self.view_mode == VIEW_TERMINAL:
            return
        visible = self.filter_btn.isChecked()
        self.filter_bar.setVisible(visible)
        if visible:
            self.filter_edit.setFocus()

    def _apply_filter(self) -> None:
        try:
            self.proxy.set_filter(
                self.filter_edit.text(),
                self.regex_check.isChecked(),
                self.rx_check.isChecked(),
                self.tx_check.isChecked(),
                self.err_check.isChecked(),
            )
        except ValueError as exc:
            self.filter_edit.setProperty("error", "true")
            repolish(self.filter_edit)
            toast(self.window(), str(exc), "danger")
            return
        self.filter_edit.setProperty("error", "false")
        repolish(self.filter_edit)

    def _flush_terminal_pending(self) -> None:
        if not self._terminal_pending:
            return
        data = bytes(self._terminal_pending)
        self._terminal_pending.clear()
        self.terminal_view.feed(data)

    def _toggle_pause(self) -> None:
        paused = self.pause_btn.isChecked()
        self.model.set_paused(paused)
        self.pausebar.setVisible(paused)
        self.pause_btn.setIcon(icons.icon("play" if paused else "pause", theme.current().hex("text.secondary"), 15))
        self._sync_toolbar_labels()
        if not paused:
            self._flush_terminal_pending()
        self.pausebar.set_text(f"显示已暂停，后台仍在接收 · {self.model.pending_count} 条待显示")
        if not paused:
            self._scroll_to_bottom()

    def _resume(self) -> None:
        self.pause_btn.setChecked(False)
        self._toggle_pause()

    def _toggle_record(self) -> None:
        if self.session.capturing:
            self.session.stop_capture()
            self.record_btn.setChecked(False)
            self.record_btn.setIcon(icons.icon("record", theme.current().hex("text.secondary"), 13))
            self._record_started = None
        else:
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            safe = self.session.device.replace("/", "_").replace("\\", "_").replace(":", "_")
            cap_dir = self.context.config.get("paths.capture_dir") or str(paths.captures_dir())
            path = Path(cap_dir) / f"{stamp}_{safe}.sblog"
            try:
                self.session.start_capture(str(path))
            except Exception as exc:
                toast(self.window(), f"录制启动失败：{exc}", "danger")
                self.record_btn.setChecked(False)
                return
            self.record_btn.setChecked(True)
            self.record_btn.setIcon(icons.icon("record", theme.current().hex("danger"), 13))
            self._record_started = time.monotonic()
        self._sync_toolbar_labels()

    def _set_encoding(self, enc: str) -> None:
        enc = enc or "utf-8"
        self.session.config.encoding = enc
        self.model.encoding = enc
        self._encoding_timer.stop()
        self._decode_pairs = [(idx, row) for idx, row in enumerate(self.model.rows) if row.is_data]
        self._decode_pos = 0
        self._decode_enc = enc
        # 先同步处理首批（小数据量时立即可见），剩余分批在事件循环中完成
        self._decode_encoding_chunk(budget=600)
        self.emulator.set_encoding(enc)
        self.terminal_view.update()
        self._update_direct_ui()

    def _decode_encoding_chunk(self, budget: int = 600) -> None:
        pairs = self._decode_pairs
        if not pairs or self._decode_pos >= len(pairs):
            return
        from .log_model import decode_text

        start_pos = self._decode_pos
        end_pos = min(len(pairs), start_pos + budget)
        enc = self._decode_enc
        for _idx, row in pairs[start_pos:end_pos]:
            row.text = decode_text(row.data, enc)
            row._search_cache = None
        self._decode_pos = end_pos
        first_idx = pairs[start_pos][0]
        last_idx = pairs[end_pos - 1][0]
        self.model.dataChanged.emit(self.model.index(first_idx, 3), self.model.index(last_idx, 3))
        if end_pos < len(pairs):
            self._encoding_timer.start()

    def _set_line_ending(self) -> None:
        key = self.ending.currentData() or "cr"
        self.session.config.line_ending = key
        self.composer.set_ending(key)
        self._update_direct_ui()

    def _set_ending_from_composer(self, key: str) -> None:
        self.session.config.line_ending = key or "cr"
        index = self.ending.findData(key)
        if index >= 0:
            self.ending.blockSignals(True)
            self.ending.setCurrentIndex(index)
            self.ending.blockSignals(False)
        self._update_direct_ui()

    def clear_display(self) -> None:
        self.model.clear()
        self._terminal_pending.clear()
        self.emulator.clear()
        self.terminal_view.reset_view()
        self._new_rows = 0
        self.newbar.setVisible(False)
        toast(self.window(), "已清空显示（日志与捕获未删除）", "info")

    def _scroll_to_bottom(self) -> None:
        self._auto_follow = True
        if self.view_mode == VIEW_TERMINAL:
            self.terminal_view.scroll_to_bottom()
        else:
            self._syncing_scroll = True
            try:
                self.table.scrollToBottom()
            finally:
                self._syncing_scroll = False
        self.newbar.setVisible(False)
        self._new_rows = 0

    # -- 窗口直接输入 -----------------------------------------------------
    def focus_input(self) -> None:
        if self.view_mode == VIEW_TERMINAL:
            self.terminal_view.setFocus(Qt.OtherFocusReason)
        else:
            self.table.setFocus(Qt.OtherFocusReason)

    def _update_direct_ui(self) -> None:
        t = theme.current()
        enabled = self.session.is_open and not self._auto_running
        self.table.set_direct_enabled(enabled)
        self.terminal_view.set_direct_enabled(enabled)
        self.ctrl_c_btn.setEnabled(enabled)
        if not enabled:
            self._cancel_special_key()
            self._stop_hold(announce=False)
        self.direct_bar.setStyleSheet(
            f"QFrame#DirectBar {{ background: {t.hex('surface.muted')}; border-top: 1px solid {t.hex('border')}; }}"
        )
        self.direct_prompt.setPixmap(icons.pixmap("keyboard", t.hex("accent" if enabled else "text.tertiary"), 14))
        if self._auto_running:
            self.direct_echo.setText("自动测试运行中，手动输入已暂停")
            self.direct_echo.setStyleSheet(f"color: {t.hex('warning')}; font-size: 12px;")
            self.direct_hint.setText("可在「自动化」页停止")
            return
        if not enabled:
            self.direct_echo.setText("连接后可直接在日志区键入发送")
            self.direct_echo.setStyleSheet(f"color: {t.hex('text.tertiary')}; font-size: 12px;")
            self.direct_hint.setText("")
            return
        ending = LINE_ENDING_LABELS.get(self.session.config.line_ending or "cr", "CR")
        encoding = (self.session.config.encoding or "utf-8").upper()
        self.direct_echo.setText(f"终端键入 · 按键即发送 · {encoding} · Enter 行尾 {ending}")
        self.direct_echo.setStyleSheet(f"color: {t.hex('text.secondary')}; font-size: 12px;")
        self.direct_hint.setText("方向键/Tab/F1-F12 发送终端序列 · Ctrl+C 中断 · ESC/空格长按 Boot")

    def _direct_control(self, code: int) -> None:
        if not self.session.is_open:
            return
        if not self._send_direct_bytes(bytes([code])):
            return
        self._update_direct_ui()
        if code == 0x03:
            self.direct_hint.setText("已发送 Ctrl+C（0x03）")
        elif code == 0x04:
            self.direct_hint.setText("已发送 Ctrl+D（0x04）")

    def _direct_typed(self, text: str) -> None:
        if not self.session.is_open or not text:
            return
        data = self._encode_direct(text)
        if data:
            self._send_direct_bytes(data)

    def _direct_alt_text(self, text: str) -> None:
        if not self.session.is_open or not text:
            return
        data = self._encode_direct(text)
        if data:
            self._send_direct_bytes(b"\x1b" + data)

    def _direct_bytes(self, data: bytes) -> None:
        if not self.session.is_open or not data:
            return
        self._send_direct_bytes(data)

    def _direct_enter(self) -> None:
        if not self.session.is_open:
            return
        ending = LINE_ENDINGS.get(self.session.config.line_ending or "cr", b"\r")
        if ending:
            self._send_direct_bytes(ending)

    def _encode_direct(self, text: str) -> bytes | None:
        enc = self.session.config.encoding or "utf-8"
        try:
            return text.encode(enc)
        except (UnicodeEncodeError, LookupError):
            toast(self.window(), f"当前编码 {enc} 无法表示输入内容", "danger")
            return None

    def _send_direct_bytes(self, data: bytes) -> bool:
        try:
            self.session.send_bytes(data, wait=False)
            return True
        except Exception as exc:
            toast(self.window(), f"发送失败：{exc}", "danger")
            return False

    # -- 长按按键（Boot 模式） --------------------------------------------
    def _special_key_pressed(self, key: int) -> None:
        if not self.session.is_open or self._auto_running or self._special_key is not None:
            return
        data = b"\x1b" if key == Qt.Key_Escape else b"\x20"
        if not self._send_direct_bytes(data):
            return
        self._special_key = key
        self._hold_arm_timer.start()

    def _arm_hold(self) -> None:
        if self._special_key == Qt.Key_Escape:
            self._start_hold(b"\x1b", "ESC")
        elif self._special_key == Qt.Key_Space:
            self._start_hold(b"\x20", "空格")

    def _special_key_released(self, key: int) -> None:
        if key != self._special_key:
            return
        self._hold_arm_timer.stop()
        if self._hold_label:
            self._stop_hold(announce=True)
        self._special_key = None

    def _cancel_special_key(self) -> None:
        self._hold_arm_timer.stop()
        if self._hold_label:
            self._stop_hold(announce=True)
        self._special_key = None

    def _start_hold(self, data: bytes, label: str) -> None:
        if not self.session.is_open:
            self._stop_hold(announce=False)
            return
        self._stop_hold(announce=False)
        self._hold_data = data
        self._hold_label = label
        self._hold_timer.start()
        self._send_hold_key()
        self.hold_bar.set_text(f"正在长按 {label} · 每 {HOLD_KEY_INTERVAL_MS} ms 发送一次；松开按键停止")
        self.hold_bar.setVisible(True)
        try:
            self.session.add_notice(f"开始长按 {label}（每 {HOLD_KEY_INTERVAL_MS} ms 发送一次）")
        except Exception:
            pass

    def _stop_hold(self, announce: bool = True) -> None:
        was = self._hold_label
        self._hold_timer.stop()
        self._hold_data = b""
        self._hold_label = ""
        self.hold_bar.setVisible(False)
        if announce and was and self.session.is_open:
            try:
                self.session.add_notice(f"停止长按 {was}")
            except Exception:
                pass

    def _send_hold_key(self) -> None:
        if not self._hold_data or not self.session.is_open:
            self._stop_hold(announce=False)
            return
        try:
            # 静默发送：计入 TX 计数与设备数据，但不逐条写入日志/捕获，避免刷屏
            self.session.send_bytes(self._hold_data, wait=False, record=False)
        except Exception:
            self._stop_hold(announce=True)

    # -- 发送 -------------------------------------------------------------
    def send_payload(self, mode: str, text: str, ending: str | None = None) -> None:
        try:
            if mode == "hex":
                data = parse_hex(text)
            else:
                data = build_payload("text", text, self.session.config.encoding, ending or self.ending.currentData() or "cr")
            self.session.send_bytes(data, wait=False)
        except ValueError as exc:
            toast(self.window(), str(exc), "danger")
        except Exception as exc:
            toast(self.window(), f"发送失败：{exc}", "danger")

    def _command_busy(self) -> bool:
        return bool(
            (self._cmd_worker is not None and self._cmd_worker.isRunning())
            or (self._file_sender is not None and self._file_sender.isRunning())
        )

    def _send_command(self, cmd: CommandSpec) -> None:
        from .command_drawer import ConfirmDestructiveDialog, apply_command

        if self._auto_running:
            toast(self.window(), "自动测试运行中，请先到「自动化」页停止后再手动发送", "info")
            return
        if self._command_busy():
            toast(self.window(), "上一条指令仍在等待响应，请稍候", "info")
            return
        if cmd.risk_level == "destructive":
            if not ConfirmDestructiveDialog.confirm(self.window(), cmd, self.session.device):
                return
        try:
            cmd2 = apply_command(cmd)
        except Exception as exc:
            toast(self.window(), f"指令执行失败：{exc}", "danger")
            return
        worker = CommandSendWorker(self.session, cmd2, RiskLimits.limiter_for(self.session.device), self)
        worker.result_ready.connect(self._on_command_result)
        worker.finished.connect(self._on_command_worker_finished)
        self._cmd_worker = worker
        toast(self.window(), f"正在执行指令 '{cmd.name}'…", "info")
        worker.start()

    def _on_command_result(self, cmd: CommandSpec, result: CommandResult) -> None:
        # 指令完成时立即拉取并刷新日志，避免二进制响应等空闲缓冲而延迟显示
        self._poll(force_flush=True)
        received = result.received
        rx_hex = format_hex(received)
        rx_show = rx_hex if len(rx_hex) <= 96 else rx_hex[:96] + "…"
        if result.ok:
            parts: list[str] = []
            if result.outcome and result.outcome.detail:
                parts.append(result.outcome.detail)
            if rx_show:
                parts.append("RX " + rx_show)
            toast(self.window(), f"指令 '{cmd.name}' 成功" + (f" · {' · '.join(parts)}" if parts else ""), "success")
        else:
            message = result.error.message if result.error else "未命中"
            if rx_show:
                message += f" · RX {rx_show}"
            toast(self.window(), f"指令 '{cmd.name}' 失败：{message}", "danger")

    def _on_command_worker_finished(self) -> None:
        worker = self.sender()
        if worker is self._cmd_worker:
            self._cmd_worker = None
        if isinstance(worker, CommandSendWorker):
            worker.deleteLater()

    def _send_file(self, path: str) -> None:
        if self._auto_running:
            toast(self.window(), "自动测试运行中，请先停止后再发送文件", "info")
            return
        if self._file_sender and self._file_sender.isRunning():
            return
        sender = FileSender(self.session, path, self.composer.chunk_spin.value(), 0, self)
        sender.progress.connect(self._on_file_progress)
        sender.finished_ok.connect(self._on_file_done)
        self._file_sender = sender
        self.file_progress.setVisible(True)
        self.file_progress.setValue(0)
        self.composer.send_btn.setEnabled(False)
        self.composer.hint.setText("文件发送中…")
        sender.start()

    def _on_file_progress(self, sent: int, total: int) -> None:
        self.file_progress.setMaximum(max(1, total))
        self.file_progress.setValue(sent)

    def _on_file_done(self, ok: bool, message: str) -> None:
        self.file_progress.setVisible(False)
        self.composer.send_btn.setEnabled(self.session.is_open)
        self.composer.hint.setText("" if self.session.is_open else "先连接端口")
        toast(self.window(), message, "success" if ok else "danger")

    def cancel_file_send(self) -> None:
        if self._file_sender and self._file_sender.isRunning():
            self._file_sender.cancel()

    def load_command(self, cmd: CommandSpec) -> None:
        mode = "hex" if cmd.payload_type == "hex" else "text"
        self.composer.mode.select(mode, emit=False)
        self.composer._set_mode(mode)
        self.composer.editor.setPlainText(cmd.payload)
        idx = self.composer.ending.findData(cmd.line_ending)
        if idx >= 0:
            self.composer.ending.blockSignals(True)
            self.composer.ending.setCurrentIndex(idx)
            self.composer.ending.blockSignals(False)
        self.composer.editor.setFocus()

    # -- 状态栏 -----------------------------------------------------------
    def _emit_stats(self) -> None:
        stats = self.session.stats()
        stats["device"] = self.session.device
        stats["baud"] = self.session.config.baud
        stats["data_bits"] = self.session.config.data_bits
        stats["parity"] = self.session.config.parity
        stats["stop_bits"] = self.session.config.stop_bits
        if self._record_started:
            stats["record_seconds"] = int(time.monotonic() - self._record_started)
        self.stats_changed.emit(stats)

    def refresh_theme(self) -> None:
        t = theme.current()
        self.filter_btn.setIcon(icons.icon("filter", t.hex("text.secondary"), 15))
        self.pause_btn.setIcon(icons.icon("pause", t.hex("text.secondary"), 15))
        self.record_btn.setIcon(icons.icon("record", t.hex("danger") if self.session.capturing else t.hex("text.secondary"), 13))
        self.composer.refresh_theme()
        self.terminal_view.refresh_theme()
        self._update_direct_ui()

    def apply_settings(self, font_size: int | None = None, max_rows: int | None = None, soft_wrap: bool | None = None) -> None:
        if font_size:
            size = int(font_size)
            self.model._mono = theme.mono_font(size)
            self.table.setFont(theme.mono_font(size))
            self.composer.editor.setFont(theme.mono_font(size))
            self.terminal_view.set_font_size(size)
        if max_rows:
            self.model.set_max_rows(int(max_rows))
        if soft_wrap is not None:
            wrap = bool(soft_wrap)
            self.table.setWordWrap(wrap)
            vh = self.table.verticalHeader()
            if wrap:
                vh.setSectionResizeMode(QHeaderView.ResizeToContents)
            else:
                vh.setSectionResizeMode(QHeaderView.Fixed)
                vh.setDefaultSectionSize(30)
            self.table.setTextElideMode(Qt.ElideNone if wrap else Qt.ElideRight)

    def shutdown(self) -> None:
        try:
            self.session.remove_state_listener(self._on_state)
        except Exception:
            pass
        try:
            self.session.remove_data_listener(self._on_session_data)
        except Exception:
            pass
        self._hold_arm_timer.stop()
        self._flush_timer.stop()
        self._encoding_timer.stop()
        self._terminal_pending.clear()
        self._special_key = None
        self._stop_hold(announce=False)
        cmd_worker = self._cmd_worker
        if cmd_worker is not None and cmd_worker.isRunning():
            cmd_worker.cancel.set()
            if not cmd_worker.wait(3000):
                cmd_worker.setParent(None)
                cmd_worker.finished.connect(cmd_worker.deleteLater)
                cmd_worker = None
        self._cmd_worker = None
        if cmd_worker is not None:
            cmd_worker.deleteLater()
        self._refresh_timer.stop()
        self._stats_timer.stop()
        self.cancel_file_send()
        if self._file_sender and self._file_sender.isRunning():
            self._file_sender.wait(1200)
        if self.session.capturing:
            self.session.stop_capture()
