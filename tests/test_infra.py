import pytest

from serialbench.core import capture
from serialbench.core import haier9603 as hc
from serialbench.core.command import CommandSpec
from serialbench.infra.config import Config
from serialbench.infra.db import Database
from serialbench.infra.files import atomic_write_text

BIN12 = bytes(range(0x80, 0x8C))
BIN1 = b"\x80"
BIN300 = bytes([0x80]) * 300


def test_capture_roundtrip_and_truncation(tmp_path):
    path = tmp_path / "cap.sblog"
    writer = capture.SblogWriter(str(path), {"notes": "测试"})
    writer.write(capture.DIR_RX, b"OK\r\n")
    writer.write(capture.DIR_TX, b"AT\r\n")
    writer.mark("检查点")
    writer.close()
    header, records, truncated = capture.read_sblog(str(path))
    assert header["notes"] == "测试"
    assert not truncated
    assert [r.direction for r in records] == ["rx", "tx", "mark"]
    assert records[0].data == b"OK\r\n"
    assert records[2].data.startswith("检查点".encode("utf-8"))
    # 截断文件：删除最后 3 字节
    data = path.read_bytes()
    path.write_bytes(data[:-3])
    header2, records2, truncated2 = capture.read_sblog(str(path))
    assert truncated2
    assert len(records2) == 3


