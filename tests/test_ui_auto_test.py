import csv
from datetime import datetime
import os
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox

from serialbench.core import haier9603 as hc
from serialbench.core.command import CommandResult, CommandSpec
from serialbench.core.session import ExpectOutcome
from serialbench.core.session import PortSession, SessionConfig
from serialbench.infra.config import Config
from serialbench.infra.db import Database
from serialbench.ui import theme
from serialbench.ui.auto_test_report import AutoRunRecord, AutoRunStep, export_auto_run_csv
from serialbench.ui.context import AppContext
from serialbench.ui.main_window import MainWindow, PAGES
from serialbench.ui.settings import SettingsDialog
from serialbench.ui.terminal import TerminalWidget


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    theme.apply_theme(app, "dark")
    yield app


def _make_window(qapp, tmp_path, *, with_commands=True):
    cfg = Config({}, tmp_path / "config.toml")
    db = Database(tmp_path / "auto.db")
    if with_commands:
        db.save_command(
            CommandSpec(
                name="PING 检查",
                group="测试",
                payload="PING",
                expect={"contains": "PING"},
                line_ending="cr",
                timeout_ms=500,
            )
        )
        db.save_command(
            CommandSpec(
                name="失败示例",
                group="测试",
                payload="BAD",
                expect={"contains": "NEVER"},
                line_ending="cr",
                timeout_ms=100,
                retries=0,
            )
        )
    context = AppContext(cfg, db)
    win = MainWindow(context)
    win.resize(1200, 780)
    win.show()
    qapp.processEvents()
    return win, context, db


def _add_terminal(win, context, qapp, device="LOOP-AUTO"):
    session = PortSession(SessionConfig(device=device, loopback=True, framing="line"))
    session.open()
    term = TerminalWidget(session, context)
    term._set_view("text")
    term.state_changed.connect(win.workbench._on_session_state)
    term.event_selected.connect(win.workbench._on_event)
    win.workbench.terminals[device] = term
    win.workbench.tabs.addTab(term, f"● {device}")
    win.workbench.tabs.setCurrentWidget(term)
    win.workbench._update_empty()
    qapp.processEvents()
    return term, session


def _cleanup(win, entries):
    win.auto_page.shutdown()
    for term, session in entries:
        win.workbench.terminals.pop(session.device, None)
        idx = win.workbench.tabs.indexOf(term)
        if idx >= 0:
            win.workbench.tabs.removeTab(idx)
        term.shutdown()
        session.close(silent=True)
    win.workbench.terminals.clear()
    win.close()


def _wait_not_running(page, timeout=5.0):
    deadline = time.monotonic() + timeout
    while page.is_running() and time.monotonic() < deadline:
        QTest.qWait(50)
    QTest.qWait(120)


