import os
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
import yaml
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox

from serialbench.core import haier9603 as hc
from serialbench.core import key_projects as kp
from serialbench.core.command import CommandSpec
from serialbench.core.payload import format_hex
from serialbench.infra.config import Config
from serialbench.infra.db import Database
from serialbench.ui import theme
from serialbench.ui.context import AppContext
from serialbench.ui.key_generator import KeyFileDialog
from serialbench.ui.main_window import MainWindow

BIN12 = bytes(range(0x80, 0x8C))
BIN1 = b"\x80"
BIN300 = bytes([0x80]) * 300
IDFILE_TEXT = (
    b"NFANDROID2-PRV-REFPLUSLTU4KMT9676GTV-MGK000003193543\n"
    b"YYt2Ec2fCN7wjFKZVBylpw==\n"
    b"eQrJ/IiL/gClhScLhIcGONaN3qUZoarjMe5JRNFE3is=\n"
)
NEW_ESNID = b"NFANDROID2-PRV-REFPLUSAIR4KMT9676GTV-MGK000000021539"
NEW_KPEPKH = bytes([0x80, 0x0A, 0x2C, 0x7B]) * 60


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    theme.apply_theme(app, "dark")
    yield app


def _make_window(qapp, tmp_path):
    cfg = Config({}, tmp_path / "config.toml")
    db = Database(tmp_path / "commands.db")
    ctx = AppContext(cfg, db)
    win = MainWindow(ctx)
    win.resize(1200, 760)
    win.show()
    qapp.processEvents()
    return win, ctx, db


def _close_window(win, ctx, db):
    win.drawer.close()
    win.workbench.terminals.clear()
    ctx.stop()
    win.close()
    db.close()


def test_command_drawer_9603_template_live_checksum_and_roundtrip(qapp, tmp_path):
    win, ctx, db = _make_window(qapp, tmp_path)
    try:
        drawer = win.drawer
        drawer.set_db(db)
        drawer.open_for_new("hex", "")
        qapp.processEvents()
        idx = drawer.template_combo.findData("wifi_bt_signal")
        assert idx > 0
        drawer.template_combo.setCurrentIndex(idx)
        qapp.processEvents()
        assert drawer._payload_type() == "hex"
        assert drawer.payload.toPlainText() == "55 E1 02 01 01 00 00 00 00 00 1B FE"
        assert "CS = 1B" in drawer.template_preview.text()
        assert drawer._protocol == {
            "protocol": "haier9603",
            "template": "wifi_bt_signal",
            "params": {"v1": 1, "v2": 1},
        }
        assert drawer.name.text() == "WiFi/蓝牙信号检测"
        assert drawer.group.currentText() == "海尔9603"

        v2 = drawer.template_param_edits["v2"]
        v2.setText("FF")
        qapp.processEvents()
        expected = hc.render_template("wifi_bt_signal", {"v1": 1, "v2": 255})
        assert drawer.payload.toPlainText() == expected.hex(" ").upper()
        assert hc.check_frame(bytes.fromhex(drawer.payload.toPlainText())).valid
        assert "校验 OK" in drawer.frame_diag.text()
        assert "CS = 1D" in drawer.template_preview.text()
        assert drawer.frame_diag_row.isVisible()
        assert not drawer.frame_fix_btn.isVisible()

        v2.setText("GG")
        qapp.processEvents()
        assert drawer.template_banner.isVisible()
        assert "HEX" in drawer.template_banner._text.text()
        assert drawer._validate() is False
        v2.setText("FF")
        qapp.processEvents()
        assert not drawer.template_banner.isVisible()

        drawer._save()
        qapp.processEvents()
        rows = db.list_commands()
        assert len(rows) == 1
        saved = rows[0]
        assert saved["group"] == "海尔9603"
        assert saved["payload"] == expected.hex(" ").upper()
        assert saved["protocol"] == {
            "protocol": "haier9603",
            "template": "wifi_bt_signal",
            "params": {"v1": 1, "v2": 255},
        }

        cmd = CommandSpec.from_dict(saved, saved["id"])
        win._edit_command(cmd)
        qapp.processEvents()
        assert drawer.template_combo.currentData() == "wifi_bt_signal"
        assert drawer.template_param_edits["v2"].text() == "FF"
        assert "CS = 1D" in drawer.template_preview.text()
        assert drawer.payload.toPlainText() == expected.hex(" ").upper()
    finally:
        _close_window(win, ctx, db)


