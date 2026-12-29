import json
import sqlite3
import threading
import time

import pytest

from serialbench.core import capture
from serialbench.core import checksum as cks
from serialbench.core.buffer import ByteRing
from serialbench.core.command import CommandSpec, execute_command
from serialbench.core.errors import ErrorCode, SerialBenchError, make_error
from serialbench.core.matcher import parse_expect
from serialbench.core.session import PortSession, SessionConfig
from serialbench.infra.config import Config
from serialbench.infra.db import Database
from serialbench.infra.redact import redact_text


def test_checksum_all_algorithms_roundtrip_and_aliases():
    data = b"\x01\x02\x03\x04\xaa\x55"
    for algo in cks.CALCULATORS:
        frame, tail = cks.apply(data, algo, "append", "little")
        assert frame == data + tail
        assert cks.verify(frame, algo, "little")
        broken = bytearray(frame)
        broken[-1] ^= 0xFF
        assert not cks.verify(bytes(broken), algo, "little")
    assert cks.crc8(b"123456789") == b"\xf4"
    assert cks.compute(b"123456789", "modbus") == cks.compute(b"123456789", "crc16_modbus")
    assert cks.compute(b"123456789", "ccitt") == cks.compute(b"123456789", "crc16_ccitt_false")
    frame, _ = cks.apply(b"AT", "modbus")
    assert cks.verify(frame, "modbus")


def test_parse_expect_validation_and_single_type_object():
    spec = parse_expect({"type": "hex", "pattern": "01 ?? 03", "timeout_ms": 250})
    assert spec.timeout_ms == 250 and len(spec.matchers) == 1
    assert spec.matchers[0].match(b"\x01\x02\x03").matched
    for bad in (
        {"bogus": "x"},
        {"matchers": []},
        {"contains": "A", "hex": "01"},
        {"regex": "("},
        {"port": "dut"},
    ):
        with pytest.raises(ValueError):
            parse_expect(bad)


def test_execute_command_invalid_expect_returns_structured_failure():
    result = execute_command(None, CommandSpec(name="bad", payload="AT", expect={"bogus": 1}))
    assert not result.ok
    assert result.error is not None and result.error.code == ErrorCode.PARAM_INVALID


def test_silence_matcher_waits_for_full_quiet_window():
    session = PortSession(SessionConfig(device="LOOP", loopback=True, framing="raw"))
    session.open()
    stop = threading.Event()

    def pulse():
        while not stop.wait(0.015):
            try:
                session.send_bytes(b"x", wait=False, record=False)
            except Exception:
                return

    # 先启动脉冲再开始 expect：数据持续到达时不能提前成功
    th = threading.Thread(target=pulse, daemon=True)
    try:
        th.start()
        spec = parse_expect({"silence": {"duration_ms": 60}, "timeout_ms": 140}, 140)
        started = time.monotonic()
        outcome = session.expect(spec)
        elapsed = time.monotonic() - started
        assert not outcome.ok, outcome.detail
        assert elapsed >= 0.12
        stop.set()
        th.join(timeout=1)
        # 停止数据后应等待静默时长后才成功
        time.sleep(0.02)
        spec2 = parse_expect({"silence": {"duration_ms": 60}, "timeout_ms": 500}, 500)
        started = time.monotonic()
        outcome2 = session.expect(spec2)
        elapsed2 = time.monotonic() - started
        assert outcome2.ok, outcome2.detail
        assert elapsed2 >= 0.05
    finally:
        stop.set()
        session.close(silent=True)


class _BlockingTransport:
    name = "BLOCK"

    def __init__(self) -> None:
        self.is_open = False
        self.entered = threading.Event()
        self.release = threading.Event()

    def open(self):
        self.is_open = True

    def close(self):
        self.is_open = False
        self.release.set()

    def read(self, size):
        time.sleep(0.01)
        return b""

    def write(self, data):
        self.entered.set()
        self.release.wait(2.0)
        return len(data)

    def flush_input(self):
        pass

    def flush_output(self):
        pass

    def set_dtr(self, value):
        pass

    def set_rts(self, value):
        pass

    def send_break(self, duration_ms=250):
        pass


