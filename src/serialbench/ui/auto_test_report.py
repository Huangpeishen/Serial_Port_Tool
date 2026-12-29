from __future__ import annotations

"""自动测试单次运行快照与 Excel 友好的 CSV 导出（无 Qt 依赖）。"""

import csv
import json
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from ..core.command import CommandResult, CommandSpec
from ..core.payload import format_hex


@dataclass
class AutoRunStep:
    index: int
    command: CommandSpec
    status: str = "待运行"
    result: CommandResult | None = None
    note: str = ""


@dataclass
class AutoRunRecord:
    device: str
    target_label: str
    target_params: dict[str, Any]
    delay_ms: int
    stop_on_failure: bool
    started_at: datetime
    steps: list[AutoRunStep] = field(default_factory=list)
    finished_at: datetime | None = None
    total_elapsed_ms: int = 0
    stopped: bool = False

    @property
    def command_elapsed_ms(self) -> int:
        return sum(step.result.elapsed_ms for step in self.steps if step.result is not None)

    @property
    def run_status(self) -> str:
        return "已停止" if self.stopped else "已完成"

    def count(self, status: str) -> int:
        return sum(step.status == status for step in self.steps)

    @property
    def not_run_count(self) -> int:
        return self.count("未运行")


def _json_default(value: Any) -> str:
    if isinstance(value, (bytes, bytearray)):
        return format_hex(bytes(value))
    return str(value)


def _json_text(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=_json_default)


def _iso(value: datetime | None) -> str:
    return value.isoformat(timespec="milliseconds") if value is not None else ""


def export_auto_run_csv(record: AutoRunRecord, path: str | Path) -> None:
    """将一次完整运行写入 UTF-8 BOM CSV，调用方负责文件对话框与错误提示。"""
    target = Path(path)
    with target.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(["SerialBench 自动测试结果"])
        writer.writerow(["目标端口", record.device])
        writer.writerow(["目标描述", record.target_label])
        writer.writerow(["串口参数", _json_text(record.target_params)])
        writer.writerow(["开始时间", _iso(record.started_at)])
        writer.writerow(["结束时间", _iso(record.finished_at)])
        writer.writerow(["运行状态", record.run_status])
        writer.writerow(["指令间隔(ms)", record.delay_ms])
        writer.writerow(["失败即停", "是" if record.stop_on_failure else "否"])
        writer.writerow(["逐条执行耗时合计(ms)", record.command_elapsed_ms])
        writer.writerow(["整轮总耗时(ms，含指令间隔)", record.total_elapsed_ms])
        writer.writerow(["通过", record.count("通过")])
        writer.writerow(["失败", record.count("失败")])
        writer.writerow(["跳过", record.count("跳过")])
        writer.writerow(["未运行", record.not_run_count])
        writer.writerow([])
        writer.writerow(
            [
                "序号",
                "指令ID",
                "指令名称",
                "分组",
                "状态",
                "单条耗时(ms)",
                "尝试次数",
                "载荷类型",
                "行尾",
                "期望响应",
                "TX HEX",
                "RX HEX",
                "重试明细",
                "错误/备注",
            ]
        )
        for step in record.steps:
            cmd = step.command
            result = step.result
            details = []
            if step.note:
                details.append(step.note)
            if result is not None and result.outcome is not None and result.outcome.detail:
                details.append(result.outcome.detail)
            if result is not None and result.error is not None:
                details.append(result.error.message)
            writer.writerow(
                [
                    step.index,
                    cmd.id,
                    cmd.name,
                    cmd.group,
                    step.status,
                    result.elapsed_ms if result is not None else "",
                    result.attempts if result is not None else "",
                    cmd.payload_type,
                    cmd.line_ending,
                    _json_text(cmd.expect) if cmd.expect else "",
                    format_hex(result.sent) if result is not None else "",
                    format_hex(result.received) if result is not None else "",
                    _json_text(result.attempts_detail) if result is not None and result.attempts_detail else "",
                    "；".join(details),
                ]
            )
