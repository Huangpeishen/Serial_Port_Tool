from __future__ import annotations

"""指令模型与执行器（GUI 指令库、终端宏与 CLI send 共用）。"""

import threading
import time
from dataclasses import dataclass, field

from .errors import ErrorCode, SerialBenchError
from .matcher import ExpectSpec, parse_expect
from .payload import build_payload
from .session import ExpectOutcome, PortSession

RISK_LEVELS = ("read", "write", "destructive")
RISK_LABELS = {"read": "只读", "write": "写入", "destructive": "高危"}


@dataclass
class CommandSpec:
    name: str
    payload_type: str = "text"
    payload: str = ""
    group: str = "默认"
    encoding: str = "utf-8"
    line_ending: str = "cr"
    expect: dict | None = None
    timeout_ms: int = 1000
    retries: int = 0
    retry_delay_ms: int = 100
    drain_before_send: bool = False
    risk_level: str = "write"
    tags: str = ""
    checksum: dict | None = None
    protocol: dict | None = None
    id: str = ""

    def payload_bytes(self) -> bytes:
        ck = self.checksum or {}
        return build_payload(
            self.payload_type,
            self.payload,
            self.encoding,
            self.line_ending,
            ck.get("algorithm") if ck else None,
            ck.get("placement", "append"),
            ck.get("endian", "little"),
        )

    def expect_spec(self) -> ExpectSpec:
        return parse_expect(self.expect, self.timeout_ms)

    def risk_rank(self) -> int:
        return RISK_LEVELS.index(self.risk_level) if self.risk_level in RISK_LEVELS else 1

    def to_dict(self) -> dict:
        d = {
            "name": self.name,
            "group": self.group,
            "payload_type": self.payload_type,
            "payload": self.payload,
            "encoding": self.encoding,
            "line_ending": self.line_ending,
            "timeout_ms": self.timeout_ms,
            "retries": self.retries,
            "retry_delay_ms": self.retry_delay_ms,
            "drain_before_send": self.drain_before_send,
            "risk_level": self.risk_level,
            "tags": self.tags,
        }
        if self.expect:
            d["expect"] = self.expect
        if self.checksum:
            d["checksum"] = self.checksum
        if self.protocol:
            d["protocol"] = self.protocol
        return d

    @classmethod
    def from_dict(cls, d: dict, cid: str = "") -> "CommandSpec":
        return cls(
            name=str(d.get("name", "未命名")),
            payload_type=str(d.get("payload_type", "text")),
            payload=str(d.get("payload", "")),
            group=str(d.get("group", "默认")),
            encoding=str(d.get("encoding", "utf-8")),
            line_ending=str(d.get("line_ending", "cr")),
            expect=d.get("expect"),
            timeout_ms=int(d.get("timeout_ms", 1000)),
            retries=int(d.get("retries", 0)),
            retry_delay_ms=int(d.get("retry_delay_ms", 100)),
            drain_before_send=bool(d.get("drain_before_send", False)),
            risk_level=str(d.get("risk_level", "write")),
            tags=str(d.get("tags", "")),
            checksum=d.get("checksum"),
            protocol=d.get("protocol"),
            id=cid,
        )


@dataclass
class CommandResult:
    ok: bool
    sent: bytes = b""
    outcome: ExpectOutcome | None = None
    attempts: int = 0
    elapsed_ms: int = 0
    error: SerialBenchError | None = None
    attempts_detail: list[dict] = field(default_factory=list)

    @property
    def received(self) -> bytes:
        return self.outcome.received if self.outcome else b""

    @property
    def captures(self) -> dict:
        return self.outcome.captures if self.outcome else {}


class RateLimiter:
    """每端口每秒指令数上限；超限直接报错而非静默排队。"""

    def __init__(self, max_per_second: int = 20) -> None:
        self.max = max(1, int(max_per_second))
        self._times: list[float] = []
        self._lock = threading.Lock()

    def acquire(self) -> None:
        with self._lock:
            now = time.monotonic()
            self._times = [t for t in self._times if now - t < 1.0]
            if len(self._times) >= self.max:
                raise SerialBenchError(ErrorCode.RATE_LIMITED, f"超过每秒 {self.max} 条指令的上限")
            self._times.append(now)


class RiskLimits:
    """进程内按端口共享的限速器。"""

    _limiters: dict[str, RateLimiter] = {}
    _lock = threading.Lock()
    max_per_second = 20

    @classmethod
    def limiter_for(cls, device: str) -> RateLimiter:
        key = (device or "").lower()
        with cls._lock:
            if key not in cls._limiters:
                cls._limiters[key] = RateLimiter(cls.max_per_second)
            return cls._limiters[key]


def execute_command(
    session: PortSession,
    command: CommandSpec,
    cancel=None,
    limiter: RateLimiter | None = None,
    dry_run: bool = False,
) -> CommandResult:
    started = time.monotonic()
    try:
        payload = command.payload_bytes()
    except (ValueError, OSError) as exc:
        return CommandResult(False, error=SerialBenchError(ErrorCode.PARAM_INVALID, f"载荷无效：{exc}"), elapsed_ms=int((time.monotonic() - started) * 1000))
    if dry_run:
        return CommandResult(True, sent=payload, elapsed_ms=0)
    try:
        spec = command.expect_spec()
    except (ValueError, TypeError) as exc:
        return CommandResult(
            False,
            sent=payload,
            error=SerialBenchError(ErrorCode.PARAM_INVALID, f"期望响应配置无效：{exc}"),
            elapsed_ms=int((time.monotonic() - started) * 1000),
        )
    attempts = max(0, command.retries) + 1
    last: CommandResult | None = None
    details: list[dict] = []
    for attempt in range(1, attempts + 1):
        if cancel is not None and cancel.is_set():
            cancelled = CommandResult(
                False,
                sent=payload,
                error=SerialBenchError(ErrorCode.CANCELLED, "已取消"),
                attempts=attempt - 1,
                elapsed_ms=int((time.monotonic() - started) * 1000),
                attempts_detail=details,
            )
            return cancelled
        if limiter:
            limiter.acquire()
        outcome = session.send_and_expect(payload, spec, cancel=cancel, drain=command.drain_before_send or attempt > 1)
        detail = {
            "attempt": attempt,
            "ok": outcome.ok,
            "detail": outcome.detail,
            "received": outcome.received,
            "elapsed_ms": outcome.elapsed_ms,
        }
        details.append(detail)
        error_code = outcome.error_code or ErrorCode.MATCH_TIMEOUT
        last = CommandResult(
            outcome.ok,
            sent=payload,
            outcome=outcome,
            attempts=attempt,
            elapsed_ms=int((time.monotonic() - started) * 1000),
            error=None if outcome.ok else SerialBenchError(error_code, outcome.detail or "期望响应未命中"),
            attempts_detail=details,
        )
        if outcome.ok:
            return last
        if cancel is not None and cancel.is_set():
            return last
        if attempt < attempts and command.retry_delay_ms:
            delay = command.retry_delay_ms / 1000.0
            if cancel is not None and hasattr(cancel, "wait"):
                if cancel.wait(delay):
                    return last
            else:
                time.sleep(delay)
    return last or CommandResult(False)
