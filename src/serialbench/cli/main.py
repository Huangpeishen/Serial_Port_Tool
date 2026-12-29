from __future__ import annotations

"""SerialBench 无头 CLI：与 GUI 共用同一核心引擎。"""

import json
import os
import platform
import queue
import sys
import threading
import time
import zipfile
from pathlib import Path
from typing import Optional

import typer
from rich.console import Console
from rich.table import Table

from .. import __version__
from ..core.command import CommandSpec, execute_command
from ..core.errors import ErrorCode, SerialBenchError
from ..core.payload import build_payload, decode, format_hex, parse_hex
from ..core.ports import PortEnumerator
from ..core.session import PortSession, SessionConfig
from ..infra import paths
from ..infra.config import Config
from ..infra.db import Database
from ..infra.files import atomic_write_text
from ..infra.redact import redact_text

app = typer.Typer(add_completion=False, no_args_is_help=True, help="SerialBench 串口调试工作台 CLI")
console = Console()

EXIT_OK = 0
EXIT_TEST_FAILED = 1
EXIT_CONFIG = 2
EXIT_HARDWARE = 3
EXIT_INTERNAL = 4


def _version_callback(value: bool) -> None:
    if value:
        console.print(f"SerialBench {__version__}")
        raise typer.Exit(EXIT_OK)


@app.callback()
def main_callback(
    version: bool = typer.Option(False, "--version", callback=_version_callback, is_eager=True, help="显示版本并退出"),
    config: Optional[Path] = typer.Option(None, "--config", help="指定 config.toml"),
    verbose: int = typer.Option(0, "-v", "--verbose", count=True, help="详细日志"),
    quiet: bool = typer.Option(False, "-q", "--quiet", help="仅输出结果与错误"),
    json_mode: bool = typer.Option(False, "--json", help="机器可读输出"),
    no_color: bool = typer.Option(False, "--no-color", help="关闭颜色"),
) -> None:
    global _CTX
    _CTX = {
        "config": Config.load(config),
        "verbose": verbose,
        "quiet": quiet,
        "json": json_mode,
        "color": not no_color and not os.environ.get("NO_COLOR"),
    }
    if no_color:
        global console
        console = Console(no_color=True, highlight=False)


_CTX: dict = {"config": Config.load(), "verbose": 0, "quiet": False, "json": False, "color": True}


def _ctx() -> dict:
    return _CTX


def _fail(message: str, code: int, hint: str = "") -> None:
    if _ctx().get("json"):
        console.print_json(json.dumps({"ok": False, "error": message, "hint": hint, "exit_code": code}, ensure_ascii=False))
    else:
        console.print(f"[bold red]错误[/] {message}")
        if hint:
            console.print(f"[dim]{hint}[/]")
    raise typer.Exit(code)


def _hardware_code(exc: SerialBenchError) -> int:
    if exc.code in (ErrorCode.PORT_NOT_FOUND, ErrorCode.PORT_BUSY, ErrorCode.PERMISSION_DENIED, ErrorCode.PORT_AMBIGUOUS, ErrorCode.DRIVER_MISSING, ErrorCode.NO_PORT):
        return EXIT_HARDWARE
    if exc.code in (ErrorCode.SUITE_INVALID, ErrorCode.PARAM_INVALID):
        return EXIT_CONFIG
    return EXIT_INTERNAL


