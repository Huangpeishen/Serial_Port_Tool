import time

from typer.testing import CliRunner

from serialbench.cli import main as cli_main
from serialbench.core.command import CommandSpec, CommandResult
from serialbench.core.payload import build_payload

runner = CliRunner()


def _invoke(tmp_path, monkeypatch, args):
    monkeypatch.setenv("SERIALBENCH_HOME", str(tmp_path / "home"))
    return runner.invoke(cli_main.app, args)


def test_cli_send_file_sends_file_bytes(tmp_path, monkeypatch):
    payload = tmp_path / "payload.bin"
    payload.write_bytes(b"\x01\x02FILE")
    captured: dict = {}

    class FakeSession:
        def __init__(self, config):
            self.config = config
            self.device = config.device

        def open(self):
            pass

        def close(self, silent=False):
            pass

    def fake_execute(session, cmd: CommandSpec, *args, **kwargs):
        captured["cmd"] = cmd
        data = cmd.payload_bytes()
        captured["sent"] = data
        return CommandResult(True, sent=data, outcome=None, error=None)

    monkeypatch.setattr(cli_main, "PortSession", FakeSession)
    monkeypatch.setattr(cli_main, "execute_command", fake_execute)
    result = _invoke(tmp_path, monkeypatch, ["send", "COM1", "--file", str(payload)])
    assert result.exit_code == 0, result.output
    assert captured["cmd"].payload_type == "file"
    assert captured["cmd"].payload == str(payload)
    assert captured["sent"] == b"\x01\x02FILE"
    assert "01 02 46 49 4C 45" in result.output


def test_cli_send_text_and_hex_still_work(tmp_path, monkeypatch):
    sent: list[bytes] = []

    class FakeSession:
        def __init__(self, config):
            self.config = config
            self.device = config.device

        def open(self):
            pass

        def close(self, silent=False):
            pass

    def fake_execute(session, cmd: CommandSpec, *args, **kwargs):
        data = cmd.payload_bytes()
        sent.append(data)
        return CommandResult(True, sent=data, outcome=None, error=None)

    monkeypatch.setattr(cli_main, "PortSession", FakeSession)
    monkeypatch.setattr(cli_main, "execute_command", fake_execute)
    r1 = _invoke(tmp_path, monkeypatch, ["send", "COM1", "--text", "AT"])
    r2 = _invoke(tmp_path, monkeypatch, ["send", "COM1", "--hex", "01 03 00 00", "--crc", "modbus"])
    assert r1.exit_code == 0, r1.output
    assert r2.exit_code == 0, r2.output
    assert sent[0] == b"AT\r"
    assert sent[1] == build_payload("hex", "01 03 00 00", "utf-8", "cr", "modbus")


def test_cli_send_rejects_invalid_regex_gracefully(tmp_path, monkeypatch):
    class FakeSession:
        def __init__(self, config):
            self.config = config
            self.device = config.device

        def open(self):
            pass

        def close(self, silent=False):
            pass

    monkeypatch.setattr(cli_main, "PortSession", FakeSession)
    result = _invoke(tmp_path, monkeypatch, ["send", "COM1", "--text", "AT", "--expect-regex", "("])
    # 不抛出未捕获 traceback；退出码为失败（1）
    assert result.exit_code == 1
    assert "Traceback" not in result.output


def test_cli_doctor_export_redacts_logs(tmp_path, monkeypatch):
    home = tmp_path / "home"
    logs = home / "logs"
    logs.mkdir(parents=True)
    (logs / "secret.log").write_text("[12:00:00] RX token=supersecret123 password=\"my secret\"\n", encoding="utf-8")
    out = tmp_path / "diag.zip"
    monkeypatch.setenv("SERIALBENCH_HOME", str(home))
    result = runner.invoke(cli_main.app, ["doctor", "--export", str(out)])
    # CliRunner 捕获 SystemExit；exit_code 0
    assert result.exit_code == 0, result.output
    import zipfile

    with zipfile.ZipFile(out) as zf:
        names = zf.namelist()
        assert "logs/secret.log" in names
        text = zf.read("logs/secret.log").decode("utf-8")
        assert "supersecret123" not in text
        assert "my secret" not in text
