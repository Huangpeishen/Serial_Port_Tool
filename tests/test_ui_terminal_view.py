import os
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QGuiApplication, QInputMethodEvent, QMouseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from serialbench.core.session import PortSession, SessionConfig
from serialbench.infra.config import Config
from serialbench.infra.db import Database
from serialbench.ui import theme
from serialbench.ui.context import AppContext
from serialbench.ui.terminal import VIEW_TERMINAL, VIEW_TEXT, TerminalWidget
from serialbench.ui.terminal_screen import PADDING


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


def _wait_text(term: TerminalWidget, needle: str, timeout: float = 1.5) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        term._poll(force_flush=True)
        if any(needle in line for line in term.emulator.text_lines()):
            return True
        QTest.qWait(20)
    return False


def _make_terminal(qapp, tmp_path, name: str) -> tuple[TerminalWidget, PortSession, AppContext]:
    config = Config({}, tmp_path / f"{name}.toml")
    db = Database(tmp_path / f"{name}.db")
    context = AppContext(config, db)
    session = PortSession(SessionConfig(device=f"LOOP-{name}", loopback=True, framing="raw"))
    session.open()
    term = TerminalWidget(session, context)
    term.resize(900, 600)
    term.show()
    qapp.processEvents()
    return term, session, context


def test_terminal_view_is_default_and_echo_appears_inline(qapp, tmp_path):
    term, session, context = _make_terminal(qapp, tmp_path, "default")
    try:
        assert term.view_seg.value == VIEW_TERMINAL
        assert term.display_stack.currentWidget() is term.terminal_view
        assert not term.filter_btn.isEnabled()
        assert term.terminal_view._keys.enabled
        session._handle_rx(b"\r\n\r\nconsole:/ $ ")
        term._poll(force_flush=True)
        term.focus_input()
        QTest.keyClicks(term.terminal_view, "logcat")
        assert _wait_text(term, "console:/ $ logcat")
        # 设备回显与提示符在同一行，TX 不重复写入终端屏幕
        matching = [line for line in term.emulator.text_lines() if "console:/ $ logcat" in line]
        assert matching == ["console:/ $ logcat"]
        assert session.stats()["tx_bytes"] == 6
        # 调试表格仍然收到 RX/TX 事件
        assert term.model.rowCount() > 0
    finally:
        term.shutdown()
        session.close(silent=True)
        context.db.close()


def test_view_switch_between_terminal_and_debug_table(qapp, tmp_path):
    term, session, context = _make_terminal(qapp, tmp_path, "switch")
    try:
        session._handle_rx(b"console:/ $ ls\r\nfile1\r\n")
        term._poll(force_flush=True)
        assert term.display_stack.currentWidget() is term.terminal_view
        assert any("console:/ $ ls" == line for line in term.emulator.text_lines())
        term.view_seg.select("text")
        qapp.processEvents()
        assert term.view_mode == VIEW_TEXT
        assert term.display_stack.currentWidget() is term.table
        assert term.filter_btn.isEnabled()
        assert term.model.rowCount() >= 2
        assert any("console:/ $ ls" in row.text for row in term.model.rows)
        term.view_seg.select("terminal")
        qapp.processEvents()
        assert term.display_stack.currentWidget() is term.terminal_view
        assert not term.filter_btn.isEnabled()
    finally:
        term.shutdown()
        session.close(silent=True)
        context.db.close()


def test_terminal_view_keyboard_input_and_application_cursor_mode(qapp, tmp_path):
    term, session, context = _make_terminal(qapp, tmp_path, "keys")
    try:
        tv = term.terminal_view
        tv.setFocus()
        qapp.processEvents()
        start = session.ring.total
        QTest.keyClicks(tv, "AT")
        assert _wait_ring(session, start, 2) == b"AT"
        start = session.ring.total
        QTest.keyClick(tv, Qt.Key_Return)
        assert _wait_ring(session, start, 1) == b"\r"
        # 普通模式方向键
        start = session.ring.total
        QTest.keyClick(tv, Qt.Key_Up)
        assert _wait_ring(session, start, 3) == b"\x1b[A"
        # 应用光标模式方向键（由 RX 的 DECCKM 序列切换）
        tv.feed(b"\x1b[?1h")
        start = session.ring.total
        QTest.keyClick(tv, Qt.Key_Up)
        assert _wait_ring(session, start, 3) == b"\x1bOA"
        tv.feed(b"\x1b[?1l")
        start = session.ring.total
        QTest.keyClick(tv, Qt.Key_Down)
        assert _wait_ring(session, start, 3) == b"\x1b[B"
        # Ctrl/Alt/IME
        start = session.ring.total
        QTest.keyClick(tv, Qt.Key_C, Qt.ControlModifier)
        assert _wait_ring(session, start, 1) == b"\x03"
        start = session.ring.total
        QTest.keyClick(tv, Qt.Key_K, Qt.AltModifier)
        assert _wait_ring(session, start, 2) == b"\x1bk"
        ev = QInputMethodEvent()
        ev.setCommitString("中文")
        start = session.ring.total
        QApplication.sendEvent(tv, ev)
        assert _wait_ring(session, start, 6) == "中文".encode("utf-8")
    finally:
        term.shutdown()
        session.close(silent=True)
        context.db.close()


