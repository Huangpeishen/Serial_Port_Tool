from __future__ import annotations

"""错误码与统一异常。

UI 与 CLI 只消费 code/message/hint；context 仅用于日志与诊断包（脱敏后）。
"""

from dataclasses import dataclass, field
from typing import Any


class ErrorCode:
    PORT_NOT_FOUND = "PORT_NOT_FOUND"
    PORT_BUSY = "PORT_BUSY"
    PERMISSION_DENIED = "PERMISSION_DENIED"
    DRIVER_MISSING = "DRIVER_MISSING"
    DEVICE_DISCONNECTED = "DEVICE_DISCONNECTED"
    PARAM_INVALID = "PARAM_INVALID"
    WRITE_TIMEOUT = "WRITE_TIMEOUT"
    FRAME_OVERFLOW = "FRAME_OVERFLOW"
    BUFFER_OVERFLOW = "BUFFER_OVERFLOW"
    RATE_LIMITED = "RATE_LIMITED"
    UNSUPPORTED_OPERATION = "UNSUPPORTED_OPERATION"
    MATCH_TIMEOUT = "MATCH_TIMEOUT"
    ASSERTION_FAILED = "ASSERTION_FAILED"
    PORT_AMBIGUOUS = "PORT_AMBIGUOUS"
    SUITE_INVALID = "SUITE_INVALID"
    INTERNAL_ERROR = "INTERNAL_ERROR"
    CANCELLED = "CANCELLED"
    NO_PORT = "NO_PORT"


HINTS: dict[str, str] = {
    ErrorCode.PORT_NOT_FOUND: "刷新端口列表，检查设备是否已插入并识别为串口。",
    ErrorCode.PORT_BUSY: "另一程序正在占用该端口，请关闭后重试；Windows 可用设备管理器/Process Explorer 排查。",
    ErrorCode.PERMISSION_DENIED: "Linux 请将当前用户加入 dialout 组；macOS 检查驱动与隐私权限。",
    ErrorCode.DRIVER_MISSING: "安装 CH340 / CP210x / FTDI 驱动后重新插拔设备。",
    ErrorCode.DEVICE_DISCONNECTED: "检查线缆与供电；恢复后可重新连接或启用自动重连。",
    ErrorCode.PARAM_INVALID: "按参数矩阵修正波特率、数据位、停止位与校验位组合。",
    ErrorCode.WRITE_TIMEOUT: "检查流控设置与设备状态，必要时增大写入超时。",
    ErrorCode.FRAME_OVERFLOW: "单帧超过上限，调整分隔符或改用空闲分帧。",
    ErrorCode.BUFFER_OVERFLOW: "降低数据速率或增大缓冲上限；报告会标注丢字节。",
    ErrorCode.RATE_LIMITED: "降低发送频率或调整每秒指令数上限。",
    ErrorCode.UNSUPPORTED_OPERATION: "当前平台/驱动不支持该操作，请更换适配器或调整参数。",
    ErrorCode.MATCH_TIMEOUT: "查看失败前后字节，确认波特率、行尾与期望响应。",
    ErrorCode.ASSERTION_FAILED: "查看捕获变量与原始响应，修正断言或设备状态。",
    ErrorCode.PORT_AMBIGUOUS: "多个设备匹配同一档案，请手动选择端口或补充序列号。",
    ErrorCode.SUITE_INVALID: "运行 serialbench lint 查看具体位置与修复建议。",
    ErrorCode.INTERNAL_ERROR: "导出诊断包并附上日志以便排查。",
    ErrorCode.CANCELLED: "操作已取消。",
    ErrorCode.NO_PORT: "请先选择一个端口并连接。",
}


@dataclass
class SerialBenchError(Exception):
    code: str
    message: str
    hint: str = ""
    context: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.hint:
            self.hint = HINTS.get(self.code, "")
        Exception.__init__(self, f"[{self.code}] {self.message}")

    def __str__(self) -> str:  # pragma: no cover - trivial
        return f"[{self.code}] {self.message}"


def make_error(exc: BaseException, port: str | None = None) -> SerialBenchError:
    """把底层异常翻译成结构化错误（统一判定顺序：类型/errno → 权限 → 不存在 → 占用）。"""
    if isinstance(exc, SerialBenchError):
        return exc
    msg = str(exc) or exc.__class__.__name__
    low = msg.lower()
    errno_val = getattr(exc, "errno", None)
    context = {"port": port}
    if errno_val == 13 or isinstance(exc, PermissionError) or "permission denied" in low or "errno 13" in low:
        return SerialBenchError(ErrorCode.PERMISSION_DENIED, msg, context=context)
    if (
        isinstance(exc, FileNotFoundError)
        or errno_val == 2
        or "file not found" in low
        or "no such file" in low
        or "cannot find" in low
        or "系统找不到" in msg
    ):
        return SerialBenchError(ErrorCode.PORT_NOT_FOUND, msg, context=context)
    if errno_val in (5, 6, 19, 20) or "device is gone" in low or "input/output error" in low:
        return SerialBenchError(ErrorCode.DEVICE_DISCONNECTED, msg, context=context)
    if "access is denied" in low or "拒绝访问" in msg or "busy" in low or "could not open port" in low:
        return SerialBenchError(ErrorCode.PORT_BUSY, msg, context=context)
    return SerialBenchError(ErrorCode.INTERNAL_ERROR, msg, context=context)