def test_auto_test_page_runs_reports_details_and_disables_terminal_input(qapp, tmp_path):
    win, context, db = _make_window(qapp, tmp_path)
    term, session = _add_terminal(win, context, qapp)
    page = win.auto_page
    try:
        assert page.table.rowCount() == 2
        assert page.target_combo.count() == 1
        assert "LOOP-AUTO" in page.target_combo.currentText()
        assert "已连接" in page.target_combo.currentText()
        assert page.start_btn.isEnabled()

        page.select_all_btn.click()
        qapp.processEvents()
        assert page.table.item(0, 1).checkState() == Qt.Checked
        assert page.table.item(1, 1).checkState() == Qt.Checked
        page.table.selectRow(0)
        qapp.processEvents()
        assert page.detail_title.text() == "PING 检查"
        assert "PING" in page.detail_payload.toPlainText()
        assert "期望响应" in page.detail_result.toPlainText()
        assert "尚未运行" in page.detail_result.toPlainText()

        page.delay_spin.setValue(400)
        page.start_run()
        assert page.is_running()
        assert not term.table.direct_enabled
        assert not term.composer.isEnabled()
        assert not page.target_combo.isEnabled()
        assert not page.table.isEnabled()
        assert not page.refresh_btn.isEnabled()
        assert page.progress_bar.maximum() == 2

        # 运行中切换回工作台：测试继续，目标终端手动输入保持禁用
        win.set_page(0)
        QTest.qWait(100)
        assert page.is_running()
        assert not term.table.direct_enabled
        assert not term.composer.isEnabled()

        _wait_not_running(page)
        assert not page.is_running()
        statuses = [page.table.item(r, 6).text() for r in range(page.table.rowCount())]
        assert statuses == ["通过", "失败"]
        assert "通过 1" in page.summary.text()
        assert "失败 1" in page.summary.text()
        assert "共 2 条" in page.summary.text()
        assert page.progress_bar.value() == 2
        assert term.table.direct_enabled
        assert term.composer.isEnabled()
        assert page.target_combo.isEnabled()
        assert page.table.isEnabled()
        assert page.refresh_btn.isEnabled()

        page.table.selectRow(0)
        qapp.processEvents()
        detail = page.detail_result.toPlainText()
        assert "执行结果：通过" in detail
        assert "实际 RX：" in detail and "（无）" not in detail
        assert page.copy_payload_btn.isEnabled()
        assert page.copy_rx_btn.isEnabled()
        page.table.selectRow(1)
        qapp.processEvents()
        assert "执行结果：失败" in page.detail_result.toPlainText()

        record = page._run_record
        assert record is not None and record.finished_at is not None
        assert len(record.steps) == 2
        assert record.command_elapsed_ms == sum(step.result.elapsed_ms for step in record.steps)
        assert record.total_elapsed_ms >= record.command_elapsed_ms
        assert "总耗时" in page.summary.text()
        page.search_edit.setText("PING")
        qapp.processEvents()
        assert page.table.rowCount() == 1
        out = tmp_path / "auto-result.csv"
        page.export_results_to(out)
        raw = out.read_bytes()
        assert raw.startswith(b"\xef\xbb\xbf")
        text = raw.decode("utf-8-sig")
        assert "PING 检查" in text and "失败示例" in text
        assert f"逐条执行耗时合计(ms),{record.command_elapsed_ms}" in text
        assert f"整轮总耗时(ms，含指令间隔),{record.total_elapsed_ms}" in text
        page.search_edit.clear()
        qapp.processEvents()
        page.table.selectRow(1)
        qapp.processEvents()

        # 重置结果只清状态与详情，不清勾选
        page.reset_btn.click()
        qapp.processEvents()
        assert all(page.table.item(r, 6).text() == "—" for r in range(page.table.rowCount()))
        assert page.table.item(0, 1).checkState() == Qt.Checked
        assert "已选 2 条" in page.summary.text()
        assert "尚未运行" in page.detail_result.toPlainText()
        assert not page.export_btn.isEnabled()

        # 手动输入在测试结束后恢复
        win.set_page(0)
        qapp.processEvents()
        base_tx = session.stats()["tx_bytes"]
        QTest.keyClicks(term.table, "HELLO")
        QTest.keyClick(term.table, Qt.Key_Return)
        deadline = time.monotonic() + 1
        while session.stats()["tx_bytes"] < base_tx + 6 and time.monotonic() < deadline:
            QTest.qWait(20)
        assert session.stats()["tx_bytes"] == base_tx + 6
    finally:
        _cleanup(win, [(term, session)])


def test_auto_test_reorder_rows(qapp, tmp_path):
    win, context, db = _make_window(qapp, tmp_path)
    term, session = _add_terminal(win, context, qapp)
    page = win.auto_page
    try:
        before = [page.table.item(r, 2).text() for r in range(page.table.rowCount())]
        page.table.selectRow(0)
        page.down_btn.click()
        qapp.processEvents()
        after = [page.table.item(r, 2).text() for r in range(page.table.rowCount())]
        assert after == [before[1], before[0]]
        assert [page.table.item(r, 0).text() for r in range(page.table.rowCount())] == ["1", "2"]
        page.up_btn.click()
        qapp.processEvents()
        assert [page.table.item(r, 2).text() for r in range(page.table.rowCount())] == before
    finally:
        _cleanup(win, [(term, session)])