def test_flush_write_queue_wakes_waiting_senders():
    transport = _BlockingTransport()
    session = PortSession(SessionConfig(device="BLOCK", read_timeout_ms=20), transport=transport)
    session.open()
    try:
        session.send_bytes(b"FIRST", wait=False)
        assert transport.entered.wait(1.0)
        result: dict = {}

        def waiter():
            started = time.monotonic()
            try:
                session.send_bytes(b"SECOND", wait=True, timeout=5.0)
            except SerialBenchError as exc:
                result["code"] = exc.code
            result["elapsed"] = time.monotonic() - started

        th = threading.Thread(target=waiter, daemon=True)
        th.start()
        deadline = time.monotonic() + 1
        while session._write_queue.qsize() < 1 and time.monotonic() < deadline:
            time.sleep(0.01)
        assert session._write_queue.qsize() >= 1
        session._flush_write_queue(SerialBenchError(ErrorCode.DEVICE_DISCONNECTED, "测试断开"))
        th.join(timeout=1.0)
        assert not th.is_alive()
        assert result["code"] == ErrorCode.DEVICE_DISCONNECTED
        assert result["elapsed"] < 0.5
    finally:
        transport.release.set()
        session.close(silent=True)


def test_old_database_schema_migration_adds_all_new_columns(tmp_path):
    path = tmp_path / "old.db"
    con = sqlite3.connect(path)
    try:
        con.executescript(
            """
            CREATE TABLE command (
              id TEXT PRIMARY KEY, group_name TEXT NOT NULL DEFAULT '默认', name TEXT NOT NULL,
              payload_type TEXT NOT NULL, payload TEXT NOT NULL, encoding TEXT NOT NULL DEFAULT 'utf-8',
              line_ending TEXT NOT NULL DEFAULT 'crlf', expect_json TEXT, timeout_ms INTEGER NOT NULL DEFAULT 1000,
              retries INTEGER NOT NULL DEFAULT 0, drain_before_send INTEGER NOT NULL DEFAULT 0,
              risk_level TEXT NOT NULL DEFAULT 'write', tags TEXT NOT NULL DEFAULT '',
              created_at TEXT NOT NULL, updated_at TEXT NOT NULL
            );
            INSERT INTO command (id, group_name, name, payload_type, payload, created_at, updated_at)
            VALUES ('cmd_old', '通用', '旧指令', 'text', 'AT', '2026-01-01', '2026-01-01');
            """
        )
        con.commit()
    finally:
        con.close()
    db = Database(path)
    try:
        cols = {r[1] for r in db._conn.execute("PRAGMA table_info(command)").fetchall()}
        assert {"retry_delay_ms", "checksum_json", "protocol_json"} <= cols
        rows = db.list_commands()
        assert len(rows) == 1 and rows[0]["name"] == "旧指令"
        assert rows[0]["retry_delay_ms"] == 100
    finally:
        db.close()


def test_database_corrupt_json_row_does_not_break_listing(tmp_path):
    db = Database(tmp_path / "corrupt.db")
    try:
        db.save_command(CommandSpec(name="正常", payload="OK", group="G"))
        db._exec("UPDATE command SET expect_json=?", ("{not-json",))
        rows = db.list_commands()
        assert len(rows) == 1 and rows[0]["expect"] is None
    finally:
        db.close()


def test_config_atomic_save_roundtrip_and_escaping(tmp_path):
    path = tmp_path / "config.toml"
    cfg = Config({}, path)
    tricky = 'a\nb"c\\d\t\u0001'
    cfg.set("paths.log_dir", tricky)
    cfg.set("logging.redact_patterns", ["(?i)(password|pwd)\\s*=\\s*\\S+", 'x"y'])
    cfg.save()
    loaded = Config.load(path)
    assert loaded.load_error is None
    assert loaded.get("paths.log_dir") == tricky
    assert loaded.get("logging.redact_patterns") == ["(?i)(password|pwd)\\s*=\\s*\\S+", 'x"y']
    # 无残留临时文件
    assert not list(tmp_path.glob("*.tmp"))


def test_redact_text_masks_quoted_and_unquoted_values():
    text = 'password = "my secret"\ntoken=abc123\npwd = plain\nnormal = ok\n'
    out = redact_text(text)
    assert "my secret" not in out
    assert "abc123" not in out
    assert "plain" not in out
    assert "normal = ok" in out
    assert "password" in out


def test_capture_missing_end_marker_marks_truncated(tmp_path):
    path = tmp_path / "cap.sblog"
    writer = capture.SblogWriter(str(path))
    writer.write(capture.DIR_RX, b"OK")
    writer.close()
    data = path.read_bytes()
    # 去掉最后的 DIR_END 记录（16 字节头 + 4 字节 CRC）
    path.write_bytes(data[:-20])
    _header, records, truncated = capture.read_sblog(str(path))
    assert truncated
    assert len(records) == 1 and records[0].data == b"OK"