def test_terminal_view_selection_copy_without_sending(qapp, tmp_path):
    term, session, context = _make_terminal(qapp, tmp_path, "select")
    try:
        tv = term.terminal_view
        tv.feed(b"hello world\r\nsecond line")
        qapp.processEvents()
        cw, ch = tv._cell_w, tv._cell_h
        p0 = QPoint(int(PADDING + 0.5 * cw), int(PADDING + 0.5 * ch))
        p1 = QPoint(int(PADDING + 4.5 * cw), int(PADDING + 0.5 * ch))
        QTest.mousePress(tv, Qt.LeftButton, Qt.NoModifier, p0)
        move = QMouseEvent(
            QEvent.MouseMove,
            QPointF(p1),
            Qt.NoButton,
            Qt.LeftButton,
            Qt.NoModifier,
        )
        QApplication.sendEvent(tv, move)
        QTest.mouseRelease(tv, Qt.LeftButton, Qt.NoModifier, p1)
        qapp.processEvents()
        assert tv.selected_text() == "hello"
        tx_before = session.stats()["tx_bytes"]
        QGuiApplication.clipboard().setText("")
        QTest.keyClick(tv, Qt.Key_C, Qt.ControlModifier | Qt.ShiftModifier)
        assert QGuiApplication.clipboard().text() == "hello"
        assert session.stats()["tx_bytes"] == tx_before
    finally:
        term.shutdown()
        session.close(silent=True)
        context.db.close()


def test_terminal_view_boot_hold_and_focus_loss(qapp, tmp_path):
    term, session, context = _make_terminal(qapp, tmp_path, "hold")
    try:
        tv = term.terminal_view
        tv.setFocus()
        qapp.processEvents()
        QTest.keyPress(tv, Qt.Key_Escape)
        assert _wait_tx(session, 1) == 1
        deadline = time.monotonic() + 1.5
        while time.monotonic() < deadline and not term.hold_bar.isVisible():
            QTest.qWait(20)
        assert term.hold_bar.isVisible()
        first = session.stats()["tx_bytes"]
        QTest.qWait(120)
        assert session.stats()["tx_bytes"] > first
        QTest.keyRelease(tv, Qt.Key_Escape)
        assert not term.hold_bar.isVisible()
        QTest.qWait(100)
        stopped = session.stats()["tx_bytes"]
        QTest.qWait(120)
        assert session.stats()["tx_bytes"] == stopped

        QTest.keyPress(tv, Qt.Key_Space)
        deadline = time.monotonic() + 1.2
        while time.monotonic() < deadline and not term.hold_bar.isVisible():
            QTest.qWait(20)
        assert term.hold_bar.isVisible()
        term.composer.editor.setFocus()
        qapp.processEvents()
        assert not term.hold_bar.isVisible()
        QTest.keyRelease(tv, Qt.Key_Space)
    finally:
        term.shutdown()
        session.close(silent=True)
        context.db.close()


def test_terminal_view_pause_buffers_then_resumes(qapp, tmp_path):
    term, session, context = _make_terminal(qapp, tmp_path, "pause")
    try:
        term.pause_btn.setChecked(True)
        term._toggle_pause()
        session._handle_rx(b"paused-text")
        term._poll(force_flush=True)
        assert not any("paused-text" in line for line in term.emulator.text_lines())
        assert bytes(term._terminal_pending) == b"paused-text"
        term._resume()
        assert any("paused-text" in line for line in term.emulator.text_lines())
        assert not term._terminal_pending
    finally:
        term.shutdown()
        session.close(silent=True)
        context.db.close()


def test_terminal_view_clear_resets_screen_and_table(qapp, tmp_path):
    term, session, context = _make_terminal(qapp, tmp_path, "clear")
    try:
        session._handle_rx(b"line1\r\nline2\r\n")
        term._poll(force_flush=True)
        assert any("line1" in line for line in term.emulator.text_lines())
        assert term.model.rowCount() > 0
        term.clear_display()
        assert all(not line for line in term.emulator.text_lines())
        assert term.emulator.scrollback_len == 0
        assert term.model.rowCount() == 0
        assert term.terminal_view.selected_text() == ""
    finally:
        term.shutdown()
        session.close(silent=True)
        context.db.close()


