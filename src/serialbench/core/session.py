from __future__ import annotations

"""端口会话：单端口读/写线程、环形缓冲、事件与期望等待。"""

import queue
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime
from itertools import islice
from typing import Callable

from .buffer import ByteRing
from .capture import DIR_RX, DIR_TX, SblogWriter
from .errors import ErrorCode, SerialBenchError, make_error
from .framing import make_framer
from .matcher import ExpectSpec, Matcher, MatchResult
from .payload import apply_line_ending, encode, parse_hex
from .transport import LoopbackTransport, SerialTransport, Transport

STATE_CLOSED = "closed"
STATE_OPENING = "opening"
STATE_OPEN = "open"
STATE_DISCONNECTING = "disconnecting"
STATE_DISCONNECTED = "disconnected"

STATE_LABELS = {
    STATE_CLOSED: "未连接",
    STATE_OPENING: "连接中",
    STATE_OPEN: "已连接",
    STATE_DISCONNECTING: "断开中",
    STATE_DISCONNECTED: "已断开",
}


@dataclass
class SessionConfig:
    device: str
    baud: int = 115200
    data_bits: int = 8
    parity: str = "none"
    stop_bits: float = 1
    flow: str = "none"
    dtr: bool | None = True
    rts: bool | None = True
    encoding: str = "utf-8"
    line_ending: str = "cr"
    framing: str = "raw"
    delimiter: str = "\\r\\n"
    idle_gap_ms: int = 20
    read_size: int = 4096
    read_timeout_ms: int = 50
    write_timeout_ms: int = 2000
    ring_bytes: int = 8 * 1024 * 1024
    auto_reconnect: bool = False
    reconnect_max: int = 5
    loopback: bool = False
    log_dir: str | None = None

    def delimiter_bytes(self) -> bytes:
        raw = self.delimiter or "\\r\\n"
        try:
            from .payload import unescape

            return unescape(raw).encode("latin-1")
        except Exception:
            return b"\r\n"


@dataclass
class SessionEvent:
    seq: int
    ts: float
    wall: datetime
    direction: str  # rx | tx | notice | error | mark
    data: bytes = b""
    note: str = ""

    @property
    def size(self) -> int:
        return len(self.data)


@dataclass
class ExpectOutcome:
    ok: bool
    captures: dict[str, str] = field(default_factory=dict)
    received: bytes = b""
    detail: str = ""
    matched_text: str = ""
    consumed_to: int = 0
    elapsed_ms: int = 0
    error_code: str = ""
    matcher_results: list[MatchResult] = field(default_factory=list)


