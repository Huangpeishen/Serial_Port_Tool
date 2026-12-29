import os
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QWidget

from serialbench.core.command import CommandSpec
from serialbench.core.session import PortSession, SessionConfig
from serialbench.infra.config import Config
from serialbench.infra.db import Database
from serialbench.ui import theme
from serialbench.ui.command_drawer import CommandDrawer
from serialbench.ui.context import AppContext
from serialbench.ui.log_model import LogAssembler, LogModel
from serialbench.ui.workbench import DevicePanel


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    theme.apply_theme(app, "dark")
    yield app


def test_device_panel_parses_all_frame_options(qapp, tmp_path):
    cfg = Config({}, tmp_path / "config.toml")
    db = Database(tmp_path / "panel.db")
    context = AppContext(cfg, db)
    panel = DevicePanel(context)
    try:
        expected = {
            "8N1": ("none", 1.0),
            "8E1": ("even", 1.0),
            "8O1": ("odd", 1.0),
            "7E1": ("even", 1.0),
            "7N1": ("none", 1.0),
            "8N2": ("none", 2.0),
            "8N1.5": ("none", 1.5),
        }
        for text, (parity, stop) in expected.items():
            idx = panel.frame_combo.findText(text)
            assert idx >= 0
            panel.frame_combo.setCurrentIndex(idx)
            params = panel._params()
            assert params["parity"] == parity, text
            assert params["stop_bits"] == stop, text
    finally:
        panel.deleteLater()
        db.close()


def test_command_drawer_preserves_advanced_expect_on_roundtrip(qapp, tmp_path):
    db = Database(tmp_path / "drawer.db")
    host = QWidget()
    drawer = CommandDrawer(host)
    drawer.set_db(db)
    try:
        cmd = CommandSpec(
            name="高级期望",
            group="测试",
            payload="AT",
            expect={"matchers": [{"type": "contains", "text": "OK"}, {"type": "byte_count", "op": ">=", "value": 2}]},
        )
        drawer.open_for_edit(cmd)
        assert drawer._collect_expect() == cmd.expect
        # 只修改名称不应丢失期望结构
        drawer.name.setText("改名")
        assert drawer._collect_expect() == cmd.expect

        crc_cmd = CommandSpec(
            name="CRC期望",
            group="测试",
            payload="0103",
            payload_type="hex",
            expect={"crc": {"algorithm": "crc8", "frame": "last", "endian": "little"}},
        )
        drawer.open_for_edit(crc_cmd)
        assert drawer._collect_expect() == crc_cmd.expect
    finally:
        drawer.deleteLater()
        host.deleteLater()
        db.close()


def test_log_model_split_large_multiline_chunk_and_regex_filter(qapp):
    model = LogModel()
    assembler = LogAssembler(model)
    from datetime import datetime

    from serialbench.core.session import SessionEvent

    now = datetime.now()
    rows = assembler.feed(SessionEvent(1, 0.0, now, "rx", b"a\nb\nc"))
    assert [r.text for r in rows] == ["a", "b"]
    tail = assembler.flush_idle(0.0)
    assert [r.text for r in tail] == ["c"]
    model.append_rows(tail)

    count = 5000
    big = b"\n".join(f"line{i:05d}".encode() for i in range(count)) + b"\n"
    started = time.monotonic()
    got = assembler.feed(SessionEvent(2, 0.0, now, "rx", big))
    elapsed = time.monotonic() - started
    assert len(got) == count
    assert elapsed < 0.8
    model.append_rows(got)

    from serialbench.ui.log_model import LogFilterProxy

    proxy = LogFilterProxy()
    proxy.setSourceModel(model)
    with pytest.raises(ValueError):
        proxy.set_filter("(", True)
    # 失败时保留原过滤状态
    proxy.set_filter("line04999", True)
    assert proxy.rowCount() == 1
    with pytest.raises(ValueError):
        proxy.set_filter("(", True)
    assert proxy.rowCount() == 1
    assert model.rows[0].search_text().startswith("c ")
    assert any(r.text == "line04999" for r in model.rows)


def test_auto_follow_stops_when_user_scrolls_up(qapp, tmp_path):
    from serialbench.ui.terminal import TerminalWidget

    cfg = Config({}, tmp_path / "c.toml")
    db = Database(tmp_path / "c.db")
    context = AppContext(cfg, db)
    session = PortSession(SessionConfig(device="LOOP-SCROLL", loopback=True, framing="line"))
    session.open()
    term = TerminalWidget(session, context)
    term.resize(800, 500)
    term.show()
    term._set_view("text")
    try:
        from datetime import datetime

        from serialbench.ui.log_model import LogRow

        rows = [LogRow(i, datetime.now(), "rx", b"x", "", f"line {i}", "78") for i in range(200)]
        term.model.append_rows(rows)
        qapp.processEvents()
        term._scroll_to_bottom()
        qapp.processEvents()
        assert term._auto_follow
        sb = term.table.verticalScrollBar()
        sb.setValue(0)
        qapp.processEvents()
        assert not term._auto_follow
        before = term._new_rows
        term.model.append_rows([LogRow(999, datetime.now(), "rx", b"y", "", "new", "79")])
        qapp.processEvents()
        assert term._new_rows > before
    finally:
        term.shutdown()
        session.close(silent=True)
        db.close()
