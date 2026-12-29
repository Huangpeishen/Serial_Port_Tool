from __future__ import annotations

"""传输抽象：真实串口与进程内回环。"""

import threading
import time
from typing import Protocol

import serial

from .ports import open_port_or_raise


class Transport(Protocol):
    name: str
    is_open: bool

    def open(self) -> None: ...
    def close(self) -> None: ...
    def read(self, size: int) -> bytes: ...
    def write(self, data: bytes) -> int: ...
    def flush_input(self) -> None: ...
    def flush_output(self) -> None: ...
    def set_dtr(self, value: bool) -> None: ...
    def set_rts(self, value: bool) -> None: ...
    def send_break(self, duration_ms: int = 250) -> None: ...


class SerialTransport:
    def __init__(
        self,
        device: str,
        baud: int = 115200,
        data_bits: int = 8,
        parity: str = "none",
        stop_bits: float = 1,
        flow: str = "none",
        dtr: bool | None = True,
        rts: bool | None = True,
        read_timeout: float = 0.05,
        write_timeout: float = 2.0,
    ) -> None:
        self.device = device
        self.name = device
        self.baud = baud
        self.data_bits = data_bits
        self.parity = parity
        self.stop_bits = stop_bits
        self.flow = flow
        self._dtr = dtr
        self._rts = rts
        self.read_timeout = read_timeout
        self.write_timeout = write_timeout
        self._serial: serial.Serial | None = None

    @property
    def is_open(self) -> bool:
        return bool(self._serial and self._serial.is_open)

    def open(self) -> None:
        # 重新打开前先释放旧句柄，避免重复打开导致端口占用
        if self._serial is not None:
            try:
                self._serial.close()
            except Exception:
                pass
            self._serial = None
        parity_map = {
            "none": serial.PARITY_NONE,
            "even": serial.PARITY_EVEN,
            "odd": serial.PARITY_ODD,
            "mark": serial.PARITY_MARK,
            "space": serial.PARITY_SPACE,
        }
        stop_map = {1: serial.STOPBITS_ONE, 1.5: serial.STOPBITS_ONE_POINT_FIVE, 2: serial.STOPBITS_TWO}
        flow_map = {
            "none": (False, False, False, False),
            "rtscts": (True, False, False, False),
            "xonxoff": (False, True, False, False),
            "dsrdtr": (False, False, True, False),
        }
        rtscts, xonxoff, dsrdtr, _ = flow_map.get(self.flow, flow_map["none"])
        self._serial = open_port_or_raise(
            self.device,
            self.baud,
            bytesize=int(self.data_bits),
            parity=parity_map.get(self.parity, serial.PARITY_NONE),
            stopbits=stop_map.get(float(self.stop_bits), serial.STOPBITS_ONE),
            timeout=self.read_timeout,
            write_timeout=self.write_timeout,
            rtscts=rtscts,
            xonxoff=xonxoff,
            dsrdtr=dsrdtr,
        )
        if self._dtr is not None:
            try:
                self._serial.dtr = self._dtr
            except Exception:
                pass
        if self._rts is not None:
            try:
                self._serial.rts = self._rts
            except Exception:
                pass

    def close(self) -> None:
        if self._serial:
            try:
                self._serial.close()
            finally:
                self._serial = None

    def read(self, size: int) -> bytes:
        if not self._serial:
            return b""
        return self._serial.read(size)

    def write(self, data: bytes) -> int:
        if not self._serial:
            raise OSError("端口已关闭")
        n = self._serial.write(data)
        return int(n or 0)

    def flush_input(self) -> None:
        if self._serial:
            self._serial.reset_input_buffer()

    def flush_output(self) -> None:
        if self._serial:
            self._serial.reset_output_buffer()

    def set_dtr(self, value: bool) -> None:
        if self._serial:
            self._serial.dtr = value

    def set_rts(self, value: bool) -> None:
        if self._serial:
            self._serial.rts = value

    def send_break(self, duration_ms: int = 250) -> None:
        if not self._serial:
            raise OSError("端口已关闭")
        try:
            self._serial.break_condition = True
            time.sleep(max(0.01, duration_ms / 1000.0))
            self._serial.break_condition = False
        except Exception as exc:
            raise NotImplementedError(str(exc)) from exc


class LoopbackTransport:
    """进程内回环：写入的数据按「设备回显」进入接收队列。

    用于无硬件自测与 CI 回显；写入的字节原样进入接收缓冲。
    """

    name = "回环"

    def __init__(self, echo_delay: float = 0.0, chunk: int = 64) -> None:
        self.echo_delay = echo_delay
        self.chunk = max(1, chunk)
        self._buf = bytearray()
        self._lock = threading.Lock()
        self._open = False
        self._cond = threading.Condition(self._lock)
        self._closed = threading.Event()

    @property
    def is_open(self) -> bool:
        return self._open

    def open(self) -> None:
        self._open = True
        self._closed.clear()

    def close(self) -> None:
        self._open = False
        self._closed.set()
        with self._cond:
            self._cond.notify_all()

    def read(self, size: int) -> bytes:
        with self._cond:
            if not self._buf and self._open:
                self._cond.wait(self.echo_delay if self.echo_delay else 0.05)
            n = min(size, len(self._buf))
            data = bytes(self._buf[:n])
            del self._buf[:n]
            return data

    def write(self, data: bytes) -> int:
        if not self._open:
            raise OSError("回环传输已关闭")
        self._push(self._respond(data))
        return len(data)

    def _respond(self, data: bytes) -> bytes:
        return data

    def _push(self, data: bytes) -> None:
        if not data:
            return
        with self._cond:
            self._buf.extend(data)
            self._cond.notify_all()

    def flush_input(self) -> None:
        with self._cond:
            self._buf.clear()

    def flush_output(self) -> None:
        pass

    def set_dtr(self, value: bool) -> None:
        pass

    def set_rts(self, value: bool) -> None:
        pass

    def send_break(self, duration_ms: int = 250) -> None:
        pass
