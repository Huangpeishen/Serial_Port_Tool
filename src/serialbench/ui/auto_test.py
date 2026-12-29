from __future__ import annotations

"""自动测试页面：按顺序执行指令库中的指令，并校验期望响应。"""

from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime
import json
from pathlib import Path
import re
import threading
import time

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtGui import QColor, QGuiApplication
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..core.command import CommandResult, CommandSpec, execute_command
from ..core.errors import ErrorCode, SerialBenchError
from ..core.payload import LINE_ENDING_LABELS, format_hex
from ..core.session import PortSession
from . import icons, theme
from .auto_test_report import AutoRunRecord, AutoRunStep, export_auto_run_csv
from .context import AppContext
from .widgets import Banner, Divider, toast

EXPECT_LABELS = {
    "contains": "包含",
    "equals": "相等",
    "regex": "正则",
    "hex": "HEX",
    "json_path": "JSON",
    "silence": "静默",
    "byte_count": "字节数",
}

TABLE_COL_NUM = 0
TABLE_COL_CHECK = 1
TABLE_COL_NAME = 2
TABLE_COL_GROUP = 3
TABLE_COL_PAYLOAD = 4
TABLE_COL_EXPECT = 5
TABLE_COL_STATUS = 6
TABLE_COL_ELAPSED = 7

KEY_STAGE_ORDER = {
    "name信息": 1,
    "name传输": 2,
    "内容信息": 3,
    "内容": 4,
    "MD5信息": 5,
    "MD5": 6,
    "MD5校验烧录": 7,
}
KEY_STAGE_RE = re.compile(
    r"^(?P<label>.+?)\s+(?P<stage>name信息|name传输|内容信息|MD5信息|MD5校验烧录|内容|MD5)(?:\s+(?P<index>\d+))?$"
)


@dataclass(frozen=True)
class AutoTestTarget:
    """自动化页可选择的目标端口（由主窗口从工作台终端同步）。"""

    device: str
    label: str
    session: PortSession | None
    is_open: bool
    busy_check: Callable[[], bool] | None = None


