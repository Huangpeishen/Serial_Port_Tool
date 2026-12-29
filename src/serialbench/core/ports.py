from __future__ import annotations

"""端口枚举与热插拔差分。"""

import threading
import time
from dataclasses import dataclass

import serial
from serial.tools import list_ports

from .errors import ErrorCode, SerialBenchError, make_error
from .events import BUS


@dataclass(frozen=True)
class PortInfo:
    device: str
    description: str = ""
    manufacturer: str = ""
    vid: str | None = None
    pid: str | None = None
    serial_number: str | None = None
    interface: str | None = None
    hwid: str | None = None
    is_open: bool = False
    last_seen: float | None = None
    virtual: bool = False

    @property
    def key(self) -> tuple:
        return (self.device, self.vid, self.pid, self.serial_number)

    @property
    def kind(self) -> str:
        text = f"{self.description} {self.manufacturer} {self.interface} {self.device}".lower()
        if self.virtual:
            return "virtual"
        if "bluetooth" in text or "蓝牙" in text:
            return "bluetooth"
        if self.vid and self.pid:
            return "usb"
        return "other"

    @property
    def kind_label(self) -> str:
        return {"usb": "USB", "bluetooth": "蓝牙", "virtual": "虚拟", "other": "其他"}[self.kind]

    @property
    def display_name(self) -> str:
        return self.description or self.device

    @property
    def identity(self) -> str:
        parts = []
        if self.vid and self.pid:
            parts.append(f"{self.vid}:{self.pid}")
        if self.serial_number:
            parts.append(self.serial_number)
        return " · ".join(parts)

    @property
    def identity_short(self) -> str:
        if self.serial_number:
            return f"{self.vid}:{self.pid} · {self.serial_number}" if self.vid else self.serial_number
        return self.identity

    def to_dict(self) -> dict:
        return {
            "device": self.device,
            "description": self.description,
            "manufacturer": self.manufacturer,
            "vid": self.vid,
            "pid": self.pid,
            "serial": self.serial_number,
            "interface": self.interface,
            "is_open": self.is_open,
        }


class PortEnumerator:
    """0.5s 轮询 + 300ms 去抖的热插拔监听。"""

    def __init__(self, poll_interval_ms: int = 500) -> None:
        self.poll_interval = max(100, poll_interval_ms) / 1000.0
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._on_added: list = []
        self._on_removed: list = []
        self._last: dict[tuple, PortInfo] = {}
        self._lock = threading.Lock()

    # -- 枚举 -------------------------------------------------------------
    def snapshot(self, include_virtual: bool = True) -> list[PortInfo]:
        ports: list[PortInfo] = []
        seen: set[tuple] = set()
        try:
            comports = list(list_ports.comports())
        except Exception:
            comports = []
        now = time.time()
        for p in comports:
            if not p.device:
                continue
            vid = f"{p.vid:04X}" if p.vid is not None else None
            pid = f"{p.pid:04X}" if p.pid is not None else None
            info = PortInfo(
                device=p.device,
                description=p.description or "",
                manufacturer=p.manufacturer or "",
                vid=vid,
                pid=pid,
                serial_number=p.serial_number or None,
                interface=p.interface or None,
                hwid=p.hwid or None,
                # 不做试探性打开：打开端口会切换 DTR/RTS，可能复位目标设备。
                # 真正占用情况以 connect() 的结果为准。
                is_open=False,
                last_seen=now,
            )
            if info.key in seen:
                continue
            seen.add(info.key)
            ports.append(info)
        ports.sort(key=lambda x: (x.kind != "usb", x.device))
        return ports

    # -- 监听 -------------------------------------------------------------
    def watch(self, on_added, on_removed, interval_ms: int | None = None) -> None:
        if self._thread and self._thread.is_alive():
            return
        if interval_ms:
            self.poll_interval = max(100, interval_ms) / 1000.0
        if on_added not in self._on_added:
            self._on_added.append(on_added)
        if on_removed not in self._on_removed:
            self._on_removed.append(on_removed)
        self._stop.clear()
        self._last = {p.key: p for p in self.snapshot()}
        self._thread = threading.Thread(target=self._loop, name="port-watch", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        thread = self._thread
        if thread and thread is not threading.current_thread():
            thread.join(timeout=1.5)
        if thread is not threading.current_thread():
            self._thread = None

    def _loop(self) -> None:
        pending_added: dict[tuple, PortInfo] = {}
        pending_removed: dict[tuple, PortInfo] = {}
        pending_at = 0.0
        while not self._stop.wait(self.poll_interval):
            current = {p.key: p for p in self.snapshot()}
            fire = False
            added: list[PortInfo] = []
            removed: list[PortInfo] = []
            added_cbs: list = []
            removed_cbs: list = []
            with self._lock:
                added_items = [(k, p) for k, p in current.items() if k not in self._last]
                removed_items = [(k, p) for k, p in self._last.items() if k not in current]
                self._last = current
                for k, p in added_items:
                    pending_added[k] = p
                    pending_removed.pop(k, None)
                for k, p in removed_items:
                    pending_removed[k] = p
                    pending_added.pop(k, None)
                if pending_added or pending_removed:
                    now = time.monotonic()
                    if not pending_at:
                        pending_at = now
                    # 300ms 去抖后统一投递
                    if now - pending_at >= 0.3:
                        added = list(pending_added.values())
                        removed = list(pending_removed.values())
                        added_cbs = list(self._on_added)
                        removed_cbs = list(self._on_removed)
                        pending_added.clear()
                        pending_removed.clear()
                        pending_at = 0.0
                        fire = True
            if not fire:
                continue
            for cb in added_cbs:
                for p in added:
                    try:
                        cb(p)
                    except Exception:
                        pass
            for cb in removed_cbs:
                for p in removed:
                    try:
                        cb(p)
                    except Exception:
                        pass
            if added or removed:
                BUS.publish(
                    "ports.changed",
                    added=[p.to_dict() for p in added],
                    removed=[p.to_dict() for p in removed],
                )


def open_port_or_raise(device: str, baud: int = 115200, **kwargs) -> serial.Serial:
    try:
        return serial.Serial(device, baud, exclusive=True, **kwargs)
    except (TypeError, ValueError):
        try:
            return serial.Serial(device, baud, **kwargs)
        except Exception as exc:  # pragma: no cover - 平台相关
            raise _translate(exc, device) from exc
    except Exception as exc:
        raise _translate(exc, device) from exc


def _translate(exc: Exception, device: str) -> SerialBenchError:
    err = make_error(exc, device)
    raw = str(exc) or exc.__class__.__name__
    if err.code == ErrorCode.PORT_BUSY:
        return SerialBenchError(err.code, f"无法打开 {device}：端口被占用或权限不足", context={"raw": raw})
    if err.code == ErrorCode.PORT_NOT_FOUND:
        return SerialBenchError(err.code, f"端口 {device} 不存在或已被拔出", context={"raw": raw})
    if err.code == ErrorCode.PERMISSION_DENIED:
        return SerialBenchError(err.code, f"无法打开 {device}：权限不足", context={"raw": raw})
    return SerialBenchError(err.code, f"打开 {device} 失败：{raw}", context={"raw": raw})


def describe_ports() -> list[dict]:
    return [p.to_dict() for p in PortEnumerator().snapshot()]