class PortSession:
    def __init__(self, config: SessionConfig, transport: Transport | None = None, bus=None) -> None:
        self.config = config
        self._transport = transport
        self._bus = bus
        self.state = STATE_CLOSED
        self.last_error: SerialBenchError | None = None
        self.ring = ByteRing(config.ring_bytes)
        self._cursor = 0
        self._framer = make_framer(config.framing, config.delimiter_bytes(), config.idle_gap_ms)
        self._state_lock = threading.RLock()
        self._events_lock = threading.Lock()
        self._events: deque[SessionEvent] = deque()
        self._event_base = 0
        self._event_seq = 0
        self._max_events = 50000
        self._dropped_display = 0
        self._read_thread: threading.Thread | None = None
        self._write_thread: threading.Thread | None = None
        self._write_queue: queue.Queue = queue.Queue(maxsize=10000)
        self._stop = threading.Event()
        self._cond = threading.Condition(self._events_lock)
        self._state_callbacks: list[Callable[[str, str, str | None], None]] = []
        self._data_callbacks: list[Callable[[str, bytes], None]] = []
        self._capture: SblogWriter | None = None
        self._capture_lock = threading.Lock()
        self._log_fh = None
        self._log_lock = threading.RLock()
        self.log_path = ""
        self._log_last_flush = 0.0
        self.rx_bytes = 0
        self.tx_bytes = 0
        self.opened_at: float | None = None
        self._reconnect_attempt = 0
        self._auto_reconnect_running = False
        self._last_rx_at = 0.0
        self._last_tx_at = 0.0
        self.frames_emitted = 0
        self.overflowed = False
        self._read_errors = 0

    # -- 状态 -------------------------------------------------------------
    @property
    def is_open(self) -> bool:
        return self.state == STATE_OPEN

    @property
    def device(self) -> str:
        return self.config.device

    def add_state_listener(self, cb: Callable[[str, str, str | None], None]) -> None:
        with self._state_lock:
            if cb not in self._state_callbacks:
                self._state_callbacks.append(cb)

    def remove_state_listener(self, cb: Callable[[str, str, str | None], None]) -> None:
        with self._state_lock:
            try:
                self._state_callbacks.remove(cb)
            except ValueError:
                pass

    def add_data_listener(self, cb: Callable[[str, bytes], None]) -> None:
        with self._state_lock:
            if cb not in self._data_callbacks:
                self._data_callbacks.append(cb)

    def remove_data_listener(self, cb: Callable[[str, bytes], None]) -> None:
        with self._state_lock:
            try:
                self._data_callbacks.remove(cb)
            except ValueError:
                pass

    def _notify_data(self, direction: str, data: bytes) -> None:
        with self._state_lock:
            callbacks = list(self._data_callbacks)
        for cb in callbacks:
            try:
                cb(direction, data)
            except Exception:
                pass

    def _notify_state(self, old: str, new_state: str, error: SerialBenchError | None) -> None:
        detail = None
        if error is not None:
            detail = error.message + (f"。{error.hint}" if error.hint else "")
        with self._state_lock:
            callbacks = list(self._state_callbacks)
        for cb in callbacks:
            try:
                cb(old, new_state, detail)
            except Exception:
                pass
        if self._bus:
            self._bus.publish(
                "session.state",
                device=self.config.device,
                old=old,
                new=new_state,
                error=error.message if error else None,
                code=error.code if error else None,
            )

    def _set_state(self, new_state: str, error: SerialBenchError | None = None) -> None:
        with self._state_lock:
            old = self.state
            self.state = new_state
            self.last_error = error
        self._notify_state(old, new_state, error)

    # -- 打开 / 关闭 -------------------------------------------------------
    def _make_transport(self) -> Transport:
        if self.config.loopback:
            return LoopbackTransport()
        return SerialTransport(
            device=self.config.device,
            baud=self.config.baud,
            data_bits=self.config.data_bits,
            parity=self.config.parity,
            stop_bits=self.config.stop_bits,
            flow=self.config.flow,
            dtr=self.config.dtr,
            rts=self.config.rts,
            read_timeout=max(0.005, self.config.read_timeout_ms / 1000.0),
            write_timeout=max(0.05, self.config.write_timeout_ms / 1000.0),
        )

    def open(self) -> None:
        with self._state_lock:
            if self.state in (STATE_OPEN, STATE_OPENING):
                return
            old_state = self.state
            self.state = STATE_OPENING
            self.last_error = None
        self._notify_state(old_state, STATE_OPENING, None)
        try:
            if self._transport is None:
                self._transport = self._make_transport()
            self._transport.open()
        except SerialBenchError as exc:
            self._set_state(STATE_CLOSED, exc)
            self.add_notice(f"连接失败：{exc.message}", level="error")
            raise
        except Exception as exc:
            err = make_error(exc, self.config.device)
            self._set_state(STATE_CLOSED, err)
            self.add_notice(f"连接失败：{err.message}", level="error")
            raise err from exc
        cancelled = False
        with self._state_lock:
            if self.state != STATE_OPENING:
                cancelled = True
            else:
                self._stop.clear()
                self._open_text_log()
                self._framer = make_framer(self.config.framing, self.config.delimiter_bytes(), self.config.idle_gap_ms)
                self._cursor = self.ring.total
                self.rx_bytes = 0
                self.tx_bytes = 0
                self.opened_at = time.monotonic()
                self._read_thread = threading.Thread(target=self._read_loop, name=f"reader-{self.config.device}", daemon=True)
                self._write_thread = threading.Thread(target=self._write_loop, name=f"writer-{self.config.device}", daemon=True)
                self._read_thread.start()
                self._write_thread.start()
                self.state = STATE_OPEN
                self.last_error = None
        if cancelled:
            try:
                if self._transport:
                    self._transport.close()
            except Exception:
                pass
            return
        self._notify_state(STATE_OPENING, STATE_OPEN, None)
        self.add_notice(f"已连接 {self.config.device} · {self.config.baud} {self.config.data_bits}{self.config.parity[:1].upper()}{int(self.config.stop_bits)}")
        self._reconnect_attempt = 0

    def close(self, silent: bool = False) -> None:
        with self._state_lock:
            if self.state in (STATE_CLOSED, STATE_DISCONNECTING):
                return
            old_state = self.state
            self.state = STATE_DISCONNECTING
            self.last_error = None
        self._notify_state(old_state, STATE_DISCONNECTING, None)
        # 先尽量排空写队列（最多 1s），再停止线程与释放句柄
        deadline = time.monotonic() + 1.0
        writer = self._write_thread
        with self._write_queue.all_tasks_done:
            while self._write_queue.unfinished_tasks and writer is not None and writer.is_alive():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self._write_queue.all_tasks_done.wait(min(remaining, 0.05))
        self._stop.set()
        self._flush_write_queue(SerialBenchError(ErrorCode.DEVICE_DISCONNECTED, "端口已关闭，发送已取消"))
        if self._transport:
            try:
                self._transport.close()
            except Exception:
                pass
        for t in (self._read_thread, self._write_thread):
            if t and t.is_alive() and t is not threading.current_thread():
                t.join(timeout=2.0)
        self._read_thread = None
        self._write_thread = None
        self.stop_capture()
        self._close_text_log()
        self._set_state(STATE_CLOSED)
        if not silent:
            self.add_notice("端口已关闭")

    def _open_text_log(self) -> None:
        with self._log_lock:
            self._close_text_log()
            if not self.config.log_dir:
                return
            try:
                from pathlib import Path

                root = Path(self.config.log_dir)
                root.mkdir(parents=True, exist_ok=True)
                safe = self.config.device.replace("/", "_").replace("\\", "_").replace(":", "_")
                stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
                self.log_path = str(root / (stamp + "_" + safe + ".log"))
                fh = open(self.log_path, "a", encoding="utf-8", buffering=65536)
                try:
                    fh.write("# SerialBench " + datetime.now().isoformat() + " " + self.config.device + chr(10))
                    fh.flush()
                except Exception:
                    fh.close()
                    raise
                self._log_fh = fh
                self._log_last_flush = time.monotonic()
            except Exception:
                self._log_fh = None
                self.log_path = ""

    def _close_text_log(self) -> None:
        with self._log_lock:
            fh = self._log_fh
            self._log_fh = None
            if fh:
                try:
                    fh.flush()
                except Exception:
                    pass
                try:
                    fh.close()
                except Exception:
                    pass

    def _write_log_line(self, direction: str, data: bytes) -> None:
        if not self._log_fh:
            return
        try:
            from .payload import escape_bytes

            ts = datetime.now().strftime("%H:%M:%S.%f")[:-3]
            line = "[" + ts + "] " + direction + " " + escape_bytes(data) + chr(10)
        except Exception:
            return
        error: Exception | None = None
        with self._log_lock:
            fh = self._log_fh
            if not fh:
                return
            try:
                fh.write(line)
                now = time.monotonic()
                if now - self._log_last_flush >= 1.0:
                    fh.flush()
                    self._log_last_flush = now
            except Exception as exc:
                self._log_fh = None
                self.log_path = ""
                error = exc
                try:
                    fh.close()
                except Exception:
                    pass
        if error is not None:
            self.add_notice(f"文本日志写入失败，已停止写入：{error}", level="error")

    def _flush_write_queue(self, error: SerialBenchError | None = None) -> None:
        while True:
            try:
                item = self._write_queue.get_nowait()
            except queue.Empty:
                return
            try:
                if isinstance(item, tuple) and len(item) == 4:
                    _data, done, error_box, _record = item
                    if isinstance(error_box, list) and error_box[0] is None:
                        error_box[0] = error or SerialBenchError(ErrorCode.DEVICE_DISCONNECTED, "端口已关闭，发送已取消")
                    if done is not None:
                        done.set()
            finally:
                self._write_queue.task_done()

    # -- 线程 -------------------------------------------------------------
    def _read_loop(self) -> None:
        while not self._stop.is_set():
            try:
                if not self._transport or not self._transport.is_open:
                    raise OSError("端口已关闭")
                chunk = self._transport.read(self.config.read_size)
            except Exception as exc:
                if self._stop.is_set():
                    return
                if _is_transient_io_error(exc) and self._read_errors < 10:
                    self._read_errors += 1
                    time.sleep(0.05)
                    continue
                self._on_io_error(exc)
                return
            if chunk:
                self._read_errors = 0
                self._handle_rx(chunk)
            else:
                self._read_errors = 0
                # 空闲分帧：无数据时检查是否该出帧
                poll = getattr(self._framer, "poll", None)
                if poll:
                    frames = poll()
                    if frames:
                        self._emit_frame_info(frames)

    def _capture_write(self, direction: int, data: bytes) -> None:
        failed: SblogWriter | None = None
        error: Exception | None = None
        with self._capture_lock:
            cap = self._capture
            if cap is None:
                return
            try:
                cap.write(direction, data)
            except Exception as exc:
                self._capture = None
                failed = cap
                error = exc
        if failed is not None:
            try:
                failed.close()
            except Exception:
                pass
            self.add_notice(f"录制写入失败，已停止录制：{error}", level="error")

    def _handle_rx(self, chunk: bytes) -> None:
        now = time.monotonic()
        self._last_rx_at = now
        self.rx_bytes += len(chunk)
        self._capture_write(DIR_RX, chunk)
        self.ring.append(chunk)
        self._write_log_line("RX", chunk)
        self._append_event("rx", chunk)
        if self._bus:
            self._bus.publish("data.rx", device=self.config.device, data=chunk, ts=now)
        self._framer.feed(chunk)
        self._notify_data("rx", chunk)

    def _emit_frame_info(self, frames: list[bytes]) -> None:
        self.frames_emitted += len(frames)

    def _write_loop(self) -> None:
        while not self._stop.is_set():
            try:
                item = self._write_queue.get(timeout=0.1)
            except queue.Empty:
                continue
            data, done, error_box, record = item
            try:
                if not self._transport or not self._transport.is_open:
                    raise OSError("端口已关闭")
                total = 0
                view = memoryview(data)
                while total < len(view):
                    n = self._transport.write(view[total:])
                    if n <= 0:
                        raise OSError("写入返回 0 字节")
                    total += n
                self.tx_bytes += len(data)
                self._last_tx_at = time.monotonic()
                if record:
                    self._capture_write(DIR_TX, data)
                    self._write_log_line("TX", data)
                    self._append_event("tx", data)
                    if self._bus:
                        self._bus.publish("data.tx", device=self.config.device, data=data, ts=time.monotonic())
                    self._notify_data("tx", data)
                error_box[0] = None
            except Exception as exc:
                err = make_error(exc, self.config.device)
                error_box[0] = err
                if not self._stop.is_set():
                    self._on_io_error(exc)
            finally:
                if done:
                    done.set()
                self._write_queue.task_done()

    def _on_io_error(self, exc: Exception) -> None:
        with self._state_lock:
            if self.state in (STATE_CLOSED, STATE_DISCONNECTED, STATE_DISCONNECTING):
                return
            old_state = self.state
            self.state = STATE_DISCONNECTING
        err = make_error(exc, self.config.device)
        if (
            not self.config.loopback
            and self.opened_at
            and time.monotonic() - self.opened_at < 2.5
            and (self.config.dtr or self.config.rts)
        ):
            err.hint = (
                "连接后立即断开：可能是 DTR/RTS 复位了目标设备。"
                "请在「高级参数」将 DTR/RTS 改为「悬空」，再重新连接。"
            )
        self._notify_state(old_state, STATE_DISCONNECTING, None)
        # 释放句柄并停止线程，保证可以重新打开；保留日志与统计
        self._stop.set()
        self._flush_write_queue(err)
        try:
            if self._transport:
                self._transport.close()
        except Exception:
            pass
        if self._log_fh:
            try:
                import datetime as _dt

                with self._log_lock:
                    fh = self._log_fh
                    if fh:
                        fh.write("# IO_ERROR " + _dt.datetime.now().isoformat() + " " + err.message + chr(10))
                        fh.flush()
            except Exception:
                pass
        self.stop_capture()
        self._close_text_log()
        self._set_state(STATE_DISCONNECTED, err)
        self.add_notice(
            f"IO 错误：{err.message}。{err.hint}（端口已释放，可重新连接）",
            level="error",
        )
        if self.config.auto_reconnect:
            start = False
            with self._state_lock:
                if not self._auto_reconnect_running:
                    self._auto_reconnect_running = True
                    start = True
            if start:
                threading.Thread(target=self._reconnect_loop, name="auto-reconnect", daemon=True).start()

    def reopen(self) -> None:
        """断开后重新打开同一端口（复用标签页与历史日志）。

        某些驱动在句柄释放后需要短暂时间才能再次打开，这里做最多 3 次
        递增退避重试；失败时抛出最后一次结构化错误。
        """
        self.close(silent=True)
        with self._state_lock:
            self.state = STATE_CLOSED
        self._transport = None
        self._stop.clear()
        self._write_queue = queue.Queue(maxsize=10000)
        self.last_error = None
        self._read_errors = 0
        last: SerialBenchError | None = None
        for attempt in range(3):
            try:
                self.open()
                return
            except SerialBenchError as exc:
                last = exc
                if attempt < 2:
                    time.sleep(0.25 * (attempt + 1))
                    with self._state_lock:
                        self.state = STATE_CLOSED
        if last is not None:
            raise last

    def _reconnect_loop(self) -> None:
        delays = [0.5, 1, 2, 5, 10]
        try:
            # 等待旧读/写线程退出后再清除停止标志，避免同时出现两个写线程
            for t in (self._read_thread, self._write_thread):
                if t and t is not threading.current_thread() and t.is_alive():
                    t.join(timeout=1.5)
            self._stop.clear()
            for attempt in range(1, max(1, self.config.reconnect_max) + 1):
                if self._stop.is_set():
                    return
                wait = delays[min(attempt - 1, len(delays) - 1)]
                self.add_notice(f"自动重连第 {attempt}/{self.config.reconnect_max} 次，{wait:.1f}s 后尝试", level="warning")
                if self._stop.wait(wait):
                    return
                try:
                    self.close(silent=True)
                    self._stop.clear()
                    self._transport = None
                    self.open()
                    self.add_notice("自动重连成功")
                    return
                except Exception as exc:
                    self.add_notice(f"第 {attempt} 次重连失败：{exc}", level="warning")
                    continue
            self.add_notice("自动重连失败，已停止", level="error")
        finally:
            self._auto_reconnect_running = False

    # -- 事件 -------------------------------------------------------------
    def _append_event(self, direction: str, data: bytes, note: str = "") -> None:
        with self._cond:
            self._event_seq += 1
            ev = SessionEvent(self._event_seq, time.monotonic(), datetime.now(), direction, data, note)
            self._events.append(ev)
            if len(self._events) > self._max_events:
                drop = len(self._events) - self._max_events
                for _ in range(drop):
                    self._events.popleft()
                self._event_base += drop
                self._dropped_display += drop
            self._cond.notify_all()

    def add_notice(self, text: str, level: str = "info") -> None:
        self._append_event("notice" if level == "info" else "error", b"", text)

    def poll_events(self, after_seq: int = 0) -> tuple[list[SessionEvent], int]:
        with self._cond:
            if after_seq < self._event_base:
                after_seq = self._event_base
            if not self._events or after_seq >= self._event_seq:
                return [], after_seq
            count = self._event_seq - after_seq
            if count >= len(self._events):
                items = list(self._events)
            else:
                items = list(islice(self._events, len(self._events) - count, None))
            new_seq = items[-1].seq if items else after_seq
        return items, new_seq

    @property
    def last_seq(self) -> int:
        with self._cond:
            return self._event_seq

    @property
    def display_dropped(self) -> int:
        return self._dropped_display

    # -- 发送 -------------------------------------------------------------
    def send_bytes(self, data: bytes, wait: bool = True, timeout: float | None = None, record: bool = True) -> None:
        """发送字节。record=False 时仍实际写入并计入 TX 计数，但不产生 TX 日志/捕获事件。"""
        if not data:
            return
        if self._stop.is_set() or self.state != STATE_OPEN:
            raise SerialBenchError(ErrorCode.NO_PORT, "端口未连接，无法发送", context={"device": self.config.device})
        done = threading.Event()
        error_box: list = [None]
        try:
            self._write_queue.put_nowait((data, done, error_box, record))
        except queue.Full as exc:
            raise SerialBenchError(ErrorCode.BUFFER_OVERFLOW, "发送队列已满（10000 条），请降低发送频率") from exc
        if wait:
            if not done.wait(timeout if timeout is not None else (self.config.write_timeout_ms / 1000.0 + 1.0)):
                raise SerialBenchError(ErrorCode.WRITE_TIMEOUT, "写入超时：设备未及时接收数据")
            if error_box[0]:
                raise error_box[0]

    def send_text(self, text: str, line_ending: str | None = None, encoding: str | None = None) -> None:
        enc = encoding or self.config.encoding
        ending = line_ending if line_ending is not None else self.config.line_ending
        from .payload import unescape

        data = apply_line_ending(encode(unescape(text), enc), ending)
        self.send_bytes(data)

    def send_hex(self, text: str) -> None:
        self.send_bytes(parse_hex(text))

    def clear_input(self) -> None:
        self.ring.clear()
        self._cursor = 0
        if self._transport:
            try:
                self._transport.flush_input()
            except Exception:
                pass

    # -- 期望 -------------------------------------------------------------
    def expect(
        self,
        spec: ExpectSpec,
        cancel: threading.Event | None = None,
        from_now: bool = True,
        from_cursor: int | None = None,
    ) -> ExpectOutcome:
        started = time.monotonic()
        if from_cursor is not None:
            start_cursor = from_cursor
        else:
            start_cursor = self.ring.total if from_now else self._cursor
        deadline = started + spec.timeout_ms / 1000.0
        first_byte_deadline = (
            started + spec.first_byte_ms / 1000.0 if spec.first_byte_ms else None
        )
        silence = next((m for m in spec.matchers if m.is_silence), None)
        non_silence = [m for m in spec.matchers if not m.is_silence]
        silence_start = started
        last_results: list[MatchResult] = []
        data = b""
        real_start = start_cursor
        last_total: int | None = None
        consumed = 0
        matched_ok = False
        while True:
            if cancel is not None and cancel.is_set():
                return ExpectOutcome(False, detail="已取消", error_code=ErrorCode.CANCELLED, elapsed_ms=int((time.monotonic() - started) * 1000))
            now = time.monotonic()
            total_now = self.ring.total
            changed = last_total is None or total_now != last_total
            if changed:
                if last_total is not None and total_now > last_total:
                    silence_start = now
                data, real_start = self.ring.read_from(start_cursor)
                last_total = total_now
                if not spec.matchers:
                    if data:
                        consumed_abs = real_start + len(data)
                        if spec.consume:
                            self._cursor = consumed_abs
                        return ExpectOutcome(True, received=data, consumed_to=consumed_abs, elapsed_ms=int((now - started) * 1000))
                    matched_ok = False
                elif non_silence:
                    if data:
                        results, consumed = self._evaluate(non_silence, data, spec.capture)
                        last_results = results
                        matched_ok = bool(results) and all(r.matched for r in results)
                    else:
                        matched_ok = False
                        consumed = 0
                else:
                    # 仅配置了静默匹配器
                    matched_ok = True
            if silence is not None:
                quiet_elapsed = now - silence_start
                if (not non_silence or matched_ok) and quiet_elapsed >= silence.duration_ms / 1000.0:  # type: ignore[attr-defined]
                    if non_silence:
                        consumed_abs = real_start + consumed
                        if spec.consume:
                            self._cursor = consumed_abs
                        detail = "; ".join(r.detail for r in last_results if r.detail)
                        silence_detail = f"静默 {silence.duration_ms}ms 达成"  # type: ignore[attr-defined]
                        return ExpectOutcome(
                            True,
                            captures=self._collect(last_results),
                            received=data[:consumed],
                            consumed_to=consumed_abs,
                            elapsed_ms=int((now - started) * 1000),
                            matcher_results=last_results,
                            detail=(detail + "; " + silence_detail) if detail else silence_detail,
                        )
                    consumed_abs = real_start + len(data)
                    if spec.consume:
                        self._cursor = consumed_abs
                    return ExpectOutcome(
                        True,
                        detail=f"静默 {silence.duration_ms}ms 达成",  # type: ignore[attr-defined]
                        elapsed_ms=int((now - started) * 1000),
                        received=data,
                        consumed_to=consumed_abs,
                    )
            elif non_silence and matched_ok and data:
                consumed_abs = real_start + consumed
                if spec.consume:
                    self._cursor = consumed_abs
                return ExpectOutcome(
                    True,
                    captures=self._collect(last_results),
                    received=data[:consumed],
                    consumed_to=consumed_abs,
                    elapsed_ms=int((now - started) * 1000),
                    matcher_results=last_results,
                    detail="; ".join(r.detail for r in last_results if r.detail),
                )
            if first_byte_deadline and not data and now >= first_byte_deadline:
                return ExpectOutcome(False, detail=f"首字节超时（{spec.first_byte_ms}ms 内无数据）", error_code=ErrorCode.MATCH_TIMEOUT, elapsed_ms=int((now - started) * 1000))
            if now >= deadline:
                tail = data[-4096:]
                detail = "超时未匹配"
                if silence is not None and non_silence and matched_ok:
                    detail = f"静默 {silence.duration_ms}ms 未达成"  # type: ignore[attr-defined]
                elif last_results:
                    detail = "；".join(r.detail for r in last_results if r.detail and not r.matched) or detail
                return ExpectOutcome(
                    False,
                    received=tail,
                    detail=f"{detail}（超时 {spec.timeout_ms}ms）",
                    error_code=ErrorCode.MATCH_TIMEOUT,
                    elapsed_ms=int((now - started) * 1000),
                    matcher_results=last_results,
                )
            time.sleep(0.005 if changed else 0.01)

    def _evaluate(self, matchers: list[Matcher], data: bytes, capture_spec: dict) -> tuple[list[MatchResult], int]:
        """所有匹配器针对同一段响应求值（AND 语义），消费游标取最远命中位置。"""
        results: list[MatchResult] = []
        scan = 0
        for m in matchers:
            if m.is_silence:
                continue
            r = m.match(data, self.config.encoding)
            results.append(r)
            if not r.matched:
                break
            scan = max(scan, r.end)
        return results, scan

    @staticmethod
    def _collect(results: list[MatchResult]) -> dict[str, str]:
        out: dict[str, str] = {}
        for r in results:
            out.update(r.captures)
        return out

    def send_and_expect(
        self,
        payload: bytes | None,
        spec: ExpectSpec,
        cancel: threading.Event | None = None,
        drain: bool = False,
    ) -> ExpectOutcome:
        if drain:
            self.clear_input()
        start_cursor = self.ring.total
        if payload:
            self.send_bytes(payload)
        if not spec.matchers:
            # 没有期望响应时只负责发送，不等待；否则会白等到超时并误报失败
            return ExpectOutcome(True, received=b"", consumed_to=self.ring.total, detail="已发送（未配置期望响应）")
        return self.expect(spec, cancel=cancel, from_now=False, from_cursor=start_cursor)

    # -- 捕获 -------------------------------------------------------------
    def start_capture(self, path: str, notes: str = "") -> SblogWriter:
        header = {
            "port": {"device": self.config.device},
            "params": {
                "baud": self.config.baud,
                "data_bits": self.config.data_bits,
                "parity": self.config.parity,
                "stop_bits": self.config.stop_bits,
                "flow": self.config.flow,
            },
            "encoding": self.config.encoding,
            "notes": notes,
        }
        writer = SblogWriter(path, header)
        with self._capture_lock:
            old = self._capture
            self._capture = writer
        if old is not None:
            try:
                old.close()
            except Exception:
                pass
        self.add_notice(f"开始录制：{path}")
        return writer

    def stop_capture(self) -> None:
        with self._capture_lock:
            cap = self._capture
            self._capture = None
        if cap is not None:
            try:
                cap.close()
            except Exception as exc:
                self.add_notice(f"停止录制失败：{exc}", level="error")
            self.add_notice("录制已停止")

    @property
    def capturing(self) -> bool:
        with self._capture_lock:
            cap = self._capture
        return cap is not None and cap.is_open

    def set_dtr(self, value: bool) -> None:
        if self._transport:
            self._transport.set_dtr(value)

    def set_rts(self, value: bool) -> None:
        if self._transport:
            self._transport.set_rts(value)

    def send_break(self, duration_ms: int = 250) -> None:
        if self._transport:
            self._transport.send_break(duration_ms)

    def stats(self) -> dict:
        now = time.monotonic()
        return {
            "rx_bytes": self.rx_bytes,
            "tx_bytes": self.tx_bytes,
            "dropped": self.ring.dropped,
            "cursor_dropped": self.ring.dropped_since(self._cursor),
            "display_dropped": self._dropped_display,
            "capturing": self.capturing,
            "log_path": self.log_path,
            "uptime": (now - self.opened_at) if self.opened_at else 0.0,
            "state": self.state,
        }


_TRANSIENT_IO_MARKERS = (
    "returned no data",
    "device reports readiness",
    "i/o operation has been aborted",
    "操作已中止",
)


def _is_transient_io_error(exc: Exception) -> bool:
    text = str(exc).lower()
    return any(marker in text for marker in _TRANSIENT_IO_MARKERS)
