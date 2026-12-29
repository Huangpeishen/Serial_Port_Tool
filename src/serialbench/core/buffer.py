from __future__ import annotations

"""固定上限的环形字节缓冲。

绝对偏移 ``total`` 持续增长；可读窗口为 [total - capacity, total)。
消费游标被窗口追上时自动前移并累计 ``dropped``，用于溢出告警。
"""

import threading


class ByteRing:
    def __init__(self, capacity: int = 8 * 1024 * 1024) -> None:
        self.capacity = max(256, int(capacity))
        self._buf = bytearray(self.capacity)
        self._total = 0          # 累计写入字节数（绝对偏移）
        self._lock = threading.Lock()
        self.dropped = 0         # 因覆盖丢失的字节数（全局计数）
        self.overflow_events = 0

    @property
    def total(self) -> int:
        with self._lock:
            return self._total

    @property
    def start_offset(self) -> int:
        with self._lock:
            return max(0, self._total - self.capacity)

    def append(self, data: bytes) -> None:
        if not data:
            return
        with self._lock:
            old_start = max(0, self._total - self.capacity)
            orig_n = len(data)
            if orig_n > self.capacity:
                # 超过整个缓冲：只保留尾部，并按窗口前进量记录丢失
                data = data[-self.capacity :]
                n = self.capacity
                self._total += orig_n
                pos = (self._total - n) % self.capacity
            else:
                n = orig_n
                pos = self._total % self.capacity
                self._total += n
            new_start = max(0, self._total - self.capacity)
            lost = max(0, new_start - old_start)
            if lost:
                self.dropped += lost
                self.overflow_events += 1
            end = pos + n
            if end <= self.capacity:
                self._buf[pos:end] = data
            else:
                first = self.capacity - pos
                self._buf[pos:] = data[:first]
                self._buf[: end - self.capacity] = data[first:]

    def read_from(self, cursor: int, limit: int | None = None) -> tuple[bytes, int]:
        """返回 (数据, 有效起点)。cursor 早于窗口起点时会被钳制。"""
        with self._lock:
            start = max(0, self._total - self.capacity)
            cur = max(cursor, start)
            end = self._total
            if limit is not None:
                end = min(end, cur + limit)
            if cur >= end:
                return b"", cur
            n = end - cur
            pos = cur % self.capacity
            view = memoryview(self._buf)
            if pos + n <= self.capacity:
                return bytes(view[pos : pos + n]), cur
            first = self.capacity - pos
            return bytes(view[pos:]) + bytes(view[: n - first]), cur

    def clear(self) -> None:
        with self._lock:
            self._total = 0
            self.dropped = 0

    def dropped_since(self, cursor: int) -> int:
        with self._lock:
            start = max(0, self._total - self.capacity)
            return max(0, start - cursor)