# ---------------------------------------------------------------------------
# list
# ---------------------------------------------------------------------------
@app.command("list")
def list_ports(
    json_out: bool = typer.Option(False, "--json", help="输出 JSON"),
    watch: bool = typer.Option(False, "--watch", help="持续输出增删事件（JSONL）"),
    all_devices: bool = typer.Option(False, "--all", help="包含所有串口设备（尽力）"),
) -> None:
    """列出端口与设备身份，供脚本消费。"""
    enumerator = PortEnumerator(int(_ctx()["config"].get("general.poll_interval_ms", 500)))
    ports = enumerator.snapshot()
    if json_out:
        console.print_json(json.dumps([p.to_dict() for p in ports], ensure_ascii=False))
    else:
        table = Table(title=f"发现 {len(ports)} 个串口")
        for col in ("端口", "设备", "厂商", "VID", "PID", "序列号", "类型"):
            table.add_column(col)
        for p in ports:
            table.add_row(p.device, p.description, p.manufacturer, p.vid or "-", p.pid or "-", p.serial_number or "-", p.kind_label)
        console.print(table)
    if watch:
        known = {p.device for p in ports}
        try:
            while True:
                time.sleep(1.0)
                current = {p.device: p for p in enumerator.snapshot()}
                for dev, p in current.items():
                    if dev not in known:
                        console.print(json.dumps({"event": "added", **p.to_dict()}, ensure_ascii=False))
                        known.add(dev)
                for dev in list(known):
                    if dev not in current:
                        console.print(json.dumps({"event": "removed", "device": dev}, ensure_ascii=False))
                        known.discard(dev)
        except KeyboardInterrupt:
            pass


# ---------------------------------------------------------------------------
# monitor
# ---------------------------------------------------------------------------
@app.command("monitor")
def monitor(
    device: str = typer.Argument(..., help="端口名，如 COM5"),
    baud: int = typer.Option(115200, "--baud"),
    hex_view: bool = typer.Option(False, "--hex", help="以 HEX 显示接收"),
    timestamp: bool = typer.Option(True, "--timestamp/--no-timestamp"),
    log: Optional[Path] = typer.Option(None, "--log", help="保存 .sblog 捕获"),
    duration: Optional[float] = typer.Option(None, "--duration", help="运行 N 秒后退出"),
    read_only: bool = typer.Option(False, "--read-only", help="不接收键盘输入"),
) -> None:
    """终端式监听端口；输入文本发送，Ctrl+C 退出。"""
    config = SessionConfig(device=device, baud=baud, framing="raw", log_dir=str(paths.logs_dir()))
    session = PortSession(config)
    try:
        session.open()
    except SerialBenchError as exc:
        _fail(exc.message, _hardware_code(exc), exc.hint)
    last_seq = 0
    started = time.monotonic()
    stop = threading.Event()
    input_q: queue.Queue = queue.Queue()
    try:
        if log:
            try:
                session.start_capture(str(log))
            except Exception as exc:
                _fail(f"无法开始录制：{exc}", EXIT_CONFIG)
        console.print(f"[green]已连接[/] {device} · {baud} 8N1 · Ctrl+C 退出")

        def reader() -> None:
            while not stop.is_set():
                try:
                    line = sys.stdin.readline()
                except Exception:
                    return
                if not line:
                    return
                input_q.put(line.rstrip("\r\n"))

        if not read_only and sys.stdin and sys.stdin.isatty():
            threading.Thread(target=reader, daemon=True).start()
        try:
            while not stop.is_set():
                if duration and time.monotonic() - started >= duration:
                    break
                events, last_seq = session.poll_events(last_seq)
                for ev in events:
                    if ev.direction == "rx":
                        text = format_hex(ev.data) if hex_view else decode(ev.data, config.encoding).rstrip("\r\n")
                        prefix = ev.wall.strftime("[%H:%M:%S.") + f"{ev.wall.microsecond // 1000:03d}] " if timestamp else ""
                        console.print(prefix + text, markup=False)
                    elif ev.direction == "error":
                        console.print(f"[red]{ev.note}[/]")
                while True:
                    try:
                        line = input_q.get_nowait()
                    except queue.Empty:
                        break
                    if line.strip() == "/close":
                        stop.set()
                    elif line.startswith("/hex "):
                        try:
                            session.send_bytes(parse_hex(line[5:]))
                        except Exception as exc:
                            console.print(f"[red]HEX 无效：{exc}[/]")
                    else:
                        session.send_text(line)
                time.sleep(0.05)
        except KeyboardInterrupt:
            pass
    finally:
        session.close(silent=True)
        console.print("[dim]已断开[/]")


