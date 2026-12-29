from __future__ import annotations

"""设置对话框：常规、终端、快捷键、日志与隐私、关于。"""

from datetime import datetime
import shutil

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from .. import __version__
from ..infra import paths
from .context import AppContext
from .widgets import Divider, toast


class SettingsDialog(QDialog):
    def __init__(self, context: AppContext, parent=None) -> None:
        super().__init__(parent)
        self.context = context
        self.setWindowTitle("设置")
        self.setMinimumSize(680, 560)
        self._build()
        self._load()

    def _build(self) -> None:
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 12)
        lay.setSpacing(10)
        head = QLabel("设置")
        head.setObjectName("PageTitle")
        lay.addWidget(head)
        tabs = QTabWidget()
        tabs.addTab(self._general_tab(), "常规")
        tabs.addTab(self._terminal_tab(), "终端")
        tabs.addTab(self._shortcuts_tab(), "快捷键")
        tabs.addTab(self._log_tab(), "日志与隐私")
        tabs.addTab(self._about_tab(), "关于")
        lay.addWidget(tabs, 1)
        lay.addWidget(Divider())
        foot = QHBoxLayout()
        foot.addStretch(1)
        cancel = QPushButton("取消")
        cancel.clicked.connect(self.reject)
        foot.addWidget(cancel)
        save = QPushButton("保存设置")
        save.setProperty("kind", "primary")
        save.clicked.connect(self._save)
        foot.addWidget(save)
        lay.addLayout(foot)

    def _form(self) -> tuple[QWidget, QFormLayout]:
        w = QWidget()
        form = QFormLayout(w)
        form.setContentsMargins(14, 14, 14, 14)
        form.setSpacing(10)
        form.setLabelAlignment(Qt.AlignRight | Qt.AlignVCenter)
        return w, form

    def _general_tab(self) -> QWidget:
        w, form = self._form()
        self.theme_combo = QComboBox()
        self.theme_combo.addItem("深色（默认）", "dark")
        self.theme_combo.addItem("浅色", "light")
        form.addRow("主题", self.theme_combo)
        self.reduce_motion = QCheckBox("减少动效（尊重系统设置）")
        self.reduce_motion.setVisible(False)
        form.addRow("", self.reduce_motion)
        self.restore_session = QCheckBox("启动时恢复窗口尺寸与面板宽度")
        form.addRow("", self.restore_session)
        self.poll_interval = QSpinBox()
        self.poll_interval.setRange(100, 5000)
        self.poll_interval.setSingleStep(100)
        self.poll_interval.setSuffix(" ms")
        form.addRow("端口轮询间隔", self.poll_interval)
        note = QLabel("轮询仅做枚举与差分，不会打开端口，也不会触发 DTR/RTS。")
        note.setObjectName("Tiny")
        note.setWordWrap(True)
        form.addRow("", note)
        form.addRow(QLabel(""))
        return w

    def _terminal_tab(self) -> QWidget:
        w, form = self._form()
        self.font_size = QSpinBox()
        self.font_size.setRange(11, 18)
        self.font_size.setSuffix(" px")
        form.addRow("等宽字体大小", self.font_size)
        self.max_lines = QSpinBox()
        self.max_lines.setRange(1000, 100000)
        self.max_lines.setSingleStep(1000)
        self.max_lines.setSuffix(" 行")
        form.addRow("显示行上限", self.max_lines)
        self.default_encoding = QComboBox()
        self.default_encoding.addItems(["UTF-8", "GBK", "Latin-1", "ASCII"])
        form.addRow("默认编码", self.default_encoding)
        self.default_ending = QComboBox()
        self.default_ending.addItem("CR（默认，单换行）", "cr")
        self.default_ending.addItem("LF", "lf")
        self.default_ending.addItem("CRLF（Windows 换行）", "crlf")
        self.default_ending.addItem("无", "none")
        form.addRow("默认行尾", self.default_ending)
        self.soft_wrap = QCheckBox("文本视图启用软换行（HEX 始终不换行）")
        form.addRow("", self.soft_wrap)
        note = QLabel("显示上限只影响界面；磁盘日志与 .sblog 捕获不受影响。")
        note.setObjectName("Tiny")
        note.setWordWrap(True)
        form.addRow("", note)
        return w

    def _shortcuts_tab(self) -> QWidget:
        w, form = self._form()
        items = [
            ("终端视图 / 调试表格", "顶部默认「终端」显示 VT100/ANSI 屏幕（提示符+回显同行、颜色/光标/清屏/回滚，滚轮回滚、拖拽选择、Ctrl+Shift+C 复制）；「文本/HEX/对照」保留事件日志表格，过滤与选中行检查器仅作用于调试表格"),
            ("日志区终端键入", "终端视图或日志表格聚焦时按 SecureCRT/VT100 逐键发送：Enter 发当前行尾（默认 CR），方向键/Tab/Home/End/PageUp/PageDown/Delete/Insert/F1-F12 发送终端序列，Ctrl 组合按控制码发送；此时优先于 F6/Ctrl+L 等窗口快捷键"),
            ("Ctrl+C（日志区）", "发送 0x03 中断 logcat 等持续输出；Ctrl+Shift+C 复制终端选择文本或调试表格选中日志"),
            ("长按 ESC / 空格", "按下立即发送 0x1B/0x20；按住超过 350 ms 后每 50 ms 静默重复，用于断电重启进入 Boot 模式；松开停止"),
            ("Alt+字符", "发送 ESC 前缀 + 字符（Meta 语义）；Alt+F4 等系统组合键不被拦截"),
            ("Ctrl+Enter", "终端输入区发送当前载荷"),
            ("Ctrl+L", "非日志区聚焦时清空当前终端显示（不删除日志与捕获）"),
            ("Ctrl+1…3", "切换工作台、自动化、诊断"),
            ("Ctrl+F", "非日志区聚焦时打开当前终端日志过滤"),
            ("F6", "非日志区聚焦时在设备、终端、发送区、检查器之间循环焦点"),
            ("Esc", "关闭抽屉、对话框或搜索；日志区聚焦时发送 0x1B（长按为 Boot 模式）"),
            ("Tab / Shift+Tab", "日志区聚焦时发送 0x09 / ESC [ Z；其他区域用于遍历设备行、指令行等"),
        ]
        for key, desc in items:
            row = QLabel(f"<b>{key}</b>　{desc}")
            row.setTextFormat(Qt.RichText)
            form.addRow("", row)
        note = QLabel("所有交互均可键盘到达；焦点环 2px，不被面板裁切。")
        note.setObjectName("Tiny")
        note.setWordWrap(True)
        form.addRow("", note)
        return w

    def _log_tab(self) -> QWidget:
        w, form = self._form()
        self.log_dir = QLineEdit()
        browse = QPushButton("选择…")
        browse.clicked.connect(lambda: self._pick_dir(self.log_dir))
        row = QHBoxLayout()
        row.addWidget(self.log_dir, 1)
        row.addWidget(browse)
        form.addRow("日志目录", row)
        self.capture_dir = QLineEdit()
        browse2 = QPushButton("选择…")
        browse2.clicked.connect(lambda: self._pick_dir(self.capture_dir))
        row2 = QHBoxLayout()
        row2.addWidget(self.capture_dir, 1)
        row2.addWidget(browse2)
        form.addRow("捕获目录", row2)
        open_btn = QPushButton("打开数据目录")
        open_btn.setProperty("kind", "ghost")
        open_btn.clicked.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(paths.data_dir()))))
        form.addRow("", open_btn)
        note = QLabel("默认不进行任何网络请求与上传；导出诊断包前会列出文件清单并脱敏。捕获文件不会自动上传，请自行管理磁盘空间。")
        note.setObjectName("Tiny")
        note.setWordWrap(True)
        form.addRow("", note)
        return w

    def _about_tab(self) -> QWidget:
        w, form = self._form()
        title = QLabel(f"SerialBench {__version__}")
        title.setStyleSheet("font-size: 18px; font-weight: 600;")
        form.addRow("", title)
        desc = QLabel("串口调试工作台\n插上就能发现 · 连上就能收发 · 直接在窗口中键入调试")
        desc.setObjectName("Muted")
        desc.setWordWrap(True)
        form.addRow("", desc)
        form.addRow("技术栈", QLabel("Python 3.12 · PySide6 · pyserial · SQLite"))
        form.addRow("数据目录", QLabel(str(paths.data_dir())))
        form.addRow("配置", QLabel(str(paths.config_path())))
        form.addRow("捕获", QLabel(str(paths.captures_dir())))
        lic = QLabel("界面与实现遵循《SerialBench 软件设计计划书 v1.1》的设计令牌与交互规范。")
        lic.setObjectName("Tiny")
        lic.setWordWrap(True)
        form.addRow("", lic)
        return w

    def _load(self) -> None:
        c = self.context.config
        self.theme_combo.setCurrentIndex(max(0, self.theme_combo.findData(c.get("general.theme", "dark"))))
        self.reduce_motion.setChecked(bool(c.get("general.reduce_motion", False)))
        self.restore_session.setChecked(bool(c.get("general.restore_session", True)))
        self.poll_interval.setValue(int(c.get("general.poll_interval_ms", 500)))
        self.font_size.setValue(int(c.get("terminal.font_size", 13)))
        self.max_lines.setValue(int(c.get("terminal.max_display_lines", 20000)))
        enc = str(c.get("terminal.default_encoding", "utf-8"))
        self.default_encoding.setCurrentText({"utf-8": "UTF-8", "gbk": "GBK", "latin-1": "Latin-1", "ascii": "ASCII"}.get(enc, "UTF-8"))
        idx = self.default_ending.findData(c.get("terminal.default_line_ending", "cr"))
        if idx >= 0:
            self.default_ending.setCurrentIndex(idx)
        self.soft_wrap.setChecked(bool(c.get("terminal.soft_wrap", False)))
        self.log_dir.setText(str(c.get("paths.log_dir") or paths.logs_dir()))
        self.capture_dir.setText(str(c.get("paths.capture_dir") or paths.captures_dir()))

    def _pick_dir(self, edit: QLineEdit) -> None:
        path = QFileDialog.getExistingDirectory(self, "选择目录", edit.text() or str(paths.data_dir()))
        if path:
            edit.setText(path)

    def _save(self) -> None:
        c = self.context.config
        c.set("general.theme", self.theme_combo.currentData())
        c.set("general.reduce_motion", self.reduce_motion.isChecked())
        c.set("general.restore_session", self.restore_session.isChecked())
        c.set("general.poll_interval_ms", self.poll_interval.value())
        c.set("terminal.font_size", self.font_size.value())
        c.set("terminal.max_display_lines", self.max_lines.value())
        c.set("terminal.default_encoding", {"UTF-8": "utf-8", "GBK": "gbk", "Latin-1": "latin-1", "ASCII": "ascii"}[self.default_encoding.currentText()])
        c.set("terminal.default_line_ending", self.default_ending.currentData())
        c.set("terminal.soft_wrap", self.soft_wrap.isChecked())
        c.set("paths.log_dir", self.log_dir.text())
        c.set("paths.capture_dir", self.capture_dir.text())
        if c.load_error and c.path.exists():
            backup = c.path.with_name(c.path.name + ".corrupt-" + datetime.now().strftime("%Y%m%d-%H%M%S") + ".bak")
            try:
                shutil.copy2(c.path, backup)
            except OSError as exc:
                toast(self.window(), f"原配置备份失败，未覆盖：{exc}", "danger")
                return
        try:
            c.save()
        except OSError as exc:
            toast(self.window(), f"设置保存失败：{exc}", "danger")
            return
        c.load_error = None
        self.context.set_theme(self.theme_combo.currentData())
        self.context.settings_changed.emit()
        self.accept()
        toast(self.window(), "设置已保存", "success")