def test_terminal_view_scrollback_follow_and_newbar(qapp, tmp_path):
    term, session, context = _make_terminal(qapp, tmp_path, "scroll")
    try:
        tv = term.terminal_view
        tv.feed(b"\r\n".join(f"line{i}".encode() for i in range(120)))
        qapp.processEvents()
        bar = tv._vbar
        assert bar.maximum() > 0
        assert tv.is_following
        bar.setValue(0)
        qapp.processEvents()
        assert not tv.is_following
        assert not term._auto_follow
        tv.feed(b"\r\nnew-output")
        qapp.processEvents()
        assert term._new_rows > 0
        assert term.newbar.isVisible()
        assert "新事件" in term.new_label.text()
        term._scroll_to_bottom()
        qapp.processEvents()
        assert tv.is_following
        assert term._auto_follow
        assert not term.newbar.isVisible()
        assert bar.value() == bar.maximum()
    finally:
        term.shutdown()
        session.close(silent=True)
        context.db.close()


def test_terminal_view_theme_font_resize_and_grab(qapp, tmp_path):
    term, session, context = _make_terminal(qapp, tmp_path, "theme")
    try:
        tv = term.terminal_view
        session._handle_rx(b"\x1b[1;31mRED\x1b[0m normal \xe4\xb8\xad\xe6\x96\x87\r\n")
        term._poll(force_flush=True)
        old_cols, old_rows = term.emulator.cols, term.emulator.rows
        term.resize(1100, 760)
        qapp.processEvents()
        assert term.emulator.cols >= old_cols and term.emulator.rows >= old_rows
        term.apply_settings(font_size=16)
        qapp.processEvents()
        assert tv._font_size == 16
        assert term.emulator.cols > 0 and term.emulator.rows > 0
        term.refresh_theme()
        pix = tv.grab()
        assert not pix.isNull()
        assert any("RED" in line and "中文" in line for line in term.emulator.text_lines())
    finally:
        term.shutdown()
        session.close(silent=True)
        context.db.close()


def test_terminal_poll_batches_rx_without_changing_stream(qapp, tmp_path, monkeypatch):
    term, session, context = _make_terminal(qapp, tmp_path, "batch")
    try:
        calls = []
        original = term.terminal_view.feed

        def spy(data):
            calls.append(bytes(data))
            original(data)

        monkeypatch.setattr(term.terminal_view, "feed", spy)
        chunks = [b"\x1b[31mA", "中".encode("utf-8")[:1], "中".encode("utf-8")[1:] + b"\x1b[0m\r\nB"]
        for chunk in chunks:
            session._append_event("rx", chunk)
        term._poll(force_flush=True)
        assert len(calls) == 1
        assert calls[0] == b"".join(chunks)
        assert any("A中" in line for line in term.emulator.text_lines())
        row = term.emulator.display_lines()[0]
        assert row[0][1].fg == 1
    finally:
        term.shutdown()
        session.close(silent=True)
        context.db.close()


def test_terminal_feed_does_not_copy_scrollback_for_lengths(qapp, tmp_path, monkeypatch):
    term, session, context = _make_terminal(qapp, tmp_path, "lengths")
    try:
        tv = term.terminal_view
        tv.feed(b"\r\n".join(f"line{i}".encode() for i in range(30)))
        assert term.emulator.history_len > 0

        def fail_display_lines():
            raise AssertionError("feed should not build a full display snapshot for lengths")

        monkeypatch.setattr(term.emulator, "display_lines", fail_display_lines)
        before = term.emulator.display_line_count
        tv.feed(b"\r\nnext")
        assert term.emulator.display_line_count == before + 1
    finally:
        term.shutdown()
        session.close(silent=True)
        context.db.close()


def test_terminal_view_scroll_region_fills_full_height(qapp, tmp_path):
    term, session, context = _make_terminal(qapp, tmp_path, "fullheight")
    try:
        term.resize(1100, 960)
        qapp.processEvents()
        QTest.qWait(80)
        qapp.processEvents()
        tv = term.terminal_view
        assert tv.emulator.rows > 24
        assert term.display_stack.height() == tv.height()
        assert tv.emulator._scroll_bottom == tv.emulator.rows - 1
        data = b"\r\n".join(f"line{i}".encode() for i in range(200))
        tv.feed(data)
        qapp.processEvents()
        assert tv.emulator.text_lines()[-1] == "line199"
        assert tv.emulator.cursor[0] == tv.emulator.rows - 1

        term._set_view(VIEW_TEXT)
        qapp.processEvents()
        term._set_view(VIEW_TERMINAL)
        qapp.processEvents()
        assert tv.emulator._scroll_bottom == tv.emulator.rows - 1
        assert tv.emulator.text_lines()[-1] == "line199"
    finally:
        term.shutdown()
        session.close(silent=True)
        context.db.close()


def test_terminal_view_disabled_during_auto_test(qapp, tmp_path):
    term, session, context = _make_terminal(qapp, tmp_path, "autorun")
    try:
        assert term.terminal_view._keys.enabled
        assert term.composer.isEnabled()
        term.set_auto_running(True)
        assert not term.terminal_view._keys.enabled
        assert not term.table.direct_enabled
        assert not term.composer.isEnabled()
        term.set_auto_running(False)
        assert term.terminal_view._keys.enabled
        assert term.table.direct_enabled
        assert term.composer.isEnabled()
    finally:
        term.shutdown()
        session.close(silent=True)
        context.db.close()
