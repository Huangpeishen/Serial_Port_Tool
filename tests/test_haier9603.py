import hashlib

import pytest

from serialbench.core import haier9603 as hc
from serialbench.core.command import CommandSpec

BIN12 = bytes(range(0x80, 0x8C))
BIN1 = b"\x80"
IDFILE_TEXT = (
    b"NFANDROID2-PRV-REFPLUSLTU4KMT9676GTV-MGK000003193543\n"
    b"YYt2Ec2fCN7wjFKZVBylpw==\n"
    b"eQrJ/IiL/gClhScLhIcGONaN3qUZoarjMe5JRNFE3is=\n"
)
NEW_ESNID = b"NFANDROID2-PRV-REFPLUSAIR4KMT9676GTV-MGK000000021539"
NEW_KPEPKH = bytes([0x80, 0x0A, 0x2C, 0x7B]) * 60


def test_checksum_and_frame_build_vectors():
    # 软件版本指令：55 29 ... D7 FE
    assert hc.build_frame(0x29, 0x00).hex(" ").upper() == "55 29 00 00 00 00 00 00 00 00 D7 FE"
    # WiFi 开启指令：源表校验 26 应为 20；固定帧可通过自定义帧模板生成
    assert hc.build_frame(0xD7, 0x07, bytes([0x02])).hex(" ").upper() == "55 D7 07 02 00 00 00 00 00 00 20 FE"
    assert hc.render_template("custom_frame", {"cmd": "D7", "sub": "07", "d1": "02"}).hex(" ").upper() == (
        "55 D7 07 02 00 00 00 00 00 00 20 FE"
    )
    frame = hc.render_template("wifi_bt_signal", {"v1": "01", "v2": "01"})
    assert frame.hex(" ").upper() == "55 E1 02 01 01 00 00 00 00 00 1B FE"
    changed = hc.render_template("wifi_bt_signal", {"v1": "00", "v2": "FF"})
    assert changed.hex(" ").upper() == "55 E1 02 00 FF 00 00 00 00 00 1E FE"
    chk = hc.check_frame(changed)
    assert chk.frame_like and chk.valid and chk.existing == chk.expected


def test_frame_check_and_checksum_fix():
    good = bytes.fromhex("55 29 00 00 00 00 00 00 00 00 D7 FE")
    assert hc.check_frame(good).valid

    # 长帧构造与校验
    data = bytes(range(0x80, 0x80 + 45))
    long_frame = hc.build_long_frame(0x9A, 0x12, 0x03, data)
    assert len(long_frame) == 7 + len(data)
    assert long_frame[:5] == bytes([0x55, 0x9A, 0x12, 0x03, len(data)])
    assert long_frame[5:-2] == data
    chk = hc.check_frame(long_frame)
    assert chk.frame_like and chk.valid and "长帧" in chk.detail
    bad_long = bytearray(long_frame)
    bad_long[-2] ^= 0xFF
    bad_chk = hc.check_frame(bytes(bad_long))
    assert bad_chk.frame_like and not bad_chk.valid
    assert hc.fix_checksum(bytes(bad_long)) == long_frame
    wrong_len = bytearray(long_frame)
    wrong_len[4] = len(data) - 1
    assert not hc.check_frame(bytes(wrong_len)).frame_like
    with pytest.raises(ValueError):
        hc.build_long_frame(0x9A, 0x12, 0, b"")
    with pytest.raises(ValueError):
        hc.build_long_frame(0x9A, 0x12, 0, bytes(256))
    with pytest.raises(ValueError):
        hc.build_long_frame(0x9A, 0x12, 256, b"x")

    assert hc.chunk_long(b"", 255) == []
    assert hc.split_long_info(b"", 255) == (0, 0)
    assert hc.split_long_info(b"a" * 255, 255) == (1, 0)
    assert hc.split_long_info(b"a" * 300, 255) == (2, 45)
    assert [len(c) for c in hc.chunk_long(b"a" * 300, 255)] == [255, 45]
    with pytest.raises(ValueError):
        hc.chunk_long(bytes(255 * 255 + 1), 255)
    bad = bytes.fromhex("55 D7 07 01 00 00 00 00 00 00 27 FE")
    chk = hc.check_frame(bad)
    assert chk.frame_like and not chk.valid
    assert chk.existing == 0x27 and chk.expected == 0x21
    assert hc.fix_checksum(bad).hex(" ").upper() == "55 D7 07 01 00 00 00 00 00 00 21 FE"
    short = hc.check_frame(bytes.fromhex("55 29 00"))
    assert not short.frame_like and not short.valid
    with pytest.raises(ValueError):
        hc.fix_checksum(b"not a frame")
    with pytest.raises(ValueError):
        hc.build_frame(0x29, 0x00, b"\x00" * 8)
    with pytest.raises(ValueError):
        hc.build_frame(0x100, 0x00)