def test_command_drawer_custom_frame_template(qapp, tmp_path):
    win, ctx, db = _make_window(qapp, tmp_path)
    try:
        drawer = win.drawer
        drawer.set_db(db)
        drawer.open_for_new("hex", "")
        qapp.processEvents()
        keys = [drawer.template_combo.itemData(i) for i in range(drawer.template_combo.count())]
        assert keys == ["", "wifi_bt_signal", "csr_request_content", "custom_frame"]
        drawer.template_combo.setCurrentIndex(drawer.template_combo.findData("custom_frame"))
        qapp.processEvents()
        assert drawer.name.text() == "自定义 9603 帧"
        drawer.template_param_edits["cmd"].setText("2E")
        drawer.template_param_edits["sub"].setText("01")
        drawer.template_param_edits["d1"].setText("01")
        qapp.processEvents()
        expected = "55 2E 01 01 00 00 00 00 00 00 D0 FE"
        assert drawer.payload.toPlainText() == expected
        assert expected == format_hex(hc.render_template("custom_frame", {"cmd": "2E", "sub": "01", "d1": "01"}))
        assert "校验 OK" in drawer.frame_diag.text()
        assert drawer._protocol["template"] == "custom_frame"
        assert drawer._protocol["params"]["cmd"] == 0x2E
        assert drawer._protocol["params"]["d1"] == 1
    finally:
        _close_window(win, ctx, db)


def test_key_file_dialog_auto_saves_and_replaces_by_key_type(qapp, tmp_path):
    from PySide6.QtTest import QSignalSpy

    db = Database(tmp_path / "auto.db")
    dlg = KeyFileDialog(db=db)
    dlg.show()
    qapp.processEvents()
    try:
        key_dir = tmp_path / "keys"
        key_dir.mkdir()
        key_file = key_dir / "hdcp22.bin"
        key_file.write_bytes(BIN300)
        dlg.kind_combo.setCurrentIndex(dlg.kind_combo.findData("HDCP22"))
        dlg.set_file(str(key_file))
        qapp.processEvents()
        seq1 = dlg.sequence
        assert seq1 is not None
        assert seq1.content_segments == 2
        deadline = time.monotonic() + 3
        while len(db.list_commands()) != len(seq1.frames) and time.monotonic() < deadline:
            QTest.qWait(50)
        rows = db.list_commands()
        assert len(rows) == len(seq1.frames)
        names = {r["name"] for r in rows}
        assert "HDCP2.2 name信息" in names and "HDCP2.2 MD5校验烧录" in names
        assert "HDCP2.2 内容 0" in names and "HDCP2.2 内容 1" in names
        assert all(r["protocol"]["generator"] == "key_file" and r["protocol"]["key_type"] == "HDCP22" for r in rows)
        assert "已自动保存到指令库" in dlg.save_status.text()

        spy = QSignalSpy(dlg.commands_saved)
        short_count_seq = hc.generate_key_sequence(BIN1, "HDCP22", "hdcp22.bin")
        key_file.write_bytes(BIN1)
        dlg.set_file(str(key_file))
        qapp.processEvents()
        deadline = time.monotonic() + 3
        while len(db.list_commands()) != len(short_count_seq.frames) and time.monotonic() < deadline:
            QTest.qWait(50)
        rows2 = db.list_commands()
        assert spy.count() == 1
        names2 = {r["name"] for r in rows2}
        assert len(rows2) == len(short_count_seq.frames)
        assert "HDCP2.2 内容 0" in names2
        assert "HDCP2.2 内容 1" not in names2
        assert dlg.save_status.text().find("清理旧指令") >= 0

        # 另一种 Key 类型生成独立批次，不覆盖 HDCP2.2；MAC 文本解析为 6 字节二进制
        dlg.kind_combo.setCurrentIndex(dlg.kind_combo.findData("MAC"))
        qapp.processEvents()
        mac_file = key_dir / "A8-21-3A-00-53-C3.txt"
        mac_file.write_bytes(b"A8:21:3A:00:53:C3\r\n")
        dlg.set_file(str(mac_file))
        qapp.processEvents()
        mac_seq = dlg.sequence
        assert mac_seq is not None
        assert mac_seq.content == bytes.fromhex("A8 21 3A 00 53 C3")
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            rows3 = db.list_commands()
            if len(rows3) == len(short_count_seq.frames) + len(mac_seq.frames) and any(
                r["protocol"]["key_type"] == "MAC" for r in rows3
            ):
                break
            QTest.qWait(50)
        rows3 = db.list_commands()
        assert len([r for r in rows3 if r["protocol"]["key_type"] == "HDCP22"]) == len(short_count_seq.frames)
        assert len([r for r in rows3 if r["protocol"]["key_type"] == "MAC"]) == len(mac_seq.frames)
        assert any(r["name"] == "HDCP2.2 name信息" for r in rows3)
        assert any(r["name"] == "MAC name信息" for r in rows3)
        mac_content_row = [r for r in rows3 if r["name"] == "MAC 内容 0"][0]
        assert "A8 21 3A 00 53 C3" in mac_content_row["payload"]
    finally:
        dlg.close()
        db.close()


