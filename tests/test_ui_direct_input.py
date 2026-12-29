import os
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QGuiApplication, QInputMethodEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from serialbench.core.command import CommandSpec
from serialbench.core.session import PortSession, SessionConfig
from serialbench.infra.config import Config
from serialbench.infra.db import Database
from serialbench.ui import theme
from serialbench.ui.context import AppContext
from serialbench.ui.terminal import TERMINAL_KEY_SEQUENCES, TerminalWidget


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    theme.apply_theme(app, "dark")
    yield app


def _wait_tx(session: PortSession, expected: int, timeout: float = 1.0) -> int:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = session.stats()["tx_bytes"]
        if value >= expected:
            return value
        QApplication.processEvents()
        time.sleep(0.01)
    return session.stats()["tx_bytes"]


def _wait_ring(session: PortSession, start: int, length: int, timeout: float = 1.0) -> bytes:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if session.ring.total >= start + length:
            break
        QApplication.processEvents()
        time.sleep(0.005)
    data, _ = session.ring.read_from(start)
    return data


def _make_terminal(qapp, tmp_path, name: str) -> tuple[TerminalWidget, PortSession, AppContext]:
    config = Config({}, tmp_path / f"{name}.toml")
    db = Database(tmp_path / f"{name}.db")
    context = AppContext(config, db)
    session = PortSession(SessionConfig(device=f"LOOP-{name}", loopback=True, framing="line"))
    session.open()
    term = TerminalWidget(session, context)
    term.show()
    term._set_view("text")
    term.table.setFocus()
    qapp.processEvents()
    return term, session, context


def test_direct_terminal_input_sends_each_key_immediately(qapp, tmp_path):
    term, session, context = _make_terminal(qapp, tmp_path, "stream")
    try:
        assert not hasattr(term, "per_key")
        QTest.keyClicks(term.table, "AT")
        assert _wait_tx(session, 2) == 2
        assert session.stats()["tx_bytes"] == 2
        QTest.keyClick(term.table, Qt.Key_Return)
        assert _wait_tx(session, 3) == 3
        assert session.stats()["tx_bytes"] == 3
    finally:
        term.shutdown()
        session.close(silent=True)
        context.db.close()


def test_direct_terminal_special_key_sequences(qapp, tmp_path):
    term, session, context = _make_terminal(qapp, tmp_path, "special")
    try:
        cases = [
            (Qt.Key_Tab, Qt.NoModifier, b"\x09"),
            (Qt.Key_Tab, Qt.ShiftModifier, b"\x1b[Z"),
            (Qt.Key_Backspace, Qt.NoModifier, b"\x08"),
            (Qt.Key_Delete, Qt.NoModifier, b"\x7f"),
            (Qt.Key_Up, Qt.NoModifier, b"\x1b[A"),
            (Qt.Key_Down, Qt.NoModifier, b"\x1b[B"),
            (Qt.Key_Right, Qt.NoModifier, b"\x1b[C"),
            (Qt.Key_Left, Qt.NoModifier, b"\x1b[D"),
            (Qt.Key_Home, Qt.NoModifier, b"\x1b[H"),
            (Qt.Key_End, Qt.NoModifier, b"\x1b[F"),
            (Qt.Key_PageUp, Qt.NoModifier, b"\x1b[5~"),
            (Qt.Key_PageDown, Qt.NoModifier, b"\x1b[6~"),
            (Qt.Key_Insert, Qt.NoModifier, b"\x1b[2~"),
            (Qt.Key_F1, Qt.NoModifier, b"\x1bOP"),
            (Qt.Key_F4, Qt.NoModifier, b"\x1bOS"),
            (Qt.Key_F5, Qt.NoModifier, b"\x1b[15~"),
            (Qt.Key_F12, Qt.NoModifier, b"\x1b[24~"),
        ]
        for key, mods, expected in cases:
            start = session.ring.total
            QTest.keyClick(term.table, key, mods)
            assert _wait_ring(session, start, len(expected)) == expected, key
        # 映射表覆盖所有 F1-F12 与标准光标/编辑键
        for key in list(range(Qt.Key_F1, Qt.Key_F12 + 1)):
            assert key in TERMINAL_KEY_SEQUENCES
        for expected_key, expected_bytes in (
            (Qt.Key_F5, b"\x1b[15~"),
            (Qt.Key_F6, b"\x1b[17~"),
            (Qt.Key_F7, b"\x1b[18~"),
            (Qt.Key_F8, b"\x1b[19~"),
            (Qt.Key_F9, b"\x1b[20~"),
            (Qt.Key_F10, b"\x1b[21~"),
            (Qt.Key_F11, b"\x1b[23~"),
            (Qt.Key_F12, b"\x1b[24~"),
        ):
            assert TERMINAL_KEY_SEQUENCES[expected_key] == expected_bytes
    finally:
        term.shutdown()
        session.close(silent=True)
        context.db.close()


