from __future__ import annotations

"""SQLite 存储：设备档案与指令库。"""

import json
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from ..core.command import CommandSpec
from . import paths

SCHEMA = """
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS device_profile (
  id                  TEXT PRIMARY KEY,
  name                TEXT NOT NULL UNIQUE,
  vid                 TEXT,
  pid                 TEXT,
  serial_number       TEXT,
  description_pattern TEXT,
  default_baud        INTEGER NOT NULL DEFAULT 115200,
  default_data_bits   INTEGER NOT NULL DEFAULT 8,
  default_parity      TEXT NOT NULL DEFAULT 'none',
  default_stop_bits   REAL NOT NULL DEFAULT 1,
  default_flow        TEXT NOT NULL DEFAULT 'none',
  auto_connect        INTEGER NOT NULL DEFAULT 0,
  notes               TEXT,
  created_at          TEXT NOT NULL,
  updated_at          TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_device_vid_pid ON device_profile(vid, pid);

CREATE TABLE IF NOT EXISTS connection_profile (
  id                 TEXT PRIMARY KEY,
  name               TEXT NOT NULL UNIQUE,
  device_profile_id  TEXT REFERENCES device_profile(id) ON DELETE SET NULL,
  port_override      TEXT,
  baud               INTEGER NOT NULL DEFAULT 115200,
  data_bits          INTEGER NOT NULL DEFAULT 8,
  parity             TEXT NOT NULL DEFAULT 'none',
  stop_bits          REAL NOT NULL DEFAULT 1,
  flow               TEXT NOT NULL DEFAULT 'none',
  dtr                INTEGER NOT NULL DEFAULT 1,
  rts                INTEGER NOT NULL DEFAULT 1,
  read_timeout_ms    INTEGER NOT NULL DEFAULT 50,
  write_timeout_ms   INTEGER NOT NULL DEFAULT 2000,
  encoding           TEXT NOT NULL DEFAULT 'utf-8',
  auto_reconnect     INTEGER NOT NULL DEFAULT 0,
  reconnect_max      INTEGER NOT NULL DEFAULT 5,
  created_at         TEXT NOT NULL,
  updated_at         TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS command (
  id                 TEXT PRIMARY KEY,
  group_name         TEXT NOT NULL DEFAULT '默认',
  name               TEXT NOT NULL,
  payload_type       TEXT NOT NULL,
  payload            TEXT NOT NULL,
  encoding           TEXT NOT NULL DEFAULT 'utf-8',
  line_ending        TEXT NOT NULL DEFAULT 'cr',
  expect_json        TEXT,
  timeout_ms         INTEGER NOT NULL DEFAULT 1000,
  retries            INTEGER NOT NULL DEFAULT 0,
  retry_delay_ms     INTEGER NOT NULL DEFAULT 100,
  drain_before_send  INTEGER NOT NULL DEFAULT 0,
  risk_level         TEXT NOT NULL DEFAULT 'write',
  tags               TEXT NOT NULL DEFAULT '',
  checksum_json      TEXT,
  protocol_json      TEXT,
  created_at         TEXT NOT NULL,
  updated_at         TEXT NOT NULL,
  UNIQUE(group_name, name)
);

CREATE TABLE IF NOT EXISTS setting (
  key        TEXT PRIMARY KEY,
  value      TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
"""


@dataclass
class BatchReplaceResult:
    created: int = 0
    updated: int = 0
    removed: int = 0


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _uid(prefix: str = "") -> str:
    return (prefix + uuid.uuid4().hex) if prefix else uuid.uuid4().hex


def _json_load(value):
    if not value:
        return None
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return None


def _json_dump(value) -> str | None:
    return json.dumps(value, ensure_ascii=False) if value else None


def _command_dict(row: sqlite3.Row) -> dict:
    return {
        "id": row["id"],
        "group": row["group_name"],
        "name": row["name"],
        "payload_type": row["payload_type"],
        "payload": row["payload"],
        "encoding": row["encoding"],
        "line_ending": row["line_ending"],
        "expect": _json_load(row["expect_json"]),
        "timeout_ms": row["timeout_ms"],
        "retries": row["retries"],
        "retry_delay_ms": row["retry_delay_ms"],
        "drain_before_send": bool(row["drain_before_send"]),
        "risk_level": row["risk_level"],
        "tags": row["tags"],
        "checksum": _json_load(row["checksum_json"]),
        "protocol": _json_load(row["protocol_json"]),
    }


