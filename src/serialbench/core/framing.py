from __future__ import annotations

"""分帧策略：把连续字节流切成「可判断的帧」。"""

import threading
import time


class LineFramer:
    def __init__(self, delimiter: bytes = b"\r\n", strip: bool = True, max_frame_bytes: int = 64 * 1024) -> None:
        self.delimiter = delimiter or b"\r\n"
        self.strip = strip
        self.max_frame_bytes = max_frame_bytes
        self._buf = bytearray()
        self.overflow = 0

    def feed(self, chunk: bytes) -> list[bytes]:
        self._buf.extend(chunk)
        frames: list[bytes] = []
        delim = self.delimiter
        dlen = len(delim)
        start = 0
        while True:
            idx = self._buf.find(delim, start)
            if idx < 0:
                break
            if self.strip:
                frames.append(bytes(self._buf[start:idx]))
            else:
                frames.append(bytes(self._buf[start : idx + dlen]))
            start = idx + dlen
        if start:
            del self._buf[:start]
        if len(self._buf) > self.max_frame_bytes:
            # 丢弃到下一个分隔符
            self._buf.clear()
            self.overflow += 1
        return frames

    def flush(self) -> list[bytes]:
        if not self._buf:
            return []
        data = bytes(self._buf)
        self._buf.clear()
        return [data]


class RawFramer:
    """不分帧：每个读取块原样上交。"""

    def __init__(self, max_frame_bytes: int = 64 * 1024) -> None:
        self.max_frame_bytes = max_frame_bytes
        self.overflow = 0

    def feed(self, chunk: bytes) -> list[bytes]:
        return [chunk] if chunk else []

    def flush(self) -> list[bytes]:
        return []


class IdleGapFramer:
    def __init__(self, idle_gap_ms: int = 20, max_frame_bytes: int = 64 * 1024) -> None:
        self.gap = max(0.001, idle_gap_ms / 1000.0)
        self.max_frame_bytes = max_frame_bytes
        self._buf = bytearray()
        self._last = 0.0
        self.overflow = 0
        self._lock = threading.Lock()

    def feed(self, chunk: bytes) -> list[bytes]:
        frames: list[bytes] = []
        with self._lock:
            now = time.monotonic()
            if self._buf and now - self._last >= self.gap:
                frames.append(bytes(self._buf))
                self._buf.clear()
            if chunk:
                self._buf.extend(chunk)
                self._last = now
                if len(self._buf) >= self.max_frame_bytes:
                    while len(self._buf) >= self.max_frame_bytes:
                        frames.append(bytes(self._buf[: self.max_frame_bytes]))
                        del self._buf[: self.max_frame_bytes]
                    self.overflow += 1
        return frames

    def poll(self) -> list[bytes]:
        """读线程周期性调用：空闲达到阈值即出帧。"""
        frames: list[bytes] = []
        with self._lock:
            if self._buf and time.monotonic() - self._last >= self.gap:
                frames.append(bytes(self._buf))
                self._buf.clear()
        return frames

    def flush(self) -> list[bytes]:
        with self._lock:
            if not self._buf:
                return []
            data = bytes(self._buf)
            self._buf.clear()
            return [data]


def make_framer(mode: str = "raw", delimiter: bytes = b"\r\n", idle_gap_ms: int = 20, max_frame_bytes: int = 64 * 1024):
    mode = (mode or "raw").lower()
    if mode == "line":
        return LineFramer(delimiter, True, max_frame_bytes)
    if mode == "idle":
        return IdleGapFramer(idle_gap_ms, max_frame_bytes)
    return RawFramer(max_frame_bytes)
