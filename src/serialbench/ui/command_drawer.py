from __future__ import annotations

"""指令编辑器抽屉与高危指令确认。"""

import copy

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from ..core import checksum as cks
from ..core import haier9603 as hc
from ..core.command import RISK_LABELS, CommandSpec
from ..core.matcher import parse_expect
from ..core.payload import LINE_ENDING_LABELS, build_payload, escape_bytes, format_hex, parse_hex
from ..core.session import PortSession
from . import theme
from .widgets import Banner, Divider, IconButton, Segmented, toast


EXPECT_TYPES = [
    ("none", "无"),
    ("contains", "包含"),
    ("equals", "相等"),
    ("regex", "正则"),
    ("hex", "HEX"),
    ("crc", "CRC"),
    ("json_path", "JSON"),
    ("silence", "静默"),
    ("byte_count", "字节数"),
]

RISK_ITEMS = [("read", "只读 read"), ("write", "写入 write"), ("destructive", "高危 destructive")]


def apply_command(cmd: CommandSpec, line_ending: str | None = None) -> CommandSpec:
    data = dict(cmd.__dict__)
    if line_ending:
        data["line_ending"] = line_ending
    return CommandSpec(**data)


class ConfirmDestructiveDialog(QDialog):
    def __init__(self, command: CommandSpec, device: str, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("确认发送高危指令")
        self.setMinimumWidth(520)
        t = theme.current()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 14)
        lay.setSpacing(10)
        title = QLabel(f"高危指令：{command.name}")
        title.setStyleSheet(f"font-size: 16px; font-weight: 600; color: {t.hex('danger')};")
        lay.addWidget(title)
        desc = QLabel("该指令被标记为 destructive，可能擦除数据、复位设备或改变硬件状态。请确认目标与字节无误。")
        desc.setWordWrap(True)
        desc.setObjectName("Muted")
        lay.addWidget(desc)
        card = QFrame()
        card.setObjectName("InspectorBlock")
        cl = QVBoxLayout(card)
        cl.setContentsMargins(12, 10, 12, 10)
        cl.setSpacing(6)
        for key, value in (
            ("目标端口", device),
            ("指令分组", command.group),
            ("风险等级", RISK_LABELS.get(command.risk_level, command.risk_level)),
        ):
            row = QHBoxLayout()
            k = QLabel(key)
            k.setObjectName("Muted")
            row.addWidget(k)
            row.addStretch(1)
            v = QLabel(value)
            row.addWidget(v)
            cl.addLayout(row)
        try:
            payload = command.payload_bytes()
        except Exception:
            payload = b""
        hex_label = QLabel("最终实际字节")
        hex_label.setObjectName("Tiny")
        cl.addWidget(hex_label)
        hex_view = QPlainTextEdit(format_hex(payload) or "（空）")
        hex_view.setReadOnly(True)
        hex_view.setFixedHeight(64)
        hex_view.setFont(theme.mono_font(12))
        cl.addWidget(hex_view)
        lay.addWidget(card)
        self.confirm_check = QCheckBox("我已确认目标设备与字节，了解可能的影响")
        lay.addWidget(self.confirm_check)
        btns = QHBoxLayout()
        btns.addStretch(1)
        cancel = QPushButton("取消")
        cancel.setDefault(True)
        cancel.clicked.connect(self.reject)
        btns.addWidget(cancel)
        ok = QPushButton("确认发送")
        ok.setProperty("kind", "danger")
        ok.setEnabled(False)
        ok.clicked.connect(self.accept)
        btns.addWidget(ok)
        lay.addLayout(btns)
        self.confirm_check.stateChanged.connect(lambda s: ok.setEnabled(bool(s)))
        self._ok = ok

    @classmethod
    def confirm(cls, parent, command: CommandSpec, device: str) -> bool:
        dlg = cls(command, device, parent)
        return dlg.exec() == QDialog.Accepted