def test_parse_byte_text():
    assert hc.parse_byte_text("00") == 0
    assert hc.parse_byte_text("0a") == 10
    assert hc.parse_byte_text("FF") == 255
    assert hc.parse_byte_text("0x10") == 16
    with pytest.raises(ValueError):
        hc.parse_byte_text("")
    with pytest.raises(ValueError):
        hc.parse_byte_text("100")
    with pytest.raises(ValueError):
        hc.parse_byte_text("GG")


def test_template_catalog_complete_and_valid():
    assert {t.key for t in hc.TEMPLATES} == {"wifi_bt_signal", "csr_request_content", "custom_frame"}
    assert len(hc.TEMPLATES) == 3
    assert len(hc.TEMPLATE_BY_KEY) == 3
    for tpl in hc.TEMPLATES:
        frame = tpl.render()
        assert len(frame) == hc.FRAME_LEN
        assert frame[0] == hc.HEADER and frame[-1] == hc.TAIL
        assert hc.check_frame(frame).valid, f"{tpl.name}: {frame.hex(' ')}"
    tpl = hc.get_template("wifi_bt_signal")
    assert [f.name for f in tpl.fields] == ["v1", "v2"]
    with pytest.raises(ValueError):
        tpl.render({"v1": 256, "v2": 0})
    protocol = hc.template_protocol("wifi_bt_signal", {"v1": "0A", "v2": "FF"})
    assert protocol == {
        "protocol": "haier9603",
        "template": "wifi_bt_signal",
        "params": {"v1": 10, "v2": 255},
    }
    custom = hc.get_template("custom_frame")
    assert [f.name for f in custom.fields] == ["cmd", "sub", "d1", "d2", "d3", "d4", "d5", "d6", "d7"]
    frame = hc.render_template("custom_frame", {"cmd": "2E", "sub": "01", "d1": "01"})
    assert frame.hex(" ").upper() == "55 2E 01 01 00 00 00 00 00 00 D0 FE"
    assert hc.template_protocol("custom_frame", {"cmd": "2E", "sub": "01", "d1": "01"})["params"] == {
        "cmd": 0x2E,
        "sub": 0x01,
        "d1": 0x01,
        "d2": 0,
        "d3": 0,
        "d4": 0,
        "d5": 0,
        "d6": 0,
        "d7": 0,
    }
    with pytest.raises(ValueError):
        custom.render({"cmd": "100"})


def test_split_and_chunk_rules():
    assert hc.split_info(b"") == (0, 0)
    assert hc.split_info(b"123456") == (1, 0)
    assert hc.split_info(b"1234567") == (2, 1)
    assert hc.split_info(bytes(16)) == (3, 4)
    chunks = hc.chunk6(b"1234567")
    assert chunks == [b"123456", b"7\x00\x00\x00\x00\x00"]
    md5_chunks = hc.chunk6(bytes(range(16)))
    assert md5_chunks[-1] == bytes([12, 13, 14, 15, 0, 0])
    assert len(hc.chunk6(bytes(256 * 6))) == 256
    with pytest.raises(ValueError):
        hc.chunk6(bytes(257 * 6))


