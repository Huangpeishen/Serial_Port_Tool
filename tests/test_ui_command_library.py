import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QSignalSpy, QTest
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox

from serialbench.core.command import CommandSpec
from serialbench.infra.config import Config
from serialbench.infra.db import Database
from serialbench.ui import theme
from serialbench.ui.context import AppContext
from serialbench.ui.main_window import MainWindow
from serialbench.ui.workbench import CommandListRow


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    theme.apply_theme(app, "dark")
    yield app


def test_command_row_double_click_does_not_open_editor(qapp):
    row = CommandListRow(CommandSpec(name="测试", group="测试组", payload="PING"))
    row.show()
    qapp.processEvents()
    single = QSignalSpy(row.clicked)
    double = QSignalSpy(row.double_clicked)
    QTest.mouseDClick(row, Qt.LeftButton)
    QTest.qWait(QApplication.doubleClickInterval() + 50)
    assert double.count() == 1
    assert single.count() == 0
    row.close()


def test_command_row_single_click_is_delayed(qapp):
    row = CommandListRow(CommandSpec(name="测试", group="测试组", payload="PING"))
    row.show()
    qapp.processEvents()
    single = QSignalSpy(row.clicked)
    QTest.mouseClick(row, Qt.LeftButton)
    assert single.count() == 0
    QTest.qWait(QApplication.doubleClickInterval() + 50)
    assert single.count() == 1
    row.close()


def test_group_filter_and_row_send_button(qapp, tmp_path):
    cfg = Config({}, tmp_path / "config.toml")
    db = Database(tmp_path / "groups.db")
    db.save_command(CommandSpec(name="A1", group="A 组", payload="X"))
    db.save_command(CommandSpec(name="B1", group="B 组", payload="Y"))
    ctx = AppContext(cfg, db)
    win = MainWindow(ctx)
    win.resize(1200, 760)
    win.show()
    qapp.processEvents()
    try:
        devices = win.workbench.devices
        devices._switch_tab("commands")
        qapp.processEvents()
        labels = [devices.cmd_group.itemText(i) for i in range(devices.cmd_group.count())]
        assert labels[0] == "全部分组 (2)"
        assert "A 组 (1)" in labels and "B 组 (1)" in labels

        devices.cmd_group.setCurrentIndex(devices.cmd_group.findData("A 组"))
        qapp.processEvents()
        assert devices.cmd_count.text() == "1/2"
        rows = [r for r in devices._cmd_rows if isinstance(r, CommandListRow)]
        assert [r.cmd.name for r in rows] == ["A1"]

        send_spy = QSignalSpy(rows[0].send_clicked)
        click_spy = QSignalSpy(rows[0].clicked)
        QTest.mouseClick(rows[0].send_btn, Qt.LeftButton)
        assert send_spy.count() == 1
        assert click_spy.count() == 0

        devices.cmd_filter.setText("没有这个指令")
        qapp.processEvents()
        assert devices.cmd_empty.isVisible()
        assert devices.cmd_empty._title.text() == "没有匹配的指令"
    finally:
        win.drawer.close()
        win.workbench.terminals.clear()
        ctx.stop()
        win.close()
        db.close()


def test_import_prevalidates_duplicates_without_partial_writes(qapp, tmp_path, monkeypatch):
    import yaml

    cfg = Config({}, tmp_path / "config.toml")
    db = Database(tmp_path / "imports.db")
    db.save_command(CommandSpec(name="原有", group="G", payload="OLD"))
    ctx = AppContext(cfg, db)
    win = MainWindow(ctx)
    try:
        devices = win.workbench.devices
        good = tmp_path / "good.yaml"
        good.write_text(
            yaml.safe_dump({"commands": [{"name": "新增A", "group": "G", "payload": "A"}, {"name": "新增B", "group": "G", "payload": "B"}]}, allow_unicode=True),
            encoding="utf-8",
        )
        monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_args, **_kwargs: (str(good), "YAML"))
        monkeypatch.setattr(QMessageBox, "question", lambda *_args, **_kwargs: QMessageBox.Yes)
        devices._import_commands()
        assert {row["name"] for row in db.list_commands()} == {"原有", "新增A", "新增B"}

        duplicate = tmp_path / "duplicate.yaml"
        duplicate.write_text(
            yaml.safe_dump({"commands": [{"name": "重复", "group": "G", "payload": "1"}, {"name": "重复", "group": "G", "payload": "2"}]}, allow_unicode=True),
            encoding="utf-8",
        )
        monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_args, **_kwargs: (str(duplicate), "YAML"))
        devices._import_commands()
        assert {row["name"] for row in db.list_commands()} == {"原有", "新增A", "新增B"}
    finally:
        win.workbench.terminals.clear()
        ctx.stop()
        win.close()
        db.close()


def test_empty_library_new_button_opens_drawer(qapp, tmp_path):
    cfg = Config({}, tmp_path / "config.toml")
    db = Database(tmp_path / "commands.db")
    ctx = AppContext(cfg, db)
    win = MainWindow(ctx)
    win.resize(1200, 760)
    win.show()
    qapp.processEvents()
    try:
        win.workbench.devices._switch_tab("commands")
        qapp.processEvents()
        empty = win.workbench.devices.cmd_empty
        assert empty.isVisible()
        new_btn = empty._actions.itemAt(0).widget()
        assert new_btn.text() == "+ 新建指令"
        QTest.mouseClick(new_btn, Qt.LeftButton)
        qapp.processEvents()
        assert win.drawer.isVisible()
    finally:
        win.drawer.close()
        win.workbench.terminals.clear()
        ctx.stop()
        win.close()
        db.close()