def test_key_file_dialog_ascii_hex_and_invalid_ascii(qapp, tmp_path):
    db = Database(tmp_path / "auto2.db")
    dlg = KeyFileDialog(db=db)
    dlg.show()
    qapp.processEvents()
    try:
        bin_file = tmp_path / "hdcp22.bin"
        bin_file.write_bytes(BIN12)
        dlg.kind_combo.setCurrentIndex(dlg.kind_combo.findData("HDCP22"))
        dlg.set_file(str(bin_file))
        qapp.processEvents()
        seq_bin = dlg.sequence
        assert seq_bin is not None
        deadline = time.monotonic() + 3
        while len(db.list_commands()) != len(seq_bin.frames) and time.monotonic() < deadline:
            QTest.qWait(50)
        before = {r["name"]: r["payload"] for r in db.list_commands()}
        assert len(before) == len(seq_bin.frames)
        assert "HDCP2.2 内容 0" in before
        assert before["HDCP2.2 内容 0"].startswith("55 98 03 00 0C ")

        hex_file = tmp_path / "hdcp22_hex.txt"
        hex_file.write_bytes(b"01 02 03\r\n")
        dlg.set_file(str(hex_file))
        qapp.processEvents()
        seq_hex = dlg.sequence
        assert seq_hex is not None
        assert seq_hex.content == b"\x01\x02\x03"
        assert seq_hex.content_format == "ascii_hex"
        assert seq_hex.raw_size == len(b"01 02 03\r\n")
        assert "ASCII HEX" in dlg.summary.text()
        expected_content_frame = "55 98 03 00 03 01 02 03 5C FE"
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            rows = db.list_commands()
            if any(r["name"] == "HDCP2.2 内容 0" and r["payload"] == expected_content_frame for r in rows):
                break
            QTest.qWait(50)
        saved = {r["name"]: r["payload"] for r in db.list_commands()}
        assert saved["HDCP2.2 内容 0"] == expected_content_frame
        assert len(saved) == len(seq_hex.frames)
        assert "HDCP2.2 内容 1" not in saved

        bad_file = tmp_path / "bad.txt"
        bad_file.write_bytes(b"HELLO\r\n")
        dlg.set_file(str(bad_file))
        qapp.processEvents()
        assert dlg.sequence is None
        assert dlg.error.isVisible()
        assert "HEX" in dlg.error._text.text()
        QTest.qWait(300)
        qapp.processEvents()
        assert {r["name"]: r["payload"] for r in db.list_commands()} == saved
    finally:
        dlg.close()
        db.close()