def test_generate_hdcp14_sequence():
    content = BIN12
    seq = hc.generate_key_sequence(content, "HDCP14", "test.bin")
    assert seq.kind.key == "HDCP14" and seq.kind.burn_type == 0x01
    assert seq.content == content
    assert seq.raw_size == len(content)
    assert seq.content_format == "binary"
    assert seq.md5_digest == hashlib.md5(content).digest()
    assert seq.md5_hex == hashlib.md5(content).hexdigest().upper()
    assert seq.content_segments == 1
    assert len(seq.frames) == 10
    assert [f.stage for f in seq.frames] == [
        "name信息", "name传输", "name传输",
        "内容信息", "内容",
        "MD5信息", "MD5", "MD5", "MD5",
        "MD5校验烧录",
    ]
    assert [f.name for f in seq.frames] == [
        "HDCP1.4 name信息",
        "HDCP1.4 name传输 0",
        "HDCP1.4 name传输 1",
        "HDCP1.4 内容信息",
        "HDCP1.4 内容 0",
        "HDCP1.4 MD5信息",
        "HDCP1.4 MD5 0",
        "HDCP1.4 MD5 1",
        "HDCP1.4 MD5 2",
        "HDCP1.4 MD5校验烧录",
    ]
    lines = [f.line for f in seq.frames if f.line is not None]
    assert lines == [0, 1, 0, 0, 1, 2]
    assert seq.frames[0].frame.hex(" ").upper() == "55 98 00 02 02 00 00 00 00 00 64 FE"
    assert seq.frames[1].frame[3] == 0 and seq.frames[1].frame[4:10] == b"test.b"
    assert seq.frames[3].frame.hex(" ").upper() == "55 98 01 01 0C 00 00 00 00 00 5A FE"
    content_frame = seq.frames[4]
    assert content_frame.frame[:5] == bytes.fromhex("55 98 03 00 0C")
    assert content_frame.frame[5:-2] == content
    assert len(content_frame.frame) == 19
    assert seq.frames[5].frame[3:5] == bytes([0x03, 0x04])
    assert seq.frames[-1].frame.hex(" ").upper() == "55 98 06 01 00 00 00 00 00 00 61 FE"
    for gf in seq.frames:
        assert hc.check_frame(gf.frame).valid
        assert gf.expect is not None
    assert seq.frames[0].expect["hex"]["pattern"] == hc.ACK_HEX
    assert seq.frames[-1].expect["hex"]["pattern"] == hc.VERIFY_TRUE_FRAME.hex(" ").upper()
    meta = {
        "protocol": "haier9603",
        "generator": "key_file",
        "key_type": "HDCP14",
        "key_label": "HDCP1.4",
        "source_name": "test.bin",
    }
    specs = seq.to_command_specs()
    assert len(specs) == len(seq.frames)
    assert specs[0].protocol == meta
    assert specs[0].payload_bytes() == seq.frames[0].frame
    commands = seq.to_yaml_commands()
    assert len(commands) == len(seq.frames)
    assert commands[0]["group"] == "海尔9603"
    assert commands[0]["name"] == "HDCP1.4 name信息"
    assert commands[0]["payload"] == seq.frames[0].frame.hex(" ").upper()
    assert commands[0]["protocol"] == meta
    parsed = CommandSpec.from_dict(commands[0])
    assert parsed.payload_bytes() == seq.frames[0].frame