class CommandDrawer(QFrame):
    saved = Signal(object, str)  # CommandSpec, id
    deleted = Signal(str)
    test_send = Signal(object)
    commands_changed = Signal()

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setObjectName("Drawer")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self._command_id = ""
        self._active_session: PortSession | None = None
        self._protocol: dict | None = None
        self._template_active = False
        self._template_loading = False
        self._syncing_payload = False
        self._template_errors: list[str] = []
        self.template_param_edits: dict[str, QLineEdit] = {}
        self._raw_expect: dict | None = None
        self._expect_untouched = False
        self._loading_expect = False
        self._save_ok: bool | None = None
        self._save_error = ""
        self._delete_ok: bool | None = None
        self._preview_timer = QTimer(self)
        self._preview_timer.setSingleShot(True)
        self._preview_timer.setInterval(120)
        self._preview_timer.timeout.connect(self._update_preview)
        self._build()
        self.setVisible(False)

    def _build(self) -> None:
        t = theme.current()
        self.setStyleSheet(
            f"QFrame#Drawer {{ background: {t.hex('surface')}; border-left: 1px solid {t.hex('border.strong')}; }}"
        )
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        head = QWidget()
        hl = QHBoxLayout(head)
        hl.setContentsMargins(16, 14, 10, 10)
        self.title = QLabel("新建指令")
        self.title.setObjectName("PageTitle")
        hl.addWidget(self.title)
        hl.addStretch(1)
        self.close_btn = IconButton("close", "关闭")
        self.close_btn.clicked.connect(self.close)
        hl.addWidget(self.close_btn)
        outer.addWidget(head)
        outer.addWidget(Divider())

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        body = QWidget()
        lay = QVBoxLayout(body)
        lay.setContentsMargins(16, 12, 16, 16)
        lay.setSpacing(10)

        # 基础
        lay.addWidget(self._label("名称与分组"))
        row = QHBoxLayout()
        self.name = QLineEdit()
        self.name.setPlaceholderText("如：读取温度")
        self.group = QComboBox()
        self.group.setEditable(True)
        self.group.setMinimumWidth(130)
        self.group.setToolTip("指令库分组")
        row.addWidget(self.name, 2)
        row.addWidget(self.group, 1)
        lay.addLayout(row)

        # 9603 协议模板
        lay.addWidget(self._label("9603 协议模板"))
        self.template_card = QFrame()
        self.template_card.setObjectName("SoftCard")
        tcl = QVBoxLayout(self.template_card)
        tcl.setContentsMargins(10, 8, 10, 8)
        tcl.setSpacing(6)
        tpl_row = QHBoxLayout()
        self.template_combo = QComboBox()
        self.template_combo.addItem("（不使用模板）", "")
        for tpl in hc.TEMPLATES:
            self.template_combo.addItem(
                f"{tpl.module} / {tpl.name}", tpl.key
            )
        self.template_combo.setToolTip("选择 9603 指令模板后填写参数，实时生成 12 字节帧并计算校验码")
        tpl_row.addWidget(self.template_combo, 1)
        self.template_clear_btn = QPushButton("清除模板")
        self.template_clear_btn.setProperty("kind", "subtle")
        self.template_clear_btn.clicked.connect(self._clear_template)
        tpl_row.addWidget(self.template_clear_btn)
        tcl.addLayout(tpl_row)
        self.template_fields_host = QWidget()
        self.template_fields_lay = QVBoxLayout(self.template_fields_host)
        self.template_fields_lay.setContentsMargins(0, 0, 0, 0)
        self.template_fields_lay.setSpacing(4)
        tcl.addWidget(self.template_fields_host)
        self.template_preview = QLabel("")
        self.template_preview.setWordWrap(True)
        self.template_preview.setFont(theme.mono_font(12))
        self.template_preview.setStyleSheet(
            f"background: {t.hex('canvas')}; border: 1px solid {t.hex('border')}; border-radius: 4px; padding: 6px;"
            f"color: {t.hex('text.secondary')};"
        )
        self.template_preview.setVisible(False)
        tcl.addWidget(self.template_preview)
        self.template_banner = Banner("", "danger")
        self.template_banner.setVisible(False)
        tcl.addWidget(self.template_banner)
        tpl_btns = QHBoxLayout()
        self.apply_template_btn = QPushButton("应用到载荷")
        self.apply_template_btn.setProperty("kind", "primary")
        self.apply_template_btn.setToolTip("把生成的 12 字节帧写入 HEX 载荷并记录模板参数")
        self.apply_template_btn.clicked.connect(self._apply_template)
        tpl_btns.addWidget(self.apply_template_btn)
        self.key_file_btn = QPushButton("从 Key 文件生成…")
        self.key_file_btn.setProperty("kind", "subtle")
        self.key_file_btn.setToolTip("根据 Key 文件生成完整烧录指令列表（仅生成，不自动发送）")
        self.key_file_btn.clicked.connect(self._open_key_generator)
        tpl_btns.addWidget(self.key_file_btn)
        tpl_btns.addStretch(1)
        tcl.addLayout(tpl_btns)
        self.template_combo.currentIndexChanged.connect(self._on_template_changed)
        lay.addWidget(self.template_card)

        # 载荷
        lay.addWidget(self._label("载荷"))
        row2 = QHBoxLayout()
        self.ptype = Segmented([("text", "文本"), ("hex", "HEX"), ("file", "文件")], current="text")
        self.ptype.changed.connect(self._on_type_changed)
        row2.addWidget(self.ptype)
        self.encoding = QComboBox()
        self.encoding.addItems(["UTF-8", "GBK", "Latin-1", "ASCII"])
        self.encoding.setFixedWidth(100)
        self.line_ending = QComboBox()
        for key, label in LINE_ENDING_LABELS.items():
            self.line_ending.addItem(f"行尾 {label}", key)
        self.line_ending.setFixedWidth(118)
        self.line_ending.setCurrentIndex(max(0, self.line_ending.findData("cr")))
        row2.addWidget(self.encoding)
        row2.addWidget(self.line_ending)
        row2.addStretch(1)
        lay.addLayout(row2)
        self.payload = QPlainTextEdit()
        self.payload.setPlaceholderText("支持 ${var} 模板变量；文本支持 \\r \\n \\t \\xNN 转义")
        self.payload.setFixedHeight(84)
        self.payload.setFont(theme.mono_font(13))
        self.payload.textChanged.connect(self._on_payload_edited)
        lay.addWidget(self.payload)
        self.file_row = QWidget()
        fl = QHBoxLayout(self.file_row)
        fl.setContentsMargins(0, 0, 0, 0)
        self.file_edit = QLineEdit()
        self.file_edit.setPlaceholderText("文件路径（发送时读取）")
        fl.addWidget(self.file_edit)
        self.file_row.setVisible(False)
        lay.addWidget(self.file_row)

        # 校验和
        self.checksum_box = QFrame()
        self.checksum_box.setObjectName("SoftCard")
        cbl = QVBoxLayout(self.checksum_box)
        cbl.setContentsMargins(10, 8, 10, 8)
        cbl.setSpacing(6)
        ck_head = QHBoxLayout()
        self.checksum_enable = QCheckBox("附加校验和（仅 HEX）")
        self.checksum_enable.stateChanged.connect(self._update_preview)
        ck_head.addWidget(self.checksum_enable)
        ck_head.addStretch(1)
        cbl.addLayout(ck_head)
        ck_row = QHBoxLayout()
        self.checksum_algo = QComboBox()
        for key in cks.ALGORITHMS:
            self.checksum_algo.addItem(cks.LABELS[key], key)
        self.checksum_place = QComboBox()
        self.checksum_place.addItem("附加到末尾", "append")
        self.checksum_place.addItem("插入到开头", "prepend")
        self.checksum_endian = QComboBox()
        self.checksum_endian.addItem("小端", "little")
        self.checksum_endian.addItem("大端", "big")
        for w in (self.checksum_algo, self.checksum_place, self.checksum_endian):
            ck_row.addWidget(w)
        cbl.addLayout(ck_row)
        for w in (self.checksum_algo, self.checksum_place, self.checksum_endian):
            w.currentIndexChanged.connect(self._update_preview)
        self.checksum_box.setVisible(False)
        lay.addWidget(self.checksum_box)

        # 期望响应
        lay.addWidget(self._label("期望响应"))
        exp_row = QHBoxLayout()
        self.expect_type = QComboBox()
        for key, label in EXPECT_TYPES:
            self.expect_type.addItem(label, key)
        self.expect_type.setFixedWidth(88)
        self.expect_type.currentIndexChanged.connect(self._on_expect_type)
        exp_row.addWidget(self.expect_type)
        self.expect_value = QLineEdit()
        self.expect_value.setPlaceholderText("期望内容 / 模式 / 路径")
        exp_row.addWidget(self.expect_value, 1)
        lay.addLayout(exp_row)
        self.json_row = QWidget()
        jl = QHBoxLayout(self.json_row)
        jl.setContentsMargins(0, 0, 0, 0)
        self.json_op = QComboBox()
        self.json_op.addItems(["==", "!=", ">", ">=", "<", "<=", "exists"])
        self.json_value = QLineEdit()
        self.json_value.setPlaceholderText("比较值")
        jl.addWidget(QLabel("操作"))
        jl.addWidget(self.json_op)
        jl.addWidget(self.json_value, 1)
        self.json_row.setVisible(False)
        lay.addWidget(self.json_row)
        self.byte_row = QWidget()
        bl = QHBoxLayout(self.byte_row)
        bl.setContentsMargins(0, 0, 0, 0)
        self.byte_op = QComboBox()
        self.byte_op.addItems([">=", "==", "<=", ">"])
        self.byte_value = QSpinBox()
        self.byte_value.setRange(0, 65536)
        self.byte_value.setValue(1)
        bl.addWidget(QLabel("字节数"))
        bl.addWidget(self.byte_op)
        bl.addWidget(self.byte_value)
        bl.addStretch(1)
        self.byte_row.setVisible(False)
        lay.addWidget(self.byte_row)
        self.capture_edit = QLineEdit()
        self.capture_edit.setPlaceholderText("捕获变量（仅正则）：temp=1, value=name")
        self.capture_edit.setVisible(False)
        lay.addWidget(self.capture_edit)
        self.expect_type.currentIndexChanged.connect(self._mark_expect_touched)
        self.expect_value.textChanged.connect(self._mark_expect_touched)
        self.capture_edit.textChanged.connect(self._mark_expect_touched)
        self.json_op.currentTextChanged.connect(self._mark_expect_touched)
        self.json_value.textChanged.connect(self._mark_expect_touched)
        self.byte_op.currentTextChanged.connect(self._mark_expect_touched)
        self.byte_value.valueChanged.connect(self._mark_expect_touched)

        # 匹配测试
        test_head = QHBoxLayout()
        test_head.addWidget(self._label("响应匹配测试"))
        test_head.addStretch(1)
        self.test_btn = QPushButton("测试匹配")
        self.test_btn.setProperty("kind", "subtle")
        self.test_btn.clicked.connect(self._test_match)
        test_head.addWidget(self.test_btn)
        lay.addLayout(test_head)
        self.test_input = QPlainTextEdit()
        self.test_input.setPlaceholderText("粘贴一段设备响应，验证匹配器是否命中…")
        self.test_input.setFixedHeight(58)
        self.test_input.setFont(theme.mono_font(12))
        lay.addWidget(self.test_input)
        self.test_result = QLabel("")
        self.test_result.setWordWrap(True)
        self.test_result.setObjectName("Tiny")
        lay.addWidget(self.test_result)

        # 超时与重试
        lay.addWidget(self._label("执行参数"))
        params = QHBoxLayout()
        self.timeout = QSpinBox()
        self.timeout.setRange(10, 600000)
        self.timeout.setValue(1000)
        self.timeout.setSuffix(" ms 超时")
        self.retries = QSpinBox()
        self.retries.setRange(0, 5)
        self.retries.setSuffix(" 次重试")
        self.risk = QComboBox()
        for key, label in RISK_ITEMS:
            self.risk.addItem(label, key)
        self.risk.setCurrentIndex(1)
        params.addWidget(self.timeout)
        params.addWidget(self.retries)
        params.addWidget(self.risk)
        lay.addLayout(params)

        row3 = QHBoxLayout()
        self.drain = QCheckBox("发送前清空接收缓冲")
        row3.addWidget(self.drain)
        self.tags = QLineEdit()
        self.tags.setPlaceholderText("标签，逗号分隔")
        row3.addWidget(self.tags, 1)
        lay.addLayout(row3)

        # 预览
        lay.addWidget(self._label("实际发送预览"))
        self.preview = QLabel("")
        self.preview.setWordWrap(True)
        self.preview.setFont(theme.mono_font(12))
        self.preview.setStyleSheet(
            f"background: {t.hex('canvas')}; border: 1px solid {t.hex('border')}; border-radius: 4px; padding: 8px;"
            f"color: {t.hex('text.secondary')};"
        )
        lay.addWidget(self.preview)
        self.frame_diag_row = QWidget()
        fdl = QHBoxLayout(self.frame_diag_row)
        fdl.setContentsMargins(0, 0, 0, 0)
        self.frame_diag = QLabel("")
        self.frame_diag.setWordWrap(True)
        self.frame_diag.setObjectName("Tiny")
        fdl.addWidget(self.frame_diag, 1)
        self.frame_fix_btn = QPushButton("修正校验字节")
        self.frame_fix_btn.setProperty("kind", "subtle")
        self.frame_fix_btn.clicked.connect(self._fix_checksum)
        fdl.addWidget(self.frame_fix_btn)
        self.frame_diag_row.setVisible(False)
        lay.addWidget(self.frame_diag_row)
        self.error = Banner("", "danger")
        self.error.setVisible(False)
        lay.addWidget(self.error)
        lay.addStretch(1)
        scroll.setWidget(body)
        outer.addWidget(scroll, 1)

        footer = QWidget()
        foot = QHBoxLayout(footer)
        foot.setContentsMargins(16, 10, 16, 12)
        foot.setSpacing(8)
        self.delete_btn = QPushButton("删除")
        self.delete_btn.setProperty("kind", "danger")
        self.delete_btn.clicked.connect(self._delete)
        self.delete_btn.setVisible(False)
        foot.addWidget(self.delete_btn)
        foot.addStretch(1)
        self.try_btn = QPushButton("试发送")
        self.try_btn.setToolTip("发送到当前已连接端口，结果不写入正式报告")
        self.try_btn.clicked.connect(self._try_send)
        foot.addWidget(self.try_btn)
        self.save_btn = QPushButton("保存")
        self.save_btn.setProperty("kind", "primary")
        self.save_btn.clicked.connect(self._save)
        foot.addWidget(self.save_btn)
        outer.addWidget(Divider())
        outer.addWidget(footer)
        self._on_expect_type()

    def _label(self, text: str) -> QLabel:
        lbl = QLabel(text)
        lbl.setObjectName("SectionTitle")
        return lbl

    def _on_type_changed(self, mode: str) -> None:
        self.checksum_box.setVisible(mode == "hex")
        self.file_row.setVisible(mode == "file")
        self.payload.setVisible(mode != "file")
        self._update_preview()

    def _mark_expect_touched(self, *_args) -> None:
        if not self._loading_expect:
            self._expect_untouched = False

    def _on_expect_type(self) -> None:
        key = self.expect_type.currentData()
        self.expect_value.setVisible(key not in ("none", "json_path", "byte_count", "silence"))
        self.json_row.setVisible(key == "json_path")
        self.byte_row.setVisible(key == "byte_count")
        self.capture_edit.setVisible(key == "regex")
        if key == "silence":
            self.expect_value.setVisible(True)
            self.expect_value.setPlaceholderText("静默时长 ms，如 200")
        elif key == "contains":
            self.expect_value.setPlaceholderText("期望包含的文本，如 OK")
        elif key == "equals":
            self.expect_value.setPlaceholderText("期望完全相等的文本")
        elif key == "regex":
            self.expect_value.setPlaceholderText("正则，如 ^TEMP=(-?\\d+\\.\\d+)C$")
        elif key == "hex":
            self.expect_value.setPlaceholderText("HEX 模式，如 01 03 04 ?? ?? ?? ?? ** **")
        elif key == "crc":
            self.expect_value.setPlaceholderText("算法,frame,endian，如 crc16_modbus,last,little")
        elif key == "json_path":
            self.expect_value.setPlaceholderText("JSON 路径，如 $.status")
        self._update_preview()

    # -- 9603 模板与校验 ---------------------------------------------------
    def _set_payload_text(self, text: str) -> None:
        self._syncing_payload = True
        try:
            self.payload.setPlainText(text)
        finally:
            self._syncing_payload = False

    def _on_payload_edited(self) -> None:
        if self._syncing_payload:
            return
        if self._template_active:
            self._template_active = False
            self._protocol = None
            self.template_banner.setVisible(False)
        self._preview_timer.start()

    def _current_template(self) -> hc.Hc9603Template | None:
        key = self.template_combo.currentData() or ""
        return hc.TEMPLATE_BY_KEY.get(key)

    def _clear_template_fields(self) -> None:
        self.template_param_edits.clear()
        while self.template_fields_lay.count():
            item = self.template_fields_lay.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()

    def _populate_template_fields(self, tpl: hc.Hc9603Template, params: dict | None = None) -> None:
        self._clear_template_fields()
        params = params or {}
        for f in tpl.fields:
            row_w = QWidget()
            rl = QHBoxLayout(row_w)
            rl.setContentsMargins(0, 0, 0, 0)
            lbl = QLabel(f.label)
            lbl.setObjectName("Muted")
            lbl.setWordWrap(True)
            edit = QLineEdit()
            edit.setFixedWidth(78)
            edit.setPlaceholderText("00~FF")
            edit.setToolTip("单字节 HEX 值 00~FF（十进制 0~255）")
            raw = params.get(f.name, f.default)
            try:
                value = hc.parse_byte_text(str(raw)) if isinstance(raw, str) else int(raw)
            except (ValueError, TypeError):
                value = f.default
            value = max(0, min(255, value))
            edit.setText(f"{value:02X}")
            edit.textChanged.connect(self._on_template_param_changed)
            rl.addWidget(lbl, 1)
            rl.addWidget(edit)
            self.template_fields_lay.addWidget(row_w)
            self.template_param_edits[f.name] = edit
        if not tpl.fields:
            lbl = QLabel("固定帧，无需参数")
            lbl.setObjectName("Tiny")
            self.template_fields_lay.addWidget(lbl)

    def _read_template_params(self, tpl: hc.Hc9603Template) -> tuple[dict[str, int], list[str]]:
        params: dict[str, int] = {}
        errors: list[str] = []
        for f in tpl.fields:
            edit = self.template_param_edits.get(f.name)
            text = edit.text() if edit else f"{f.default:02X}"
            try:
                params[f.name] = hc.parse_byte_text(text)
            except ValueError as exc:
                errors.append(f"{f.label}：{exc}")
        return params, errors

    def _render_template_state(self) -> tuple[hc.Hc9603Template | None, dict[str, int], bytes | None]:
        tpl = self._current_template()
        if tpl is None:
            self._template_errors = []
            self.template_preview.setText("")
            self.template_preview.setVisible(False)
            self.template_banner.setVisible(False)
            self.apply_template_btn.setEnabled(False)
            return None, {}, None
        self.apply_template_btn.setEnabled(True)
        params, errors = self._read_template_params(tpl)
        frame: bytes | None = None
        if not errors:
            try:
                frame = tpl.render(params)
            except Exception as exc:
                errors = [str(exc)]
        if errors or frame is None:
            self._template_errors = errors or ["模板生成失败"]
            self.template_preview.setText("—")
            self.template_preview.setVisible(True)
            self.template_banner.set_text("；".join(self._template_errors))
            self.template_banner.setVisible(True)
            return tpl, params, None
        self._template_errors = []
        self.template_banner.setVisible(False)
        self.template_preview.setVisible(True)
        self.template_preview.setText(
            f"{format_hex(frame)}\n校验 CS = {frame[10]:02X} · 长度 {len(frame)} B"
        )
        return tpl, params, frame

    def _sync_template_payload(self, tpl: hc.Hc9603Template, params: dict[str, int], frame: bytes) -> None:
        self._protocol = hc.template_protocol(tpl.key, params)
        text = format_hex(frame)
        changed = self.payload.toPlainText().strip().upper() != text.upper()
        if changed:
            self._set_payload_text(text)
        self._update_preview()

    def _on_template_changed(self, *_args) -> None:
        if self._template_loading:
            return
        tpl = self._current_template()
        if tpl is None:
            self._template_active = False
            self._protocol = None
            self._clear_template_fields()
            self._render_template_state()
            return
        self._template_loading = True
        try:
            self._populate_template_fields(tpl)
        finally:
            self._template_loading = False
        self._template_active = True
        self._apply_template()

    def _on_template_param_changed(self, *_args) -> None:
        if self._template_loading:
            return
        tpl, params, frame = self._render_template_state()
        if self._template_active and tpl is not None and frame is not None:
            self._sync_template_payload(tpl, params, frame)

    def _apply_template(self) -> None:
        tpl, params, frame = self._render_template_state()
        if tpl is None or frame is None:
            return
        self._template_active = True
        if self._payload_type() != "hex":
            self.ptype.select("hex", emit=False)
            self._on_type_changed("hex")
        idx = self.line_ending.findData("none")
        if idx >= 0:
            self.line_ending.setCurrentIndex(idx)
        self.checksum_enable.setChecked(False)
        if not self.name.text().strip():
            self.name.setText(tpl.name)
        group_text = self.group.currentText().strip()
        if not group_text or group_text == "默认":
            gidx = self.group.findText("海尔9603")
            if gidx < 0:
                self.group.addItem("海尔9603")
                gidx = self.group.findText("海尔9603")
            self.group.setCurrentIndex(gidx)
        if self.expect_type.currentData() == "none" and tpl.expect:
            self._load_expect(tpl.expect)
        self._sync_template_payload(tpl, params, frame)

    def _clear_template(self) -> None:
        self.template_combo.blockSignals(True)
        self.template_combo.setCurrentIndex(0)
        self.template_combo.blockSignals(False)
        self._template_active = False
        self._protocol = None
        self._clear_template_fields()
        self._render_template_state()

    def _load_protocol_metadata(self, meta: dict | None) -> None:
        reset = True
        self._template_loading = True
        self.template_combo.blockSignals(True)
        try:
            if isinstance(meta, dict) and meta.get("protocol") == "haier9603":
                key = str(meta.get("template") or "")
                idx = self.template_combo.findData(key)
                if key and idx >= 0:
                    tpl = hc.TEMPLATE_BY_KEY[key]
                    self.template_combo.setCurrentIndex(idx)
                    self._populate_template_fields(tpl, meta.get("params") or {})
                    self._template_active = True
                    self._protocol = dict(meta)
                    reset = False
            if reset:
                self.template_combo.setCurrentIndex(0)
                self._clear_template_fields()
                self._template_active = False
                self._protocol = None
        finally:
            self.template_combo.blockSignals(False)
            self._template_loading = False
        self._render_template_state()

    def _fix_checksum(self) -> None:
        if self._payload_type() != "hex":
            return
        try:
            data = parse_hex(self._payload_text())
            fixed = hc.fix_checksum(data)
        except Exception as exc:
            toast(self.window(), f"无法修正校验：{exc}", "danger")
            return
        self._template_active = False
        self._protocol = None
        self._set_payload_text(format_hex(fixed))
        self._update_preview()
        toast(self.window(), "已按 9603 公式修正校验字节", "success")

    def _open_key_generator(self) -> None:
        from .key_generator import KeyFileDialog

        dlg = KeyFileDialog(self.window(), db=getattr(self, "_db", None))
        dlg.commands_saved.connect(lambda *_args: self.commands_changed.emit())
        dlg.exec()

    # -- 数据 -------------------------------------------------------------
    def open_for_new(self, payload_type: str = "text", payload: str = "") -> None:
        self._command_id = ""
        self._raw_expect = None
        self._expect_untouched = False
        self.title.setText("新建指令")
        self.name.setText("")
        self.name.setPlaceholderText("如：读取温度")
        self._template_active = False
        self._protocol = None
        self.file_edit.setText("")
        if payload_type == "file":
            self.file_edit.setText(payload)
            self._set_payload_text("")
        else:
            self._set_payload_text(payload)
        self._loading_expect = True
        try:
            self.ptype.select(payload_type if payload_type in ("text", "hex", "file") else "text", emit=False)
            self._on_type_changed(self.ptype.value)
            self.expect_type.setCurrentIndex(0)
            self.expect_value.setText("")
            self.capture_edit.setText("")
            self.json_op.setCurrentText("==")
            self.json_value.setText("")
            self.byte_op.setCurrentText(">=")
            self.byte_value.setValue(1)
        finally:
            self._loading_expect = False
        self.timeout.setValue(1000)
        self.retries.setValue(0)
        self.risk.setCurrentIndex(1)
        self.tags.setText("")
        self.drain.setChecked(False)
        self.checksum_enable.setChecked(False)
        self.delete_btn.setVisible(False)
        self.test_result.setText("")
        self.test_input.clear()
        self._reload_groups()
        self._load_protocol_metadata(None)
        self._update_preview()
        self.show_drawer()
        self.name.setFocus()

    def open_for_edit(self, cmd: CommandSpec) -> None:
        self._command_id = cmd.id
        self._raw_expect = copy.deepcopy(cmd.expect) if cmd.expect else None
        self._expect_untouched = bool(cmd.expect)
        self.title.setText("编辑指令")
        self.name.setText(cmd.name)
        group = cmd.group or "默认"
        self._reload_groups()
        idx = self.group.findText(group)
        if idx < 0:
            self.group.addItem(group)
            idx = self.group.findText(group)
        self.group.setCurrentIndex(idx)
        self.ptype.select(cmd.payload_type, emit=False)
        self._on_type_changed(cmd.payload_type)
        if cmd.payload_type == "file":
            self.file_edit.setText(cmd.payload)
        else:
            self._set_payload_text(cmd.payload)
        enc_idx = self.encoding.findText({"utf-8": "UTF-8", "gbk": "GBK", "latin-1": "Latin-1", "ascii": "ASCII"}.get(cmd.encoding, "UTF-8"))
        if enc_idx >= 0:
            self.encoding.setCurrentIndex(enc_idx)
        le_idx = self.line_ending.findData(cmd.line_ending)
        if le_idx >= 0:
            self.line_ending.setCurrentIndex(le_idx)
        self.timeout.setValue(cmd.timeout_ms)
        self.retries.setValue(cmd.retries)
        risk_idx = self.risk.findData(cmd.risk_level)
        if risk_idx >= 0:
            self.risk.setCurrentIndex(risk_idx)
        self.tags.setText(cmd.tags)
        self.drain.setChecked(cmd.drain_before_send)
        self._load_expect(cmd.expect)
        self._load_protocol_metadata(cmd.protocol)
        ck = cmd.checksum or {}
        self.checksum_enable.setChecked(bool(ck))
        if ck:
            for combo, key in ((self.checksum_algo, "algorithm"), (self.checksum_place, "placement"), (self.checksum_endian, "endian")):
                i = combo.findData(ck.get(key))
                if i >= 0:
                    combo.setCurrentIndex(i)
        self.delete_btn.setVisible(bool(cmd.id))
        self._update_preview()
        self.show_drawer()

    def _load_expect(self, expect: dict | None) -> None:
        self._loading_expect = True
        try:
            self.expect_type.setCurrentIndex(0)
            self.expect_value.setText("")
            self.capture_edit.setText("")
            if not expect:
                return
            mapping = {
                "contains": "contains",
                "equals": "equals",
                "regex": "regex",
                "hex": "hex",
                "crc": "crc",
                "json_path": "json_path",
                "silence": "silence",
                "byte_count": "byte_count",
            }
            kind = ""
            for key in mapping:
                if key in expect:
                    kind = mapping[key]
                    break
            if not kind:
                # matchers 数组或顶层 type 对象等高级结构由 _raw_expect 原样保留
                return
            idx = self.expect_type.findData(kind)
            if idx >= 0:
                self.expect_type.setCurrentIndex(idx)
            value = expect.get(kind)
            if kind in ("contains", "equals"):
                self.expect_value.setText(str(value if not isinstance(value, dict) else value.get("text", "")))
            elif kind == "regex":
                if isinstance(value, dict):
                    self.expect_value.setText(str(value.get("pattern", "")))
                else:
                    self.expect_value.setText(str(value))
            elif kind == "hex":
                self.expect_value.setText(str(value.get("pattern", "")) if isinstance(value, dict) else str(value))
            elif kind == "crc":
                d = value if isinstance(value, dict) else {"algorithm": str(value)}
                parts = [str(d.get("algorithm", "crc16_modbus")), str(d.get("frame", "last")), str(d.get("endian", "little"))]
                self.expect_value.setText(", ".join(parts))
            elif kind == "json_path":
                d = value if isinstance(value, dict) else {}
                self.expect_value.setText(str(d.get("path", "")))
                self.json_op.setCurrentText(str(d.get("op", "==")))
                self.json_value.setText(str(d.get("value", "")))
            elif kind == "silence":
                self.expect_value.setText(str(value.get("duration_ms", value)) if isinstance(value, dict) else str(value))
            elif kind == "byte_count":
                d = value if isinstance(value, dict) else {}
                self.byte_op.setCurrentText(str(d.get("op", ">=")))
                try:
                    self.byte_value.setValue(int(d.get("value", value if not isinstance(value, dict) else 1)))
                except (TypeError, ValueError):
                    self.byte_value.setValue(1)
            capture = expect.get("capture")
            if capture:
                self.capture_edit.setText(", ".join(f"{k}={v}" for k, v in capture.items()))
        finally:
            self._loading_expect = False

    def _collect_expect(self) -> dict | None:
        if self._expect_untouched and self._raw_expect is not None:
            return copy.deepcopy(self._raw_expect)
        kind = self.expect_type.currentData()
        if kind == "none":
            return None
        expect: dict = {}
        if kind in ("contains", "equals", "regex", "hex", "silence", "crc"):
            text = self.expect_value.text()
            if kind == "silence":
                try:
                    expect["silence"] = {"duration_ms": int(text or 200)}
                except ValueError:
                    expect["silence"] = 200
            elif kind == "hex":
                expect["hex"] = {"pattern": text}
            elif kind == "crc":
                parts = [p.strip() for p in text.split(",") if p.strip()]
                d: dict = {"algorithm": parts[0] if parts else "crc16_modbus"}
                if len(parts) > 1:
                    d["frame"] = parts[1]
                if len(parts) > 2:
                    d["endian"] = parts[2]
                expect["crc"] = d
            else:
                expect[kind] = text
            if kind == "regex":
                capture = {}
                for part in self.capture_edit.text().split(","):
                    if "=" in part:
                        k, v = part.split("=", 1)
                        v = v.strip()
                        capture[k.strip()] = int(v) if v.isdigit() else v
                if capture:
                    if isinstance(expect.get("regex"), dict):
                        expect["regex"]["capture"] = capture
                    else:
                        expect["regex"] = {"pattern": expect["regex"], "capture": capture}
        elif kind == "json_path":
            expect["json_path"] = {
                "path": self.expect_value.text(),
                "op": self.json_op.currentText(),
                "value": self.json_value.text(),
            }
        elif kind == "byte_count":
            expect["byte_count"] = {"op": self.byte_op.currentText(), "value": self.byte_value.value()}
        return expect

    def _payload_type(self) -> str:
        return self.ptype.value

    def _payload_text(self) -> str:
        return self.file_edit.text() if self._payload_type() == "file" else self.payload.toPlainText()

    def _payload_bytes(self) -> bytes:
        ptype = self._payload_type()
        text = self._payload_text()
        ck = None
        if self.checksum_enable.isChecked() and ptype == "hex":
            ck = {
                "algorithm": self.checksum_algo.currentData(),
                "placement": self.checksum_place.currentData(),
                "endian": self.checksum_endian.currentData(),
            }
        enc = {"UTF-8": "utf-8", "GBK": "gbk", "Latin-1": "latin-1", "ASCII": "ascii"}[self.encoding.currentText()]
        return build_payload(
            ptype,
            text,
            enc,
            self.line_ending.currentData() or "cr",
            ck["algorithm"] if ck else None,
            ck["placement"] if ck else "append",
            ck["endian"] if ck else "little",
        )

    def _update_preview(self) -> None:
        self._preview_timer.stop()
        diag = ""
        diag_ok = True
        fixable = False
        try:
            data = self._payload_bytes()
            preview = format_hex(data[:40])[:120] if self._payload_type() == "hex" else escape_bytes(data[:120])[:120]
            self.preview.setText(f"{preview or '（空载荷）'}\n{len(data)} B · {self.encoding.currentText()} · {self.line_ending.currentText().upper()}")
            self.error.setVisible(False)
            if self._payload_type() == "hex" and len(data) == hc.FRAME_LEN and (data[0] == hc.HEADER or data[-1] == hc.TAIL):
                chk = hc.check_frame(data)
                if chk.frame_like:
                    diag = f"9603 {chk.detail}"
                    diag_ok = chk.valid
                    fixable = not chk.valid
                else:
                    diag = f"9603 帧格式：{chk.detail}"
                    diag_ok = False
        except Exception as exc:
            self.preview.setText("—")
            self.error.set_text(str(exc))
            self.error.setVisible(True)
        self.frame_diag_row.setVisible(bool(diag))
        if diag:
            color = theme.current().hex("success" if diag_ok else "danger")
            self.frame_diag.setText(diag)
            self.frame_diag.setStyleSheet(f"color: {color};")
            self.frame_fix_btn.setVisible(fixable)

    def _spec(self) -> CommandSpec:
        return CommandSpec(
            id=self._command_id,
            name=self.name.text().strip(),
            group=self.group.currentText().strip() or "默认",
            payload_type=self._payload_type(),
            payload=self._payload_text(),
            encoding={"UTF-8": "utf-8", "GBK": "gbk", "Latin-1": "latin-1", "ASCII": "ascii"}[self.encoding.currentText()],
            line_ending=self.line_ending.currentData() or "cr",
            expect=self._collect_expect(),
            timeout_ms=self.timeout.value(),
            retries=self.retries.value(),
            drain_before_send=self.drain.isChecked(),
            risk_level=self.risk.currentData(),
            tags=self.tags.text(),
            checksum={
                "algorithm": self.checksum_algo.currentData(),
                "placement": self.checksum_place.currentData(),
                "endian": self.checksum_endian.currentData(),
            }
            if self.checksum_enable.isChecked()
            else None,
            protocol=self._protocol if self._template_active else None,
        )

    def _validate(self) -> bool:
        spec = self._spec()
        errors = []
        if self._template_active and self._template_errors:
            errors.extend(self._template_errors)
        if not spec.name:
            errors.append("名称必填")
        if not spec.payload.strip():
            errors.append("载荷不能为空")
        try:
            data = spec.payload_bytes()
            if spec.payload_type == "hex":
                chk = hc.check_frame(data)
                if chk.frame_like and not chk.valid:
                    errors.append(f"9603 校验错误：当前 {chk.existing:02X}，应为 {chk.expected:02X}，请点击「修正校验字节」")
        except Exception as exc:
            errors.append(f"载荷无效：{exc}")
        if spec.expect:
            try:
                es = parse_expect(spec.expect, spec.timeout_ms)
                for m in es.matchers:
                    errors.extend(m.validate())
            except ValueError as exc:
                errors.append(f"期望响应无效：{exc}")
        if errors:
            self.error.set_text("；".join(errors))
            self.error.setVisible(True)
            return False
        return True

    def set_save_result(self, ok: bool, error: str = "") -> None:
        self._save_ok = bool(ok)
        self._save_error = error

    def set_delete_result(self, ok: bool) -> None:
        self._delete_ok = bool(ok)

    def _save(self) -> None:
        if not self._validate():
            return
        spec = self._spec()
        self._save_ok = None
        self._save_error = ""
        self.saved.emit(spec, self._command_id)
        if self._save_ok is False:
            self.error.set_text(self._save_error or "保存失败")
            self.error.setVisible(True)
            return
        self.close()

    def _delete(self) -> None:
        if self._command_id and self.deleted:
            self._delete_ok = None
            self.deleted.emit(self._command_id)
            if self._delete_ok is False:
                return
            self.close()

    def _try_send(self) -> None:
        if not self._validate():
            return
        self.test_send.emit(self._spec())

    def _test_match(self) -> None:
        spec = self._spec()
        if not spec.expect:
            self.test_result.setText("未设置期望响应")
            return
        raw = self.test_input.toPlainText()
        try:
            data = parse_hex(raw) if all(c in "0123456789abcdefABCDEF \t\r\n0x,:;-" for c in raw) and raw.strip() else raw.encode("utf-8")
        except ValueError:
            data = raw.encode("utf-8")
        try:
            es = parse_expect(spec.expect, spec.timeout_ms)
            results = []
            for m in es.matchers:
                result = m.match(data, "utf-8")
                results.append(result)
            ok = all(r.matched for r in results)
            detail = "；".join(r.detail for r in results)
            t = theme.current()
            self.test_result.setStyleSheet(f"color: {t.hex('success' if ok else 'danger')}; font-size: 12px;")
            self.test_result.setText(("✓ 命中 · " if ok else "✕ 未命中 · ") + detail)
        except Exception as exc:
            self.test_result.setStyleSheet(f"color: {theme.current().hex('danger')}; font-size: 12px;")
            self.test_result.setText(f"匹配器配置错误：{exc}")

    def _reload_groups(self) -> None:
        current = self.group.currentText() if self.group.count() else "默认"
        self.group.clear()
        groups = [g for g, _n in self.context_groups()]
        for g in groups or ["默认"]:
            self.group.addItem(g)
        idx = self.group.findText(current)
        if idx >= 0:
            self.group.setCurrentIndex(idx)

    def context_groups(self) -> list[tuple[str, int]]:
        db = getattr(self, "_db", None)
        if db is None:
            return [("默认", 0)]
        try:
            return db.command_groups()
        except Exception:
            return [("默认", 0)]

    def set_db(self, db) -> None:
        self._db = db

    # -- 显示 -------------------------------------------------------------
    def show_drawer(self) -> None:
        parent = self.parentWidget()
        if parent:
            self.setGeometry(parent.width() - self.width(), 0, self.width(), parent.height())
        self.setVisible(True)
        self.raise_()
        self.setFocus()

    def close(self) -> None:
        self.setVisible(False)

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key_Escape:
            self.close()
        else:
            super().keyPressEvent(event)
