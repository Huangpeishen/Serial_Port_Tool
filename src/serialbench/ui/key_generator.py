from __future__ import annotations

"""海尔 9603 Key 文件生成指令对话框（仅生成列表，不自动发送）。"""

from pathlib import Path

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QColor, QGuiApplication
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from ..core import haier9603 as hc
from . import theme
from .widgets import Banner, toast


class KeyFileDialog(QDialog):
    commands_saved = Signal(int, int, int)

    def __init__(self, parent=None, db=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("9603 Key 文件生成指令")
        self.resize(1000, 700)
        self.db = db
        self.sequence: hc.KeySequence | None = None
        self._file_path = ""
        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(250)
        self._save_timer.timeout.connect(self.save_generated_commands)
        self._options_timer = QTimer(self)
        self._options_timer.setSingleShot(True)
        self._options_timer.setInterval(200)
        self._options_timer.timeout.connect(self._generate)
        self._build()

    def _build(self) -> None:
        t = theme.current()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(10)
        title = QLabel("海尔 9603 Key 文件 → 烧录指令列表")
        title.setObjectName("PageTitle")
        lay.addWidget(title)
        hint = QLabel(
            "MAC/HDCP/CI 生成顺序：name信息 → name传输 → 内容信息 → 内容 → MD5信息 → MD5 → MD5校验烧录；"
            "Netflix 无 name 帧，顺序为内容信息 → 内容 → MD5信息 → MD5 → MD5校验烧录。"
            "12 字节短帧：55 CMD SUB line value1..value6 CS FE · 每数据位 0~255 · 6 字节/行 · line 从 0 开始 · "
            "MD5 使用 16 字节原始值 · 余数 0 表示整除 · Netflix 始终按原文原始字节（含末尾换行，不做 ASCII HEX 转换）发送，"
            "支持单文件 idfile 或 9603lite 目录 ESNID+KpeKph（ESNID 后加单个换行 LF，再原样拼接 KpeKph，KpeKph 字节不修改）；"
            "Netflix 内容使用长帧 55 9A 12 line len data CS FE；"
            "HDCP/CI（55 98）内容数据使用长帧 55 98 03 line len data CS FE"
            "（单帧 ≤255 字节），name/MD5/校验烧录仍为 12 字节短帧，校验均为累加取补 · 其他 Key 类型自动识别："
            "全部为可打印 ASCII/空白则按 HEX 文本转换，非 ASCII 按原始字节发送；ASCII 非 HEX 会报错 · 仅生成并入库指令，不自动发送"
        )
        hint.setObjectName("Tiny")
        hint.setWordWrap(True)
        lay.addWidget(hint)

        row1 = QHBoxLayout()
        row1.addWidget(QLabel("Key 类型"))
        self.kind_combo = QComboBox()
        for kind in hc.KEY_KINDS:
            self.kind_combo.addItem(kind.label, kind.key)
        row1.addWidget(self.kind_combo)
        row1.addSpacing(12)
        row1.addWidget(QLabel("Key 文件"))
        self.file_edit = QLineEdit()
        self.file_edit.setReadOnly(True)
        self.file_edit.setPlaceholderText("选择要生成指令的 Key 文件")
        row1.addWidget(self.file_edit, 1)
        self.pick_btn = QPushButton("选择文件…")
        self.pick_btn.setProperty("kind", "subtle")
        self.pick_btn.clicked.connect(self._pick_file)
        row1.addWidget(self.pick_btn)
        self.pick_dir_btn = QPushButton("选择目录…")
        self.pick_dir_btn.setProperty("kind", "subtle")
        self.pick_dir_btn.setToolTip("选择含 ESNID + KpeKph 的 9603lite Netflix Key 目录")
        self.pick_dir_btn.clicked.connect(self._pick_directory)
        row1.addWidget(self.pick_dir_btn)
        lay.addLayout(row1)

        row2 = QHBoxLayout()
        self.name_label = QLabel("名称（名称帧）")
        row2.addWidget(self.name_label)
        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText("默认取文件名")
        row2.addWidget(self.name_edit, 1)
        row2.addSpacing(12)
        self.burn_label = QLabel("烧录类型 value1")
        row2.addWidget(self.burn_label)
        self.burn_edit = QLineEdit("00")
        self.burn_edit.setFixedWidth(64)
        self.burn_edit.setPlaceholderText("00~FF")
        self.burn_edit.setToolTip("单字节 HEX 值 00~FF（MAC 校验烧录帧 value1）")
        row2.addWidget(self.burn_edit)
        lay.addLayout(row2)

        self.summary = QLabel("请选择 Key 文件和 Key 类型")
        self.summary.setObjectName("Muted")
        self.summary.setWordWrap(True)
        lay.addWidget(self.summary)
        self.save_status = QLabel("")
        self.save_status.setObjectName("Tiny")
        self.save_status.setWordWrap(True)
        lay.addWidget(self.save_status)

        self.error = Banner("", "danger")
        self.error.setVisible(False)
        lay.addWidget(self.error)

        self.table = QTableWidget(0, 7)
        self.table.setHorizontalHeaderLabels(["#", "阶段", "命令", "行号", "帧 HEX", "校验", "预期返回"])
        self.table.setShowGrid(False)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(28)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.table.setWordWrap(False)
        self.table.setFont(theme.mono_font(12))
        header = self.table.horizontalHeader()
        for col in (0, 1, 2, 3, 5):
            header.setSectionResizeMode(col, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(4, QHeaderView.Stretch)
        header.setSectionResizeMode(6, QHeaderView.Stretch)
        lay.addWidget(self.table, 1)

        footer = QHBoxLayout()
        self.copy_selected_btn = QPushButton("复制选中")
        self.copy_selected_btn.setProperty("kind", "subtle")
        self.copy_selected_btn.clicked.connect(self._copy_selected)
        footer.addWidget(self.copy_selected_btn)
        self.copy_all_btn = QPushButton("复制全部")
        self.copy_all_btn.setProperty("kind", "subtle")
        self.copy_all_btn.clicked.connect(self._copy_all)
        footer.addWidget(self.copy_all_btn)
        self.export_btn = QPushButton("导出 YAML")
        self.export_btn.setProperty("kind", "primary")
        self.export_btn.clicked.connect(self._export_yaml)
        footer.addWidget(self.export_btn)
        footer.addStretch(1)
        close_btn = QPushButton("关闭")
        close_btn.clicked.connect(self.accept)
        footer.addWidget(close_btn)
        lay.addLayout(footer)

        self.kind_combo.currentIndexChanged.connect(self._on_kind_changed)
        self.name_edit.textChanged.connect(self._on_options_changed)
        self.burn_edit.textChanged.connect(self._on_options_changed)
        self._update_option_visibility()
        self._set_actions_enabled(False)

    def _set_actions_enabled(self, enabled: bool) -> None:
        for btn in (self.copy_selected_btn, self.copy_all_btn, self.export_btn):
            btn.setEnabled(enabled)

    def current_kind(self) -> hc.KeyKind:
        key = self.kind_combo.currentData() or hc.KEY_KINDS[0].key
        return hc.KEY_KIND_BY_KEY[key]

    def _update_option_visibility(self) -> None:
        kind = self.current_kind()
        show_name = kind.has_name
        self.name_label.setVisible(show_name)
        self.name_edit.setVisible(show_name)
        show_burn = kind.key == "MAC"
        self.burn_label.setVisible(show_burn)
        self.burn_edit.setVisible(show_burn)

    def _on_kind_changed(self, *_args) -> None:
        self._update_option_visibility()
        self._generate()

    def _on_options_changed(self, *_args) -> None:
        if self._file_path:
            self._options_timer.start()

    def _pick_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "选择 Key 文件", "", "所有文件 (*);;Key 文件 (*.bin *.key *.txt *.json)")
        if path:
            self.set_file(path)

    def _pick_directory(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "选择 Key 目录（含 ESNID + KpeKph）")
        if path:
            self.set_file(path)

    @staticmethod
    def _find_child(directory: Path, name: str) -> Path | None:
        exact = directory / name
        if exact.is_file():
            return exact
        target = name.casefold()
        try:
            for child in directory.iterdir():
                if child.is_file() and child.name.casefold() == target:
                    return child
        except OSError:
            return None
        return None

    def _load_netflix_source(self, path: Path) -> tuple[bytes, tuple[int, int] | None]:
        """读取 Netflix 单文件 idfile 或 9603lite 双文件 ESNID+KpeKph（ESNID + LF + KpeKph）。"""
        if path.is_dir():
            esnid = self._find_child(path, "ESNID")
            kpekph = self._find_child(path, "KpeKph")
            if esnid is not None and kpekph is not None:
                esnid_bytes = esnid.read_bytes()
                kpekph_bytes = kpekph.read_bytes()
                return hc.combine_netflix_key_content(esnid_bytes, kpekph_bytes), (len(esnid_bytes), len(kpekph_bytes))
            idfile = self._find_child(path, "idfile")
            if idfile is not None:
                return idfile.read_bytes(), None
            missing = []
            if esnid is None:
                missing.append("ESNID")
            if kpekph is None:
                missing.append("KpeKph")
            raise ValueError(f"目录缺少 Netflix Key 文件：{'、'.join(missing)}（或 idfile）")
        if path.name.casefold() in ("esnid", "kpekph"):
            esnid = self._find_child(path.parent, "ESNID")
            kpekph = self._find_child(path.parent, "KpeKph")
            if esnid is None:
                raise ValueError("同目录缺少 ESNID 文件")
            if kpekph is None:
                raise ValueError("同目录缺少 KpeKph 文件")
            esnid_bytes = esnid.read_bytes()
            kpekph_bytes = kpekph.read_bytes()
            return hc.combine_netflix_key_content(esnid_bytes, kpekph_bytes), (len(esnid_bytes), len(kpekph_bytes))
        return path.read_bytes(), None

    def set_file(self, path: str) -> None:
        self._file_path = path
        p = Path(path)
        self.file_edit.setText(path)
        is_pair_input = p.is_dir() or p.name.casefold() in ("esnid", "kpekph")
        if is_pair_input:
            idx = self.kind_combo.findData("NETFLIX")
            if idx >= 0 and self.kind_combo.currentData() != "NETFLIX":
                self.kind_combo.blockSignals(True)
                self.kind_combo.setCurrentIndex(idx)
                self.kind_combo.blockSignals(False)
                self._update_option_visibility()
        self.name_edit.blockSignals(True)
        self.name_edit.setText(p.name)
        self.name_edit.blockSignals(False)
        self._generate()

    def _generate(self) -> None:
        self._save_timer.stop()
        self._options_timer.stop()
        if not self._file_path:
            self.sequence = None
            self._populate_table()
            self.summary.setText("请选择 Key 文件和 Key 类型")
            self.save_status.setText("")
            self.error.setVisible(False)
            self._set_actions_enabled(False)
            return
        try:
            path = Path(self._file_path)
            kind = self.current_kind()
            is_pair_input = path.is_dir() or path.name.casefold() in ("esnid", "kpekph")
            if is_pair_input and kind.family != "netflix":
                raise ValueError("ESNID/KpeKph（或目录）是 Netflix 双文件 Key，请将 Key 类型切换为 Netflix")
            pair_sizes: tuple[int, int] | None = None
            if kind.family == "netflix":
                content, pair_sizes = self._load_netflix_source(path)
            else:
                content = path.read_bytes()
            burn_type = hc.parse_byte_text(self.burn_edit.text() or "00") if kind.key == "MAC" else None
            name = self.name_edit.text().strip()
            seq = hc.generate_key_sequence(content, kind.key, name, burn_type)
        except Exception as exc:
            self.sequence = None
            self._populate_table()
            self.error.set_text(str(exc))
            self.error.setVisible(True)
            self.summary.setText("生成失败")
            if self.db is not None:
                self.save_status.setText("生成失败，指令库中的旧批次保持不变")
                self.save_status.setStyleSheet(f"color: {theme.current().hex('danger')};")
            else:
                self.save_status.setText("")
            self._set_actions_enabled(False)
            return
        self.sequence = seq
        self.error.setVisible(False)
        self._populate_table()
        if seq.kind.family == "netflix":
            if pair_sizes is not None:
                source_text = (
                    f"ESNID {pair_sizes[0]} B + KpeKph {pair_sizes[1]} B → 原文 {len(seq.content)} B（长帧）"
                )
            else:
                source_text = f"文件 {seq.raw_size} B → 原文 {len(seq.content)} B（长帧）"
            self.summary.setText(
                f"Key 类型：{seq.kind.label} · {source_text} · "
                f"内容 {seq.content_segments} 段（长帧） · MD5(16B)：{seq.md5_hex} · 共生成 {len(seq.frames)} 帧"
            )
        else:
            fmt_label = "ASCII HEX" if seq.content_format == "ascii_hex" else "二进制"
            long_note = "（长帧）" if seq.kind.long_content else ""
            self.summary.setText(
                f"Key 类型：{seq.kind.label} · 文件 {seq.raw_size} B → 内容 {len(seq.content)} B（{fmt_label}） · "
                f"内容 {seq.content_segments} 段{long_note} · MD5(16B)：{seq.md5_hex} · 共生成 {len(seq.frames)} 帧"
            )
        self._set_actions_enabled(True)
        if self.db is not None:
            self.save_status.setStyleSheet(f"color: {theme.current().hex('text.tertiary')};")
            self.save_status.setText(f"正在自动保存 {len(seq.frames)} 条指令到指令库…")
            self._save_timer.start()
        else:
            self.save_status.setText("")

    def save_generated_commands(self):
        """将当前生成的指令按 Key 类型整批写入指令库（同名覆盖、旧行清理）。"""
        self._save_timer.stop()
        if self.db is None or self.sequence is None:
            return None
        try:
            specs = self.sequence.to_command_specs()
            meta = self.sequence.generation_protocol()
            result = self.db.replace_generated_commands(
                group="海尔9603",
                generator=meta["generator"],
                key_type=meta["key_type"],
                commands=specs,
            )
        except Exception as exc:
            self.save_status.setStyleSheet(f"color: {theme.current().hex('danger')};")
            self.save_status.setText(f"自动保存到指令库失败：{exc}")
            return None
        self.save_status.setStyleSheet(f"color: {theme.current().hex('success')};")
        self.save_status.setText(
            f"已自动保存到指令库：新增 {result.created} 条、更新 {result.updated} 条、清理旧指令 {result.removed} 条（本批 {len(specs)} 帧）"
        )
        self.commands_saved.emit(result.created, result.updated, result.removed)
        return result

    def _flush_pending_generation(self) -> None:
        if self._options_timer.isActive():
            self._options_timer.stop()
            self._generate()

    def accept(self) -> None:
        self._flush_pending_generation()
        if self._save_timer.isActive():
            self.save_generated_commands()
        super().accept()

    def reject(self) -> None:
        self._flush_pending_generation()
        if self._save_timer.isActive():
            self.save_generated_commands()
        super().reject()

    def closeEvent(self, event) -> None:
        self._flush_pending_generation()
        if self._save_timer.isActive():
            self.save_generated_commands()
        super().closeEvent(event)

    def _populate_table(self) -> None:
        self.table.setUpdatesEnabled(False)
        try:
            self._populate_table_rows()
        finally:
            self.table.setUpdatesEnabled(True)

    def _populate_table_rows(self) -> None:
        self.table.setRowCount(0)
        if self.sequence is None:
            return
        t = theme.current()
        self.table.setRowCount(len(self.sequence.frames))
        for r, gf in enumerate(self.sequence.frames):
            check = hc.check_frame(gf.frame)
            values = [
                str(gf.seq),
                gf.stage,
                gf.name,
                "" if gf.line is None else str(gf.line),
                gf.frame.hex(" ").upper(),
                "✓ OK" if check.valid else "✗ 错误",
                self._expect_text(gf),
            ]
            for c, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setFlags(item.flags() & ~Qt.ItemIsEditable)
                if c == 5:
                    item.setForeground(QColor(t.hex("success" if check.valid else "danger")))
                if c == 4:
                    tip = gf.frame.hex(" ").upper()
                    if gf.note:
                        tip += "\n" + gf.note
                    item.setToolTip(tip)
                if c == 2:
                    item.setToolTip(f"55 {gf.cmd:02X} {gf.sub:02X}")
                if c == 6 and gf.note:
                    item.setToolTip(gf.note)
                self.table.setItem(r, c, item)

    @staticmethod
    def _expect_text(gf: hc.GeneratedFrame) -> str:
        if not gf.expect:
            return "—"
        pattern = str((gf.expect.get("hex") or {}).get("pattern", ""))
        if pattern.upper() == hc.ACK_HEX:
            return "ACK（55 B0…50 FE）"
        if pattern.upper() in (hc.VERIFY_PATTERN.upper(), hc.VERIFY_TRUE_FRAME.hex(" ").upper()):
            return "true / false"
        if not pattern:
            return "—"
        return pattern if len(pattern) <= 26 else pattern[:23] + "…"

    def all_hex_lines(self) -> list[str]:
        if self.sequence is None:
            return []
        return [gf.frame.hex(" ").upper() for gf in self.sequence.frames]

    def selected_hex_lines(self) -> list[str]:
        if self.sequence is None:
            return []
        rows = sorted({idx.row() for idx in self.table.selectionModel().selectedRows()})
        return [self.sequence.frames[r].frame.hex(" ").upper() for r in rows if 0 <= r < len(self.sequence.frames)]

    def _copy_lines(self, lines: list[str]) -> None:
        if not lines:
            toast(self, "没有可复制的指令", "info")
            return
        clipboard = QGuiApplication.clipboard()
        if clipboard is not None:
            clipboard.setText("\n".join(lines))
        toast(self, f"已复制 {len(lines)} 条帧 HEX", "success")

    def _copy_selected(self) -> None:
        self._copy_lines(self.selected_hex_lines())

    def _copy_all(self) -> None:
        self._copy_lines(self.all_hex_lines())

    def export_yaml(self, path: str | Path) -> int:
        if self.sequence is None:
            raise ValueError("尚未生成 Key 指令")
        import yaml

        data = {"commands": self.sequence.to_yaml_commands()}
        Path(path).write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")
        return len(self.sequence.frames)

    def _export_yaml(self) -> None:
        if self.sequence is None:
            return
        path, _ = QFileDialog.getSaveFileName(self, "导出 Key 指令", "key_commands.yaml", "YAML (*.yaml)")
        if not path:
            return
        try:
            count = self.export_yaml(path)
        except Exception as exc:
            toast(self, f"导出失败：{exc}", "danger")
            return
        toast(self, f"已导出 {count} 条指令", "success")