def test_direct_terminal_control_and_alt_keys(qapp, tmp_path):
    term, session, context = _make_terminal(qapp, tmp_path, "ctrl")
    try:
        cases = [
            (Qt.Key_A, Qt.ControlModifier, b"\x01"),
            (Qt.Key_C, Qt.ControlModifier, b"\x03"),
            (Qt.Key_D, Qt.ControlModifier, b"\x04"),
            (Qt.Key_Space, Qt.ControlModifier, b"\x00"),
            (Qt.Key_BracketLeft, Qt.ControlModifier, b"\x1b"),
            (Qt.Key_Question, Qt.ControlModifier, b"\x7f"),
            (Qt.Key_K, Qt.AltModifier, b"\x1bk"),
        ]
        for key, mods, expected in cases:
            start = session.ring.total
            QTest.keyClick(term.table, key, mods)
            assert _wait_ring(session, start, len(expected)) == expected, (key, mods)
        # 底部 Ctrl+C 按钮仍发送 0x03
        start = session.ring.total
        QTest.mouseClick(term.ctrl_c_btn, Qt.LeftButton)
        assert _wait_ring(session, start, 1) == b"\x03"
        assert "Ctrl+C" in term.direct_hint.text()
    finally:
        term.shutdown()
        session.close(silent=True)
        context.db.close()


def test_direct_ctrl_shift_c_copies_without_sending(qapp, tmp_path):
    from datetime import datetime

    from serialbench.ui.log_model import LogRow

    term, session, context = _make_terminal(qapp, tmp_path, "copy")
    try:
        term.model.append_rows([LogRow(1, datetime.now(), "rx", b"COPTEST", "", "COPTEST", "43 4F 50")])
        qapp.processEvents()
        term.table.selectRow(0)
        qapp.processEvents()
        QGuiApplication.clipboard().setText("")
        start_tx = session.stats()["tx_bytes"]
        QTest.keyClick(term.table, Qt.Key_C, Qt.ControlModifier | Qt.ShiftModifier)
        qapp.processEvents()
        time.sleep(0.03)
        assert session.stats()["tx_bytes"] == start_tx
        assert "COPTEST" in QGuiApplication.clipboard().text()
    finally:
        term.shutdown()
        session.close(silent=True)
        context.db.close()


def test_direct_terminal_ime_commit_uses_session_encoding(qapp, tmp_path):
    term, session, context = _make_terminal(qapp, tmp_path, "ime")
    try:
        ev = QInputMethodEvent()
        ev.setCommitString("中文")
        start = session.ring.total
        QApplication.sendEvent(term.table, ev)
        assert _wait_ring(session, start, len("中文".encode("utf-8"))).startswith("中文".encode("utf-8"))

        term._set_encoding("gbk")
        ev2 = QInputMethodEvent()
        ev2.setCommitString("中文")
        start = session.ring.total
        QApplication.sendEvent(term.table, ev2)
        assert _wait_ring(session, start, len("中文".encode("gbk"))) == "中文".encode("gbk")

        term._set_encoding("ascii")
        ev3 = QInputMethodEvent()
        ev3.setCommitString("中")
        before = session.stats()["tx_bytes"]
        QApplication.sendEvent(term.table, ev3)
        qapp.processEvents()
        time.sleep(0.05)
        assert session.stats()["tx_bytes"] == before
    finally:
        term.shutdown()
        session.close(silent=True)
        context.db.close()


def test_line_ending_controls_stay_in_sync_and_enter(qapp, tmp_path):
    term, session, context = _make_terminal(qapp, tmp_path, "ending")
    try:
        term.ending.setCurrentIndex(term.ending.findData("lf"))
        assert session.config.line_ending == "lf"
        assert term.composer.ending.currentData() == "lf"
        QTest.keyClicks(term.table, "X")
        QTest.keyClick(term.table, Qt.Key_Return)
        assert _wait_tx(session, 2) == 2
        start = session.ring.total
        term.composer.ending.setCurrentIndex(term.composer.ending.findData("cr"))
        assert session.config.line_ending == "cr"
        assert term.ending.currentData() == "cr"
        QTest.keyClicks(term.table, "Y")
        QTest.keyClick(term.table, Qt.Key_Return)
        assert _wait_ring(session, start, 2) == b"Y\r"
    finally:
        term.shutdown()
        session.close(silent=True)
        context.db.close()