def test_auto_test_stop(qapp, tmp_path):
    win, context, db = _make_window(qapp, tmp_path)
    term, session = _add_terminal(win, context, qapp)
    page = win.auto_page
    try:
        page.delay_spin.setValue(5000)
        page.select_all_btn.click()
        page.start_run()
        QTest.qWait(100)
        assert page.is_running()
        page.stop_run(silent=True)
        _wait_not_running(page, timeout=3)
        assert not page.is_running()
        assert "已停止" in page.summary.text()
        assert page._run_record is not None and page._run_record.stopped
        assert page._run_record.not_run_count >= 1
        assert page._run_record.total_elapsed_ms >= 0
        assert term.table.direct_enabled
        assert term.composer.isEnabled()
    finally:
        _cleanup(win, [(term, session)])


def test_auto_test_target_selection_and_disconnect(qapp, tmp_path):
    win, context, db = _make_window(qapp, tmp_path)
    term_a, session_a = _add_terminal(win, context, qapp, "LOOP-A")
    term_b, session_b = _add_terminal(win, context, qapp, "LOOP-B")
    page = win.auto_page
    try:
        assert page.target_combo.count() == 2
        assert page.target_combo.currentData() == "LOOP-B"

        # 工作台切换标签时默认跟随当前终端
        win.workbench.tabs.setCurrentWidget(term_a)
        qapp.processEvents()
        assert page.target_combo.currentData() == "LOOP-A"

        # 也可手动切到其他已连接端口，运行只发往选中目标
        page.target_combo.setCurrentIndex(page.target_combo.findData("LOOP-B"))
        qapp.processEvents()
        assert page.target_combo.currentData() == "LOOP-B"
        page.select_all_btn.click()
        page.delay_spin.setValue(0)
        before_a = session_a.stats()["tx_bytes"]
        before_b = session_b.stats()["tx_bytes"]
        page.start_run()
        assert page.is_running()
        assert not page.target_combo.isEnabled()
        _wait_not_running(page)
        assert session_b.stats()["tx_bytes"] > before_b
        assert session_a.stats()["tx_bytes"] == before_a

        # 目标端口断开后提示并禁止开始
        win.workbench.tabs.setCurrentWidget(term_b)
        qapp.processEvents()
        assert page.target_combo.currentData() == "LOOP-B"
        session_b.close(silent=True)
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline and page.start_btn.isEnabled():
            QTest.qWait(30)
        win.set_page(1)
        qapp.processEvents()
        assert "LOOP-B" in page.target_combo.currentText()
        assert "已断开" in page.target_combo.currentText()
        assert page.target_banner.isVisible()
        assert "LOOP-B" in page.target_banner._text.text()
        assert not page.start_btn.isEnabled()
    finally:
        _cleanup(win, [(term_a, session_a), (term_b, session_b)])


def test_auto_test_no_port_shows_banner_and_blocks_start(qapp, tmp_path):
    win, context, db = _make_window(qapp, tmp_path)
    page = win.auto_page
    try:
        win.set_page(1)
        qapp.processEvents()
        assert page.table.rowCount() == 2
        assert page.target_combo.count() == 0
        assert page.target_banner.isVisible()
        assert "尚未打开端口" in page.target_banner._text.text()
        assert not page.start_btn.isEnabled()
        page.select_all_btn.click()
        page.start_run()
        assert not page.is_running()
    finally:
        win.close()


