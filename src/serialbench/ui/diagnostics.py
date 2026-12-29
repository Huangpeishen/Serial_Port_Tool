from __future__ import annotations

"""环境诊断：检查项—结果—修复动作，与诊断包导出。"""

import json
import os
import platform
import time
import zipfile
from datetime import datetime

from PySide6.QtCore import Qt, QThread, QTimer, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtCore import QUrl
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from .. import __version__
from ..core.transport import LoopbackTransport
from ..infra import paths
from ..infra.redact import redact_text
from . import icons, theme
from .context import AppContext
from .widgets import Divider, toast


class CheckRow(QFrame):
    def __init__(self, title: str, detail: str = "", status: str = "pending", parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("CheckRow")
        self._status = status
        self._build(title, detail)
        self.set_status(status, detail)

    def _build(self, title: str, detail: str) -> None:
        lay = QHBoxLayout(self)
        lay.setContentsMargins(12, 10, 10, 10)
        lay.setSpacing(10)
        self.icon = QLabel()
        self.icon.setFixedSize(20, 20)
        lay.addWidget(self.icon, 0, Qt.AlignTop)
        col = QVBoxLayout()
        col.setSpacing(2)
        self.title = QLabel(title)
        self.title.setStyleSheet("font-weight: 500;")
        col.addWidget(self.title)
        self.detail = QLabel(detail)
        self.detail.setObjectName("Tiny")
        self.detail.setWordWrap(True)
        col.addWidget(self.detail)
        lay.addLayout(col, 1)
        self.action = QPushButton("")
        self.action.setProperty("kind", "ghost")
        self.action.setVisible(False)
        self.action.clicked.connect(self._run_action)
        self._action_callback = None
        lay.addWidget(self.action, 0, Qt.AlignTop)

    def set_status(self, status: str, detail: str | None = None) -> None:
        self._status = status
        if detail is not None:
            self.detail.setText(detail)
        t = theme.current()
        mapping = {
            "pass": ("check", t.hex("success"), t.hex("success.soft")),
            "warn": ("warning", t.hex("warning"), t.hex("warning.soft")),
            "fail": ("close", t.hex("danger"), t.hex("danger.soft")),
            "pending": ("dot", t.hex("text.tertiary"), t.hex("surface")),
        }
        name, color, bg = mapping.get(status, mapping["pending"])
        self.icon.setPixmap(icons.pixmap(name, color, 18))
        self.setStyleSheet(
            f"QFrame#CheckRow {{ background: {bg if status != 'pass' else t.hex('surface')};"
            f"border: 1px solid {t.hex('border')}; border-left: 3px solid {color}; border-radius: 4px; }}"
        )

    def _run_action(self) -> None:
        if callable(self._action_callback):
            self._action_callback()

    def set_action(self, text: str, callback) -> None:
        self.action.setText(text)
        self.action.setVisible(bool(text))
        self._action_callback = callback


class _ExportWorker(QThread):
    succeeded = Signal(str)
    failed = Signal(str)

    def __init__(self, out: str, version: dict, ports: list[dict], cfg_text: str, log_files: list, patterns, parent=None) -> None:
        super().__init__(parent)
        self.out = out
        self.version = version
        self.ports = ports
        self.cfg_text = cfg_text
        self.log_files = log_files
        self.patterns = patterns

    def run(self) -> None:
        tmp = self.out + ".tmp"
        try:
            with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("version.json", json.dumps(self.version, ensure_ascii=False, indent=2))
                zf.writestr("ports.json", json.dumps(self.ports, ensure_ascii=False, indent=2))
                zf.writestr("config.redacted.toml", redact_text(self.cfg_text, self.patterns))
                for f in self.log_files:
                    try:
                        content = f.read_text(encoding="utf-8", errors="replace")
                    except OSError:
                        continue
                    zf.writestr(f"logs/{f.name}", redact_text(content, self.patterns))
            os.replace(tmp, self.out)
        except Exception as exc:
            try:
                if os.path.exists(tmp):
                    os.unlink(tmp)
            except OSError:
                pass
            self.failed.emit(str(exc))
        else:
            self.succeeded.emit(self.out)


class DiagnosticsPage(QWidget):
    def __init__(self, context: AppContext, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("Page")
        self.context = context
        self.rows: list[CheckRow] = []
        self._build()
        QTimer.singleShot(0, self.run_checks)

    def _build(self) -> None:
        t = theme.current()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        head = QWidget()
        hl = QHBoxLayout(head)
        hl.setContentsMargins(16, 12, 16, 10)
        hl.setSpacing(8)
        title = QLabel("环境诊断")
        title.setObjectName("PageTitle")
        hl.addWidget(title)
        self.summary = QLabel("")
        self.summary.setObjectName("Tiny")
        hl.addWidget(self.summary)
        hl.addStretch(1)
        recheck = QPushButton("重新检查")
        recheck.setProperty("kind", "ghost")
        recheck.setIcon(icons.icon("refresh", t.hex("text.secondary"), 14))
        recheck.clicked.connect(self.run_checks)
        hl.addWidget(recheck)
        export = QPushButton("导出诊断包")
        export.setProperty("kind", "primary")
        export.setIcon(icons.icon("download", t.hex("accent.on"), 14))
        export.clicked.connect(self.export_package)
        hl.addWidget(export)
        lay.addWidget(head)
        lay.addWidget(Divider())

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        host = QWidget()
        self.checks_lay = QVBoxLayout(host)
        self.checks_lay.setContentsMargins(16, 12, 16, 20)
        self.checks_lay.setSpacing(8)
        scroll.setWidget(host)
        lay.addWidget(scroll, 1)

        info = QFrame()
        info.setObjectName("SoftCard")
        il = QVBoxLayout(info)
        il.setContentsMargins(12, 8, 12, 8)
        il.setSpacing(2)
        self.version_label = QLabel("")
        self.version_label.setObjectName("Tiny")
        self.version_label.setWordWrap(True)
        il.addWidget(self.version_label)
        self.checks_lay.addWidget(info)

        # 固定检查项
        self.row_enum = self._add_row("串口枚举", "正在扫描系统串口…")
        self.row_list = self._add_row("端口与身份", "")
        self.row_driver = self._add_row("驱动与占用线索", "")
        self.row_dirs = self._add_row("数据目录与写入权限", "")
        self.row_config = self._add_row("配置与数据库", "")
        self.row_loop = self._add_row("回环链路自检", "使用进程内回环传输验证收发链路；真实回环需短接 TX/RX 后使用终端验证。")
        self.row_loop.set_action("运行回环自检", self._loopback_test)
        self.row_occupy = self._add_row("端口占用检测", "打开端口会切换 DTR/RTS，可能复位部分开发板；仅在确认安全时执行。")
        self.row_occupy.set_action("检测首个端口", self._occupancy_test)
        self.checks_lay.addStretch(1)

    def _add_row(self, title: str, detail: str) -> CheckRow:
        row = CheckRow(title, detail)
        self.rows.append(row)
        # 插入到末尾的伸缩项之前
        self.checks_lay.insertWidget(self.checks_lay.count() - 1, row)
        return row

    # -- 检查 -------------------------------------------------------------
    def run_checks(self) -> None:
        started = time.monotonic()
        ports = self.context.refresh_ports()
        elapsed = (time.monotonic() - started) * 1000
        self.row_enum.set_status("pass", f"发现 {len(ports)} 个端口，耗时 {elapsed:.0f} ms")
        if ports:
            lines = []
            for p in ports[:12]:
                ident = p.identity or p.kind_label
                lines.append(f"{p.device} · {p.description or '未知设备'} · {ident}")
            self.row_list.set_status("pass", "\n".join(lines))
        else:
            self.row_list.set_status("warn", "未发现串口设备。检查 USB 连接、驱动是否安装，或换一个 USB 口。")

        unknown = [p for p in ports if p.kind in ("usb", "other") and not p.vid and not p.pid]
        if unknown:
            self.row_driver.set_status(
                "warn",
                "以下端口未提供 VID/PID（可能是蓝牙/虚拟口或驱动未加载完整）：" + "、".join(p.device for p in unknown),
            )
        else:
            self.row_driver.set_status("pass", "所有端口都提供了设备身份信息；打开失败时会返回结构化错误码与修复建议。")

        writable, detail = self._check_dirs()
        self.row_dirs.set_status("pass" if writable else "fail", detail)

        db_ok, db_detail = self._check_db()
        self.row_config.set_status("pass" if db_ok else "fail", db_detail)
        self.version_label.setText(
            f"SerialBench {__version__} · {platform.system()} {platform.release()} · Python {platform.python_version()} · "
            f"数据目录 {paths.data_dir()}"
        )
        passed = sum(1 for r in self.rows if r._status == "pass")
        warn = sum(1 for r in self.rows if r._status == "warn")
        fail = sum(1 for r in self.rows if r._status == "fail")
        self.summary.setText(f"{passed} 项通过 · {warn} 项提醒 · {fail} 项失败")

    def _check_dirs(self) -> tuple[bool, str]:
        targets = [paths.data_dir(), paths.logs_dir(), paths.captures_dir(), paths.diagnostics_dir()]
        problems = []
        for d in targets:
            probe = d / ".write_test"
            try:
                probe.write_text("ok", encoding="utf-8")
            except OSError as exc:
                problems.append(f"{d}: {exc}")
                continue
            try:
                probe.unlink()
            except OSError as exc:
                problems.append(f"{d}: 无法删除检查文件: {exc}")
        if problems:
            return False, "无法写入：\n" + "\n".join(problems)
        return True, f"配置、日志、捕获与报告目录均可写：{paths.data_dir()}"

    def _check_db(self) -> tuple[bool, str]:
        try:
            n = len(self.context.db.list_commands())
            return True, f"SQLite 正常（{self.context.db.path}），指令库 {n} 条，配置 {self.context.config.path}"
        except Exception as exc:
            return False, f"数据库异常：{exc}"

    def _loopback_test(self) -> None:
        self.row_loop.set_status("pending", "正在回环自检…")
        try:
            t = LoopbackTransport()
            t.open()
            payload = b"PING\r\n"
            t.write(payload)
            time.sleep(0.05)
            data = t.read(64)
            t.close()
            if data == payload:
                self.row_loop.set_status("pass", "进程内回环通过（写入即回显）。真实回环请短接 TX/RX 后在终端验证。")
            else:
                self.row_loop.set_status("warn", f"回环传输未返回原始字节：{data!r}")
        except Exception as exc:
            self.row_loop.set_status("fail", f"回环自检失败：{exc}")

    def _occupancy_test(self) -> None:
        if not self.context.ports:
            self.row_occupy.set_status("warn", "没有可用端口")
            return
        p = self.context.ports[0]
        ret = QMessageBox.question(
            self,
            "端口占用检测",
            f"将尝试以独占方式打开 {p.device} 并立即关闭。\n打开串口可能切换 DTR/RTS，导致部分开发板复位。是否继续？",
        )
        if ret != QMessageBox.Yes:
            return
        try:
            import serial

            s = serial.Serial(p.device, 115200, timeout=0.05, exclusive=True)
            dtr = s.dtr
            s.close()
            self.row_occupy.set_status("pass", f"{p.device} 可独占打开并关闭（DTR 原状态 {dtr}）。")
        except Exception as exc:
            self.row_occupy.set_status("warn", f"{p.device} 打开失败：{exc}。可能是其他程序占用或权限不足。")

    # -- 诊断包 -----------------------------------------------------------
    def export_package(self) -> None:
        files = [
            "version.json（版本与平台）",
            "ports.json（端口与设备身份）",
            "config.redacted.toml（脱敏配置）",
            "logs/（最近日志文件，最多 5 个）",
        ]
        ret = QMessageBox.question(
            self,
            "导出诊断包",
            "将打包以下内容（敏感字段已脱敏，不会上传任何数据）：\n\n" + "\n".join(files),
        )
        if ret != QMessageBox.Yes:
            return
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        out = paths.diagnostics_dir() / f"serialbench-diag-{stamp}.zip"
        patterns = self.context.config.get("logging.redact_patterns", None)
        cfg_text = self.context.config.path.read_text(encoding="utf-8") if self.context.config.path.exists() else ""
        try:
            log_files = sorted(paths.logs_dir().glob("*.log"), key=lambda p: p.stat().st_mtime, reverse=True)[:5]
        except OSError:
            log_files = []
        version = {
            "app": f"SerialBench {__version__}",
            "os": f"{platform.system()} {platform.release()}",
            "python": platform.python_version(),
            "generated_at": datetime.now().isoformat(),
        }
        worker = _ExportWorker(
            str(out),
            version,
            [p.to_dict() for p in self.context.ports],
            cfg_text,
            log_files,
            patterns,
            self,
        )
        self._export_worker = worker
        worker.succeeded.connect(self._on_export_done)
        worker.failed.connect(self._on_export_failed)
        toast(self.window(), "正在导出诊断包…", "info")
        worker.start()

    def _on_export_done(self, path: str) -> None:
        worker = getattr(self, "_export_worker", None)
        if worker is not None:
            worker.deleteLater()
            self._export_worker = None
        toast(self.window(), f"诊断包已导出：{path}", "success")
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(os.path.dirname(path))))

    def _on_export_failed(self, message: str) -> None:
        worker = getattr(self, "_export_worker", None)
        if worker is not None:
            worker.deleteLater()
            self._export_worker = None
        toast(self.window(), f"诊断包导出失败：{message}", "danger")
