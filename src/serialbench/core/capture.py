from __future__ import annotations

"""`.sblog` 原始捕获：写入与读取校验。"""

import json
import platform
import struct
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone

import zlib

from .. import __version__

MAGIC = b"SBLG"
VERSION = 1
DIR_RX = 0x01
DIR_TX = 0x02
DIR_MARK = 0x03
DIR_END = 0xFF

_DIR_NAMES = {DIR_RX: "rx", DIR_TX: "tx", DIR_MARK: "mark"}


@dataclass
class CaptureRecord:
    ts_us: int
    direction: str
    data: bytes
    flags: int = 0


class SblogWriter:
    def __init__(self, path: str, header: dict | None = None) -> None:
        self.path = path
        self.header = {
            "created_at": datetime.now(timezone.utc).isoformat(),
            "app": f"SerialBench {__version__}",
            "os": platform.system() or "Unknown",
            "port": {},
            "params": {},
            "encoding": "utf-8",
            "notes": "",
        }
        if header:
            self.header.update(header)
        self._fh = None
        self._start = time.monotonic()
        self._lock = threading.Lock()
        self._last_flush = 0.0
        self.bytes_written = 0
        self.records = 0
        self._open()

    def _open(self) -> None:
        fh = open(self.path, "wb")
        try:
            hjson = json.dumps(self.header, ensure_ascii=False).encode("utf-8")
            fh.write(MAGIC)
            fh.write(struct.pack("<HI", VERSION, len(hjson)))
            fh.write(hjson)
            fh.flush()
        except Exception:
            fh.close()
            raise
        self._fh = fh

    @property
    def is_open(self) -> bool:
        with self._lock:
            return self._fh is not None

    def write(self, direction: int, payload: bytes, ts_us: int | None = None, flags: int = 0) -> None:
        with self._lock:
            fh = self._fh
            if not fh:
                return
            if ts_us is None:
                ts_us = int((time.monotonic() - self._start) * 1_000_000)
            body = struct.pack("<BBHQ", direction, flags, 0, ts_us) + struct.pack("<I", len(payload)) + payload
            crc = zlib.crc32(body) & 0xFFFFFFFF
            fh.write(body + struct.pack("<I", crc))
            self.bytes_written += len(payload)
            self.records += 1
            now = time.monotonic()
            if now - self._last_flush >= 1.0:
                fh.flush()
                self._last_flush = now

    def mark(self, text: str) -> None:
        self.write(DIR_MARK, text.encode("utf-8"))

    def close(self) -> None:
        with self._lock:
            fh = self._fh
            if not fh:
                return
            self._fh = None
            try:
                body = struct.pack("<BBHQ", DIR_END, 0, 0, int((time.monotonic() - self._start) * 1_000_000))
                body += struct.pack("<I", 0)
                crc = zlib.crc32(body) & 0xFFFFFFFF
                fh.write(body + struct.pack("<I", crc))
                fh.flush()
            finally:
                try:
                    fh.close()
                except Exception:
                    pass


def read_sblog(path: str) -> tuple[dict, list[CaptureRecord], bool]:
    """返回 (header, records, truncated)。损坏记录停止解析并标记截断。"""
    with open(path, "rb") as fh:
        data = fh.read()
    if len(data) < 10 or data[:4] != MAGIC:
        raise ValueError("不是有效的 .sblog 文件（magic 检查失败）")
    version, hlen = struct.unpack("<HI", data[4:10])
    if version != VERSION:
        raise ValueError(f"不支持的 .sblog 版本: {version}")
    if 10 + hlen > len(data):
        raise ValueError("不是有效的 .sblog 文件（头部被截断）")
    header = json.loads(data[10 : 10 + hlen].decode("utf-8"))
    pos = 10 + hlen
    records: list[CaptureRecord] = []
    truncated = False
    saw_end = False
    while pos < len(data):
        if pos + 20 > len(data):
            truncated = True
            break
        direction, flags, _reserved, ts_us = struct.unpack("<BBHQ", data[pos : pos + 12])
        length = struct.unpack("<I", data[pos + 12 : pos + 16])[0]
        end = pos + 16 + length + 4
        if end > len(data):
            truncated = True
            break
        payload = data[pos + 16 : pos + 16 + length]
        crc = struct.unpack("<I", data[pos + 16 + length : pos + 20 + length])[0]
        expect_crc = zlib.crc32(data[pos : pos + 16 + length]) & 0xFFFFFFFF
        if crc != expect_crc:
            truncated = True
            break
        if direction == DIR_END:
            saw_end = True
            break
        records.append(CaptureRecord(ts_us, _DIR_NAMES.get(direction, "unknown"), payload, flags))
        pos = end
    if not saw_end:
        truncated = True
    return header, records, truncated