def test_key_file_dialog_netflix_idfile_raw_long_frame(qapp, tmp_path):
    db = Database(tmp_path / "nf.db")
    dlg = KeyFileDialog(db=db)
    dlg.show()
    qapp.processEvents()
    try:
        key_file = tmp_path / "idfile"
        key_file.write_bytes(IDFILE_TEXT)
        dlg.kind_combo.setCurrentIndex(dlg.kind_combo.findData("NETFLIX"))
        dlg.set_file(str(key_file))
        qapp.processEvents()
        seq = dlg.sequence
        assert seq is not None
        assert seq.content == IDFILE_TEXT
        assert seq.content_format == "raw"
        assert len(seq.frames) == 7
        assert dlg.table.rowCount() == 7
        assert "原文 123 B" in dlg.summary.text()
        assert "已去末尾换行" not in dlg.summary.text()
        assert "1 段（长帧）" in dlg.summary.text()
        assert not dlg.name_edit.isVisible()
        assert all("name" not in dlg.table.item(r, 1).text() for r in range(7))
        assert dlg.table.item(0, 4).text() == "55 9A 11 01 7B 00 00 00 00 00 D9 FE"
        content_hex = dlg.table.item(1, 4).text()
        assert content_hex.startswith("55 9A 12 00 7B ")
        assert len(bytes.fromhex(content_hex)) == 130
        assert dlg.table.item(1, 5).text() == "✓ OK"
        assert dlg.table.item(6, 2).text() == "Netflix MD5校验烧录"

        deadline = time.monotonic() + 3
        while len(db.list_commands()) != 7 and time.monotonic() < deadline:
            QTest.qWait(50)
        rows = db.list_commands()
        assert len(rows) == 7
        assert all(r["protocol"]["key_type"] == "NETFLIX" for r in rows)
        content_row = [r for r in rows if r["name"] == "Netflix 内容 0"][0]
        assert len(content_row["payload"].split()) == 130
        assert IDFILE_TEXT.hex(" ").upper() in content_row["payload"]
        out = tmp_path / "nf.yaml"
        assert dlg.export_yaml(out) == 7
        data = yaml.safe_load(out.read_text(encoding="utf-8"))
        assert len(data["commands"]) == 7
        assert data["commands"][1]["payload"] == content_hex
    finally:
        dlg.close()
        db.close()


def test_key_file_dialog_netflix_9603lite_pair_sources(qapp, tmp_path):
    db = Database(tmp_path / "nf_pair.db")
    dlg = KeyFileDialog(db=db)
    dlg.show()
    qapp.processEvents()
    try:
        key_dir = tmp_path / "NFANDROID2-PRV-REFPLUSAIR4KMT9676GTV-MGK000000021539"
        key_dir.mkdir()
        esnid = key_dir / "ESNID"
        esnid.write_bytes(NEW_ESNID)
        kpekph = key_dir / "KpeKph"
        kpekph.write_bytes(NEW_KPEPKH)
        combined = hc.combine_netflix_key_content(NEW_ESNID, NEW_KPEPKH)
        assert len(combined) == 293

        for i, source in enumerate((esnid, kpekph, key_dir)):
            dlg.set_file(str(source))
            qapp.processEvents()
            seq = dlg.sequence
            assert seq is not None
            assert dlg.kind_combo.currentData() == "NETFLIX"
            assert dlg.file_edit.text() == str(source)
            assert dlg._file_path == str(source)
            assert seq.content == combined
            assert len(seq.frames) == 8
            assert seq.content_segments == 2
            assert dlg.table.rowCount() == 8
            assert not dlg.name_edit.isVisible()
            assert dlg.table.item(0, 2).text() == "Netflix 内容信息"
            assert dlg.table.item(0, 4).text().startswith("55 9A 11 02 26 ")
            assert dlg.table.item(1, 4).text().startswith("55 9A 12 00 FF ")
            assert dlg.table.item(2, 4).text().startswith("55 9A 12 01 26 ")
            assert len(bytes.fromhex(dlg.table.item(1, 4).text())) == 262
            assert len(bytes.fromhex(dlg.table.item(2, 4).text())) == 45
            assert dlg.table.item(1, 5).text() == "✓ OK"
            assert "ESNID 52 B + KpeKph 240 B" in dlg.summary.text()
            assert "原文 293 B" in dlg.summary.text()
            assert "2 段（长帧）" in dlg.summary.text()
            assert "8 帧" in dlg.summary.text()
            if i == 0:
                deadline = time.monotonic() + 3
                while len(db.list_commands()) != 8 and time.monotonic() < deadline:
                    QTest.qWait(50)
                rows = db.list_commands()
                assert len(rows) == 8
                assert all(r["protocol"]["key_type"] == "NETFLIX" for r in rows)
                names = {r["name"] for r in rows}
                assert {"Netflix 内容信息", "Netflix 内容 0", "Netflix 内容 1", "Netflix MD5校验烧录"} <= names
                out = tmp_path / "nf_pair.yaml"
                assert dlg.export_yaml(out) == 8
                data = yaml.safe_load(out.read_text(encoding="utf-8"))
                assert len(data["commands"]) == 8
        saved = {r["name"]: r["payload"] for r in db.list_commands()}

        bad_dir = tmp_path / "bad_pair"
        bad_dir.mkdir()
        bad_esnid = bad_dir / "ESNID"
        bad_esnid.write_bytes(NEW_ESNID)
        dlg.set_file(str(bad_esnid))
        qapp.processEvents()
        assert dlg.sequence is None
        assert dlg.error.isVisible()
        assert "KpeKph" in dlg.error._text.text()
        assert not dlg.export_btn.isEnabled()
        QTest.qWait(300)
        qapp.processEvents()
        assert {r["name"]: r["payload"] for r in db.list_commands()} == saved

        old_dir = tmp_path / "old_idfile_dir"
        old_dir.mkdir()
        (old_dir / "idfile").write_bytes(IDFILE_TEXT)
        dlg.set_file(str(old_dir))
        qapp.processEvents()
        seq_old = dlg.sequence
        assert seq_old is not None
        assert seq_old.content == IDFILE_TEXT
        assert len(seq_old.frames) == 7
        assert seq_old.frames[0].name == "Netflix 内容信息"
    finally:
        dlg.close()
        db.close()