def test_normalize_key_content_ascii_and_binary():
    mac = bytes.fromhex("A8 21 3A 00 53 C3")
    assert hc.normalize_key_content(b"A8:21:3A:00:53:C3\r\n", "MAC") == (mac, "ascii_hex")
    assert hc.normalize_key_content(b"A8-21-3A-00-53-C3", "MAC") == (mac, "ascii_hex")
    assert hc.normalize_key_content(b"A8213A0053C3", "MAC") == (mac, "ascii_hex")
    assert hc.normalize_key_content(b"0xA8 0x21 0x3A 0x00 0x53 0xC3", "MAC") == (mac, "ascii_hex")
    assert hc.normalize_key_content(b"01 02 03\n04,05;06-07_08:09", "HDCP14") == (
        bytes([1, 2, 3, 4, 5, 6, 7, 8, 9]),
        "ascii_hex",
    )
    assert hc.normalize_key_content(b"0xAB 0xCD", "NETFLIX") == (b"0xAB 0xCD", "raw")
    assert hc.normalize_key_content(b"A8:21:3A:00:53:C3", "NETFLIX") == (b"A8:21:3A:00:53:C3", "raw")
    assert hc.normalize_key_content(IDFILE_TEXT, "NETFLIX") == (IDFILE_TEXT, "raw")
    crlf_content = IDFILE_TEXT.rstrip(b"\r\n").replace(b"\n", b"\r\n")
    assert hc.normalize_key_content(crlf_content + b"\r\n", "NETFLIX") == (crlf_content + b"\r\n", "raw")
    with pytest.raises(ValueError):
        hc.normalize_key_content(b"", "NETFLIX")
    # 全部是 ASCII HEX 字符的文本按 HEX 转换
    assert hc.normalize_key_content(b"ABCDEF", "HDCP14") == (b"\xab\xcd\xef", "ascii_hex")
    # 非 ASCII 二进制原样返回
    raw = bytes([0x80, 0x01, 0x00, 0xFF])
    assert hc.normalize_key_content(raw, "HDCP14") == (raw, "binary")
    raw_mac = bytes.fromhex("A8 21 3A 00 53 C3")
    assert hc.normalize_key_content(raw_mac, "MAC") == (raw_mac, "binary")

    for bad in (b"", b"HELLO", b"abc", b"0x", b"   \r\n", b"01 0G", b"01 0"):
        with pytest.raises(ValueError):
            hc.normalize_key_content(bad, "HDCP14")
    with pytest.raises(ValueError):
        hc.normalize_key_content(b"ABCDEF", "MAC")  # 3 字节，MAC 必须 6 字节
    with pytest.raises(ValueError):
        hc.normalize_key_content(bytes([0x80, 0x01]), "MAC")


def test_parse_mac_content_variants():
    mac = bytes.fromhex("A8 21 3A 00 53 C3")
    assert hc.parse_mac_content(b"A8:21:3A:00:53:C3\r\n") == mac
    assert hc.parse_mac_content(b"A8-21-3A-00-53-C3") == mac
    assert hc.parse_mac_content(b"A8213A0053C3") == mac
    assert hc.parse_mac_content(b"0xA8 0x21 0x3A 0x00 0x53 0xC3") == mac
    assert hc.parse_mac_content(mac) == mac
    for bad in (b"", b"abc", b"ABCDEF", b"A8:21:3A:00:53", b"A8:21:3A:00:53:C3:00"):
        with pytest.raises(ValueError):
            hc.parse_mac_content(bad)


def test_generate_key_sequence_ascii_hex_content():
    seq = hc.generate_key_sequence(b"01 02 03\r\n", "HDCP14", "hex.txt")
    assert seq.content == b"\x01\x02\x03"
    assert seq.content_format == "ascii_hex"
    assert seq.raw_size == len(b"01 02 03\r\n")
    assert seq.md5_digest == hashlib.md5(b"\x01\x02\x03").digest()
    content_frame = [f for f in seq.frames if f.sub == 0x03][0]
    assert content_frame.frame.hex(" ").upper() == "55 98 03 00 03 01 02 03 5C FE"
    assert len(content_frame.frame) == 10
    netflix = hc.generate_key_sequence(b"A8:21:3A:00:53:C3", "NETFLIX", "x.txt")
    assert netflix.content == b"A8:21:3A:00:53:C3"
    assert netflix.content_format == "raw"
    assert netflix.md5_digest == hashlib.md5(b"A8:21:3A:00:53:C3").digest()


