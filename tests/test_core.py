import time

import pytest

from serialbench.core import checksum as cks
from serialbench.core.buffer import ByteRing
from serialbench.core.framing import IdleGapFramer, LineFramer
from serialbench.core.matcher import (
    ContainsMatcher,
    CrcMatcher,
    HexMatcher,
    JsonPathMatcher,
    RegexMatcher,
    ByteCountMatcher,
    parse_expect,
)
from serialbench.core.payload import (
    apply_line_ending,
    build_payload,
    escape_bytes,
    parse_hex,
    unescape,
)
from serialbench.core.command import CommandSpec, execute_command
from serialbench.core.session import PortSession, SessionConfig
from serialbench.core.transport import LoopbackTransport


def test_hex_parse_variants():
    assert parse_hex("01 03 00 0A") == b"\x01\x03\x00\x0a"
    assert parse_hex("0103000A") == b"\x01\x03\x00\x0a"
    assert parse_hex("0x01,0x03;0x00-0x0A") == b"\x01\x03\x00\x0a"
    with pytest.raises(ValueError):
        parse_hex("01 0")
    with pytest.raises(ValueError):
        parse_hex("01 0G")


def test_escape_and_line_ending():
    assert unescape("A\\r\\nB\\t\\x41") == "A\r\nB\tA"
    assert escape_bytes(b"A\r\n\t\x00") == "A\\r\\n\\t\\0"
    assert apply_line_ending(b"AT", "crlf") == b"AT\r\n"
    assert apply_line_ending(b"AT\r\n", "crlf") == b"AT\r\n"


def test_build_payload_text_and_checksum():
    data = build_payload("text", "AT", "utf-8", "crlf")
    assert data == b"AT\r\n"
    modbus = build_payload("hex", "01 03 00 00 00 02", checksum_algo="crc16_modbus")
    assert modbus == bytes.fromhex("010300000002C40B")


def test_checksum_vectors():
    payload = bytes.fromhex("010300000002")
    assert cks.compute(payload, "crc16_modbus").hex() == "c40b"
    assert cks.compute(b"\x01\x02\x03", "sum8") == b"\x06"
    assert cks.compute(b"\x01\x02\x03", "xor8") == b"\x00"
    frame = payload + cks.compute(payload, "crc16_modbus")
    assert cks.verify(frame, "crc16_modbus")
    corrupted = bytearray(frame)
    corrupted[2] ^= 0xFF
    assert not cks.verify(bytes(corrupted), "crc16_modbus")


def test_line_framer_splits_and_strips():
    framer = LineFramer(b"\r\n", strip=True)
    frames = framer.feed(b"OK\r\nTEMP=24.6")
    assert frames == [b"OK"]
    assert framer.feed(b"C\r\n") == [b"TEMP=24.6C"]
    assert framer.flush() == []
    assert LineFramer(b"\n").feed(b"A\nB\n") == [b"A", b"B"]


def test_idle_gap_framer():
    framer = IdleGapFramer(idle_gap_ms=10)
    assert framer.feed(b"ABC") == []
    time.sleep(0.02)
    frames = framer.poll()
    assert frames == [b"ABC"]


def test_matchers_text_and_regex_with_crlf():
    assert ContainsMatcher("OK").match(b"ready\r\nOK\r\n").matched
    assert RegexMatcher(r"^TEMP=(-?\d+\.\d+)C$").match(b"OK\r\nTEMP=24.6C\r\n").matched
    r = RegexMatcher(r"^TEMP=(-?\d+\.\d+)C$", capture={"temp": 1})
    result = r.match(b"TEMP=24.6C\r\n")
    assert result.matched and result.captures["temp"] == "24.6"


def test_hex_matcher_wildcards():
    m = HexMatcher("01 03 04 ?? ?? ?? ?? ** **")
    result = m.match(bytes.fromhex("01030411223344AABB"))
    assert result.matched
    assert not m.match(bytes.fromhex("01040411223344AABB")).matched
    assert HexMatcher("01 ** 03").validate() == []


def test_json_path_matcher():
    payload = b'{"status":"ok","temp":24.6,"nested":{"a":1}}\r\n'
    assert JsonPathMatcher("$.status", "==", "ok").match(payload).matched
    assert JsonPathMatcher("$.temp", ">=", 20).match(payload).matched
    assert JsonPathMatcher("$.nested.a", "==", 1).match(payload).matched
    assert not JsonPathMatcher("$.missing", "exists").match(payload).matched
    assert not JsonPathMatcher("$.status", "==", "bad").match(payload).matched


def test_crc_matcher():
    body = bytes.fromhex("01030411223344")
    frame = body + cks.compute(body, "crc16_modbus") + b"\r\n"
    assert CrcMatcher("crc16_modbus").match(frame).matched