def test_drawer_commands_changed_refreshes_library(qapp, tmp_path):
    win, ctx, db = _make_window(qapp, tmp_path)
    try:
        devices = win.workbench.devices
        devices._switch_tab("commands")
        qapp.processEvents()
        seq = hc.generate_key_sequence(BIN1, "HDCP22", "hdcp22.bin")
        db.replace_generated_commands("海尔9603", "key_file", "HDCP22", seq.to_command_specs())
        win.drawer.commands_changed.emit()
        qapp.processEvents()
        rows = [r for r in devices._cmd_rows if hasattr(r, "cmd")]
        names = [r.cmd.name for r in rows]
        assert "HDCP2.2 name信息" in names
        assert "海尔9603" in [devices.cmd_group.itemData(i) for i in range(devices.cmd_group.count())]
        row = [r for r in rows if r.cmd.name == "HDCP2.2 name信息"][0]
        assert row.send_btn is not None
        assert row.cmd.payload == seq.frames[0].frame.hex(" ").upper()
    finally:
        _close_window(win, ctx, db)


def test_command_drawer_manual_9603_checksum_diagnostic_and_fix(qapp, tmp_path):
    win, ctx, db = _make_window(qapp, tmp_path)
    try:
        drawer = win.drawer
        drawer.set_db(db)
        drawer.open_for_new("hex", "55 D7 07 01 00 00 00 00 00 00 27 FE")
        qapp.processEvents()
        assert drawer.frame_diag_row.isVisible()
        assert "应为 21" in drawer.frame_diag.text()
        assert drawer.frame_fix_btn.isVisible()
        drawer.name.setText("错误校验指令")
        assert drawer._validate() is False
        assert "9603 校验错误" in drawer.error._text.text()

        drawer.frame_fix_btn.click()
        qapp.processEvents()
        assert drawer.payload.toPlainText() == "55 D7 07 01 00 00 00 00 00 00 21 FE"
        assert "校验 OK" in drawer.frame_diag.text()
        assert not drawer.frame_fix_btn.isVisible()
        assert drawer._validate() is True
    finally:
        _close_window(win, ctx, db)


