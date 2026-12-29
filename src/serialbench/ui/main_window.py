from __future__ import annotations

"""主窗口：导航、全局头部、工作域切换、状态栏与全局命令。"""

import time

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QButtonGroup,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from ..core.command import CommandSpec
from . import icons, theme
from .auto_test import AutoTestPage, AutoTestTarget
from .command_drawer import CommandDrawer
from .context import AppContext
from .diagnostics import DiagnosticsPage
from .search import GlobalSearchDialog
from .settings import SettingsDialog
from .terminal import fmt_bytes, fmt_rate
from .widgets import NavButton, toast
from .workbench import WorkbenchPage

PAGES = [
    ("workbench", "工作台", "发现设备、连接、收发与保存指令"),
    ("automation", "自动化", "按顺序执行指令并校验期望响应"),
    ("diagnostics", "诊断", "解决驱动、权限、占用与回环问题"),
]
PAGE_INDEX = {key: idx for idx, (key, _label, _tip) in enumerate(PAGES)}


class MainWindow(QMainWindow):
    def __init__(self, context: AppContext) -> None:
        super().__init__()
        self.context = context
        self._last_stats: dict[str, float] = {}
        self._last_stats_at = 0.0
        self.setWindowTitle("SerialBench")
        self.setMinimumSize(1180, 720)
        self._build()
        self._wire()
        self._shortcuts()
        self._restore_window()
        self._update_ports_badge()
        context.ports_changed.connect(self._update_ports_badge)
        QTimer.singleShot(200, lambda: context.start_watching())

    # -- 构建 -------------------------------------------------------------
    def _build(self) -> None:
        root = QWidget()
        self.setCentralWidget(root)
        outer = QVBoxLayout(root)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)
        outer.addLayout(body, 1)

        self.nav = QWidget()
        self.nav.setObjectName("NavRail")
        self.nav.setFixedWidth(52)
        nav_lay = QVBoxLayout(self.nav)
        nav_lay.setContentsMargins(0, 4, 0, 6)
        nav_lay.setSpacing(0)
        logo = QLabel()
        logo.setAlignment(Qt.AlignCenter)
        logo.setPixmap(icons.pixmap("terminal", theme.current().hex("accent"), 22))
        logo.setFixedHeight(40)
        logo.setToolTip("SerialBench")
        nav_lay.addWidget(logo)
        self.nav_group = QButtonGroup(self)
        self.nav_group.setExclusive(True)
        self.nav_buttons: list[NavButton] = []
        for i, (key, label, tip) in enumerate(PAGES):
            btn = NavButton(key, label, tip)
            self.nav_group.addButton(btn, i)
            btn.clicked.connect(lambda _=False, idx=i: self.set_page(idx))
            nav_lay.addWidget(btn)
            self.nav_buttons.append(btn)
        nav_lay.addStretch(1)
        self.settings_btn = NavButton("settings", "设置", "常规、终端与日志设置")
        self.settings_btn.setCheckable(False)
        self.settings_btn.clicked.connect(self.open_settings)
        nav_lay.addWidget(self.settings_btn)
        body.addWidget(self.nav)

        main = QWidget()
        main_lay = QVBoxLayout(main)
        main_lay.setContentsMargins(0, 0, 0, 0)
        main_lay.setSpacing(0)
        main_lay.addWidget(self._build_header())

        self.stack = QStackedWidget()
        self.workbench = WorkbenchPage(self.context)
        self.auto_page = AutoTestPage(self.context)
        self.diagnostics = DiagnosticsPage(self.context)
        for page in (self.workbench, self.auto_page, self.diagnostics):
            self.stack.addWidget(page)
        main_lay.addWidget(self.stack, 1)
        main_lay.addWidget(self._build_statusbar())
        body.addWidget(main, 1)

        self.drawer = CommandDrawer(self)
        self.drawer.set_db(self.context.db)
        self.drawer.resize(640, self.height())
        self.drawer.hide()

        self.nav_buttons[0].setChecked(True)
        self._update_header_title()

    def _build_header(self) -> QWidget:
        t = theme.current()
        header = QWidget()
        header.setObjectName("Header")
        header.setFixedHeight(48)
        lay = QHBoxLayout(header)
        lay.setContentsMargins(14, 0, 12, 0)
        lay.setSpacing(10)
        self.app_name = QLabel("SerialBench")
        self.app_name.setObjectName("AppName")
        lay.addWidget(self.app_name)
        self.module_title = QLabel("工作台")
        self.module_title.setStyleSheet(f"color: {t.hex('text.secondary')}; font-size: 12.5px;")
        lay.addWidget(self.module_title)
        lay.addStretch(1)
        self.search_btn = QPushButton("搜索指令、端口或操作")
        self.search_btn.setIcon(icons.icon("search", t.hex("text.tertiary"), 15))
        self.search_btn.setCursor(Qt.PointingHandCursor)
        self.search_btn.setFixedWidth(320)
        self.search_btn.setStyleSheet(
            f"QPushButton {{ background: {t.hex('surface.muted')}; border: 1px solid {t.hex('border')};"
            f"border-radius: 4px; color: {t.hex('text.tertiary')}; text-align: left; padding-left: 10px; min-height: 28px; font-size: 12.5px; }}"
            f"QPushButton:hover {{ border-color: {t.hex('border.strong')}; color: {t.hex('text.secondary')}; }}"
        )
        self.search_btn.clicked.connect(self.open_search)
        lay.addWidget(self.search_btn)
        self.shortcut_hint = QLabel("Ctrl K")
        self.shortcut_hint.setObjectName("Tiny")
        lay.addWidget(self.shortcut_hint)
        lay.addStretch(1)
        self.ports_badge = QPushButton("检测到 0 个串口")
        self.ports_badge.setCursor(Qt.PointingHandCursor)
        self.ports_badge.setStyleSheet(
            f"QPushButton {{ background: {t.hex('accent.soft')}; color: {t.hex('accent')}; border: 1px solid transparent;"
            f"border-radius: 4px; padding: 0 12px; min-height: 28px; font-size: 12.5px; }}"
            f"QPushButton:hover {{ border-color: {t.hex('accent')}; }}"
        )
        self.ports_badge.clicked.connect(self._jump_ports)
        lay.addWidget(self.ports_badge)
        diag = QPushButton("环境诊断")
        diag.setProperty("kind", "ghost")
        diag.setIcon(icons.icon("diagnostics", t.hex("text.secondary"), 15))
        diag.clicked.connect(lambda: self.set_page(PAGE_INDEX["diagnostics"]))
        lay.addWidget(diag)
        return header

    def _build_statusbar(self) -> QWidget:
        t = theme.current()
        bar = QWidget()
        bar.setObjectName("StatusBar")
        bar.setFixedHeight(28)
        lay = QHBoxLayout(bar)
        lay.setContentsMargins(12, 0, 12, 0)
        lay.setSpacing(10)
        self.status_left = QLabel("未连接")
        self.status_left.setStyleSheet(f"color: {t.hex('text.secondary')}; font-size: 12px;")
        lay.addWidget(self.status_left)
        self.status_meta = QLabel("")
        self.status_meta.setStyleSheet(f"color: {t.hex('text.tertiary')}; font-size: 12px;")
        lay.addWidget(self.status_meta)
        lay.addStretch(1)
        self.status_mid = QLabel("")
        self.status_mid.setStyleSheet(f"color: {t.hex('text.secondary')}; font-size: 12px;")
        lay.addWidget(self.status_mid)
        lay.addStretch(1)
        self.status_record = QLabel("")
        lay.addWidget(self.status_record)
        self.status_right = QLabel("本地运行 · 无网络请求")
        self.status_right.setStyleSheet(f"color: {t.hex('text.tertiary')}; font-size: 12px;")
        lay.addWidget(self.status_right)
        return bar

    # -- 连接 -------------------------------------------------------------
    def _wire(self) -> None:
        self.workbench.status_message.connect(self._on_workbench_status)
        self.workbench.stats_message.connect(self._on_stats)
        self.workbench.new_command.connect(self._new_command)
        self.workbench.open_command_editor.connect(self._edit_command)
        self.workbench.tabs.currentChanged.connect(self._on_tab_changed)
        self.drawer.saved.connect(self._save_command)
        self.drawer.deleted.connect(self._delete_command)
        self.drawer.test_send.connect(self._test_send_command)
        self.drawer.commands_changed.connect(self.workbench.devices.reload_commands)
        self.workbench.devices.commands_changed.connect(self.auto_page.reload_commands)
        self.workbench.terminals_changed.connect(lambda: self._sync_auto_targets(follow_active=False))
        self.workbench.active_terminal_changed.connect(lambda: self._sync_auto_targets(follow_active=True))
        self.workbench.session_closing.connect(self.auto_page.handle_session_closing)
        self.auto_page.running_changed.connect(self._on_auto_running_changed)
        self.auto_page.open_workbench_requested.connect(lambda: self.set_page(PAGE_INDEX["workbench"]))
        self.context.toast_requested.connect(lambda text, tone: toast(self, text, tone))
        self.context.theme_changed.connect(self._on_theme_changed)
        self.context.settings_changed.connect(self._apply_settings)

    def _apply_settings(self) -> None:
        c = self.context.config
        try:
            poll = max(100, int(c.get("general.poll_interval_ms", 500))) / 1000.0
            self.context.enumerator.poll_interval = poll
        except (TypeError, ValueError):
            pass
        default_enc = str(c.get("terminal.default_encoding", "utf-8"))
        enc_label = {"utf-8": "UTF-8", "gbk": "GBK", "latin-1": "Latin-1", "ascii": "ASCII"}.get(default_enc, "UTF-8")
        try:
            self.workbench.devices.encode.setCurrentText(enc_label)
        except Exception:
            pass
        font_size = int(c.get("terminal.font_size", 13))
        max_rows = int(c.get("terminal.max_display_lines", 20000))
        soft_wrap = bool(c.get("terminal.soft_wrap", False))
        for term in self.workbench.terminals.values():
            try:
                term.apply_settings(font_size=font_size, max_rows=max_rows, soft_wrap=soft_wrap)
            except Exception:
                pass

    def _shortcuts(self) -> None:
        QShortcut(QKeySequence("Ctrl+K"), self, activated=self.open_search)
        for i in range(len(PAGES)):
            QShortcut(QKeySequence(f"Ctrl+{i + 1}"), self, activated=lambda idx=i: self.set_page(idx))
        QShortcut(QKeySequence("Ctrl+F"), self, activated=self._focus_filter)
        QShortcut(QKeySequence("F6"), self, activated=self._cycle_focus)

    # -- 页面 -------------------------------------------------------------
    def set_page(self, index: int) -> None:
        if not 0 <= index < len(PAGES):
            return
        self.stack.setCurrentIndex(index)
        self.nav_buttons[index].setChecked(True)
        self._update_header_title()
        key = PAGES[index][0]
        if key == "workbench":
            term = self.workbench.active_terminal()
            if term is not None:
                QTimer.singleShot(0, term.focus_input)
        elif key == "automation":
            self._sync_auto_targets(follow_active=True)
            self.auto_page.on_shown()
        elif key == "diagnostics":
            self.diagnostics.run_checks()

    def _update_header_title(self) -> None:
        idx = self.stack.currentIndex()
        self.module_title.setText(PAGES[idx][1])
        self.setWindowTitle(f"SerialBench — {PAGES[idx][1]}")

    def _sync_auto_targets(self, follow_active: bool = False) -> None:
        targets: list[AutoTestTarget] = []
        active = self.workbench.active_terminal()
        active_device = active.session.device if active is not None else ""
        state_labels = {"open": "已连接", "opening": "连接中", "disconnected": "已断开", "closed": "已断开"}
        for device, term in self.workbench.terminals.items():
            session = term.session
            cfg = session.config
            parity = (cfg.parity or "none")[:1].upper()
            state_label = state_labels.get(session.state, session.state)
            label = f"{device} · {cfg.baud} {cfg.data_bits}{parity}{int(cfg.stop_bits)} · {state_label}"
            targets.append(
                AutoTestTarget(
                    device=device,
                    label=label,
                    session=session,
                    is_open=session.is_open,
                    busy_check=term._command_busy,
                )
            )
        self.auto_page.update_targets(targets, active_device=active_device, follow_active=follow_active)

    def _on_auto_running_changed(self, session, running: bool) -> None:
        if session is None:
            return
        term = self.workbench.terminals.get(session.device)
        if term is not None and term.session is session:
            term.set_auto_running(bool(running))

    def _jump_ports(self) -> None:
        self.set_page(PAGE_INDEX["workbench"])
        self.context.refresh_ports()
        self.workbench.devices.tabs.select("devices")

    def _focus_filter(self) -> None:
        term = self.workbench.active_terminal()
        if term:
            if term.view_mode == "terminal":
                term.view_seg.select("text")
            term.filter_bar.setVisible(True)
            term.filter_btn.setChecked(True)
            term.filter_edit.setFocus()

    def _cycle_focus(self) -> None:
        w = self.focusWidget()
        term = self.workbench.active_terminal()
        display = None
        if term is not None:
            display = term.terminal_view if term.view_mode == "terminal" else term.table
        seq = [
            self.workbench.devices,
            self.workbench.tabs,
            display,
            term.composer if term is not None else None,
            self.workbench.inspector,
        ]
        widgets = [x for x in seq if x is not None]
        if not widgets:
            return
        try:
            i = widgets.index(w)
        except ValueError:
            i = -1
        target = widgets[(i + 1) % len(widgets)]
        target.setFocus()

    # -- 头部状态 ---------------------------------------------------------
    def _update_ports_badge(self) -> None:
        n = len(self.context.ports)
        kinds: dict[str, int] = {}
        for p in self.context.ports:
            kinds[p.kind_label] = kinds.get(p.kind_label, 0) + 1
        detail = " · ".join(f"{k} {v}" for k, v in kinds.items())
        self.ports_badge.setText(f"● 检测到 {n} 个串口")
        self.ports_badge.setToolTip("点击查看端口过滤" + (f"\n{detail}" if detail else ""))
        self._on_workbench_status(self._status_default_text())

    def _status_default_text(self) -> str:
        term = self.workbench.active_terminal()
        if term and term.session.is_open:
            cfg = term.session.config
            return f"● 已连接 {term.session.device} · {cfg.baud} {cfg.data_bits}{cfg.parity[:1].upper()}{int(cfg.stop_bits)}"
        return "未连接 · 选择端口开始调试" if self.context.ports else "未检测到串口"

    def _on_workbench_status(self, message: str) -> None:
        if message == "open-diagnostics":
            self.set_page(PAGE_INDEX["diagnostics"])
            return
        term = self.workbench.active_terminal()
        if term:
            cfg = term.session.config
            state = term.session.state
            if state == "closed":
                state = "disconnected"  # 标签页保留时，关闭会话呈现为已断开
            state_label = {"open": "已连接", "opening": "连接中", "disconnected": "已断开", "disconnecting": "断开中"}.get(state, state)
            color = theme.current().hex(
                {"open": "success", "opening": "warning", "disconnected": "danger"}.get(state, "text.secondary")
            )
            self.status_left.setText(f"● {state_label} {term.session.device}")
            self.status_left.setStyleSheet(f"color: {color}; font-size: 12px;")
            flow = "" if cfg.flow in ("none", "", None) else f" · {cfg.flow}"
            self.status_meta.setText(f"{cfg.baud} {cfg.data_bits}{cfg.parity[:1].upper()}{int(cfg.stop_bits)}{flow}")
        else:
            self.status_left.setText(self._status_default_text())
            self.status_left.setStyleSheet(f"color: {theme.current().hex('text.secondary')}; font-size: 12px;")
            self.status_meta.setText("")
        self.status_meta.setStyleSheet(f"color: {theme.current().hex('text.tertiary')}; font-size: 12px;")

    def _on_tab_changed(self, idx: int) -> None:
        self._last_stats = {}
        self._on_workbench_status("")

    def _on_stats(self, stats: dict) -> None:
        term = self.workbench.active_terminal()
        if term is None or stats.get("device") != term.session.device:
            return
        now = time.monotonic()
        rx = stats.get("rx_bytes", 0)
        tx = stats.get("tx_bytes", 0)
        rate = 0.0
        if self._last_stats_at and stats.get("device") in self._last_stats:
            dt = max(0.001, now - self._last_stats_at)
            prev = self._last_stats.get(stats.get("device"), {})
            rate = max(0.0, (rx - prev.get("rx", rx)) / dt)
        self._last_stats[stats.get("device", "")] = {"rx": rx, "tx": tx}
        self._last_stats_at = now
        self.status_mid.setText(f"RX {fmt_bytes(rx)} / TX {fmt_bytes(tx)} · {fmt_rate(rate)}")
        rec = stats.get("record_seconds")
        if rec is not None:
            h, rem = divmod(int(rec), 3600)
            m, s = divmod(rem, 60)
            self.status_record.setText(f"● 录制中 {h:02d}:{m:02d}:{s:02d}")
            self.status_record.setStyleSheet(f"color: {theme.current().hex('danger')}; font-size: 12px;")
        elif stats.get("capturing"):
            self.status_record.setText("● 录制中")
            self.status_record.setStyleSheet(f"color: {theme.current().hex('danger')}; font-size: 12px;")
        else:
            self.status_record.setText("")
        dropped = stats.get("dropped", 0)
        if dropped:
            self.status_meta.setText(f"丢字节 {dropped} B · 请降低速率或增大缓冲")
            self.status_meta.setStyleSheet(f"color: {theme.current().hex('warning')}; font-size: 12px;")
        else:
            self.status_meta.setStyleSheet(f"color: {theme.current().hex('text.tertiary')}; font-size: 12px;")
        log_path = stats.get("log_path")
        if log_path:
            self.status_right.setText("日志已落盘")
            self.status_right.setToolTip(log_path)
        else:
            self.status_right.setText("本地运行 · 无网络请求")
            self.status_right.setToolTip("")

    def _select_port_in_workbench(self, device: str) -> None:
        self.set_page(PAGE_INDEX["workbench"])
        for row in self.workbench.devices.rows:
            if row.info.device.lower() == device.lower():
                row.setFocus()
                self.workbench.devices._select_row(row)
                return
        toast(self, f"端口 {device} 未出现在当前列表中", "info")

    # -- 指令 -------------------------------------------------------------
    def _new_command(self, mode: str = "text", payload: str = "") -> None:
        self.drawer.set_db(self.context.db)
        self.drawer.open_for_new(mode, payload)

    def _edit_command(self, cmd: CommandSpec) -> None:
        self.drawer.set_db(self.context.db)
        self.drawer.open_for_edit(cmd)

    def _save_command(self, spec: CommandSpec, command_id: str) -> None:
        try:
            self.context.db.save_command(spec, command_id or None)
        except Exception as exc:
            self.drawer.set_save_result(False, f"保存失败：{exc}")
            toast(self, f"保存指令失败：{exc}", "danger")
            return
        self.drawer.set_save_result(True)
        self.workbench.devices.reload_commands()
        toast(self, f"指令已保存：{spec.name}", "success")

    def _delete_command(self, command_id: str) -> None:
        ret = QMessageBox.question(
            self,
            "删除指令",
            "该指令将从指令库中移除，已打开的终端宏会在下次刷新后更新。\n\n确定删除？",
        )
        if ret != QMessageBox.Yes:
            self.drawer.set_delete_result(False)
            return
        try:
            self.context.db.delete_command(command_id)
        except Exception as exc:
            self.drawer.set_delete_result(False)
            toast(self, f"删除指令失败：{exc}", "danger")
            return
        self.drawer.set_delete_result(True)
        self.workbench.devices.reload_commands()
        toast(self, "指令已删除", "info")

    def _test_send_command(self, spec: CommandSpec) -> None:
        term = self.workbench.active_terminal()
        if not term:
            toast(self, "请先在工作台连接一个端口", "info")
            return
        term._send_command(spec)

    # -- 搜索 -------------------------------------------------------------
    def _search_actions(self) -> list[tuple[str, str, str, object]]:
        actions: list[tuple[str, str, str, object]] = []
        for i, (key, label, tip) in enumerate(PAGES):
            actions.append(("nav", f"前往{label}", tip, lambda idx=i: self.set_page(idx)))
        actions.append(("action", "打开设置", "主题、终端、日志与隐私", self.open_settings))
        actions.append(
            ("action", "运行环境诊断", "检查端口、驱动、权限与回环", lambda: self.set_page(PAGE_INDEX["diagnostics"]))
        )
        actions.append(("action", "新建指令", "在工作台抽屉中新建命令模板", lambda: self._new_command()))
        for p in self.context.ports:
            actions.append(
                (
                    "port",
                    f"{p.device} · {p.description or '串口设备'}",
                    p.identity or p.kind_label,
                    lambda dev=p.device: self._select_port_in_workbench(dev),
                )
            )
        try:
            for d in self.context.db.list_commands():
                actions.append(
                    (
                        "command",
                        f"{d['group']} / {d['name']}",
                        d.get("payload", "")[:60],
                        lambda dd=d: self._edit_command(CommandSpec.from_dict(dd, dd["id"])),
                    )
                )
        except Exception:
            pass
        return actions

    def open_search(self) -> None:
        dlg = GlobalSearchDialog(self.context, self._search_actions(), self)
        rect = self.geometry()
        dlg.move(rect.center().x() - dlg.width() // 2, rect.top() + 120)
        dlg.exec()

    # -- 设置与主题 -------------------------------------------------------
    def open_settings(self) -> None:
        dlg = SettingsDialog(self.context, self)
        dlg.exec()

    def _on_theme_changed(self, name: str) -> None:
        from PySide6.QtWidgets import QApplication

        app = QApplication.instance()
        if app:
            theme.apply_theme(app, name)
        self.refresh_theme()

    def refresh_theme(self) -> None:
        t = theme.current()
        self.workbench.refresh_theme()
        self.auto_page.refresh_theme()
        self.search_btn.setIcon(icons.icon("search", t.hex("text.tertiary"), 15))
        self.search_btn.setStyleSheet(
            f"QPushButton {{ background: {t.hex('surface.muted')}; border: 1px solid {t.hex('border')};"
            f"border-radius: 4px; color: {t.hex('text.tertiary')}; text-align: left; padding-left: 10px; min-height: 28px; font-size: 12.5px; }}"
            f"QPushButton:hover {{ border-color: {t.hex('border.strong')}; color: {t.hex('text.secondary')}; }}"
        )
        self.ports_badge.setStyleSheet(
            f"QPushButton {{ background: {t.hex('accent.soft')}; color: {t.hex('accent')}; border: 1px solid transparent;"
            f"border-radius: 4px; padding: 0 12px; min-height: 28px; font-size: 12.5px; }}"
            f"QPushButton:hover {{ border-color: {t.hex('accent')}; }}"
        )
        self.nav.update()
        for btn in self.nav_buttons + [self.settings_btn]:
            btn.update()
        self.update()

    # -- 窗口 -------------------------------------------------------------
    def _restore_window(self) -> None:
        c = self.context.config
        w = int(c.get("window.width", 1440))
        h = int(c.get("window.height", 900))
        self.resize(w, h)
        if c.get("general.restore_session", True):
            try:
                sizes = [int(c.get(f"window.splitter{i}", 0)) for i in range(3)]
                if sum(sizes) > 100:
                    self.workbench.splitter.setSizes(sizes)
            except Exception:
                pass
        self._center()

    def _center(self) -> None:
        screen = self.screen()
        if not screen:
            return
        geo = screen.availableGeometry()
        self.move(geo.center().x() - self.width() // 2, max(geo.top() + 20, geo.center().y() - self.height() // 2))

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if hasattr(self, "drawer") and self.drawer.isVisible():
            self.drawer.setGeometry(self.width() - self.drawer.width(), 0, self.drawer.width(), self.height())

    def closeEvent(self, event) -> None:
        terms = list(self.workbench.terminals.values())
        if terms:
            ret = QMessageBox.question(
                self,
                "退出 SerialBench",
                "以下端口会话将关闭：\n\n"
                + "、".join(t.session.device for t in terms)
                + "\n\n退出后会话将关闭、录制停止。确定退出？",
            )
            if ret != QMessageBox.Yes:
                event.ignore()
                return
        self.auto_page.shutdown()
        self.workbench.close_all()
        self.context.stop()
        c = self.context.config
        if c.get("general.restore_session", True):
            c.set("window.width", self.width())
            c.set("window.height", self.height())
            for i, size in enumerate(self.workbench.splitter.sizes()):
                c.set(f"window.splitter{i}", int(size))
        if c.load_error is None:
            try:
                c.save()
            except Exception:
                pass
        try:
            self.context.db.close()
        except Exception:
            pass
        event.accept()