def test_byte_count_matcher():
    assert ByteCountMatcher(">=", 4).match(b"abcd").matched
    assert not ByteCountMatcher("==", 3).match(b"abcd").matched


def test_parse_expect_shorthand_and_full():
    spec = parse_expect({"port": "dut", "regex": "^(OK)$", "capture": {"ok": 1}, "timeout_ms": 300})
    assert spec.timeout_ms == 300 and len(spec.matchers) == 1
    assert spec.matchers[0].capture == {"ok": 1}
    full = parse_expect({"port": "dut", "matchers": [{"type": "contains", "text": "OK"}, {"type": "byte_count", "op": ">=", "value": 2}]})
    assert len(full.matchers) == 2


def test_byte_ring_overflow_and_cursor():
    ring = ByteRing(256)
    head = b"0123456789"
    ring.append(head)
    assert ring.read_from(0)[0] == head
    tail = b"a" * 250
    ring.append(tail)
    data, start = ring.read_from(0)
    assert start == len(head) + len(tail) - ring.capacity
    assert data == (head + tail)[-ring.capacity :]


def test_session_loopback_send_and_expect():
    session = PortSession(SessionConfig(device="LOOP", loopback=True, framing="line"))
    session.open()
    try:
        start_cursor = session.ring.total
        session.send_bytes(b"TEMP=24.6C\r\n")
        spec = parse_expect({"port": "dut", "regex": "^TEMP=(-?\\d+\\.\\d+)C$", "capture": {"temp": 1}, "timeout_ms": 1000})
        outcome = session.expect(spec, from_now=False, from_cursor=start_cursor)
        assert outcome.ok, outcome.detail
        assert outcome.captures["temp"] == "24.6"
    finally:
        session.close(silent=True)


def test_session_quiet_send_has_no_tx_event():
    session = PortSession(SessionConfig(device="LOOP", loopback=True))
    session.open()
    try:
        time.sleep(0.02)
        session.send_bytes(b"\x1b", wait=True, record=False)
        events, _ = session.poll_events(0)
        assert not any(ev.direction == "tx" for ev in events)
        assert session.stats()["tx_bytes"] == 1
    finally:
        session.close(silent=True)


class _SilentTransport:
    name = "SILENT"

    def __init__(self) -> None:
        self.is_open = False
        self.written = b""

    def open(self) -> None:
        self.is_open = True

    def close(self) -> None:
        self.is_open = False

    def read(self, size: int) -> bytes:
        time.sleep(0.01)
        return b""

    def write(self, data: bytes) -> int:
        self.written += bytes(data)
        return len(data)

    def flush_input(self) -> None:
        pass

    def flush_output(self) -> None:
        pass

    def set_dtr(self, value: bool) -> None:
        pass

    def set_rts(self, value: bool) -> None:
        pass

    def send_break(self, duration_ms: int = 250) -> None:
        pass


def test_session_data_listener_notified():
    session = PortSession(SessionConfig(device="LOOP", loopback=True))
    seen: list[tuple[str, bytes]] = []
    listener = lambda direction, data: seen.append((direction, data))
    session.add_data_listener(listener)
    session.open()
    try:
        session.send_bytes(b"XY")
        deadline = time.monotonic() + 1
        while time.monotonic() < deadline and ("rx", b"XY") not in seen:
            time.sleep(0.01)
        assert ("tx", b"XY") in seen
        assert ("rx", b"XY") in seen
    finally:
        session.remove_data_listener(listener)
        session.close(silent=True)


def test_command_without_expect_returns_after_send():
    transport = _SilentTransport()
    session = PortSession(SessionConfig(device="SILENT", read_timeout_ms=20), transport=transport)
    session.open()
    try:
        cmd = CommandSpec(name="noexpect", payload="ABC", line_ending="cr", expect=None, timeout_ms=500)
        started = time.monotonic()
        result = execute_command(session, cmd)
        elapsed_ms = (time.monotonic() - started) * 1000
        assert result.ok, result.error
        assert transport.written == b"ABC\r"
        assert elapsed_ms < 200
    finally:
        session.close(silent=True)


def test_session_timeout_returns_context():
    session = PortSession(SessionConfig(device="LOOP", loopback=True))
    session.open()
    try:
        spec = parse_expect({"port": "dut", "contains": "NEVER", "timeout_ms": 120}, 120)
        outcome = session.expect(spec)
        assert not outcome.ok
        assert "超时" in outcome.detail
    finally:
        session.close(silent=True)


def test_loopback_transport_echo():
    t = LoopbackTransport()
    t.open()
    t.write(b"HELLO\r\n")
    time.sleep(0.01)
    assert t.read(64) == b"HELLO\r\n"
    t.close()
    assert not t.is_open