def test_expect_validation_rejects_empty_and_invalid_matchers_before_send():
    for bad in (
        {"regex": ""},
        {"regex": {"pattern": "(a)", "capture": {"value": 2}}},
        {"hex": ""},
        {"hex": "01 ** 02 ** 03"},
        {"hex": "not hex"},
    ):
        with pytest.raises(ValueError):
            parse_expect(bad)

    session = PortSession(SessionConfig(device="LOOP", loopback=True))
    session.open()
    try:
        before = session.stats()["tx_bytes"]
        result = execute_command(session, CommandSpec(name="bad", payload="AT", expect={"regex": ""}))
        assert not result.ok
        assert result.error is not None and result.error.code == ErrorCode.PARAM_INVALID
        assert session.stats()["tx_bytes"] == before
    finally:
        session.close(silent=True)


def test_expect_consume_applies_to_empty_and_silence_matchers():
    session = PortSession(SessionConfig(device="LOOP", loopback=True))
    session.ring.append(b"abc")
    outcome = session.expect(parse_expect(None, 50), from_now=False, from_cursor=0)
    assert outcome.ok and outcome.received == b"abc"
    assert outcome.consumed_to == session._cursor == 3
    session.ring.append(b"def")
    outcome2 = session.expect(parse_expect({"byte_count": 3, "timeout_ms": 50}), from_now=False)
    assert outcome2.ok and outcome2.received == b"def"

    quiet = PortSession(SessionConfig(device="LOOP", loopback=True))
    quiet.ring.append(b"old")
    outcome3 = quiet.expect(parse_expect({"silence": 20, "timeout_ms": 200}), from_now=False, from_cursor=0)
    assert outcome3.ok and outcome3.received == b"old"
    assert outcome3.consumed_to == quiet._cursor == 3
    quiet.ring.append(b"new")
    outcome4 = quiet.expect(parse_expect({"byte_count": 3, "timeout_ms": 50}), from_now=False)
    assert outcome4.ok and outcome4.received == b"new"


def test_expect_consume_false_preserves_cursor():
    session = PortSession(SessionConfig(device="LOOP", loopback=True))
    session.ring.append(b"abc")
    for spec in (parse_expect(None, 50), parse_expect({"silence": 20, "timeout_ms": 200})):
        spec.consume = False
        outcome = session.expect(spec, from_now=False, from_cursor=0)
        assert outcome.ok and outcome.consumed_to == 3
        assert session._cursor == 0


def test_byte_ring_tracks_real_overwrite_drops():
    ring = ByteRing(256)
    for _ in range(257):
        ring.append(b"x")
    assert ring.dropped == 1
    assert ring.overflow_events == 1
    ring.append(b"y" * 100)
    assert ring.dropped == 101
    assert ring.overflow_events == 2
    ring.append(b"z" * 300)
    assert ring.dropped == 401
    assert ring.overflow_events == 3


class _FailingLogFile:
    def __init__(self):
        self.closed = False

    def write(self, _text):
        raise OSError("disk full")

    def flush(self):
        raise OSError("disk full")

    def close(self):
        self.closed = True


def test_log_and_capture_write_failures_notice_once_without_losing_rx(tmp_path):
    session = PortSession(SessionConfig(device="LOOP", loopback=True))
    log = _FailingLogFile()
    session._log_fh = log
    session.log_path = "broken.log"
    session._write_log_line("RX", b"a")
    session._write_log_line("RX", b"b")
    events, _ = session.poll_events(0)
    errors = [ev for ev in events if ev.direction == "error" and "文本日志写入失败" in ev.note]
    assert len(errors) == 1
    assert session._log_fh is None and log.closed

    cap = capture.SblogWriter(str(tmp_path / "broken.sblog"))

    def fail_write(*_args, **_kwargs):
        raise OSError("disk full")

    cap.write = fail_write
    session._capture = cap
    session._handle_rx(b"still-received")
    session._handle_rx(b"-again")
    events, _ = session.poll_events(0)
    capture_errors = [ev for ev in events if ev.direction == "error" and "录制写入失败" in ev.note]
    assert len(capture_errors) == 1
    assert not session.capturing
    data, _ = session.ring.read_from(0)
    assert data == b"still-received-again"
    session.close(silent=True)


def test_error_classification_is_consistent():
    assert make_error(SerialBenchError(ErrorCode.NO_PORT, "x")).code == ErrorCode.NO_PORT
    assert make_error(Exception("could not open port 'COM99': FileNotFoundError(2, '系统找不到指定的文件。')"), "COM99").code == ErrorCode.PORT_NOT_FOUND
    assert make_error(Exception("could not open port 'COM1': PermissionError(13, 'Permission denied')"), "COM1").code == ErrorCode.PERMISSION_DENIED
    assert make_error(Exception("could not open port 'COM1': PermissionError(13, 'Access is denied', None, 5)"), "COM1").code == ErrorCode.PORT_BUSY
    assert make_error(OSError(19, "No such device"), "COM1").code == ErrorCode.DEVICE_DISCONNECTED