def test_auto_test_filters_and_command_library_refresh(qapp, tmp_path):
    win, context, db = _make_window(qapp, tmp_path)
    term, session = _add_terminal(win, context, qapp)
    page = win.auto_page
    try:
        db.save_command(CommandSpec(name="版本查询", group="其他", payload="VERSION", line_ending="cr"))
        win.workbench.devices.reload_commands()
        qapp.processEvents()
        assert page.table.rowCount() == 3
        group_labels = [page.group_combo.itemText(i) for i in range(page.group_combo.count())]
        assert group_labels[0] == "全部分组 (3)"
        assert "其他 (1)" in group_labels

        page.search_edit.setText("版本")
        qapp.processEvents()
        assert page.table.rowCount() == 1
        assert page.table.item(0, 2).text() == "版本查询"

        page.search_edit.clear()
        page.group_combo.setCurrentIndex(page.group_combo.findData("其他"))
        qapp.processEvents()
        assert page.table.rowCount() == 1
        page.select_all_btn.click()
        qapp.processEvents()
        assert page._checked == {page._key(page._row_specs[0])}
        page.clear_btn.click()
        qapp.processEvents()
        assert not page._checked
    finally:
        _cleanup(win, [(term, session)])


def test_auto_test_high_risk_confirmation(qapp, tmp_path, monkeypatch):
    win, context, db = _make_window(qapp, tmp_path)
    term, session = _add_terminal(win, context, qapp)
    page = win.auto_page
    try:
        db.save_command(
            CommandSpec(
                name="高危指令",
                group="测试",
                payload="DANGER",
                risk_level="destructive",
                line_ending="cr",
                timeout_ms=300,
            )
        )
        win.workbench.devices.reload_commands()
        qapp.processEvents()
        page._clear_selection()
        target_row = [r for r in range(page.table.rowCount()) if page.table.item(r, 2).text() == "高危指令"][0]
        page.table.item(target_row, 1).setCheckState(Qt.Checked)
        page.allow_destructive.setChecked(False)
        page.start_run()
        assert not page.is_running()

        page.allow_destructive.setChecked(True)
        monkeypatch.setattr(
            "serialbench.ui.auto_test.QMessageBox.question",
            lambda *args, **kwargs: QMessageBox.No,
        )
        page.start_run()
        assert not page.is_running()

        monkeypatch.setattr(
            "serialbench.ui.auto_test.QMessageBox.question",
            lambda *args, **kwargs: QMessageBox.Yes,
        )
        page.start_run()
        assert page.is_running()
        _wait_not_running(page)
        assert page.table.item(target_row, 6).text() == "通过"
    finally:
        _cleanup(win, [(term, session)])


def test_auto_test_orders_key_commands_by_protocol_stage(qapp, tmp_path):
    win, context, db = _make_window(qapp, tmp_path)
    term, session = _add_terminal(win, context, qapp)
    page = win.auto_page
    try:
        hdcp = hc.generate_key_sequence(bytes(range(0x80, 0x8C)), "HDCP22", "hdcp22.bin")
        netflix = hc.generate_key_sequence(bytes([0x80, 0x81, 0x82]) * 100, "NETFLIX", "idfile")
        db.replace_generated_commands("海尔9603", "key_file", "HDCP22", hdcp.to_command_specs())
        db.replace_generated_commands("海尔9603", "key_file", "NETFLIX", netflix.to_command_specs())
        win.workbench.devices.reload_commands()
        qapp.processEvents()

        def names_for(prefix: str) -> tuple[list[str], list[int]]:
            rows = [
                (r, page.table.item(r, 2).text())
                for r in range(page.table.rowCount())
                if page.table.item(r, 2).text().startswith(prefix)
            ]
            return [name for _r, name in rows], [r for r, _name in rows]

        names, indices = names_for("HDCP2.2 ")
        assert names == [f.name for f in hdcp.frames]
        assert indices == list(range(indices[0], indices[0] + len(hdcp.frames)))
        assert names[0] == "HDCP2.2 name信息"
        assert names[1:3] == ["HDCP2.2 name传输 0", "HDCP2.2 name传输 1"]
        assert names[3] == "HDCP2.2 内容信息"
        assert names[4] == "HDCP2.2 内容 0"
        assert names[5] == "HDCP2.2 MD5信息"
        assert names[-1] == "HDCP2.2 MD5校验烧录"

        nf_names, nf_indices = names_for("Netflix ")
        assert nf_names == [f.name for f in netflix.frames]
        assert nf_indices == list(range(nf_indices[0], nf_indices[0] + len(netflix.frames)))
        assert nf_names[0] == "Netflix 内容信息"
        assert nf_names[-1] == "Netflix MD5校验烧录"

        # 普通指令仍保留在原有相对位置
        assert [page.table.item(r, 2).text() for r in range(2)] == ["PING 检查", "失败示例"]
    finally:
        _cleanup(win, [(term, session)])