def test_config_migrates_old_crlf_default_once(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text('[terminal]\ndefault_line_ending = "crlf"\n', encoding="utf-8")
    cfg = Config.load(path)
    assert cfg.get("terminal.default_line_ending") == "cr"
    cfg.save()
    assert Config.load(path).get("terminal.default_line_ending") == "cr"
    # 迁移完成后，用户显式改回 CRLF 不应被再次覆盖
    cfg.set("terminal.default_line_ending", "crlf")
    cfg.save()
    assert Config.load(path).get("terminal.default_line_ending") == "crlf"


def test_config_roundtrip(tmp_path):
    path = tmp_path / "config.toml"
    cfg = Config({"general": {"theme": "light"}, "terminal": {"max_display_lines": 5000}}, path)
    cfg.save()
    loaded = Config.load(path)
    assert loaded.get("general.theme") == "light"
    assert loaded.get("terminal.max_display_lines") == 5000
    assert loaded.get("terminal.default_encoding") == "utf-8"
    assert loaded.get("buffer.ring_bytes") == 8388608


def test_database_migration_removes_builtin_commands(tmp_path):
    path = tmp_path / "legacy.db"
    db = Database(path)
    try:
        db.save_command(CommandSpec(name="Ping", group="通用", payload="PING"))
        db.save_command(CommandSpec(name="我的指令", group="我的", payload="HELLO"))
        db._exec("DELETE FROM setting WHERE key=?", ("migration.remove_builtin_commands_v1",))
    finally:
        db.close()
    reopened = Database(path)
    try:
        names = [c["name"] for c in reopened.list_commands()]
        assert "Ping" not in names
        assert "我的指令" in names
    finally:
        reopened.close()


def test_database_command_protocol_roundtrip(tmp_path):
    db = Database(tmp_path / "protocol.db")
    try:
        proto = {"protocol": "haier9603", "template": "wifi_bt_signal", "params": {"v1": 1, "v2": 255}}
        cmd = CommandSpec(
            name="WiFi/蓝牙信号检测",
            group="海尔9603",
            payload_type="hex",
            payload="55 E1 02 01 FF 00 00 00 00 00 1D FE",
            line_ending="none",
            protocol=proto,
        )
        cid = db.save_command(cmd)
        rows = db.list_commands()
        assert rows[0]["protocol"] == proto
        found = db.get_command_by_name("海尔9603/WiFi/蓝牙信号检测")
        assert found and found.protocol == proto
        cmd.id = cid
        cmd.protocol = None
        db.save_command(cmd, cid)
        assert db.list_commands()[0]["protocol"] is None
    finally:
        db.close()


def test_database_migrates_old_command_table_for_protocol_column(tmp_path):
    import sqlite3

    from serialbench.infra import db as dbmod

    path = tmp_path / "old_schema.db"
    old_schema = dbmod.SCHEMA.replace("  protocol_json      TEXT,\n", "")
    con = sqlite3.connect(path)
    try:
        con.executescript(old_schema)
        con.commit()
    finally:
        con.close()
    db = Database(path)
    try:
        cols = {r[1] for r in db._conn.execute("PRAGMA table_info(command)").fetchall()}
        assert "protocol_json" in cols
        proto = {"protocol": "haier9603", "template": "wifi_on", "params": {}}
        db.save_command(CommandSpec(name="开 WiFi", group="海尔9603", payload_type="hex", payload="55", protocol=proto))
        assert db.list_commands()[0]["protocol"] == proto
    finally:
        db.close()


def test_database_replace_generated_commands_by_key_type(tmp_path):
    db = Database(tmp_path / "generated.db")
    try:
        db.save_command(CommandSpec(name="手工指令", group="海尔9603", payload="MANUAL"))
        seq1 = hc.generate_key_sequence(BIN300, "HDCP22", "hdcp22.bin")
        specs1 = seq1.to_command_specs()
        res1 = db.replace_generated_commands("海尔9603", "key_file", "HDCP22", specs1)
        assert (res1.created, res1.updated, res1.removed) == (len(specs1), 0, 0)
        rows = db.list_commands()
        names = {r["name"] for r in rows}
        assert "HDCP2.2 name信息" in names and "HDCP2.2 MD5校验烧录" in names
        assert "HDCP2.2 内容 1" in names
        assert "手工指令" in names
        assert all(
            r["protocol"]["generator"] == "key_file" and r["protocol"]["key_type"] == "HDCP22"
            for r in rows
            if r["name"] != "手工指令"
        )

        # 另一种 Key 类型独立批次
        seq_mac = hc.generate_key_sequence(b"A8:21:3A:00:53:C3\r\n", "MAC", "mac.bin")
        res_mac = db.replace_generated_commands("海尔9603", "key_file", "MAC", seq_mac.to_command_specs())
        assert res_mac.created == len(seq_mac.frames) and res_mac.removed == 0

        # 同 Key 类型换更短内容：旧批次整批替换，多余内容行被删除
        seq2 = hc.generate_key_sequence(BIN1, "HDCP22", "hdcp22.bin")
        res2 = db.replace_generated_commands("海尔9603", "key_file", "HDCP22", seq2.to_command_specs())
        assert res2.removed == len(specs1)
        assert res2.created == len(seq2.frames) and res2.updated == 0
        rows2 = db.list_commands()
        names2 = {r["name"] for r in rows2}
        assert "HDCP2.2 内容 1" not in names2
        assert "HDCP2.2 内容 0" in names2
        assert "MAC name信息" in names2
        assert len(rows2) == 1 + len(seq_mac.frames) + len(seq2.frames)
        hdcp_rows = [r for r in rows2 if r["protocol"] and r["protocol"].get("key_type") == "HDCP22"]
        assert len(hdcp_rows) == len(seq2.frames)

        # 同组同名手工指令冲突时沿用导入逻辑覆盖同名项
        db.save_command(CommandSpec(name="CI2.0 name信息", group="海尔9603", payload="MANUAL"))
        seq_ci = hc.generate_key_sequence(BIN1, "CI20", "ci.bin")
        res_ci = db.replace_generated_commands("海尔9603", "key_file", "CI20", seq_ci.to_command_specs())
        assert res_ci.updated == 1
        assert res_ci.created == len(seq_ci.frames) - 1
        assert res_ci.removed == 0
        updated = [r for r in db.list_commands() if r["name"] == "CI2.0 name信息"][0]
        assert updated["payload"].startswith("55 98 00")
        assert updated["protocol"]["key_type"] == "CI20"
    finally:
        db.close()


def test_database_replace_generated_commands_project_scope(tmp_path):
    db = Database(tmp_path / "project_scope.db")

    def spec(name: str, protocol: dict) -> CommandSpec:
        return CommandSpec(
            name=name,
            group="海尔9603",
            payload_type="hex",
            payload="55 00 00 00 00 00 00 00 00 00 AB FE",
            protocol=protocol,
        )

    try:
        legacy_proto = {
            "protocol": "haier9603",
            "generator": "key_file",
            "key_type": "HDCP22",
            "key_label": "HDCP2.2",
            "source_name": "old",
        }
        res = db.replace_generated_commands(
            "海尔9603", "key_file", "HDCP22", [spec("A", legacy_proto), spec("B", legacy_proto)]
        )
        assert (res.created, res.updated, res.removed) == (2, 0, 0)

        other_proto = {
            "project_id": "other",
            "protocol": "other",
            "generator": "key_file",
            "key_type": "HDCP22",
            "key_label": "Other",
            "source_name": "other",
        }
        res_other = db.replace_generated_commands(
            "海尔9603", "key_file", "HDCP22", [spec("其他项目帧", other_proto)], project_id="other"
        )
        assert (res_other.created, res_other.updated, res_other.removed) == (1, 0, 0)

        # 指定 haier9603 只替换 9603 批次（含无 project_id 的旧数据），不影响其他项目
        new_proto = dict(legacy_proto)
        new_proto.update({"project_id": "haier9603", "source_name": "new"})
        res_new = db.replace_generated_commands(
            "海尔9603", "key_file", "HDCP22", [spec("A", new_proto)], project_id="haier9603"
        )
        assert res_new.removed == 2
        assert res_new.created == 1
        rows = {r["name"]: r for r in db.list_commands()}
        assert set(rows) == {"A", "其他项目帧"}
        assert rows["A"]["protocol"]["source_name"] == "new"
        assert rows["A"]["protocol"]["project_id"] == "haier9603"
        assert rows["其他项目帧"]["protocol"]["project_id"] == "other"

        res_clear = db.replace_generated_commands("海尔9603", "key_file", "HDCP22", [], project_id="other")
        assert res_clear.removed == 1
        assert {r["name"] for r in db.list_commands()} == {"A"}
    finally:
        db.close()


def test_database_commands_and_profiles(tmp_path):
    db = Database(tmp_path / "test.db")
    try:
        commands = db.list_commands()
        assert commands == []
        cmd = CommandSpec(name="测试指令", group="测试组", payload="HELLO", expect={"contains": "OK"}, risk_level="read")
        cid = db.save_command(cmd)
        assert cid
        found = db.get_command_by_name("测试组/测试指令")
        assert found and found.payload == "HELLO"
        groups = dict(db.command_groups())
        assert groups.get("测试组") == 1
        db.delete_command(cid)
        assert db.get_command_by_name("测试组/测试指令") is None
        profile_id = db.save_device_profile({"name": "板卡A", "vid": "1A86", "pid": "7523", "default_baud": 921600})
        profiles = db.list_device_profiles()
        assert any(p["id"] == profile_id and p["default_baud"] == 921600 for p in profiles)
        db.delete_device_profile(profile_id)
        assert not any(p["id"] == profile_id for p in db.list_device_profiles())
    finally:
        db.close()


def test_database_bulk_save_rolls_back_entire_batch(tmp_path):
    db = Database(tmp_path / "bulk.db")
    try:
        db.save_command(CommandSpec(name="原有", group="G", payload="OLD"))
        good = CommandSpec(name="新增", group="G", payload="NEW")
        bad = CommandSpec(name="坏数据", group="G", payload="BAD", timeout_ms="not-int")  # type: ignore[arg-type]
        with pytest.raises((ValueError, TypeError)):
            db.save_commands([(good, None), (bad, None)])
        rows = db.list_commands()
        assert [row["name"] for row in rows] == ["原有"]
    finally:
        db.close()


def test_atomic_write_text_preserves_old_file_on_replace_failure(tmp_path, monkeypatch):
    path = tmp_path / "commands.yaml"
    path.write_text("old-content", encoding="utf-8")

    def fail_replace(*_args):
        raise OSError("replace failed")

    monkeypatch.setattr("serialbench.infra.files.os.replace", fail_replace)
    with pytest.raises(OSError):
        atomic_write_text(path, "new-content")
    assert path.read_text(encoding="utf-8") == "old-content"
    assert not list(tmp_path.glob("*.tmp"))