def test_key_file_dialog_generates_sequence_and_exports_yaml(qapp, tmp_path):
    key_path = tmp_path / "hdcp.bin"
    key_path.write_bytes(BIN12)
    dlg = KeyFileDialog()
    dlg.show()
    qapp.processEvents()
    try:
        dlg.kind_combo.setCurrentIndex(dlg.kind_combo.findData("HDCP14"))
        dlg.set_file(str(key_path))
        qapp.processEvents()
        assert dlg.sequence is not None
        assert len(dlg.sequence.frames) == 10
        assert dlg.table.rowCount() == 10
        assert dlg.table.item(0, 2).text() == "HDCP1.4 name信息"
        assert dlg.table.item(0, 4).text() == "55 98 00 02 02 00 00 00 00 00 64 FE"
        assert dlg.table.item(0, 5).text() == "✓ OK"
        assert dlg.table.item(4, 2).text() == "HDCP1.4 内容 0"
        assert dlg.table.item(4, 4).text().startswith("55 98 03 00 0C ")
        assert dlg.table.item(4, 5).text() == "✓ OK"
        assert len(dlg.all_hex_lines()) == 10
        assert dlg.export_btn.isEnabled()
        assert not dlg.save_status.text()

        dlg.table.selectRow(1)
        assert dlg.selected_hex_lines() == [dlg.sequence.frames[1].frame.hex(" ").upper()]

        # 手动切换 Key 类型：清空旧文件与生成结果，等待重新选择文件
        dlg.kind_combo.setCurrentIndex(dlg.kind_combo.findData("NETFLIX"))
        qapp.processEvents()
        assert dlg.sequence is None
        assert dlg.generation is None
        assert dlg.file_edit.text() == ""
        assert dlg._file_path == ""
        assert dlg.name_edit.text() == ""
        assert dlg.table.rowCount() == 0
        assert not dlg.export_btn.isEnabled()
        assert "请选择" in dlg.summary.text()
        assert not dlg.name_edit.isVisible()

        # 重新选择文件后按新类型生成
        dlg.set_file(str(key_path))
        qapp.processEvents()
        assert dlg.sequence is not None
        assert dlg.table.rowCount() == 7
        assert not dlg.name_edit.isVisible()
        assert all("name" not in dlg.table.item(r, 1).text() for r in range(7))
        assert dlg.table.item(0, 2).text() == "Netflix 内容信息"
        assert dlg.table.item(1, 2).text() == "Netflix 内容 0"
        assert dlg.table.item(1, 4).text().startswith("55 9A 12 00 0C ")
        assert dlg.table.item(1, 5).text() == "✓ OK"
        assert dlg.table.item(6, 2).text() == "Netflix MD5校验烧录"

        out = tmp_path / "key.yaml"
        assert dlg.export_yaml(out) == 7
        data = yaml.safe_load(out.read_text(encoding="utf-8"))
        assert len(data["commands"]) == 7
        first = CommandSpec.from_dict(data["commands"][0])
        assert first.payload_bytes() == dlg.sequence.frames[0].frame
        assert data["commands"][-1]["payload"] == dlg.sequence.frames[-1].frame.hex(" ").upper()

        empty = tmp_path / "empty.bin"
        empty.write_bytes(b"")
        dlg.set_file(str(empty))
        qapp.processEvents()
        assert dlg.sequence is None
        assert dlg.table.rowCount() == 0
        assert dlg.error.isVisible()
        assert not dlg.export_btn.isEnabled()
    finally:
        dlg.close()