def test_auto_test_key_order_prefers_protocol_metadata():
    from serialbench.ui.auto_test import AutoTestPage

    cmd = CommandSpec(
        name="自定义阶段帧",
        group="自定义项目",
        protocol={
            "generator": "key_file",
            "project_id": "demo",
            "key_type": "TOKEN",
            "stage_order": 4,
            "stage_index": 2,
        },
    )
    assert AutoTestPage._key_stage_order(cmd) == (4, 2)
    assert AutoTestPage._key_batch_id(cmd) == ("自定义项目", "demo", "TOKEN")

    legacy = CommandSpec(
        name="HDCP2.2 MD5校验烧录",
        group="海尔9603",
        protocol={
            "generator": "key_file",
            "protocol": "haier9603",
            "key_type": "HDCP22",
        },
    )
    assert AutoTestPage._key_stage_order(legacy) == (7, -1)
    assert AutoTestPage._key_batch_id(legacy) == ("海尔9603", "haier9603", "HDCP22")


def test_auto_test_target_close_stops_worker(qapp, tmp_path):
    win, context, db = _make_window(qapp, tmp_path)
    term, session = _add_terminal(win, context, qapp)
    page = win.auto_page
    try:
        page.delay_spin.setValue(5000)
        page.select_all_btn.click()
        page.start_run()
        QTest.qWait(100)
        assert page.is_running()
        win.workbench._close_session(session)
        deadline = time.monotonic() + 3
        while (page.is_running() or page._worker is not None) and time.monotonic() < deadline:
            QTest.qWait(50)
        qapp.processEvents()
        assert not page.is_running()
        assert page._worker is None
        assert page.target_combo.count() == 0
        assert not page.start_btn.isEnabled()
    finally:
        page.shutdown()
        win.workbench.terminals.clear()
        try:
            session.close(silent=True)
        except Exception:
            pass
        win.close()


def test_auto_run_csv_escapes_text_and_includes_all_statuses(tmp_path):
    command = CommandSpec(name='中文, "Key"\n下一行', group="海尔9603", payload="AT", id="cmd-1")
    result = CommandResult(
        True,
        sent=b"AT",
        outcome=ExpectOutcome(True, received=b"OK", detail="命中"),
        attempts=1,
        elapsed_ms=187,
        attempts_detail=[{"attempt": 1, "received": b"OK"}],
    )
    now = datetime.now().astimezone()
    record = AutoRunRecord(
        device="COM6",
        target_label="COM6 · 已连接",
        target_params={"baud": 115200},
        delay_ms=300,
        stop_on_failure=False,
        started_at=now,
        finished_at=now,
        total_elapsed_ms=1000,
        steps=[
            AutoRunStep(1, command, "通过", result),
            AutoRunStep(2, CommandSpec(name="跳过", payload="B"), "跳过", note="未允许高危"),
            AutoRunStep(3, CommandSpec(name="未运行", payload="C"), "未运行", note="提前结束"),
        ],
    )
    out = tmp_path / "report.csv"
    export_auto_run_csv(record, out)
    with out.open(encoding="utf-8-sig", newline="") as fh:
        text = fh.read()
    assert record.command_elapsed_ms == 187
    assert '中文, ""Key""\n下一行' in text
    assert "41 54" in text and "4F 4B" in text
    assert "未允许高危" in text and "提前结束" in text
    with out.open(encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.reader(fh))
    assert ["逐条执行耗时合计(ms)", "187"] in rows
    assert ["整轮总耗时(ms，含指令间隔)", "1000"] in rows
    detail = next(row for row in rows if row and row[0] == "1")
    assert detail[2] == command.name
    assert detail[10] == "41 54" and detail[11] == "4F 4B"