def test_empty_enter_does_not_create_blank_log_rows(qapp, tmp_path):
    term, session, context = _make_terminal(qapp, tmp_path, "blank")
    try:
        QTest.qWait(150)
        term.model.clear()
        term._poll(force_flush=True)
        before = term.model.rowCount()
        QTest.keyClick(term.table, Qt.Key_Return)
        assert _wait_tx(session, 1) == 1
        QTest.qWait(80)
        term._poll(force_flush=True)
        assert term.model.rowCount() == before
    finally:
        term.shutdown()
        session.close(silent=True)
        context.db.close()


def test_line_ending_only_events_do_not_create_blank_rows(qapp):
    from datetime import datetime

    from serialbench.core.session import SessionEvent
    from serialbench.ui.log_model import LogAssembler, LogModel

    model = LogModel()
    assembler = LogAssembler(model)
    now = datetime.now()
    assert assembler.feed(SessionEvent(1, 0.0, now, "tx", b"\r\n")) == []
    assert assembler.feed(SessionEvent(2, 0.0, now, "rx", b"\r\n")) == []
    rows = assembler.feed(SessionEvent(3, 0.0, now, "rx", b"OK\r\n"))
    assert len(rows) == 1
    assert rows[0].text == "OK"
    assert assembler.flush_idle(max_age=0) == []


def test_send_saved_command_non_destructive(qapp, tmp_path):
    term, session, context = _make_terminal(qapp, tmp_path, "sendcmd")
    try:
        cmd = CommandSpec(name="ping", payload="PING", line_ending="cr", risk_level="write")
        term._send_command(cmd)
        assert _wait_tx(session, 5) == 5
    finally:
        term.shutdown()
        session.close(silent=True)
        context.db.close()


def test_escape_space_tap_sends_once_without_hold(qapp, tmp_path):
    term, session, context = _make_terminal(qapp, tmp_path, "tap")
    try:
        start = session.ring.total
        QTest.keyPress(term.table, Qt.Key_Escape)
        assert _wait_ring(session, start, 1) == b"\x1b"
        QTest.qWait(60)
        QTest.keyRelease(term.table, Qt.Key_Escape)
        assert not term.hold_bar.isVisible()

        start = session.ring.total
        QTest.keyPress(term.table, Qt.Key_Space)
        assert _wait_ring(session, start, 1) == b"\x20"
        QTest.qWait(60)
        QTest.keyRelease(term.table, Qt.Key_Space)
        assert not term.hold_bar.isVisible()
        time.sleep(0.05)
        assert session.stats()["tx_bytes"] == 2
    finally:
        term.shutdown()
        session.close(silent=True)
        context.db.close()


def test_physical_hold_esc_immediate_then_repeats_without_extra_tx_rows(qapp, tmp_path):
    term, session, context = _make_terminal(qapp, tmp_path, "hold")
    try:
        QTest.keyPress(term.table, Qt.Key_Escape)
        assert _wait_tx(session, 1) == 1
        assert not term.hold_bar.isVisible()
        deadline = time.monotonic() + 1.5
        while time.monotonic() < deadline and (not term.hold_bar.isVisible() or session.stats()["tx_bytes"] < 2):
            QTest.qWait(20)
        assert term.hold_bar.isVisible()
        first = session.stats()["tx_bytes"]
        assert first >= 2
        deadline = time.monotonic() + 1.0
        while session.stats()["tx_bytes"] <= first and time.monotonic() < deadline:
            QTest.qWait(20)
        assert session.stats()["tx_bytes"] > first
        term._poll(force_flush=True)
        tx_rows = [row for row in term.model.rows if row.direction == "tx"]
        assert len(tx_rows) == 1
        assert any("开始长按 ESC" in row.note for row in term.model.rows if not row.is_data)

        QTest.keyRelease(term.table, Qt.Key_Escape)
        assert not term.hold_bar.isVisible()
        QTest.qWait(100)
        stopped = session.stats()["tx_bytes"]
        QTest.qWait(150)
        assert session.stats()["tx_bytes"] == stopped
    finally:
        term.shutdown()
        session.close(silent=True)
        context.db.close()


def test_hold_stops_on_focus_loss(qapp, tmp_path):
    term, session, context = _make_terminal(qapp, tmp_path, "holdfocus")
    try:
        QTest.keyPress(term.table, Qt.Key_Space)
        deadline = time.monotonic() + 1.2
        while time.monotonic() < deadline and not term.hold_bar.isVisible():
            QTest.qWait(20)
        assert term.hold_bar.isVisible()
        term.composer.editor.setFocus()
        qapp.processEvents()
        assert not term.hold_bar.isVisible()
        stopped = session.stats()["tx_bytes"]
        QTest.qWait(150)
        assert session.stats()["tx_bytes"] == stopped
    finally:
        QTest.keyRelease(term.table, Qt.Key_Space)
        term.shutdown()
        session.close(silent=True)
        context.db.close()