def test_key_file_dialog_projects_and_compact_hint(qapp, tmp_path, monkeypatch):
    from types import SimpleNamespace

    class DemoProject(kp.KeyProject):
        id = "demo"
        label = "示例项目"
        description = "示例 Key 项目"
        help_text = "示例项目说明：按自定义规则生成一帧指令。"
        group = "示例项目"
        generator = "key_file"
        directory_tooltip = "选择示例目录"
        directory_dialog_title = "选择示例目录"

        def key_types(self):
            return (
                kp.KeyTypeSpec(
                    "TOKEN",
                    "令牌",
                    options=(
                        kp.KeyOptionSpec(
                            "token_value",
                            "令牌值",
                            default="AB",
                            placeholder="HEX",
                        ),
                    ),
                ),
            )

        def load_source(self, path, kind_key):
            return kp.LoadedKeySource(path.read_bytes(), {"path": str(path)})

        def generate(self, source, kind_key, options):
            token = options.get("token_value", "")
            frame = bytes.fromhex("AA BB") + source.content
            gf = SimpleNamespace(
                seq=1,
                stage="内容",
                name="示例项目 令牌 内容 0",
                frame=frame,
                line=0,
                expect=None,
                note="",
                cmd=0xAA,
                sub=0x01,
            )
            spec = CommandSpec(
                name=gf.name,
                group=self.group,
                payload_type="hex",
                payload=frame.hex(" ").upper(),
                line_ending="none",
                protocol={
                    "project_id": self.id,
                    "protocol": self.id,
                    "generator": self.generator,
                    "key_type": kind_key,
                    "key_label": "令牌",
                    "source_name": "",
                    "stage": "内容",
                    "stage_order": 4,
                    "stage_index": 0,
                },
            )
            return kp.KeyGeneration(
                project_id=self.id,
                kind_key=kind_key,
                kind_label="令牌",
                frames=[gf],
                summary=f"示例项目 · 令牌值 {token} · 共 1 帧",
                command_specs=[spec],
            )

        def check_frame(self, frame):
            return kp.KeyFrameCheck(frame[:2] == b"\xAA\xBB", "示例校验")

        def expect_label(self, expect):
            return "—"

    kp.register_key_project(DemoProject())
    db = Database(tmp_path / "projects.db")
    dlg = KeyFileDialog(db=db)
    dlg.show()
    qapp.processEvents()
    try:
        labels = [dlg.project_combo.itemText(i) for i in range(dlg.project_combo.count())]
        assert "海尔9603" in labels
        assert dlg.project_combo.currentData() == "haier9603"
        assert dlg.kind_combo.findData("MAC") >= 0
        # 顶部只保留简短提示，详细规则进入协议说明
        assert len(dlg.hint.text()) < 80
        assert "name信息" not in dlg.hint.text()
        assert "55 9A 12" not in dlg.hint.text()

        calls = []
        monkeypatch.setattr(
            QMessageBox,
            "information",
            staticmethod(lambda *args, **kwargs: calls.append(args)),
        )
        dlg.help_btn.click()
        assert len(calls) == 1
        assert "海尔9603" in calls[0][1]
        assert "生成顺序" in calls[0][2]

        # 先生成一批 9603 指令
        mac_file = tmp_path / "mac.txt"
        mac_file.write_bytes(b"A8:21:3A:00:53:C3\r\n")
        dlg.kind_combo.setCurrentIndex(dlg.kind_combo.findData("MAC"))
        dlg.set_file(str(mac_file))
        qapp.processEvents()
        mac_frames = len(dlg.sequence.frames)
        deadline = time.monotonic() + 3
        while len(db.list_commands()) != mac_frames and time.monotonic() < deadline:
            QTest.qWait(50)
        rows_9603 = db.list_commands()
        assert len(rows_9603) == mac_frames
        assert all(r["protocol"]["project_id"] == "haier9603" for r in rows_9603)
        assert all(r["protocol"]["generator"] == "key_file" for r in rows_9603)
        assert {r["protocol"]["stage_order"] for r in rows_9603} >= {1, 2, 3, 4, 5, 6, 7}
        assert any(r["protocol"]["stage"] == "name信息" and r["protocol"]["stage_index"] == -1 for r in rows_9603)

        # 切换到另一个项目：清空旧项目文件与生成结果，Key 类型与选项由 Provider 驱动
        dlg.project_combo.setCurrentIndex(dlg.project_combo.findData("demo"))
        qapp.processEvents()
        assert dlg.kind_combo.count() == 1
        assert dlg.kind_combo.currentData() == "TOKEN"
        assert "token_value" in dlg._option_edits
        assert dlg.generation is None
        assert dlg.file_edit.text() == ""
        assert dlg._file_path == ""
        assert dlg.table.rowCount() == 0
        assert not [r for r in db.list_commands() if r["group"] == "示例项目"]

        demo_file = tmp_path / "demo.bin"
        demo_file.write_bytes(b"\x01\x02")
        dlg.set_file(str(demo_file))
        qapp.processEvents()
        assert dlg.generation is not None
        assert dlg.generation.project_id == "demo"
        assert "示例项目" in dlg.summary.text()
        assert dlg.table.rowCount() == 1
        assert dlg.table.item(0, 4).text() == "AA BB 01 02"
        assert dlg.table.item(0, 5).text() == "✓ OK"
        assert dlg.table.item(0, 6).text() == "—"

        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            demo_rows = [r for r in db.list_commands() if r["group"] == "示例项目"]
            if len(demo_rows) == 1:
                break
            QTest.qWait(50)
        demo_rows = [r for r in db.list_commands() if r["group"] == "示例项目"]
        assert len(demo_rows) == 1
        assert demo_rows[0]["protocol"]["project_id"] == "demo"
        assert demo_rows[0]["protocol"]["stage_order"] == 4
        assert demo_rows[0]["protocol"]["stage_index"] == 0

        # 通用选项变化会重新生成并覆盖同一项目批次
        dlg._option_edits["token_value"].setText("CD")
        QTest.qWait(350)
        qapp.processEvents()
        assert "CD" in dlg.generation.summary
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            demo_rows = [r for r in db.list_commands() if r["group"] == "示例项目"]
            if demo_rows and demo_rows[0]["protocol"]["project_id"] == "demo":
                break
            QTest.qWait(50)
        # 9603 批次不受其他项目保存影响
        assert len([r for r in db.list_commands() if r["group"] == "海尔9603"]) == mac_frames
    finally:
        dlg.close()
        db.close()
        kp.unregister_key_project("demo")