class AutoTestWorker(QThread):
    step_started = Signal(int, object)
    step_finished = Signal(int, object, object)
    step_skipped = Signal(int, object, str)
    all_finished = Signal(bool, str)

    def __init__(
        self,
        session: PortSession,
        items: list[tuple[int, CommandSpec]],
        delay_ms: int,
        stop_on_failure: bool,
        allow_destructive: bool,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.session = session
        self.items = items
        self.delay_ms = max(0, delay_ms)
        self.stop_on_failure = stop_on_failure
        self.allow_destructive = allow_destructive
        self.cancel = threading.Event()
        self.started_at: datetime | None = None
        self.finished_at: datetime | None = None
        self.total_elapsed_ms = 0

    def run(self) -> None:
        started = time.monotonic()
        self.started_at = datetime.now().astimezone()
        passed = failed = skipped = 0
        for pos, (row, cmd) in enumerate(self.items):
            if self.cancel.is_set():
                break
            if cmd.risk_level == "destructive" and not self.allow_destructive:
                skipped += 1
                self.step_skipped.emit(row, cmd, "已跳过：未允许高危指令")
                continue
            self.step_started.emit(row, cmd)
            try:
                result = execute_command(self.session, cmd, cancel=self.cancel)
            except SerialBenchError as exc:
                result = CommandResult(False, error=exc)
            except Exception as exc:  # pragma: no cover - 防御性兜底
                result = CommandResult(False, error=SerialBenchError(ErrorCode.INTERNAL_ERROR, str(exc)))
            self.step_finished.emit(row, cmd, result)
            if result.ok:
                passed += 1
            else:
                failed += 1
            if not result.ok and self.stop_on_failure:
                break
            if pos < len(self.items) - 1 and self.delay_ms:
                if self.cancel.wait(self.delay_ms / 1000.0):
                    break
        self.finished_at = datetime.now().astimezone()
        self.total_elapsed_ms = max(0, int(round((time.monotonic() - started) * 1000)))
        summary = f"通过 {passed} · 失败 {failed} · 跳过 {skipped}"
        if self.cancel.is_set():
            summary = "已停止 · " + summary
        self.all_finished.emit(self.cancel.is_set(), summary)


class AutoTestPage(QWidget):
    """独立「自动化」页面：指令队列、目标端口、运行控制、结果详情。"""

    running_changed = Signal(object, bool)  # PortSession, running
    open_workbench_requested = Signal()

    def __init__(self, context: AppContext, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("Page")
        self.context = context
        self._targets: list[AutoTestTarget] = []
        self._all_commands: list[CommandSpec] = []
        self._checked: set[str] = set()
        self._row_specs: list[CommandSpec] = []
        self._order: list[str] = []
        self._status: dict[str, tuple[str, int | None, str]] = {}
        self._results: dict[str, CommandResult] = {}
        self._worker: AutoTestWorker | None = None
        self._running = False
        self._run_session: PortSession | None = None
        self._failed_count = 0
        self._run_total = 0
        self._run_done = 0
        self._passed = 0
        self._failed = 0
        self._skipped = 0
        self._summary_prefix = ""
        self._run_record: AutoRunRecord | None = None
        self._run_steps_by_key: dict[str, AutoRunStep] = {}
        self._run_started_monotonic: float | None = None
        self._detail_payload_text = ""
        self._detail_rx_text = ""
        self._build()
        self.reload_commands()

    # -- 构建 -------------------------------------------------------------
    def _build(self) -> None:
        t = theme.current()
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        head = QWidget()
        hl = QHBoxLayout(head)
        hl.setContentsMargins(16, 12, 16, 10)
        hl.setSpacing(8)
        title = QLabel("自动测试")
        title.setObjectName("PageTitle")
        hl.addWidget(title)
        subtitle = QLabel("选择目标端口，按顺序执行指令库指令并校验期望响应")
        subtitle.setObjectName("Tiny")
        hl.addWidget(subtitle)
        hl.addStretch(1)
        self.refresh_btn = QPushButton("刷新指令库")
        self.refresh_btn.setProperty("kind", "ghost")
        self.refresh_btn.setIcon(icons.icon("refresh", t.hex("text.secondary"), 14))
        self.refresh_btn.setToolTip("从指令库重新载入指令（保留勾选与执行顺序）")
        self.refresh_btn.clicked.connect(self.reload_commands)
        hl.addWidget(self.refresh_btn)
        self.reset_btn = QPushButton("重置结果")
        self.reset_btn.setProperty("kind", "ghost")
        self.reset_btn.setToolTip("清空运行状态、耗时与详情，不清空勾选与顺序")
        self.reset_btn.clicked.connect(self.reset_results)
        hl.addWidget(self.reset_btn)
        self.export_btn = QPushButton("导出结果…")
        self.export_btn.setProperty("kind", "ghost")
        self.export_btn.setToolTip("导出本次完整运行记录为 Excel 可打开的 CSV（含逐条与整轮耗时）")
        self.export_btn.clicked.connect(self.export_results)
        hl.addWidget(self.export_btn)
        root.addWidget(head)
        root.addWidget(Divider())

        body = QWidget()
        lay = QVBoxLayout(body)
        lay.setContentsMargins(16, 12, 16, 12)
        lay.setSpacing(10)
        root.addWidget(body, 1)

        self.target_banner = Banner("", "info", "前往工作台")
        self.target_banner.action_clicked.connect(self.open_workbench_requested.emit)
        self.target_banner.setVisible(False)
        lay.addWidget(self.target_banner)

        controls = QFrame()
        controls.setObjectName("SoftCard")
        cl = QVBoxLayout(controls)
        cl.setContentsMargins(12, 8, 12, 8)
        cl.setSpacing(8)

        row1 = QHBoxLayout()
        row1.setSpacing(8)
        row1.addWidget(QLabel("目标端口"))
        self.target_combo = QComboBox()
        self.target_combo.setMinimumWidth(260)
        self.target_combo.setToolTip("选择要执行测试的已打开端口；默认跟随工作台当前终端")
        self.target_combo.currentIndexChanged.connect(self._on_target_changed)
        row1.addWidget(self.target_combo)
        row1.addSpacing(8)
        row1.addWidget(QLabel("分组"))
        self.group_combo = QComboBox()
        self.group_combo.setMinimumWidth(150)
        self.group_combo.setToolTip("按分组筛选可测试的指令")
        self.group_combo.currentIndexChanged.connect(self._rebuild_table)
        row1.addWidget(self.group_combo)
        row1.addSpacing(8)
        row1.addWidget(QLabel("搜索"))
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("指令名称、分组或载荷关键字")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.textChanged.connect(self._rebuild_table)
        row1.addWidget(self.search_edit, 1)
        cl.addLayout(row1)

        row2 = QHBoxLayout()
        row2.setSpacing(8)
        row2.addWidget(QLabel("间隔"))
        self.delay_spin = QSpinBox()
        self.delay_spin.setRange(0, 10000)
        self.delay_spin.setSingleStep(100)
        self.delay_spin.setValue(300)
        self.delay_spin.setSuffix(" ms")
        self.delay_spin.setFixedWidth(100)
        row2.addWidget(self.delay_spin)
        self.stop_on_failure = QCheckBox("失败即停")
        self.stop_on_failure.setChecked(True)
        row2.addWidget(self.stop_on_failure)
        self.allow_destructive = QCheckBox("允许高危")
        self.allow_destructive.setToolTip("高危指令默认不执行；勾选后仍会二次确认")
        row2.addWidget(self.allow_destructive)
        row2.addStretch(1)
        self.select_all_btn = QPushButton("全选当前")
        self.select_all_btn.setProperty("kind", "subtle")
        self.select_all_btn.setToolTip("勾选当前筛选条件下显示的全部指令")
        self.select_all_btn.clicked.connect(self._select_all)
        row2.addWidget(self.select_all_btn)
        self.clear_btn = QPushButton("清空选择")
        self.clear_btn.setProperty("kind", "subtle")
        self.clear_btn.clicked.connect(self._clear_selection)
        row2.addWidget(self.clear_btn)
        self.up_btn = QPushButton("上移")
        self.up_btn.setProperty("kind", "subtle")
        self.up_btn.setToolTip("将选中行上移，调整执行顺序")
        self.up_btn.clicked.connect(lambda: self._move_row(-1))
        row2.addWidget(self.up_btn)
        self.down_btn = QPushButton("下移")
        self.down_btn.setProperty("kind", "subtle")
        self.down_btn.setToolTip("将选中行下移，调整执行顺序")
        self.down_btn.clicked.connect(lambda: self._move_row(1))
        row2.addWidget(self.down_btn)
        cl.addLayout(row2)
        lay.addWidget(controls)

        self.table = QTableWidget(0, 8)
        self.table.setHorizontalHeaderLabels(["#", "选", "指令名称", "分组", "载荷", "期望响应", "状态", "耗时"])
        self.table.verticalHeader().setVisible(False)
        self.table.setShowGrid(False)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.setSelectionMode(QTableWidget.SingleSelection)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.verticalHeader().setDefaultSectionSize(30)
        self.table.horizontalHeader().setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self.table.horizontalHeader().setStretchLastSection(False)
        self.table.setColumnWidth(TABLE_COL_NUM, 38)
        self.table.setColumnWidth(TABLE_COL_CHECK, 34)
        self.table.setColumnWidth(TABLE_COL_NAME, 220)
        self.table.setColumnWidth(TABLE_COL_GROUP, 100)
        self.table.setColumnWidth(TABLE_COL_PAYLOAD, 260)
        self.table.setColumnWidth(TABLE_COL_EXPECT, 190)
        self.table.setColumnWidth(TABLE_COL_STATUS, 78)
        self.table.setColumnWidth(TABLE_COL_ELAPSED, 72)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(TABLE_COL_NAME, QHeaderView.Stretch)
        header.setSectionResizeMode(TABLE_COL_PAYLOAD, QHeaderView.Stretch)
        header.setSectionResizeMode(TABLE_COL_EXPECT, QHeaderView.Stretch)
        self.table.itemChanged.connect(self._on_item_changed)
        self.table.itemSelectionChanged.connect(self._update_detail)
        self.table.setMinimumHeight(180)
        lay.addWidget(self.table, 1)

        self.empty_label = QLabel("")
        self.empty_label.setObjectName("Muted")
        self.empty_label.setAlignment(Qt.AlignCenter)
        self.empty_label.setWordWrap(True)
        self.empty_label.setVisible(False)
        lay.addWidget(self.empty_label, 1)

        detail = QFrame()
        detail.setObjectName("SoftCard")
        dl = QVBoxLayout(detail)
        dl.setContentsMargins(12, 8, 12, 8)
        dl.setSpacing(4)
        dtop = QHBoxLayout()
        dtop.setSpacing(8)
        self.detail_title = QLabel("选中指令详情")
        self.detail_title.setObjectName("SectionTitle")
        dtop.addWidget(self.detail_title)
        self.detail_meta = QLabel("在表格中选择一条指令查看完整载荷、期望响应与执行结果")
        self.detail_meta.setObjectName("Tiny")
        dtop.addWidget(self.detail_meta, 1)
        self.copy_payload_btn = QPushButton("复制载荷")
        self.copy_payload_btn.setProperty("kind", "subtle")
        self.copy_payload_btn.setEnabled(False)
        self.copy_payload_btn.clicked.connect(self._copy_payload)
        dtop.addWidget(self.copy_payload_btn)
        self.copy_rx_btn = QPushButton("复制 RX")
        self.copy_rx_btn.setProperty("kind", "subtle")
        self.copy_rx_btn.setEnabled(False)
        self.copy_rx_btn.clicked.connect(self._copy_rx)
        dtop.addWidget(self.copy_rx_btn)
        dl.addLayout(dtop)
        self.detail_payload = QPlainTextEdit()
        self.detail_payload.setReadOnly(True)
        self.detail_payload.setFixedHeight(46)
        self.detail_payload.setLineWrapMode(QPlainTextEdit.NoWrap)
        self.detail_payload.setFont(theme.mono_font(11))
        self.detail_payload.setPlaceholderText("完整载荷")
        dl.addWidget(self.detail_payload)
        self.detail_result = QPlainTextEdit()
        self.detail_result.setReadOnly(True)
        self.detail_result.setFixedHeight(66)
        self.detail_result.setLineWrapMode(QPlainTextEdit.NoWrap)
        self.detail_result.setFont(theme.mono_font(11))
        self.detail_result.setPlaceholderText("期望响应与实际返回")
        dl.addWidget(self.detail_result)
        lay.addWidget(detail)

        footer = QHBoxLayout()
        footer.setSpacing(8)
        self.summary = QLabel("")
        self.summary.setObjectName("Tiny")
        footer.addWidget(self.summary, 1)
        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 1)
        self.progress_bar.setValue(0)
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setFixedHeight(8)
        self.progress_bar.setFixedWidth(220)
        footer.addWidget(self.progress_bar)
        self.stop_btn = QPushButton("停止")
        self.stop_btn.setProperty("kind", "danger")
        self.stop_btn.setEnabled(False)
        self.stop_btn.clicked.connect(lambda: self.stop_run())
        footer.addWidget(self.stop_btn)
        self.start_btn = QPushButton("开始测试")
        self.start_btn.setProperty("kind", "primary")
        self.start_btn.clicked.connect(self.start_run)
        footer.addWidget(self.start_btn)
        lay.addLayout(footer)

        self._update_idle_summary()
        self._sync_controls()
        self._update_detail()

    # -- 目标端口 ---------------------------------------------------------
    def update_targets(
        self, targets: list[AutoTestTarget], active_device: str = "", follow_active: bool = False
    ) -> None:
        """同步工作台已打开的终端列表；follow_active 时跟随工作台当前终端，否则保留现有选择。"""
        self._targets = list(targets)
        if self._running and self._run_session is not None:
            open_ids = {id(t.session) for t in self._targets if t.session is not None and t.is_open}
            if id(self._run_session) not in open_ids:
                self.stop_run(silent=True)
        current = self.target_combo.currentData()
        self.target_combo.blockSignals(True)
        self.target_combo.clear()
        for target in self._targets:
            self.target_combo.addItem(target.label, target.device)
        if self._running:
            desired = current
        elif follow_active and active_device:
            desired = active_device
        elif current and any(t.device == current for t in self._targets):
            desired = current
        elif active_device:
            desired = active_device
        else:
            desired = self._targets[0].device if self._targets else ""
        idx = self.target_combo.findData(desired)
        if idx < 0 and active_device:
            idx = self.target_combo.findData(active_device)
        if idx < 0:
            idx = 0 if self._targets else -1
        self.target_combo.setCurrentIndex(idx)
        self.target_combo.blockSignals(False)
        self._refresh_target_state()

    def on_shown(self) -> None:
        self._refresh_target_state()
        self._update_detail()

    def _current_target(self) -> AutoTestTarget | None:
        device = self.target_combo.currentData()
        for target in self._targets:
            if target.device == device:
                return target
        return None

    def _on_target_changed(self, *_args) -> None:
        self._refresh_target_state()

    def _refresh_target_state(self) -> None:
        target = self._current_target()
        target_open = bool(target is not None and target.is_open and target.session is not None)
        if target is None:
            if self._targets:
                self.target_banner.set_text("请选择一个目标端口。")
            else:
                self.target_banner.set_text("尚未打开端口：请先在工作台连接设备，自动化测试会通过该端口发送指令。")
            self.target_banner.setVisible(True)
        elif not target_open:
            self.target_banner.set_text(f"目标端口 {target.device} 未连接，请先在工作台重新连接。")
            self.target_banner.setVisible(True)
        else:
            self.target_banner.setVisible(False)
        self._sync_controls()

    # -- 数据 -------------------------------------------------------------
    def reload_commands(self) -> None:
        if self._running or (self._worker is not None and self._worker.isRunning()):
            return
        try:
            rows = self.context.db.list_commands()
        except Exception:
            rows = []
        self._all_commands = [CommandSpec.from_dict(d, d["id"]) for d in rows]
        valid = {self._key(cmd) for cmd in self._all_commands}
        self._checked &= valid
        existing = [key for key in self._order if key in valid]
        existing_set = set(existing)
        baseline = existing + [key for key in (self._key(cmd) for cmd in self._all_commands) if key not in existing_set]
        self._order = self._arrange_order(self._all_commands, baseline)
        self._refresh_groups()
        self._clear_result_state()
        self._rebuild_table()

    @staticmethod
    def _key_batch_id(cmd: CommandSpec) -> tuple[str, str, str] | None:
        proto = cmd.protocol or {}
        if proto.get("generator") != "key_file":
            return None
        key_type = str(proto.get("key_type") or proto.get("key_label") or "").strip()
        if not key_type:
            return None
        project = str(proto.get("project_id") or proto.get("protocol") or "").strip()
        return cmd.group, project, key_type

    @staticmethod
    def _key_stage_order(cmd: CommandSpec) -> tuple[int, int]:
        proto = cmd.protocol or {}
        if "stage_order" in proto:
            try:
                return int(proto.get("stage_order", 99)), int(proto.get("stage_index", -1))
            except (TypeError, ValueError):
                pass
        parsed = KEY_STAGE_RE.match(str(cmd.name).strip())
        if not parsed:
            return 99, -1
        rank = KEY_STAGE_ORDER.get(parsed.group("stage"), 99)
        index_text = parsed.group("index")
        return rank, int(index_text) if index_text is not None else -1

    def _arrange_order(self, commands: list[CommandSpec], baseline: list[str]) -> list[str]:
        """按 Key 协议阶段排序生成批次，同时保留普通指令/批次的相对顺序。"""
        cmd_by_key = {self._key(cmd): cmd for cmd in commands}
        base: list[str] = []
        seen: set[str] = set()
        for key in baseline:
            if key in cmd_by_key and key not in seen:
                base.append(key)
                seen.add(key)
        for cmd in commands:
            key = self._key(cmd)
            if key not in seen:
                base.append(key)
                seen.add(key)
        base_pos = {key: idx for idx, key in enumerate(base)}
        blocks: dict[tuple, list[str]] = {}
        block_order: list[tuple] = []
        for key in base:
            cmd = cmd_by_key[key]
            batch = self._key_batch_id(cmd)
            block = ("key",) + batch if batch is not None else ("cmd", key)
            if block not in blocks:
                blocks[block] = []
                block_order.append(block)
            blocks[block].append(key)
        result: list[str] = []
        for block in block_order:
            keys = blocks[block]
            if block[0] == "key":
                keys = sorted(keys, key=lambda k: (self._key_stage_order(cmd_by_key[k]), base_pos[k]))
            result.extend(keys)
        return result

    def _refresh_groups(self) -> None:
        current = self.group_combo.currentData() or ""
        counts: dict[str, int] = {}
        for cmd in self._all_commands:
            counts[cmd.group] = counts.get(cmd.group, 0) + 1
        self.group_combo.blockSignals(True)
        self.group_combo.clear()
        self.group_combo.addItem(f"全部分组 ({len(self._all_commands)})", "")
        for group in sorted(counts):
            self.group_combo.addItem(f"{group} ({counts[group]})", group)
        idx = self.group_combo.findData(current)
        self.group_combo.setCurrentIndex(max(0, idx))
        self.group_combo.blockSignals(False)

    @staticmethod
    def _key(cmd: CommandSpec) -> str:
        return cmd.id or f"{cmd.group}/{cmd.name}"

    def _visible_commands(self) -> list[CommandSpec]:
        group = self.group_combo.currentData() or ""
        query = self.search_edit.text().strip().casefold()
        cmds = [cmd for cmd in self._all_commands if not group or cmd.group == group]
        if query:
            cmds = [
                cmd
                for cmd in cmds
                if query in cmd.name.casefold()
                or query in cmd.group.casefold()
                or query in str(cmd.payload).casefold()
            ]
        order_index = {key: i for i, key in enumerate(self._order)}
        cmds.sort(key=lambda cmd: order_index.get(self._key(cmd), 10**9))
        return cmds

    def _rebuild_table(self, *_args) -> None:
        cmds = self._visible_commands()
        self._row_specs = cmds
        self.table.blockSignals(True)
        self.table.setRowCount(0)
        for row, cmd in enumerate(cmds):
            key = self._key(cmd)
            self.table.insertRow(row)
            num = QTableWidgetItem(str(row + 1))
            num.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
            self.table.setItem(row, TABLE_COL_NUM, num)
            check = QTableWidgetItem()
            check.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable | Qt.ItemIsUserCheckable)
            check.setCheckState(Qt.Checked if key in self._checked else Qt.Unchecked)
            check.setData(Qt.UserRole, key)
            self.table.setItem(row, TABLE_COL_CHECK, check)
            name = QTableWidgetItem(cmd.name)
            name.setToolTip(f"{cmd.payload_type.upper()} · {cmd.payload}\n行尾 {cmd.line_ending}")
            self.table.setItem(row, TABLE_COL_NAME, name)
            self.table.setItem(row, TABLE_COL_GROUP, QTableWidgetItem(cmd.group))
            payload_preview = " ".join(str(cmd.payload).split())
            payload_item = QTableWidgetItem(f"{cmd.payload_type.upper()} · {payload_preview}"[:120])
            payload_item.setToolTip(str(cmd.payload))
            self.table.setItem(row, TABLE_COL_PAYLOAD, payload_item)
            expect = QTableWidgetItem(self._expect_text(cmd))
            expect.setToolTip(self._expect_full_text(cmd))
            self.table.setItem(row, TABLE_COL_EXPECT, expect)
            status_text, elapsed_ms, tip = self._status.get(key, ("—", None, ""))
            status = QTableWidgetItem(status_text)
            status.setToolTip(tip)
            self.table.setItem(row, TABLE_COL_STATUS, status)
            self._color_status(status, status_text)
            self.table.setItem(
                row,
                TABLE_COL_ELAPSED,
                QTableWidgetItem(f"{elapsed_ms} ms" if elapsed_ms is not None else ""),
            )
        self.table.blockSignals(False)

        if not self._all_commands:
            self.empty_label.setText("指令库为空，请先在工作台左侧「指令库」创建指令，再回到自动化页测试。")
            self.empty_label.setVisible(True)
            self.table.setVisible(False)
        elif not cmds:
            self.empty_label.setText("当前筛选条件下没有可测试的指令。")
            self.empty_label.setVisible(True)
            self.table.setVisible(False)
        else:
            self.empty_label.setVisible(False)
            self.table.setVisible(True)
        self._sync_controls()
        self._update_detail()

    def _expect_text(self, cmd: CommandSpec) -> str:
        expect = cmd.expect or {}
        if not expect:
            return "—"
        for key, label in EXPECT_LABELS.items():
            if key not in expect:
                continue
            value = expect[key]
            if isinstance(value, dict):
                value = (
                    value.get("pattern")
                    or value.get("text")
                    or value.get("path")
                    or value.get("duration_ms")
                    or value.get("value")
                    or ""
                )
            return f"{label} {value}"[:80]
        return "已配置"

    @staticmethod
    def _expect_full_text(cmd: CommandSpec) -> str:
        if not cmd.expect:
            return "未配置期望响应"
        try:
            return json.dumps(cmd.expect, ensure_ascii=False)
        except Exception:
            return str(cmd.expect)

    def _on_item_changed(self, item: QTableWidgetItem) -> None:
        if item.column() != TABLE_COL_CHECK:
            return
        key = item.data(Qt.UserRole)
        if not key:
            return
        if item.checkState() == Qt.Checked:
            self._checked.add(key)
        else:
            self._checked.discard(key)
        if not self._running and self._run_total == 0:
            self._update_idle_summary()
        self._sync_controls()

    def _select_all(self) -> None:
        self.table.blockSignals(True)
        for row in range(self.table.rowCount()):
            item = self.table.item(row, TABLE_COL_CHECK)
            item.setCheckState(Qt.Checked)
            self._checked.add(item.data(Qt.UserRole))
        self.table.blockSignals(False)
        if not self._running and self._run_total == 0:
            self._update_idle_summary()
        self._sync_controls()

    def _clear_selection(self) -> None:
        self._checked.clear()
        self.table.blockSignals(True)
        for row in range(self.table.rowCount()):
            self.table.item(row, TABLE_COL_CHECK).setCheckState(Qt.Unchecked)
        self.table.blockSignals(False)
        if not self._running and self._run_total == 0:
            self._update_idle_summary()
        self._sync_controls()

    def _move_row(self, delta: int) -> None:
        row = self.table.currentRow()
        target = row + delta
        if row < 0 or not (0 <= target < len(self._row_specs)):
            return
        key_a = self._key(self._row_specs[row])
        key_b = self._key(self._row_specs[target])
        try:
            ia = self._order.index(key_a)
            ib = self._order.index(key_b)
        except ValueError:
            return
        self._order[ia], self._order[ib] = self._order[ib], self._order[ia]
        self._rebuild_table()
        for r, cmd in enumerate(self._row_specs):
            if self._key(cmd) == key_a:
                self.table.selectRow(r)
                break

    # -- 详情 -------------------------------------------------------------
    def _selected_row(self) -> int:
        rows = self.table.selectionModel().selectedRows()
        return rows[0].row() if rows else -1

    def _update_detail(self) -> None:
        row = self._selected_row()
        if row < 0 or row >= len(self._row_specs):
            self._detail_payload_text = ""
            self._detail_rx_text = ""
            self.detail_title.setText("选中指令详情")
            self.detail_meta.setText("在表格中选择一条指令查看完整载荷、期望响应与执行结果")
            self.detail_payload.clear()
            self.detail_result.clear()
            self.copy_payload_btn.setEnabled(False)
            self.copy_rx_btn.setEnabled(False)
            return
        cmd = self._row_specs[row]
        key = self._key(cmd)
        status_text, elapsed_ms, _tip = self._status.get(key, ("—", None, ""))
        result = self._results.get(key)
        ending = LINE_ENDING_LABELS.get(cmd.line_ending, cmd.line_ending)
        self.detail_title.setText(cmd.name)
        self.detail_meta.setText(f"{cmd.group} · {cmd.payload_type.upper()} · 行尾 {ending} · 状态 {status_text}")
        self._detail_payload_text = str(cmd.payload)
        self.detail_payload.setPlainText(self._detail_payload_text)

        lines = [f"期望响应：{self._expect_full_text(cmd)}"]
        if result is not None:
            verdict = "通过" if result.ok else "失败"
            lines.append(f"执行结果：{verdict} · {result.elapsed_ms} ms")
            if result.error is not None:
                lines.append(f"错误：{result.error.message}")
            if result.ok and not cmd.expect:
                lines.append("已发送（未配置期望响应，未做内容校验）")
            rx_hex = format_hex(result.received) if result.received else ""
            self._detail_rx_text = rx_hex
            lines.append(f"实际 RX：{rx_hex or '（无）'}")
        elif status_text in ("通过", "失败"):
            lines.append(f"执行结果：{status_text}" + (f" · {elapsed_ms} ms" if elapsed_ms is not None else ""))
            self._detail_rx_text = ""
            lines.append("实际 RX：（无）")
        else:
            self._detail_rx_text = ""
            lines.append("执行结果：尚未运行")
            lines.append("实际 RX：—")
        self.detail_result.setPlainText("\n".join(lines))
        self.copy_payload_btn.setEnabled(bool(self._detail_payload_text))
        self.copy_rx_btn.setEnabled(bool(self._detail_rx_text))

    def _copy_payload(self) -> None:
        if not self._detail_payload_text:
            return
        clipboard = QGuiApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(self._detail_payload_text)
        toast(self.window(), "已复制指令载荷", "success")

    def _copy_rx(self) -> None:
        if not self._detail_rx_text:
            return
        clipboard = QGuiApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(self._detail_rx_text)
        toast(self.window(), "已复制实际 RX", "success")

    # -- 运行 -------------------------------------------------------------
    def is_running(self) -> bool:
        return self._running

    def _sync_controls(self) -> None:
        if not hasattr(self, "start_btn"):
            return
        target = self._current_target()
        target_open = bool(target is not None and target.is_open and target.session is not None)
        worker_busy = self._worker is not None and self._worker.isRunning()
        self.start_btn.setEnabled(
            not self._running and not worker_busy and target_open and bool(self._all_commands)
        )
        self.stop_btn.setEnabled(self._running)
        self.export_btn.setEnabled(
            self._run_record is not None
            and self._run_record.finished_at is not None
            and not self._running
            and not worker_busy
        )
        has_rows = bool(self._row_specs) and not self._running
        self.select_all_btn.setEnabled(has_rows)
        self.up_btn.setEnabled(has_rows)
        self.down_btn.setEnabled(has_rows)
        self.clear_btn.setEnabled(bool(self._checked) and not self._running)
        self.target_combo.setEnabled(bool(self._targets) and not self._running)

    def start_run(self) -> None:
        if self._running:
            return
        if self._worker is not None and self._worker.isRunning():
            toast(self.window(), "上一条测试正在收尾，请稍候", "info")
            return
        target = self._current_target()
        if target is None or target.session is None:
            toast(self.window(), "请先在「工作台」连接端口", "info")
            return
        if not target.is_open or not target.session.is_open:
            toast(self.window(), f"目标端口 {target.device} 未连接，请先在工作台连接", "info")
            return
        if target.busy_check is not None and target.busy_check():
            toast(self.window(), "上一条指令仍在等待响应，请稍候", "info")
            return
        selected: list[tuple[int, CommandSpec]] = []
        for row in range(self.table.rowCount()):
            item = self.table.item(row, TABLE_COL_CHECK)
            if item and item.checkState() == Qt.Checked:
                selected.append((row, self._row_specs[row]))
        if not selected:
            toast(self.window(), "请先勾选要测试的指令", "info")
            return
        dangerous = [cmd for _row, cmd in selected if cmd.risk_level == "destructive"]
        if dangerous and not self.allow_destructive.isChecked():
            toast(self.window(), "选中指令包含高危指令，请先勾选「允许高危」", "warning")
            return
        if dangerous:
            names = "、".join(cmd.name for cmd in dangerous)
            ret = QMessageBox.question(
                self,
                "确认执行高危指令",
                f"本次将执行 {len(dangerous)} 条高危指令：\n{names}\n\n请确认目标设备与风险。是否继续？",
            )
            if ret != QMessageBox.Yes:
                return

        cfg = target.session.config
        steps = [
            AutoRunStep(index=pos + 1, command=deepcopy(cmd))
            for pos, (_row, cmd) in enumerate(selected)
        ]
        self._run_record = AutoRunRecord(
            device=target.device,
            target_label=target.label,
            target_params={
                "baud": cfg.baud,
                "data_bits": cfg.data_bits,
                "parity": cfg.parity,
                "stop_bits": cfg.stop_bits,
                "flow": cfg.flow,
                "encoding": cfg.encoding,
                "framing": cfg.framing,
            },
            delay_ms=self.delay_spin.value(),
            stop_on_failure=self.stop_on_failure.isChecked(),
            started_at=datetime.now().astimezone(),
            steps=steps,
        )
        self._run_steps_by_key = {self._key(step.command): step for step in steps}
        self._run_started_monotonic = time.monotonic()
        self._results.clear()
        self._status.clear()
        for row in range(self.table.rowCount()):
            item = self.table.item(row, TABLE_COL_CHECK)
            checked = bool(item and item.checkState() == Qt.Checked)
            self._set_status(row, "待运行" if checked else "—", None, "")
        self._failed_count = 0
        self._run_total = len(selected)
        self._run_done = 0
        self._passed = self._failed = self._skipped = 0
        self._summary_prefix = "正在测试 · "
        self._run_session = target.session
        self.progress_bar.setRange(0, max(1, self._run_total))
        self.progress_bar.setValue(0)
        self._update_run_summary()
        self._set_running(True)
        worker = AutoTestWorker(
            target.session,
            selected,
            self.delay_spin.value(),
            self.stop_on_failure.isChecked(),
            self.allow_destructive.isChecked(),
            self,
        )
        worker.step_started.connect(self._on_step_started)
        worker.step_finished.connect(self._on_step_finished)
        worker.step_skipped.connect(self._on_step_skipped)
        worker.all_finished.connect(self._on_all_finished)
        worker.finished.connect(self._on_thread_finished)
        self._worker = worker
        worker.start()
        self._update_detail()

    def stop_run(self, silent: bool = False) -> None:
        if not self._running or not self._worker:
            return
        self._worker.cancel.set()
        self.stop_btn.setEnabled(False)
        self.summary.setText("正在停止…")
        if not silent:
            toast(self.window(), "正在停止自动测试…", "info")

    def handle_session_closing(self, session: PortSession) -> None:
        """目标端口标签关闭前取消对应测试，避免 Worker 使用已释放会话。"""
        if self._run_session is not session:
            return
        worker = self._worker
        if worker is not None:
            worker.cancel.set()
            if worker.isRunning() and not worker.wait(2000):
                worker.setParent(None)
                worker.finished.connect(worker.deleteLater)
                self._worker = None
        if self._running:
            self._set_running(False)

    def _set_running(self, value: bool) -> None:
        if self._running == value:
            return
        self._running = value
        for widget in (
            self.target_combo,
            self.group_combo,
            self.search_edit,
            self.select_all_btn,
            self.clear_btn,
            self.up_btn,
            self.down_btn,
            self.refresh_btn,
            self.reset_btn,
            self.delay_spin,
            self.stop_on_failure,
            self.allow_destructive,
            self.table,
        ):
            widget.setEnabled(not value)
        self._sync_controls()
        session = self._run_session
        if session is not None:
            self.running_changed.emit(session, value)
        if not value:
            self._run_session = None

    def _update_idle_summary(self) -> None:
        self.summary.setText(f"已选 {len(self._checked)} 条 · 指令库 {len(self._all_commands)} 条")

    def _update_run_summary(self) -> None:
        if self._run_total <= 0:
            self._update_idle_summary()
            return
        record = self._run_record
        not_run = record.not_run_count if record is not None else 0
        text = (
            f"{self._summary_prefix}通过 {self._passed} · 失败 {self._failed} · 跳过 {self._skipped}"
            f" · 未运行 {not_run} · 共 {self._run_total} 条"
        )
        if record is not None and record.finished_at is not None:
            text += f" · 指令 {record.command_elapsed_ms} ms · 总耗时 {record.total_elapsed_ms / 1000:.2f} s"
        self.summary.setText(text)

    def _clear_result_state(self) -> None:
        self._status.clear()
        self._results.clear()
        self._failed_count = 0
        self._run_total = 0
        self._run_done = 0
        self._passed = self._failed = self._skipped = 0
        self._summary_prefix = ""
        self._run_record = None
        self._run_steps_by_key = {}
        self._run_started_monotonic = None
        self.progress_bar.setRange(0, 1)
        self.progress_bar.setValue(0)
        if hasattr(self, "summary"):
            self._update_idle_summary()
        if hasattr(self, "export_btn"):
            self._sync_controls()

    def reset_results(self) -> None:
        if self._running:
            return
        self._clear_result_state()
        for row in range(self.table.rowCount()):
            self._set_status(row, "—", None, "")
        self._update_idle_summary()
        self._update_detail()

    def export_results_to(self, path: str | Path) -> None:
        record = self._run_record
        if record is None or record.finished_at is None:
            raise ValueError("尚无已完成的自动测试结果")
        export_auto_run_csv(record, path)

    def export_results(self) -> None:
        record = self._run_record
        if record is None or record.finished_at is None or self._running:
            toast(self.window(), "请先完成一轮自动测试", "info")
            return
        default_name = f"auto_test_{record.started_at.strftime('%Y%m%d_%H%M%S')}.csv"
        path, _ = QFileDialog.getSaveFileName(self, "导出自动测试结果", default_name, "CSV (*.csv)")
        if not path:
            return
        try:
            self.export_results_to(path)
        except (OSError, ValueError) as exc:
            toast(self.window(), f"导出失败：{exc}", "danger")
            return
        toast(self.window(), f"已导出 {len(record.steps)} 条运行记录", "success")

    def _on_step_started(self, row: int, cmd: CommandSpec) -> None:
        step = self._run_steps_by_key.get(self._key(cmd))
        if step is not None:
            step.status = "运行中…"
        self._set_status(row, "运行中…", None, "")
        item = self.table.item(row, TABLE_COL_NAME)
        if item:
            self.table.scrollToItem(item)
        self._update_detail()

    def _on_step_finished(self, row: int, cmd: CommandSpec, result: CommandResult) -> None:
        key = self._key(cmd)
        self._results[key] = result
        step = self._run_steps_by_key.get(key)
        if step is not None:
            step.result = result
            step.status = "通过" if result.ok else "失败"
        if result.ok:
            self._passed += 1
            tip = result.outcome.detail if result.outcome else ""
            if not cmd.expect:
                tip = "已发送（未配置期望响应，未做内容校验）"
            if result.received:
                tip = (tip + "\n" if tip else "") + "RX " + format_hex(result.received)
            self._set_status(row, "通过", result.elapsed_ms, tip)
        else:
            self._failed += 1
            self._failed_count += 1
            tip = result.error.message if result.error else "未命中"
            received = result.outcome.received if result.outcome else b""
            if received:
                tip += "\nRX " + format_hex(received)
            self._set_status(row, "失败", result.elapsed_ms, tip)
        self._run_done += 1
        self.progress_bar.setValue(min(self._run_done, self.progress_bar.maximum()))
        self._update_run_summary()
        self._update_detail()

    def _on_step_skipped(self, row: int, cmd: CommandSpec, reason: str) -> None:
        step = self._run_steps_by_key.get(self._key(cmd))
        if step is not None:
            step.status = "跳过"
            step.note = reason
        self._set_status(row, "跳过", None, reason)
        self._skipped += 1
        self._run_done += 1
        self.progress_bar.setValue(min(self._run_done, self.progress_bar.maximum()))
        self._update_run_summary()
        self._update_detail()

    def _on_all_finished(self, stopped: bool, summary: str) -> None:
        for row in range(self.table.rowCount()):
            item = self.table.item(row, TABLE_COL_STATUS)
            if item and item.text() in ("待运行", "运行中…"):
                self._set_status(row, "未运行", None, "测试已停止或提前结束")
        record = self._run_record
        if record is not None:
            for step in record.steps:
                if step.status in ("待运行", "运行中…"):
                    step.status = "未运行"
                    if not step.note:
                        step.note = "测试已停止或提前结束"
            worker = self._worker
            if worker is not None and worker.started_at is not None:
                record.started_at = worker.started_at
            record.finished_at = (
                worker.finished_at
                if worker is not None and worker.finished_at is not None
                else datetime.now().astimezone()
            )
            if worker is not None:
                record.total_elapsed_ms = worker.total_elapsed_ms
            elif self._run_started_monotonic is not None:
                record.total_elapsed_ms = max(0, int(round((time.monotonic() - self._run_started_monotonic) * 1000)))
            record.stopped = stopped
        self._summary_prefix = "已停止 · " if stopped else ""
        self._update_run_summary()
        self._set_running(False)
        self._update_detail()
        tone = "danger" if self._failed_count else ("info" if stopped else "success")
        toast(self.window(), f"自动测试完成：{summary}", tone)

    def _on_thread_finished(self) -> None:
        sender = self.sender()
        worker = sender if isinstance(sender, AutoTestWorker) else self._worker
        if worker is not self._worker:
            if isinstance(worker, AutoTestWorker):
                worker.deleteLater()
            return
        self._worker = None
        if self._running:
            # all_finished 通常先到；兜底避免界面卡在运行态
            self.summary.setText("已结束")
            self._set_running(False)
        self._sync_controls()
        if worker is not None:
            worker.deleteLater()

    def _set_status(self, row: int, text: str, elapsed_ms: int | None, tip: str) -> None:
        if 0 <= row < len(self._row_specs):
            key = self._key(self._row_specs[row])
            self._status[key] = (text, elapsed_ms, tip)
        status = self.table.item(row, TABLE_COL_STATUS)
        if status is None:
            return
        status.setText(text)
        status.setToolTip(tip)
        self._color_status(status, text)
        elapsed = self.table.item(row, TABLE_COL_ELAPSED)
        if elapsed is not None:
            elapsed.setText(f"{elapsed_ms} ms" if elapsed_ms is not None else "")

    def _color_status(self, item: QTableWidgetItem, text: str) -> None:
        t = theme.current()
        color = {
            "通过": t.hex("success"),
            "失败": t.hex("danger"),
            "运行中…": t.hex("warning"),
            "跳过": t.hex("text.tertiary"),
            "未运行": t.hex("text.tertiary"),
            "待运行": t.hex("text.secondary"),
        }.get(text, t.hex("text.tertiary"))
        item.setForeground(QColor(color))

    # -- 生命周期 ---------------------------------------------------------
    def refresh_theme(self) -> None:
        t = theme.current()
        self.refresh_btn.setIcon(icons.icon("refresh", t.hex("text.secondary"), 14))
        for row in range(self.table.rowCount()):
            item = self.table.item(row, TABLE_COL_STATUS)
            if item:
                self._color_status(item, item.text())

    def shutdown(self) -> None:
        worker = self._worker
        if worker and worker.isRunning():
            worker.cancel.set()
            if not worker.wait(2000):
                # 不能销毁仍在运行的 QThread：解除父对象并待其自然结束后回收
                worker.setParent(None)
                worker.finished.connect(worker.deleteLater)
                self._worker = None
                if self._running:
                    self._set_running(False)
                return
        self._worker = None
        if self._running:
            self._set_running(False)
        if worker is not None:
            worker.deleteLater()