def test_generate_netflix_long_frame_raw_idfile():
    assert len(IDFILE_TEXT) == 123
    seq = hc.generate_key_sequence(IDFILE_TEXT, "NETFLIX", "idfile")
    assert seq.content == IDFILE_TEXT
    assert seq.content_format == "raw"
    assert seq.raw_size == 123
    assert seq.md5_hex == "0FC7057FF2E603B20C2339CA3467C711"
    assert seq.content_segments == 1
    assert len(seq.frames) == 7
    assert [f.sub for f in seq.frames] == [0x11, 0x12, 0x0E, 0x0F, 0x0F, 0x0F, 0x10]
    assert [f.stage for f in seq.frames] == [
        "内容信息", "内容",
        "MD5信息", "MD5", "MD5", "MD5",
        "MD5校验烧录",
    ]
    assert all("name" not in f.stage for f in seq.frames)
    info = seq.frames[0]
    assert info.name == "Netflix 内容信息"
    assert info.frame.hex(" ").upper() == "55 9A 11 01 7B 00 00 00 00 00 D9 FE"
    content = seq.frames[1]
    assert content.name == "Netflix 内容 0"
    assert content.line == 0
    assert len(content.frame) == 130
    assert content.frame[:5] == bytes.fromhex("55 9A 12 00 7B")
    assert content.frame[5:5 + 123] == IDFILE_TEXT
    chk = hc.check_frame(content.frame)
    assert chk.frame_like and chk.valid
    for f in seq.frames:
        if f.seq == 2:
            continue
        assert len(f.frame) == 12
        assert hc.check_frame(f.frame).valid
    md5_bytes = bytes.fromhex("0FC7057FF2E603B20C2339CA3467C711")
    assert seq.frames[3].frame[4:10] == md5_bytes[:6]
    assert seq.frames[4].frame[4:10] == md5_bytes[6:12]
    assert seq.frames[5].frame[4:8] == md5_bytes[12:16]
    assert seq.frames[2].frame[:5] == bytes.fromhex("55 9A 0E 03 04")
    assert seq.frames[-1].name == "Netflix MD5校验烧录"
    assert seq.frames[-1].frame.hex(" ").upper() == "55 9A 10 00 00 00 00 00 00 00 56 FE"
    assert seq.frames[0].expect["hex"]["pattern"] == hc.ACK_HEX
    assert seq.frames[-1].expect["hex"]["pattern"] == hc.VERIFY_PATTERN
    assert seq.to_command_specs()[0].protocol["key_type"] == "NETFLIX"


def test_combine_netflix_key_content_direct_concat():
    assert len(NEW_ESNID) == 52
    assert len(NEW_KPEPKH) == 240
    combined = hc.combine_netflix_key_content(NEW_ESNID, NEW_KPEPKH)
    assert combined == NEW_ESNID + b"\n" + NEW_KPEPKH
    assert len(combined) == 293
    assert combined[52] == 0x0A
    assert combined[53:57] == bytes([0x80, 0x0A, 0x2C, 0x7B])
    assert combined[-1] == 0x7B
    # KpeKph 内部字节原样保留；ESNID 后固定一个 LF
    assert hc.combine_netflix_key_content(b"A\n", b"B, C\r\n") == b"A\n\nB, C\r\n"
    with pytest.raises(ValueError):
        hc.combine_netflix_key_content(b"", NEW_KPEPKH)
    with pytest.raises(ValueError):
        hc.combine_netflix_key_content(NEW_ESNID, b"")
    with pytest.raises(ValueError):
        hc.combine_netflix_key_content("not-bytes", NEW_KPEPKH)  # type: ignore[arg-type]