def test_key_file_dialog_switching_kind_clears_file_and_flushes_previous_batch(qapp, tmp_path):
    db = Database(tmp_path / "switch.db")
    dlg = KeyFileDialog(db=db)
    dlg.show()
    qapp.processEvents()
    try:
        mac_file = tmp_path / "mac.txt"
        mac_file.write_bytes(b"A8:21:3A:00:53:C3\r\n")
        dlg.kind_combo.setCurrentIndex(dlg.kind_combo.findData("MAC"))
        dlg.set_file(str(mac_file))
        qapp.processEvents()
        assert dlg.generation is not None
        mac_frames = len(dlg.generation.frames)

        # 生成后立即切换类型（自动保存防抖未到）：旧 MAC 批次先落盘，再清空当前文件与结果
        dlg.kind_combo.setCurrentIndex(dlg.kind_combo.findData("HDCP14"))
        qapp.processEvents()
        assert dlg.sequence is None
        assert dlg.generation is None
        assert dlg.file_edit.text() == ""
        assert dlg._file_path == ""
        assert dlg.name_edit.text() == ""
        assert dlg.table.rowCount() == 0
        assert not dlg.export_btn.isEnabled()
        assert "请选择" in dlg.summary.text()
        assert not dlg.error.isVisible()
        mac_rows = [r for r in db.list_commands() if r["protocol"]["key_type"] == "MAC"]
        assert len(mac_rows) == mac_frames

        # 未重新选择文件前继续切换类型，仍保持空状态
        dlg.kind_combo.setCurrentIndex(dlg.kind_combo.findData("NETFLIX"))
        qapp.processEvents()
        assert dlg.sequence is None
        assert dlg.table.rowCount() == 0
        assert not dlg.name_edit.isVisible()
        assert "请选择" in dlg.summary.text()

        # 重新选择对应类型文件后正常生成
        dlg.kind_combo.setCurrentIndex(dlg.kind_combo.findData("HDCP14"))
        hdcp_file = tmp_path / "hdcp.bin"
        hdcp_file.write_bytes(BIN12)
        dlg.set_file(str(hdcp_file))
        qapp.processEvents()
        assert dlg.sequence is not None
        assert len(dlg.sequence.frames) == 10
        assert dlg.table.rowCount() == 10
        assert dlg.export_btn.isEnabled()
    finally:
        dlg.close()
        db.close()


def test_workbench_yaml_export_import_keeps_protocol(qapp, tmp_path, monkeypatch):
    win, ctx, db = _make_window(qapp, tmp_path)
    try:
        proto = {"protocol": "haier9603", "template": "wifi_bt_signal", "params": {"v1": 1, "v2": 255}}
        frame = hc.render_template("wifi_bt_signal", {"v1": 1, "v2": 255})
        db.save_command(
            CommandSpec(
                name="信号检测",
                group="海尔9603",
                payload_type="hex",
                payload=frame.hex(" ").upper(),
                line_ending="none",
                expect={"hex": {"pattern": "55 B2 02 ?? ?? 00 00 00 00 00 ?? FE"}},
                protocol=proto,
            )
        )
        devices = win.workbench.devices
        devices._switch_tab("commands")
        qapp.processEvents()
        assert devices.key_btn.text() == "Key 文件生成"
        assert win.drawer.key_file_btn.text() == "从 Key 文件生成…"

        out = tmp_path / "commands.yaml"
        monkeypatch.setattr(QFileDialog, "getSaveFileName", staticmethod(lambda *a, **k: (str(out), "")))
        devices._export_commands()
        data = yaml.safe_load(out.read_text(encoding="utf-8"))
        assert data["commands"][0]["protocol"] == proto

        # 删除后重新导入，确认 protocol 元数据恢复
        for cmd in db.list_commands():
            db.delete_command(cmd["id"])
        monkeypatch.setattr(QFileDialog, "getOpenFileName", staticmethod(lambda *a, **k: (str(out), "")))
        monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.Yes))
        devices._import_commands()
        rows = db.list_commands()
        assert len(rows) == 1
        assert rows[0]["protocol"] == proto
        assert rows[0]["payload"] == frame.hex(" ").upper()
    finally:
        _close_window(win, ctx, db)