class _FakeFileSender:
    def __init__(self):
        self.running = True

    def isRunning(self):
        return self.running


def test_auto_test_waits_for_file_sender(qapp, tmp_path):
    win, context, db = _make_window(qapp, tmp_path)
    term, session = _add_terminal(win, context, qapp)
    page = win.auto_page
    sender = _FakeFileSender()
    term._file_sender = sender
    try:
        page.select_all_btn.click()
        page.delay_spin.setValue(0)
        before = session.stats()["tx_bytes"]
        page.start_run()
        assert not page.is_running()
        assert page._worker is None
        assert session.stats()["tx_bytes"] == before

        sender.running = False
        page.start_run()
        assert page.is_running()
        _wait_not_running(page)
        assert page._run_record is not None
    finally:
        term._file_sender = None
        _cleanup(win, [(term, session)])


def test_corrupt_config_is_not_overwritten_and_explicit_save_backs_up(qapp, tmp_path):
    path = tmp_path / "config.toml"
    original = b"[terminal\ndefault_line_ending = 'cr'\n"
    path.write_bytes(original)
    cfg = Config.load(path)
    assert cfg.load_error
    db = Database(tmp_path / "corrupt-config.db")
    win = MainWindow(AppContext(cfg, db))
    win.show()
    qapp.processEvents()
    try:
        win.close()
        qapp.processEvents()
        assert path.read_bytes() == original
    finally:
        win.deleteLater()
        qapp.processEvents()
        db.close()

    cfg2 = Config.load(path)
    db2 = Database(tmp_path / "corrupt-config-explicit.db")
    dialog = SettingsDialog(AppContext(cfg2, db2))
    dialog.show()
    qapp.processEvents()
    try:
        dialog._save()
        qapp.processEvents()
        backups = list(tmp_path.glob("config.toml.corrupt-*.bak"))
        assert len(backups) == 1
        assert backups[0].read_bytes() == original
        assert path.read_bytes() != original
        assert cfg2.load_error is None
        assert Config.load(path).load_error is None
    finally:
        dialog.close()
        dialog.deleteLater()
        qapp.processEvents()
        db2.close()


def test_navigation_and_workbench_has_no_auto_test_tab(qapp, tmp_path):
    assert [p[0] for p in PAGES] == ["workbench", "automation", "diagnostics"]
    assert [p[1] for p in PAGES] == ["工作台", "自动化", "诊断"]
    win, context, db = _make_window(qapp, tmp_path, with_commands=False)
    term, session = _add_terminal(win, context, qapp)
    try:
        assert len(win.nav_buttons) == 3
        win.set_page(1)
        qapp.processEvents()
        assert win.stack.currentWidget() is win.auto_page
        assert win.module_title.text() == "自动化"
        assert "自动化" in win.windowTitle()
        win.set_page(2)
        qapp.processEvents()
        assert win.stack.currentWidget() is win.diagnostics
        assert win.module_title.text() == "诊断"
        win.set_page(0)
        qapp.processEvents()
        assert win.stack.currentWidget() is win.workbench
        assert win.module_title.text() == "工作台"

        term._set_view("terminal")
        win.set_page(1)
        win.auto_page.search_edit.setFocus()
        qapp.processEvents()
        win.set_page(0)
        QTest.qWait(20)
        assert term.terminal_view.hasFocus()
        term._set_view("text")
        win.set_page(1)
        win.auto_page.search_edit.setFocus()
        qapp.processEvents()
        win.set_page(0)
        QTest.qWait(20)
        assert term.table.hasFocus()

        # 工作台底部不再有「自动测试」标签页，Composer 直接可见
        assert not hasattr(term, "input_tabs")
        assert term.composer.isVisibleTo(term)

        actions = win._search_actions()
        assert any(item[1] == "前往自动化" for item in actions)
        assert any(item[1] == "运行环境诊断" and item[3] is not None for item in actions)
    finally:
        _cleanup(win, [(term, session)])