# ---------------------------------------------------------------------------
# send
# ---------------------------------------------------------------------------
@app.command("send")
def send(
    device: str = typer.Argument(..., help="端口名"),
    text: Optional[str] = typer.Option(None, "--text", help="文本载荷"),
    hex_data: Optional[str] = typer.Option(None, "--hex", help="HEX 载荷"),
    file: Optional[Path] = typer.Option(None, "--file", help="文件载荷"),
    line_ending: str = typer.Option("cr", "--line-ending", help="none/lf/cr/crlf"),
    expect: Optional[str] = typer.Option(None, "--expect", help="期望包含的文本"),
    expect_hex: Optional[str] = typer.Option(None, "--expect-hex", help="期望 HEX 模式"),
    expect_regex: Optional[str] = typer.Option(None, "--expect-regex", help="期望正则"),
    timeout: int = typer.Option(1000, "--timeout", help="业务超时 ms"),
    retries: int = typer.Option(0, "--retries"),
    retry_delay: int = typer.Option(100, "--retry-delay"),
    drain: bool = typer.Option(False, "--drain", help="发送前清空接收缓冲"),
    crc: Optional[str] = typer.Option(None, "--crc", help="附加校验和算法"),
    baud: int = typer.Option(115200, "--baud"),
    json_out: bool = typer.Option(False, "--json"),
) -> None:
    """发送单条指令并等待响应。"""
    provided = [x for x in (text, hex_data, file) if x is not None]
    if len(provided) != 1:
        _fail("--text / --hex / --file 必须且只能指定一个", EXIT_CONFIG)
    expect_count = sum(1 for x in (expect, expect_hex, expect_regex) if x)
    if expect_count > 1:
        _fail("期望响应只能指定一种", EXIT_CONFIG)
    if hex_data is not None:
        payload_type, payload_value = "hex", hex_data
    elif file is not None:
        payload_type, payload_value = "file", str(file)
    else:
        payload_type, payload_value = "text", text or ""
    try:
        build_payload(
            payload_type,
            payload_value,
            "utf-8",
            line_ending,
            crc,
        )
    except Exception as exc:
        _fail(f"载荷无效：{exc}", EXIT_CONFIG)
    spec_dict = {}
    if expect:
        spec_dict = {"contains": expect}
    elif expect_hex:
        spec_dict = {"hex": expect_hex}
    elif expect_regex:
        spec_dict = {"regex": expect_regex}
    cmd = CommandSpec(
        name="cli-send",
        payload_type=payload_type,
        payload=payload_value,
        line_ending=line_ending,
        expect=spec_dict or None,
        timeout_ms=timeout,
        retries=retries,
        retry_delay_ms=retry_delay,
        drain_before_send=drain,
        checksum={"algorithm": crc} if crc else None,
    )
    session = PortSession(SessionConfig(device=device, baud=baud, framing="raw"))
    try:
        session.open()
    except SerialBenchError as exc:
        _fail(exc.message, _hardware_code(exc), exc.hint)
    started = time.monotonic()
    try:
        result = execute_command(session, cmd)
    finally:
        session.close(silent=True)
    payload_out = {"ok": result.ok, "sent": result.sent.hex(" ").upper(), "received": result.received.hex(" ").upper(), "elapsed_ms": int((time.monotonic() - started) * 1000)}
    if json_out:
        console.print_json(json.dumps(payload_out, ensure_ascii=False))
    else:
        console.print(f"TX  {payload_out['sent']}")
        console.print(f"RX  {payload_out['received'] or '—'}")
        if result.ok:
            console.print(f"[green]✓ 命中[/] {result.outcome.detail if result.outcome else ''}")
        else:
            console.print(f"[red]✕ 未命中[/] {result.error.message if result.error else ''}")
    raise typer.Exit(EXIT_OK if result.ok else EXIT_TEST_FAILED)


