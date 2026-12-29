from __future__ import annotations

"""config.toml 读写（标准库 tomllib + 轻量序列化）。"""

import copy
import os
import tempfile
import tomllib
from pathlib import Path
from typing import Any

from . import paths

DEFAULTS: dict[str, Any] = {
    "general": {
        "language": "zh-CN",
        "theme": "dark",
        "poll_interval_ms": 500,
        "debounce_ms": 300,
        "restore_session": True,
        "reduce_motion": False,
    },
    "terminal": {
        "default_encoding": "utf-8",
        # 串口终端惯例：Enter 发送单个 CR；CRLF 在 Unix/Linux Shell 中会被当成两次换行
        "default_line_ending": "cr",
        "timestamp_format": "%H:%M:%S.%f",
        "max_display_lines": 20000,
        "scrollback_lines": 5000,
        "ui_flush_ms": 50,
        "font_size": 13,
        "soft_wrap": False,
        "auto_scroll": True,
    },
    "buffer": {"ring_bytes": 8388608, "write_queue_bytes": 4194304},
    "capture": {"enabled_by_default": False, "max_total_gb": 2, "flush_bytes": 65536, "flush_interval_ms": 1000},
    "logging": {
        "level": "info",
        "rotate_mb": 100,
        "keep_files": 10,
        "redact_patterns": [
            "(?i)(password|pwd|token)\\s*=\\s*(?:\"[^\"]*\"|'[^']*'|\\S+)",
        ],
    },
    "window": {"width": 1440, "height": 900, "x": -1, "y": -1, "device_panel_width": 248, "inspector_width": 288},
    "paths": {"log_dir": "", "capture_dir": ""},
}


def _deep_merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


class Config:
    def __init__(self, data: dict | None = None, path: Path | None = None) -> None:
        self.path = path or paths.config_path()
        self.data = _deep_merge(DEFAULTS, data or {})
        self.load_error: str | None = None

    @classmethod
    def load(cls, path: Path | None = None) -> "Config":
        p = path or paths.config_path()
        data: dict = {}
        load_error: str | None = None
        if p.exists():
            try:
                with p.open("rb") as fh:
                    data = tomllib.load(fh)
            except Exception as exc:
                data = {}
                load_error = str(exc)
        cls._migrate(data)
        cfg = cls(data, p)
        cfg.load_error = load_error
        return cfg

    @staticmethod
    def _migrate(data: dict) -> None:
        """一次性迁移：旧版本默认 CRLF，在 Unix Shell 中一次 Enter 会变成两行。"""
        general = data.setdefault("general", {})
        if general.get("line_ending_default_cr"):
            return
        terminal = data.setdefault("terminal", {})
        if terminal.get("default_line_ending", "crlf") == "crlf":
            terminal["default_line_ending"] = "cr"
        general["line_ending_default_cr"] = True

    def get(self, dotted: str, default: Any = None) -> Any:
        cur: Any = self.data
        for part in dotted.split("."):
            if not isinstance(cur, dict) or part not in cur:
                return default
            cur = cur[part]
        return cur

    def set(self, dotted: str, value: Any) -> None:
        parts = dotted.split(".")
        cur = self.data
        for part in parts[:-1]:
            cur = cur.setdefault(part, {})
        cur[parts[-1]] = value

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        text = _dump_toml(self.data)
        fd, tmp = tempfile.mkstemp(prefix=self.path.name + ".", suffix=".tmp", dir=str(self.path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(text)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, self.path)
        except Exception:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise


def _fmt(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(_fmt(item) for item in value) + "]"
    text = str(value)
    out: list[str] = []
    for ch in text:
        code = ord(ch)
        if ch == "\\":
            out.append("\\\\")
        elif ch == '"':
            out.append('\\"')
        elif ch == "\b":
            out.append("\\b")
        elif ch == "\t":
            out.append("\\t")
        elif ch == "\n":
            out.append("\\n")
        elif ch == "\f":
            out.append("\\f")
        elif ch == "\r":
            out.append("\\r")
        elif code < 0x20 or code == 0x7F:
            out.append(f"\\u{code:04x}")
        else:
            out.append(ch)
    return '"' + "".join(out) + '"'


def _dump_toml(data: dict, prefix: str = "") -> str:
    lines: list[str] = []
    scalars = {k: v for k, v in data.items() if not isinstance(v, dict)}
    tables = {k: v for k, v in data.items() if isinstance(v, dict)}
    if scalars:
        if prefix:
            lines.append(f"[{prefix}]")
        for k, v in scalars.items():
            lines.append(f"{k} = {_fmt(v)}")
        lines.append("")
    for k, v in tables.items():
        section = f"{prefix}.{k}" if prefix else k
        lines.append(_dump_toml(v, section))
    return "\n".join(lines)