def test_generate_netflix_9603lite_pair_content():
    combined = hc.combine_netflix_key_content(NEW_ESNID, NEW_KPEPKH)
    seq = hc.generate_key_sequence(combined, "NETFLIX", "idfile")
    assert seq.content == combined
    assert len(seq.content) == 293
    assert seq.content_segments == 2
    assert seq.md5_hex == hashlib.md5(combined).hexdigest().upper()
    assert len(seq.frames) == 8
    assert [f.sub for f in seq.frames] == [0x11, 0x12, 0x12, 0x0E, 0x0F, 0x0F, 0x0F, 0x10]
    info = seq.frames[0]
    assert info.name == "Netflix 内容信息"
    assert info.frame[:5] == bytes.fromhex("55 9A 11 02 26")
    assert info.frame[10] == 0x2D
    content_frames = [f for f in seq.frames if f.sub == 0x12]
    assert [len(f.frame) for f in content_frames] == [262, 45]
    assert [f.frame[3] for f in content_frames] == [0, 1]
    assert [f.frame[4] for f in content_frames] == [0xFF, 0x26]
    assert b"".join(f.frame[5:-2] for f in content_frames) == combined
    assert all(hc.check_frame(f.frame).valid for f in seq.frames)
    assert seq.frames[-1].frame.hex(" ").upper() == "55 9A 10 00 00 00 00 00 00 00 56 FE"


def test_netflix_long_frame_multiple_segments():
    content = bytes([0x80]) * 300
    seq = hc.generate_key_sequence(content, "NETFLIX")
    assert seq.content_format == "raw"
    assert seq.content_segments == 2
    assert [f.sub for f in seq.frames] == [0x11, 0x12, 0x12, 0x0E, 0x0F, 0x0F, 0x0F, 0x10]
    content_frames = [f for f in seq.frames if f.sub == 0x12]
    assert [len(f.frame) - 7 for f in content_frames] == [255, 45]
    assert [f.line for f in content_frames] == [0, 1]
    assert [f.frame[5:-2] for f in content_frames] == [content[:255], content[255:]]
    assert seq.frames[0].frame[3:5] == bytes([0x02, 0x2D])
    assert all(hc.check_frame(f.frame).valid for f in content_frames)
    seq_exact = hc.generate_key_sequence(bytes([0x80]) * 255, "NETFLIX")
    assert seq_exact.frames[0].frame[3:5] == bytes([0x01, 0x00])
    assert len(seq_exact.frames[1].frame) == 262


def test_generate_hdcp_ci_long_content_multi_segments():
    content = bytes(range(256)) + bytes(range(208))
    assert len(content) == 464
    for kind, label, burn_type in (
        ("HDCP14", "HDCP1.4", 0x01),
        ("HDCP22", "HDCP2.2", 0x02),
        ("CI14", "CI1.4", 0x03),
        ("CI20", "CI2.0", 0x04),
    ):
        seq = hc.generate_key_sequence(content, kind, "key.bin")
        assert seq.content_segments == 2
        content_frames = [f for f in seq.frames if f.sub == 0x03]
        assert [len(f.frame) - 7 for f in content_frames] == [255, 209]
        assert [f.frame[3] for f in content_frames] == [0, 1]
        assert b"".join(f.frame[5:-2] for f in content_frames) == content
        assert [f.name for f in content_frames] == [f"{label} 内容 0", f"{label} 内容 1"]
        info = [f for f in seq.frames if f.sub == 0x01][0]
        assert info.frame[3:5] == bytes([0x02, 0xD1])
        assert len([f for f in seq.frames if f.sub == 0x05]) == 3
        short_frames = [f for f in seq.frames if f.sub in (0x00, 0x02, 0x01, 0x04, 0x05, 0x06)]
        assert all(len(f.frame) == 12 for f in short_frames)
        assert seq.frames[-1].frame[:4] == bytes([0x55, 0x98, 0x06, burn_type])
        assert all(hc.check_frame(f.frame).valid for f in seq.frames)
    mac_seq = hc.generate_key_sequence(b"A8:21:3A:00:53:C3\r\n", "MAC", "mac.bin")
    mac_content = [f for f in mac_seq.frames if f.sub == 0x03]
    assert all(len(f.frame) == 12 for f in mac_content)
    assert mac_seq.frames[-1].frame[:4] == bytes([0x55, 0x97, 0x06, 0x00])