# ---------------------------------------------------------------------------
# doctor
# ---------------------------------------------------------------------------
@app.command("doctor")
def doctor(
    json_out: bool = typer.Option(False, "--json"),
    export: Optional[Path] = typer.Option(None, "--export", help="导出诊断包 zip"),
) -> None:
    """环境诊断：端口、驱动线索、权限、占用与路径。"""
    started = time.monotonic()
    ports = PortEnumerator().snapshot()
    elapsed = (time.monotonic() - started) * 1000
    db_ok = True
    try:
        Database().close()
    except Exception:
        db_ok = False
    report = {
        "app": f"SerialBench {__version__}",
        "os": f"{platform.system()} {platform.release()}",
        "python": platform.python_version(),
        "data_dir": str(paths.data_dir()),
        "port_count": len(ports),
        "enum_ms": round(elapsed, 1),
        "ports": [p.to_dict() for p in ports],
        "db_ok": db_ok,
        "checks": [
            {"name": "串口枚举", "ok": True, "detail": f"{len(ports)} 个端口，{elapsed:.0f} ms"},
            {"name": "数据库", "ok": db_ok, "detail": str(paths.db_path())},
            {
                "name": "驱动线索",
                "ok": not any(p.kind in ("usb", "other") and not p.vid for p in ports),
                "detail": "所有 USB 端口都提供 VID/PID" if ports else "未发现串口",
            },
        ],
    }
    if export:
        export.parent.mkdir(parents=True, exist_ok=True)
        patterns = _ctx()["config"].get("logging.redact_patterns", None)
        tmp = export.with_name(export.name + ".tmp")
        try:
            with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("doctor.json", json.dumps(report, ensure_ascii=False, indent=2))
                cfg = paths.config_path()
                if cfg.exists():
                    text = redact_text(cfg.read_text(encoding="utf-8"), patterns)
                    zf.writestr("config.redacted.toml", text)
                for f in sorted(paths.logs_dir().glob("*.log"), key=lambda p: p.stat().st_mtime, reverse=True)[:5]:
                    try:
                        content = f.read_text(encoding="utf-8", errors="replace")
                    except OSError:
                        continue
                    zf.writestr(f"logs/{f.name}", redact_text(content, patterns))
            tmp.replace(export)
        except Exception:
            try:
                if tmp.exists():
                    tmp.unlink()
            except OSError:
                pass
            raise
        console.print(f"诊断包已导出：{export}")
    if json_out:
        console.print_json(json.dumps(report, ensure_ascii=False))
    else:
        table = Table(title="环境诊断")
        table.add_column("检查")
        table.add_column("结果")
        table.add_column("详情")
        for check in report["checks"]:
            table.add_row(check["name"], "[green]✓ 通过[/]" if check["ok"] else "[yellow]! 提醒[/]", check["detail"])
        console.print(table)
        console.print(f"[dim]{report['app']} · {report['os']} · {report['data_dir']}[/]")
    raise typer.Exit(EXIT_OK)


# ---------------------------------------------------------------------------
# export-commands
# ---------------------------------------------------------------------------
@app.command("export-commands")
def export_commands(
    file: Path = typer.Argument(..., help="输出 YAML 路径"),
    group: Optional[str] = typer.Option(None, "--group", help="仅导出指定分组"),
) -> None:
    """导出指令库为 YAML（可入 Git 备份与迁移）。"""
    import yaml

    db = Database()
    try:
        rows = db.list_commands()
    finally:
        db.close()
    items = []
    for row in rows:
        if group and row["group"] != group:
            continue
        items.append(
            {
                "group": row["group"],
                "name": row["name"],
                "payload_type": row["payload_type"],
                "payload": row["payload"],
                "encoding": row["encoding"],
                "line_ending": row["line_ending"],
                "expect": row["expect"],
                "timeout_ms": row["timeout_ms"],
                "retries": row["retries"],
                "retry_delay_ms": row.get("retry_delay_ms", 100),
                "drain_before_send": row["drain_before_send"],
                "risk_level": row["risk_level"],
                "tags": row["tags"],
                "checksum": row["checksum"],
                "protocol": row.get("protocol"),
            }
        )
    file.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(file, yaml.safe_dump({"commands": items}, allow_unicode=True, sort_keys=False))
    console.print(f"已导出 {len(items)} 条指令 → {file}")
    raise typer.Exit(EXIT_OK)


@app.command("gui")
def gui() -> None:
    """启动图形界面。"""
    from ..ui.app import main as gui_main

    raise typer.Exit(gui_main(sys.argv[:1]))


if __name__ == "__main__":  # pragma: no cover
    app()
