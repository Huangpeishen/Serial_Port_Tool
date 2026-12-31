from __future__ import annotations

"""Key 文件生成指令对话框（项目化框架，生成列表不自动发送）。"""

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
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..core.key_projects import (
    KeyGeneration,
    KeyProject,
    KeyTypeSpec,
    default_key_project,
    get_key_project,
    list_key_projects,
)
from . import theme
from .widgets import Banner, toast


class KeyFileDialog(QDialog):
    commands_saved = Signal(int, int, int)

    def __init__(self, parent=None, db=None, project_id: str | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Key 文件生成指令 - SerialBench 串口调试工作台")
        self.resize(1000, 700)
        self.db = db
        self.sequence = None
        self.generation: KeyGeneration | None = None
        self._file_path = ""
        self._syncing_kind = False
        self._option_edits: dict[str, QLineEdit] = {}
        self._option_labels: dict[str, QLabel] = {}
        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(250)
        self._save_timer.timeout.connect(self.save_generated_commands)
        self._options_timer = QTimer(self)
        self._options_timer.setSingleShot(True)
        self._options_timer.setInterval(200)
        self._options_timer.timeout.connect(self._generate)
        self._build()
        if project_id:
            idx = self.project_combo.findData(project_id)
            if idx >= 0:
                self.project_combo.setCurrentIndex(idx)

    def _build(self) -> None:
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(10)

        head = QHBoxLayout()
        head.setSpacing(8)
        title = QLabel("Key 文件 → 烧录指令列表")
        title.setObjectName("PageTitle")
        head.addWidget(title)
        head.addStretch(1)
        self.help_btn = QPushButton("协议说明")
        self.help_btn.setProperty("kind", "ghost")
        self.help_btn.setToolTip("查看当前项目的 Key 生成规则")
        self.help_btn.clicked.connect(self._show_help)
        head.addWidget(self.help_btn)
        lay.addLayout(head)

        self.hint = QLabel("按所选项目协议生成 Key 烧录指令；生成后自动保存到指令库，不自动发送。")
        self.hint.setObjectName("Tiny")
        self.hint.setWordWrap(True)
        lay.addWidget(self.hint)

        row1 = QHBoxLayout()
        row1.setSpacing(6)
        row1.addWidget(QLabel("项目"))
        self.project_combo = QComboBox()
        self.project_combo.setMinimumWidth(120)
        for project in list_key_projects():
            self.project_combo.addItem(project.label, project.id)
        row1.addWidget(self.project_combo)
        row1.addSpacing(8)
        row1.addWidget(QLabel("Key 类型"))
        self.kind_combo = QComboBox()
        self.kind_combo.setMinimumWidth(110)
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
        self.pick_dir_btn.clicked.connect(self._pick_directory)
        row1.addWidget(self.pick_dir_btn)
        lay.addLayout(row1)

        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText("默认取文件名")
        self.name_edit.textChanged.connect(self._on_options_changed)
        self.burn_edit = QLineEdit("00")
        self.burn_edit.setFixedWidth(64)
        self.burn_edit.setPlaceholderText("00~FF")
        self.burn_edit.setToolTip("单字节 HEX 值 00~FF（MAC 校验烧录帧 value1）")
        self.burn_edit.textChanged.connect(self._on_options_changed)
        self.name_label = QLabel("名称（名称帧）")
        self.burn_label = QLabel("烧录类型 value1")

        self.options_container = QWidget()
        self.options_layout = QHBoxLayout(self.options_container)
        self.options_layout.setContentsMargins(0, 0, 0, 0)
        self.options_layout.setSpacing(8)
        lay.addWidget(self.options_container)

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

        self._rebuild_for_project(initial=True)
        self.project_combo.currentIndexChanged.connect(self._on_project_changed)
        self.kind_combo.currentIndexChanged.connect(self._on_kind_changed)
        self._set_actions_enabled(False)

    # -- 项目与选项 -------------------------------------------------------
    def current_project(self) -> KeyProject:
        project_id = self.project_combo.currentData()
        if project_id:
            try:
                return get_key_project(str(project_id))
            except ValueError:
                pass
        projects = list_key_projects()
        return projects[0] if projects else default_key_project()

    def current_kind(self) -> KeyTypeSpec:
        provider = self.current_project()
        key = self.kind_combo.currentData() or provider.default_kind_key()
        for spec in provider.key_types():
            if spec.key == key:
                return spec
        specs = provider.key_types()
        return specs[0] if specs else KeyTypeSpec("", "")

    def _rebuild_for_project(self, *, initial: bool = False) -> None:
        provider = self.current_project()
        self.setWindowTitle(f"{provider.label} Key 文件生成指令 - SerialBench 串口调试工作台")
        self.kind_combo.blockSignals(True)
        self.kind_combo.clear()
        for spec in provider.key_types():
            self.kind_combo.addItem(spec.label, spec.key)
        default_key = provider.default_kind_key()
        idx = self.kind_combo.findData(default_key)
        if idx < 0 and self.kind_combo.count():
            idx = 0
        self.kind_combo.setCurrentIndex(idx)
        self.kind_combo.blockSignals(False)
        self.pick_dir_btn.setToolTip(provider.directory_tooltip)
        self._rebuild_option_fields(reset_defaults=True)
        if not initial:
            self._generate()

    def _rebuild_option_fields(self, *, reset_defaults: bool = False) -> None:
        while self.options_layout.count():
            item = self.options_layout.takeAt(0)
            widget = item.widget()
            if widget is None:
                continue
            if widget is self.name_edit or widget is self.burn_edit:
                widget.hide()
                widget.setParent(None)
            else:
                widget.hide()
                widget.setParent(None)
                widget.deleteLater()
        self._option_edits = {}
        self._option_labels = {}
        spec = self.current_kind()
        if not spec.options:
            self.options_container.setVisible(False)
            return
        self.options_container.setVisible(True)
        first = True
        for opt in spec.options:
            if not first:
                self.options_layout.addSpacing(12)
            first = False
            label = QLabel(opt.label)
            if opt.key == "name":
                edit = self.name_edit
                self.name_label = label
                edit.blockSignals(True)
                if opt.placeholder:
                    edit.setPlaceholderText(opt.placeholder)
                if opt.tooltip:
                    edit.setToolTip(opt.tooltip)
                edit.blockSignals(False)
            elif opt.key == "burn_type":
                edit = self.burn_edit
                self.burn_label = label
                edit.blockSignals(True)
                if reset_defaults or not edit.text():
                    edit.setText(opt.default)
                if opt.placeholder:
                    edit.setPlaceholderText(opt.placeholder)
                if opt.tooltip:
                    edit.setToolTip(opt.tooltip)
                edit.blockSignals(False)
            else:
                edit = QLineEdit(opt.default)
                if opt.placeholder:
                    edit.setPlaceholderText(opt.placeholder)
                if opt.tooltip:
                    edit.setToolTip(opt.tooltip)
                edit.textChanged.connect(self._on_options_changed)
            if opt.width > 0:
                edit.setFixedWidth(opt.width)
            else:
                edit.setMinimumWidth(0)
                edit.setMaximumWidth(16777215)
            self.options_layout.addWidget(label)
            if opt.stretch:
                self.options_layout.addWidget(edit, 1)
            else:
                self.options_layout.addWidget(edit)
            edit.show()
            self._option_edits[opt.key] = edit
            self._option_labels[opt.key] = label

    def _flush_pending_save(self) -> None:
        if self._save_timer.isActive():
            self._save_timer.stop()
            self.save_generated_commands()

    def _clear_file_selection(self) -> None:
        self._file_path = ""
        self.file_edit.clear()
        self.name_edit.blockSignals(True)
        self.name_edit.clear()
        self.name_edit.blockSignals(False)

    def _on_project_changed(self, *_args) -> None:
        self._options_timer.stop()
        self._flush_pending_save()
        self._clear_file_selection()
        self._rebuild_for_project(initial=False)

    def _on_kind_changed(self, *_args) -> None:
        if self._syncing_kind:
            return
        self._options_timer.stop()
        self._flush_pending_save()
        self._clear_file_selection()
        self._rebuild_option_fields(reset_defaults=False)
        self._generate()

    def _on_options_changed(self, *_args) -> None:
        if self._file_path:
            self._options_timer.start()

    def _show_help(self) -> None:
        provider = self.current_project()
        QMessageBox.information(self, f"{provider.label} 协议说明", provider.help_text)

    def _pick_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "选择 Key 文件", "", "所有文件 (*);;Key 文件 (*.bin *.key *.txt *.json)")
        if path:
            self.set_file(path)

    def _pick_directory(self) -> None:
        provider = self.current_project()
        path = QFileDialog.getExistingDirectory(self, provider.directory_dialog_title)
        if path:
            self.set_file(path)

    # -- 文件与生成 -------------------------------------------------------
    def set_file(self, path: str) -> None:
        self._file_path = path
        p = Path(path)
        self.file_edit.setText(path)
        self.name_edit.blockSignals(True)
        self.name_edit.setText(p.name)
        self.name_edit.blockSignals(False)
        self._generate()

    def _generate(self) -> None:
        self._save_timer.stop()
        self._options_timer.stop()
        if not self._file_path:
            self.sequence = None
            self.generation = None
            self._populate_table()
            self.summary.setText("请选择 Key 文件和 Key 类型")
            self.save_status.setText("")
            self.save_status.setStyleSheet("")
            self.error.setVisible(False)
            self.error.set_text("")
            self._set_actions_enabled(False)
            return
        try:
            provider = self.current_project()
            path = Path(self._file_path)
            kind_key = self.kind_combo.currentData() or provider.default_kind_key()
            detected = provider.detect_kind(path)
            if detected and detected != kind_key:
                idx = self.kind_combo.findData(detected)
                if idx >= 0:
                    self._syncing_kind = True
                    try:
                        self.kind_combo.blockSignals(True)
                        self.kind_combo.setCurrentIndex(idx)
                        self.kind_combo.blockSignals(False)
                        self._rebuild_option_fields(reset_defaults=False)
                    finally:
                        self._syncing_kind = False
                    kind_key = detected
            options = {key: edit.text() for key, edit in self._option_edits.items()}
            source = provider.load_source(path, kind_key)
            generation = provider.generate(source, kind_key, options)
        except Exception as exc:
            self.sequence = None
            self.generation = None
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
        self.generation = generation
        self.sequence = generation.sequence
        self.error.setVisible(False)
        self._populate_table()
        self.summary.setText(generation.summary)
        self._set_actions_enabled(True)
        if self.db is not None:
            self.save_status.setStyleSheet(f"color: {theme.current().hex('text.tertiary')};")
            self.save_status.setText(f"正在自动保存 {len(generation.frames)} 条指令到指令库…")
            self._save_timer.start()
        else:
            self.save_status.setText("")

    def _set_actions_enabled(self, enabled: bool) -> None:
        for btn in (self.copy_selected_btn, self.copy_all_btn, self.export_btn):
            btn.setEnabled(enabled)

    def save_generated_commands(self):
        """将当前生成的指令按 Key 类型整批写入指令库（同名覆盖、旧行清理）。"""
        self._save_timer.stop()
        if self.db is None or self.generation is None:
            return None
        generation = self.generation
        try:
            provider = get_key_project(generation.project_id)
            specs = generation.command_specs
            result = self.db.replace_generated_commands(
                group=provider.group,
                generator=provider.generator,
                key_type=generation.kind_key,
                commands=specs,
                project_id=provider.id,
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

    # -- 表格与导出 -------------------------------------------------------
    def _frames(self):
        return self.generation.frames if self.generation is not None else []

    def _generation_provider(self) -> KeyProject | None:
        if self.generation is None:
            return None
        try:
            return get_key_project(self.generation.project_id)
        except ValueError:
            return None

    def _populate_table(self) -> None:
        self.table.setUpdatesEnabled(False)
        try:
            self._populate_table_rows()
        finally:
            self.table.setUpdatesEnabled(True)

    def _populate_table_rows(self) -> None:
        self.table.setRowCount(0)
        frames = self._frames()
        if not frames:
            return
        provider = self._generation_provider() or self.current_project()
        t = theme.current()
        self.table.setRowCount(len(frames))
        for r, gf in enumerate(frames):
            check = provider.check_frame(gf.frame)
            values = [
                str(gf.seq),
                gf.stage,
                gf.name,
                "" if gf.line is None else str(gf.line),
                gf.frame.hex(" ").upper(),
                "✓ OK" if check.valid else "✗ 错误",
                self._expect_text(gf, provider),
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
                    cmd = getattr(gf, "cmd", None)
                    sub = getattr(gf, "sub", None)
                    if cmd is not None and sub is not None:
                        item.setToolTip(f"55 {cmd:02X} {sub:02X}")
                if c == 6 and gf.note:
                    item.setToolTip(gf.note)
                self.table.setItem(r, c, item)

    @staticmethod
    def _expect_text(gf, provider: KeyProject) -> str:
        return provider.expect_label(getattr(gf, "expect", None))

    def all_hex_lines(self) -> list[str]:
        return [gf.frame.hex(" ").upper() for gf in self._frames()]

    def selected_hex_lines(self) -> list[str]:
        frames = self._frames()
        rows = sorted({idx.row() for idx in self.table.selectionModel().selectedRows()})
        return [frames[r].frame.hex(" ").upper() for r in rows if 0 <= r < len(frames)]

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
        if self.generation is None:
            raise ValueError("尚未生成 Key 指令")
        import yaml

        data = {"commands": [spec.to_dict() for spec in self.generation.command_specs]}
        Path(path).write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")
        return len(self.generation.frames)

    def _export_yaml(self) -> None:
        if self.generation is None:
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