def _command_spec(row: sqlite3.Row) -> CommandSpec:
    return CommandSpec(
        name=row["name"],
        group=row["group_name"],
        payload_type=row["payload_type"],
        payload=row["payload"],
        encoding=row["encoding"],
        line_ending=row["line_ending"],
        expect=_json_load(row["expect_json"]),
        timeout_ms=row["timeout_ms"],
        retries=row["retries"],
        retry_delay_ms=row["retry_delay_ms"],
        drain_before_send=bool(row["drain_before_send"]),
        risk_level=row["risk_level"],
        tags=row["tags"],
        checksum=_json_load(row["checksum_json"]),
        protocol=_json_load(row["protocol_json"]),
        id=row["id"],
    )


class Database:
    def __init__(self, path: str | Path | None = None) -> None:
        self.path = Path(path) if path else paths.db_path()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.executescript(SCHEMA)
            self._conn.commit()
        self._migrate_schema()
        self._cleanup_demo_seed()
        self._remove_builtin_commands()

    def _migrate_schema(self) -> None:
        """为旧数据库补充新增列。"""
        required = {
            "retry_delay_ms": "INTEGER NOT NULL DEFAULT 100",
            "checksum_json": "TEXT",
            "protocol_json": "TEXT",
        }
        with self._lock:
            columns = {r[1] for r in self._conn.execute("PRAGMA table_info(command)").fetchall()}
            changed = False
            for name, ddl in required.items():
                if name not in columns:
                    self._conn.execute(f"ALTER TABLE command ADD COLUMN {name} {ddl}")
                    changed = True
            if changed:
                self._conn.commit()

    # -- 基础 -------------------------------------------------------------
    def __enter__(self) -> "Database":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    @contextmanager
    def transaction(self):
        """跨多条语句的事务（持有连接锁，异常回滚）。"""
        with self._lock:
            try:
                yield self._conn
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise

    def _exec(self, sql: str, params: tuple = ()) -> sqlite3.Cursor:
        with self._lock:
            cur = self._conn.execute(sql, params)
            self._conn.commit()
            return cur

    def _query(self, sql: str, params: tuple = ()) -> list[sqlite3.Row]:
        with self._lock:
            return list(self._conn.execute(sql, params).fetchall())

    def _cleanup_demo_seed(self) -> None:
        """一次性清理旧版本写入的模拟设备档案与演示指令（不动用户自建数据）。"""
        key = "migration.remove_demo_v1"
        try:
            if self.get_setting(key):
                return
            self._exec("DELETE FROM device_profile WHERE name=? AND notes LIKE ?", ("演示温控板", "%模拟%"))
            seeds = (("读取温度", "GET_TEMP"), ("设置温度", "SET_TEMP 25"), ("复位", "RESET"))
            for name, payload in seeds:
                self._exec(
                    "DELETE FROM command WHERE group_name=? AND name=? AND payload=?",
                    ("温控板 v2", name, payload),
                )
            self.set_setting(key, "1")
        except Exception:
            pass

    def _remove_builtin_commands(self) -> None:
        """一次性删除旧版本内置示例指令；用户自建指令保留。"""
        key = "migration.remove_builtin_commands_v1"
        try:
            if self.get_setting(key):
                return
            builtins = (
                ("通用", "AT 检查", "AT"),
                ("通用", "Ping", "PING"),
                ("通用", "查询固件版本", "GET_VERSION"),
                ("通用", "JSON 状态", "GET_STATUS"),
                ("通用", "复位", "RESET"),
            )
            for group, name, payload in builtins:
                self._exec(
                    "DELETE FROM command WHERE group_name=? AND name=? AND payload=?",
                    (group, name, payload),
                )
            self.set_setting(key, "1")
        except Exception:
            pass

    # -- 指令库 -----------------------------------------------------------
    def list_commands(self) -> list[dict]:
        rows = self._query("SELECT * FROM command ORDER BY group_name, name")
        return [_command_dict(r) for r in rows]

    def get_command_by_name(self, name: str) -> CommandSpec | None:
        if "/" in name:
            group, cname = name.split("/", 1)
            rows = self._query("SELECT * FROM command WHERE group_name=? AND name=?", (group, cname))
        else:
            rows = self._query("SELECT * FROM command WHERE name=? ORDER BY group_name LIMIT 1", (name,))
        if not rows:
            return None
        return _command_spec(rows[0])

    def save_commands(self, items: list[tuple[CommandSpec, str | None]]) -> list[str]:
        """在一个事务中保存多条指令，任一条失败时整批回滚。"""
        now = _now()
        ids: list[str] = []
        with self.transaction() as conn:
            for cmd, command_id in items:
                cid = command_id or cmd.id or _uid("cmd_")
                ids.append(cid)
                values = (
                    cid,
                    cmd.group,
                    cmd.name,
                    cmd.payload_type,
                    cmd.payload,
                    cmd.encoding,
                    cmd.line_ending,
                    _json_dump(cmd.expect),
                    int(cmd.timeout_ms),
                    int(cmd.retries),
                    int(cmd.retry_delay_ms),
                    1 if cmd.drain_before_send else 0,
                    cmd.risk_level,
                    cmd.tags,
                    _json_dump(cmd.checksum),
                    _json_dump(cmd.protocol),
                    now,
                    now,
                )
                conn.execute(
                    """INSERT INTO command (id, group_name, name, payload_type, payload, encoding,
                    line_ending, expect_json, timeout_ms, retries, retry_delay_ms, drain_before_send,
                    risk_level, tags, checksum_json, protocol_json, created_at, updated_at)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                    ON CONFLICT(id) DO UPDATE SET group_name=excluded.group_name, name=excluded.name,
                    payload_type=excluded.payload_type, payload=excluded.payload, encoding=excluded.encoding,
                    line_ending=excluded.line_ending, expect_json=excluded.expect_json,
                    timeout_ms=excluded.timeout_ms, retries=excluded.retries,
                    retry_delay_ms=excluded.retry_delay_ms, drain_before_send=excluded.drain_before_send,
                    risk_level=excluded.risk_level, tags=excluded.tags,
                    checksum_json=excluded.checksum_json, protocol_json=excluded.protocol_json,
                    updated_at=excluded.updated_at""",
                    values,
                )
        return ids

    def save_command(self, cmd: CommandSpec, command_id: str | None = None) -> str:
        return self.save_commands([(cmd, command_id)])[0]

    def delete_command(self, command_id: str) -> None:
        self._exec("DELETE FROM command WHERE id=?", (command_id,))

    def replace_generated_commands(
        self,
        group: str,
        generator: str,
        key_type: str,
        commands: list[CommandSpec],
        project_id: str | None = None,
    ) -> BatchReplaceResult:
        """按 Key 类型整批替换生成指令：删除同批旧指令，再同名覆盖/新增，单事务提交。

        project_id 可选：传入时只清理同项目批次；旧数据没有 project_id 时按 protocol 字段兼容识别。
        """
        now = _now()
        result = BatchReplaceResult()
        with self._lock:
            try:
                rows = self._conn.execute(
                    "SELECT id, group_name, name, protocol_json FROM command WHERE group_name=?",
                    (group,),
                ).fetchall()
                old_ids: list[str] = []
                for r in rows:
                    if not r["protocol_json"]:
                        continue
                    try:
                        proto = json.loads(r["protocol_json"])
                    except (TypeError, ValueError):
                        continue
                    if not isinstance(proto, dict):
                        continue
                    if proto.get("generator") != generator or proto.get("key_type") != key_type:
                        continue
                    if project_id is not None:
                        row_project = proto.get("project_id") or proto.get("protocol")
                        if row_project != project_id:
                            continue
                    old_ids.append(r["id"])
                for oid in old_ids:
                    self._conn.execute("DELETE FROM command WHERE id=?", (oid,))
                result.removed = len(old_ids)

                existing = {
                    (r["group_name"], r["name"]): r["id"]
                    for r in self._conn.execute("SELECT id, group_name, name FROM command").fetchall()
                }
                for cmd in commands:
                    g = cmd.group or group
                    cid = existing.get((g, cmd.name))
                    enc_expect = json.dumps(cmd.expect, ensure_ascii=False) if cmd.expect else None
                    enc_checksum = json.dumps(cmd.checksum, ensure_ascii=False) if cmd.checksum else None
                    enc_protocol = json.dumps(cmd.protocol, ensure_ascii=False) if cmd.protocol else None
                    if cid:
                        self._conn.execute(
                            """UPDATE command SET group_name=?, name=?, payload_type=?, payload=?, encoding=?,
                            line_ending=?, expect_json=?, timeout_ms=?, retries=?, retry_delay_ms=?,
                            drain_before_send=?, risk_level=?, tags=?, checksum_json=?, protocol_json=?, updated_at=? WHERE id=?""",
                            (
                                g,
                                cmd.name,
                                cmd.payload_type,
                                cmd.payload,
                                cmd.encoding,
                                cmd.line_ending,
                                enc_expect,
                                int(cmd.timeout_ms),
                                int(cmd.retries),
                                int(cmd.retry_delay_ms),
                                1 if cmd.drain_before_send else 0,
                                cmd.risk_level,
                                cmd.tags,
                                enc_checksum,
                                enc_protocol,
                                now,
                                cid,
                            ),
                        )
                        result.updated += 1
                    else:
                        cid = cmd.id or _uid("cmd_")
                        self._conn.execute(
                            """INSERT INTO command (id, group_name, name, payload_type, payload, encoding,
                            line_ending, expect_json, timeout_ms, retries, retry_delay_ms, drain_before_send,
                            risk_level, tags, checksum_json, protocol_json, created_at, updated_at)
                            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                            (
                                cid,
                                g,
                                cmd.name,
                                cmd.payload_type,
                                cmd.payload,
                                cmd.encoding,
                                cmd.line_ending,
                                enc_expect,
                                int(cmd.timeout_ms),
                                int(cmd.retries),
                                int(cmd.retry_delay_ms),
                                1 if cmd.drain_before_send else 0,
                                cmd.risk_level,
                                cmd.tags,
                                enc_checksum,
                                enc_protocol,
                                now,
                                now,
                            ),
                        )
                        existing[(g, cmd.name)] = cid
                        result.created += 1
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
        return result

    def command_groups(self) -> list[tuple[str, int]]:
        rows = self._query("SELECT group_name, COUNT(*) AS n FROM command GROUP BY group_name ORDER BY group_name")
        return [(r["group_name"], r["n"]) for r in rows]

    # -- 设备档案 ---------------------------------------------------------
    def list_device_profiles(self) -> list[dict]:
        return [dict(r) for r in self._query("SELECT * FROM device_profile ORDER BY name")]

    def save_device_profile(self, data: dict, profile_id: str | None = None) -> str:
        pid = profile_id or data.get("id") or _uid("dev_")
        now = _now()
        exists = self._query("SELECT id FROM device_profile WHERE id=?", (pid,))
        vals = (
            data.get("name", "未命名设备"),
            data.get("vid"),
            data.get("pid"),
            data.get("serial_number"),
            data.get("description_pattern"),
            int(data.get("default_baud", 115200)),
            int(data.get("default_data_bits", 8)),
            data.get("default_parity", "none"),
            float(data.get("default_stop_bits", 1)),
            data.get("default_flow", "none"),
            1 if data.get("auto_connect") else 0,
            data.get("notes", ""),
            now,
        )
        if exists:
            self._exec(
                """UPDATE device_profile SET name=?, vid=?, pid=?, serial_number=?, description_pattern=?,
                default_baud=?, default_data_bits=?, default_parity=?, default_stop_bits=?, default_flow=?,
                auto_connect=?, notes=?, updated_at=? WHERE id=?""",
                vals + (pid,),
            )
        else:
            self._exec(
                """INSERT INTO device_profile (id, name, vid, pid, serial_number, description_pattern,
                default_baud, default_data_bits, default_parity, default_stop_bits, default_flow,
                auto_connect, notes, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (pid,) + vals + (now,),
            )
        return pid

    def delete_device_profile(self, profile_id: str) -> None:
        self._exec("DELETE FROM device_profile WHERE id=?", (profile_id,))

    # -- 设置 -------------------------------------------------------------
    def set_setting(self, key: str, value: str) -> None:
        self._exec(
            "INSERT INTO setting (key, value, updated_at) VALUES (?,?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
            (key, value, _now()),
        )

    def get_setting(self, key: str, default: str | None = None) -> str | None:
        rows = self._query("SELECT value FROM setting WHERE key=?", (key,))
        return rows[0]["value"] if rows else default