def test_generate_other_key_kinds_and_errors():
    seq = hc.generate_key_sequence(BIN12, "CI20", "ci.bin")
    assert seq.content == BIN12 and seq.content_format == "binary"
    ci_content = [f for f in seq.frames if f.sub == 0x03][0]
    assert ci_content.frame[:5] == bytes.fromhex("55 98 03 00 0C")
    assert ci_content.frame[5:-2] == BIN12
    assert seq.frames[-1].frame.hex(" ").upper() == "55 98 06 04 00 00 00 00 00 00 5E FE"
    mac_seq = hc.generate_key_sequence(b"A8:21:3A:00:53:C3\r\n", "MAC", "mac.bin", burn_type=0x07)
    assert mac_seq.content == bytes.fromhex("A8 21 3A 00 53 C3")
    assert mac_seq.content_format == "ascii_hex"
    assert mac_seq.raw_size == 19
    assert mac_seq.md5_hex == "A1017BA6E8A84F1D2DFEA90F0B1AF1A7"
    assert len(mac_seq.frames) == 10
    assert mac_seq.content_lines == 1
    content_frame = [f for f in mac_seq.frames if f.sub == 0x03][0]
    assert content_frame.frame.hex(" ").upper() == "55 97 03 00 A8 21 3A 00 53 C3 4D FE"
    assert mac_seq.frames[-1].frame.hex(" ").upper() == "55 97 06 07 00 00 00 00 00 00 5C FE"

    netflix = hc.generate_key_sequence(bytes([0x80, 0x81, 0x82, 0x83, 0x84]), "NETFLIX", "ignored.name")
    assert netflix.content_format == "raw"
    assert [f.sub for f in netflix.frames] == [0x11, 0x12, 0x0E, 0x0F, 0x0F, 0x0F, 0x10]
    assert all("name" not in f.stage for f in netflix.frames)
    assert netflix.frames[0].name == "Netflix 内容信息"
    assert netflix.frames[1].name == "Netflix 内容 0"
    assert netflix.frames[-1].name == "Netflix MD5校验烧录"
    assert netflix.frames[1].frame[:5] == bytes([0x55, 0x9A, 0x12, 0x00, 0x05])
    assert netflix.frames[-1].frame.hex(" ").upper() == "55 9A 10 00 00 00 00 00 00 00 56 FE"
    assert netflix.frames[0].expect["hex"]["pattern"] == hc.ACK_HEX
    assert netflix.frames[-1].expect["hex"]["pattern"] == hc.VERIFY_PATTERN
    assert netflix.to_command_specs()[0].protocol["key_type"] == "NETFLIX"

    with pytest.raises(ValueError):
        hc.generate_key_sequence(b"", "MAC", "x")
    with pytest.raises(ValueError):
        hc.generate_key_sequence(b"abc", "MAC", "x")
    with pytest.raises(ValueError):
        hc.generate_key_sequence(b"HELLO", "HDCP14", "x")
    with pytest.raises(ValueError):
        hc.generate_key_sequence(bytes.fromhex("A8 21 3A 00 53 C3"), "MAC", "")
    with pytest.raises(ValueError):
        hc.generate_key_sequence(b"abc", "UNKNOWN", "x")
    with pytest.raises(ValueError):
        hc.generate_key_sequence(bytes.fromhex("A8 21 3A 00 53 C3"), "MAC", "x", burn_type=256)
    with pytest.raises(ValueError):
        hc.generate_key_sequence(bytes(255 * 255 + 1), "HDCP14", "x")
    assert hc.generate_key_sequence(bytes(255 * 255), "HDCP14", "x").content_segments == 255
