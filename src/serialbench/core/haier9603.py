from __future__ import annotations

"""海尔 9603（603C1）串口协议：定长帧构建、校验、模板与 Key 烧录指令生成。"""

from dataclasses import dataclass, field
import hashlib
import re

from .payload import parse_hex

HEADER = 0x55
TAIL = 0xFE
FRAME_LEN = 12
DATA_LEN = 7
LINE_DATA_LEN = 6
MAX_LINE_COUNT = 256  # line 为单字节，0..255

ACK_FRAME = bytes.fromhex("55 B0 00 00 00 00 00 00 00 00 50 FE")
VERIFY_TRUE_FRAME = bytes.fromhex("55 B2 01 01 00 00 00 00 00 00 4C FE")
VERIFY_FALSE_FRAME = bytes.fromhex("55 B2 01 00 00 00 00 00 00 00 4D FE")

ACK_HEX = "55 B0 00 00 00 00 00 00 00 00 50 FE"
VERIFY_PATTERN = "55 B2 01 01 00 00 00 00 00 00 4C FE"


def _hex_expect(pattern: str) -> dict:
    return {"hex": {"pattern": pattern}}


def parse_byte_text(text: str) -> int:
    """解析单字节参数：HEX（可带 0x 前缀），范围 00~FF。"""
    raw = (text or "").strip()
    if not raw:
        raise ValueError("参数不能为空")
    if raw.lower().startswith("0x"):
        raw = raw[2:]
    if not re.fullmatch(r"[0-9A-Fa-f]{1,2}", raw):
        raise ValueError("单字节参数应为 1~2 位 HEX（00~FF）")
    value = int(raw, 16)
    if value > 0xFF:
        raise ValueError("单字节参数不能超过 255（FF）")
    return value


def calc_checksum_bytes(body: bytes) -> int:
    """任意长度字节的累加取补校验：sum(body) + CS ≡ 0 (mod 256)。"""
    return (-sum(body)) & 0xFF


def calc_checksum(body9: bytes) -> int:
    """校验字节：byte1..byte9 累加和的 8 位补码。"""
    if len(body9) != 9:
        raise ValueError("9603 校验范围为 9 字节（CMD、SUB 与 7 字节数据）")
    return calc_checksum_bytes(body9)


def build_frame(cmd: int, sub: int, data7: bytes = b"") -> bytes:
    """构建 12 字节帧：55 CMD SUB D1..D7 CS FE。"""
    for label, value in (("CMD", cmd), ("SUB", sub)):
        if not 0 <= int(value) <= 0xFF:
            raise ValueError(f"{label} 超出单字节范围 0..255")
    if len(data7) > DATA_LEN:
        raise ValueError(f"数据区最多 {DATA_LEN} 字节，当前 {len(data7)} 字节")
    data = bytes(data7).ljust(DATA_LEN, b"\x00")
    body = bytes([int(cmd), int(sub)]) + data  # byte1..byte9
    cs = calc_checksum(body)
    return bytes([HEADER]) + body + bytes([cs, TAIL])


def build_info_frame(cmd: int, sub: int, value1: int, value2: int) -> bytes:
    return build_frame(cmd, sub, bytes([value1 & 0xFF, value2 & 0xFF]))


def build_line_frame(cmd: int, sub: int, line: int, values6: bytes) -> bytes:
    if len(values6) > LINE_DATA_LEN:
        raise ValueError(f"行数据最多 {LINE_DATA_LEN} 字节")
    if not 0 <= line <= 0xFF:
        raise ValueError("line 行号必须在 0..255")
    data7 = bytes([line]) + bytes(values6).ljust(LINE_DATA_LEN, b"\x00")
    return build_frame(cmd, sub, data7)


def build_long_frame(cmd: int, sub: int, line: int, data: bytes) -> bytes:
    """构建长帧：55 CMD SUB line len data[len] CS FE（len 最大 255，CS 累加取补）。"""
    for label, value in (("CMD", cmd), ("SUB", sub)):
        if not 0 <= int(value) <= 0xFF:
            raise ValueError(f"{label} 超出单字节范围 0..255")
    if not 0 <= line <= 0xFF:
        raise ValueError("line 行号必须在 0..255")
    payload = bytes(data)
    if not 1 <= len(payload) <= 255:
        raise ValueError(f"长帧数据长度必须在 1..255 字节，当前 {len(payload)} 字节")
    body = bytes([int(cmd), int(sub), line, len(payload)]) + payload  # CMD..data
    cs = calc_checksum_bytes(body)
    return bytes([HEADER]) + body + bytes([cs, TAIL])


@dataclass(frozen=True)
class FrameCheck:
    frame_like: bool
    valid: bool
    length: int
    existing: int | None = None
    expected: int | None = None
    detail: str = ""


def is_frame_like(data: bytes) -> bool:
    return len(data) == FRAME_LEN and data[0] == HEADER and data[-1] == TAIL


def is_long_frame_like(data: bytes) -> bool:
    return (
        len(data) >= 8
        and data[0] == HEADER
        and data[-1] == TAIL
        and data[4] >= 1
        and data[4] == len(data) - 7
    )


def check_frame(data: bytes) -> FrameCheck:
    if len(data) == FRAME_LEN and data[0] == HEADER and data[-1] == TAIL:
        expected = calc_checksum(data[1:10])
        existing = data[10]
        if expected == existing:
            return FrameCheck(True, True, len(data), existing, expected, f"校验 OK（CS={existing:02X}）")
        return FrameCheck(True, False, len(data), existing, expected, f"校验错误：当前 {existing:02X}，应为 {expected:02X}")
    if len(data) >= 8 and data[0] == HEADER and data[-1] == TAIL:
        if not is_long_frame_like(data):
            return FrameCheck(
                False,
                False,
                len(data),
                detail=f"长帧长度字段与帧长不匹配（len={data[4]}，实际数据应为 {len(data) - 7} 字节）",
            )
        expected = calc_checksum_bytes(data[1:-2])
        existing = data[-2]
        if expected == existing:
            return FrameCheck(True, True, len(data), existing, expected, f"长帧校验 OK（CS={existing:02X}）")
        return FrameCheck(True, False, len(data), existing, expected, f"校验错误：当前 {existing:02X}，应为 {expected:02X}")
    if len(data) != FRAME_LEN:
        return FrameCheck(False, False, len(data), detail=f"长度 {len(data)} 字节，应为 12 字节短帧或 8~262 字节长帧")
    return FrameCheck(False, False, len(data), detail="帧头应为 55，帧尾应为 FE")


def fix_checksum(data: bytes) -> bytes:
    fixed = bytearray(data)
    if len(data) == FRAME_LEN and data[0] == HEADER and data[-1] == TAIL:
        fixed[10] = calc_checksum(bytes(fixed[1:10]))
        return bytes(fixed)
    if is_long_frame_like(data):
        fixed[-2] = calc_checksum_bytes(bytes(fixed[1:-2]))
        return bytes(fixed)
    raise ValueError("不是合法的 9603 帧（需 55 开头、FE 结尾的 12 字节短帧或长帧）")


@dataclass(frozen=True)
class TemplateField:
    name: str
    label: str
    position: int
    default: int = 0
    max_value: int = 255


@dataclass(frozen=True)
class Hc9603Template:
    key: str
    module: str
    name: str
    cmd: int
    sub: int
    base_data: bytes = b"\x00" * DATA_LEN
    fields: tuple[TemplateField, ...] = ()
    expect: dict | None = None
    risk_level: str = "write"
    tags: str = "海尔9603"

    def render(self, params: dict[str, int | str] | None = None) -> bytes:
        params = params or {}
        data = bytearray(self.base_data.ljust(DATA_LEN, b"\x00"))
        cmd = self.cmd
        sub = self.sub
        for f in self.fields:
            raw = params.get(f.name, f.default)
            if isinstance(raw, str):
                value = parse_byte_text(raw)
            else:
                value = int(raw)
            if not 0 <= value <= min(255, f.max_value):
                raise ValueError(f"{f.label} 超出范围 0..{min(255, f.max_value)}")
            if f.position == -2:
                cmd = value
            elif f.position == -1:
                sub = value
            else:
                data[f.position] = value
        return build_frame(cmd, sub, bytes(data))


def _data_fields(count: int = DATA_LEN) -> tuple[TemplateField, ...]:
    return tuple(TemplateField(f"d{i}", f"D{i}", i - 1, 0) for i in range(1, count + 1))


TEMPLATES: tuple[Hc9603Template, ...] = (
    Hc9603Template(
        key="wifi_bt_signal",
        module="功能测试",
        name="WiFi/蓝牙信号检测",
        cmd=0xE1,
        sub=0x02,
        fields=(
            TemplateField("v1", "v1 WiFi 阈值（00~FF）", 0, 1),
            TemplateField("v2", "v2 蓝牙阈值（00~FF）", 1, 1),
        ),
        expect=_hex_expect("55 B2 02 ?? ?? 00 00 00 00 00 ?? FE"),
        risk_level="read",
    ),
    Hc9603Template(
        key="csr_request_content",
        module="从TV获取CSR KEY",
        name="请求CSR文件内容",
        cmd=0x96,
        sub=0x04,
        fields=(TemplateField("value1", "value1 数据段序号", 0, 0),),
        risk_level="read",
    ),
    Hc9603Template(
        key="custom_frame",
        module="自定义",
        name="自定义 9603 帧",
        cmd=0x00,
        sub=0x00,
        fields=(
            TemplateField("cmd", "CMD 功能码（00~FF）", -2, 0x00),
            TemplateField("sub", "SUB 子码（00~FF）", -1, 0x00),
            *_data_fields(DATA_LEN),
        ),
        risk_level="write",
    ),
)
TEMPLATE_BY_KEY: dict[str, Hc9603Template] = {t.key: t for t in TEMPLATES}


def get_template(key: str) -> Hc9603Template:
    try:
        return TEMPLATE_BY_KEY[key]
    except KeyError as exc:
        raise ValueError(f"未知的 9603 模板：{key}") from exc


def render_template(key: str, params: dict[str, int | str] | None = None) -> bytes:
    return get_template(key).render(params)


def template_protocol(key: str, params: dict[str, int | str] | None = None) -> dict:
    tpl = get_template(key)
    clean: dict[str, int] = {}
    params = params or {}
    for f in tpl.fields:
        raw = params.get(f.name, f.default)
        if isinstance(raw, str):
            clean[f.name] = parse_byte_text(raw)
        else:
            clean[f.name] = int(raw)
    return {"protocol": "haier9603", "template": tpl.key, "params": clean}


# -- Key 文件指令生成 --------------------------------------------------------


@dataclass(frozen=True)
class KeyKind:
    key: str
    label: str
    cmd: int
    family: str  # full | netflix
    burn_type: int = 0
    has_name: bool = True
    verify_sub: int = 0x06
    long_content: bool = False


KEY_KINDS: tuple[KeyKind, ...] = (
    KeyKind("MAC", "MAC", 0x97, "full", 0x00, True, 0x06, False),
    KeyKind("HDCP14", "HDCP1.4", 0x98, "full", 0x01, True, 0x06, True),
    KeyKind("HDCP22", "HDCP2.2", 0x98, "full", 0x02, True, 0x06, True),
    KeyKind("CI14", "CI1.4", 0x98, "full", 0x03, True, 0x06, True),
    KeyKind("CI20", "CI2.0", 0x98, "full", 0x04, True, 0x06, True),
    KeyKind("NETFLIX", "Netflix", 0x9A, "netflix", 0x00, False, 0x10),
)
KEY_KIND_BY_KEY: dict[str, KeyKind] = {k.key: k for k in KEY_KINDS}


@dataclass(frozen=True)
class GeneratedFrame:
    seq: int
    stage: str
    name: str
    frame: bytes
    cmd: int
    sub: int
    line: int | None = None
    expect: dict | None = None
    note: str = ""


@dataclass
class KeySequence:
    kind: KeyKind
    file_name: str
    content: bytes
    md5_digest: bytes
    frames: list[GeneratedFrame] = field(default_factory=list)
    raw_size: int = 0
    content_format: str = "binary"

    @property
    def md5_hex(self) -> str:
        return self.md5_digest.hex().upper()

    @property
    def content_lines(self) -> int:
        return (len(self.content) + LINE_DATA_LEN - 1) // LINE_DATA_LEN

    @property
    def content_segments(self) -> int:
        if self.kind.family == "netflix" or self.kind.long_content:
            return (len(self.content) + 254) // 255 if self.content else 0
        return self.content_lines

    def generation_protocol(self) -> dict:
        return {
            "protocol": "haier9603",
            "generator": "key_file",
            "key_type": self.kind.key,
            "key_label": self.kind.label,
            "source_name": self.file_name,
        }

    def to_command_specs(self, group: str = "海尔9603"):
        from .command import CommandSpec

        protocol = self.generation_protocol()
        out: list[CommandSpec] = []
        for gf in self.frames:
            out.append(
                CommandSpec(
                    name=gf.name,
                    group=group,
                    payload_type="hex",
                    payload=gf.frame.hex(" ").upper(),
                    encoding="utf-8",
                    line_ending="none",
                    expect=gf.expect,
                    timeout_ms=1000,
                    retries=0,
                    retry_delay_ms=100,
                    drain_before_send=False,
                    risk_level="write",
                    tags=f"海尔9603,Key烧录,{self.kind.label}",
                    checksum=None,
                    protocol=dict(protocol),
                )
            )
        return out

    def to_yaml_commands(self) -> list[dict]:
        return [spec.to_dict() for spec in self.to_command_specs()]


def chunk6(data: bytes) -> list[bytes]:
    if len(data) == 0:
        return []
    chunks = [data[i : i + LINE_DATA_LEN] for i in range(0, len(data), LINE_DATA_LEN)]
    if len(chunks) > MAX_LINE_COUNT:
        raise ValueError(f"内容共 {len(chunks)} 行，超过 line 单字节上限 {MAX_LINE_COUNT} 行（{MAX_LINE_COUNT * LINE_DATA_LEN} 字节）")
    return [c.ljust(LINE_DATA_LEN, b"\x00") for c in chunks]


def split_info(data: bytes) -> tuple[int, int]:
    """返回 (段数, 末段余字节)；长度整除 6 时余数为 0。"""
    if len(data) == 0:
        return 0, 0
    count = (len(data) + LINE_DATA_LEN - 1) // LINE_DATA_LEN
    return count, len(data) % LINE_DATA_LEN


def chunk_long(data: bytes, payload_size: int = 255) -> list[bytes]:
    """按 payload_size（默认 255）切分长帧内容，不补零。"""
    if not 1 <= payload_size <= 255:
        raise ValueError("长帧 payload 大小必须在 1..255 字节")
    if len(data) == 0:
        return []
    chunks = [data[i : i + payload_size] for i in range(0, len(data), payload_size)]
    if len(chunks) > 255:
        raise ValueError(
            f"内容共 {len(chunks)} 段，超过 line/value1 单字节上限 255 段（{255 * payload_size} 字节）"
        )
    return chunks


def split_long_info(data: bytes, payload_size: int = 255) -> tuple[int, int]:
    """返回 (长帧段数, 末段余字节)；长度整除 payload_size 时余数为 0。"""
    if len(data) == 0:
        return 0, 0
    count = (len(data) + payload_size - 1) // payload_size
    return count, len(data) % payload_size


def is_ascii_key_text(raw: bytes) -> bool:
    """全部字节为可打印 ASCII（0x20~0x7E）或制表/换行空白时视为 ASCII 文本。"""
    return all(0x20 <= b <= 0x7E or b in (0x09, 0x0A, 0x0D) for b in raw)


def normalize_key_content(raw: bytes, kind_key: str = "") -> tuple[bytes, str]:
    """统一 Key 文件内容：Netflix 始终按原始字节；其他 ASCII 文本按 HEX 解析，非 ASCII 原始字节。"""
    if not isinstance(raw, (bytes, bytearray)):
        raise ValueError("Key 内容必须是字节数据")
    raw = bytes(raw)
    if not raw:
        raise ValueError("Key 文件内容为空")
    if kind_key == "NETFLIX":
        return raw, "raw"
    if is_ascii_key_text(raw):
        try:
            content = parse_hex(raw.decode("ascii"))
        except (ValueError, UnicodeDecodeError) as exc:
            raise ValueError(f"ASCII Key 文件内容不是合法 HEX：{exc}") from exc
        if not content:
            raise ValueError("ASCII Key 文件内容不是合法 HEX：内容为空")
        content_format = "ascii_hex"
    else:
        content = raw
        content_format = "binary"
    if kind_key == "MAC" and len(content) != 6:
        raise ValueError(f"MAC 内容必须为 6 字节，当前为 {len(content)} 字节（示例：A8:21:3A:00:53:C3）")
    return content, content_format


def combine_netflix_key_content(esnid: bytes, kpekph: bytes) -> bytes:
    """9603lite Netflix 双文件 Key：ESNID 后加单个 LF，再原始拼接 KpeKph（KpeKph 字节不改）。"""
    if not isinstance(esnid, (bytes, bytearray)) or not isinstance(kpekph, (bytes, bytearray)):
        raise ValueError("ESNID 与 KpeKph 必须是字节数据")
    esnid_body = bytes(esnid)
    kpekph_body = bytes(kpekph)
    if not esnid_body:
        raise ValueError("ESNID 文件内容为空")
    if not kpekph_body:
        raise ValueError("KpeKph 文件内容为空")
    return esnid_body + b"\n" + kpekph_body


def parse_mac_content(raw: bytes) -> bytes:
    """解析 MAC 文件内容：支持 6 字节二进制或 ASCII HEX（如 A8:21:3A:00:53:C3）。"""
    content, _fmt = normalize_key_content(raw, "MAC")
    return content


def generate_key_sequence(content: bytes, kind: str, name: str = "", burn_type: int | None = None) -> KeySequence:
    if not isinstance(content, (bytes, bytearray)):
        raise ValueError("Key 内容必须是字节数据")
    raw = bytes(content)
    try:
        kind_spec = KEY_KIND_BY_KEY[kind]
    except KeyError as exc:
        raise ValueError(f"未知的 Key 类型：{kind}") from exc
    normalized, content_format = normalize_key_content(raw, kind_spec.key)
    content = normalized
    if not 0 <= (burn_type if burn_type is not None else kind_spec.burn_type) <= 0xFF:
        raise ValueError("烧录类型必须在 0..255")

    if kind_spec.has_name:
        name_bytes = (name or "").encode("utf-8")
        if not name_bytes:
            raise ValueError("Key 名称不能为空")
        name_chunks = chunk6(name_bytes)
    else:
        name_bytes = b""
        name_chunks = []

    md5_digest = hashlib.md5(content).digest()
    md5_chunks = chunk6(md5_digest)

    frames: list[GeneratedFrame] = []

    def add_frame(stage: str, sub: int, frame: bytes, expect: dict | None, line: int | None = None, note: str = "") -> None:
        title = f"{kind_spec.label} {stage}" + (f" {line}" if line is not None else "")
        frames.append(
            GeneratedFrame(
                seq=len(frames) + 1,
                stage=stage,
                name=title,
                frame=frame,
                cmd=kind_spec.cmd,
                sub=sub,
                line=line,
                expect=expect,
                note=note,
            )
        )

    def add(stage: str, sub: int, data7: bytes, expect: dict | None, line: int | None = None, note: str = "") -> None:
        add_frame(stage, sub, build_frame(kind_spec.cmd, sub, data7), expect, line=line, note=note)

    def add_stream(info_stage: str, line_stage: str, info_sub: int, line_sub: int, data: bytes, chunks: list[bytes]) -> None:
        count, remainder = split_info(data)
        add(info_stage, info_sub, bytes([count, remainder]), _hex_expect(ACK_HEX))
        for idx, chunk in enumerate(chunks):
            add(line_stage, line_sub, bytes([idx]) + chunk, _hex_expect(ACK_HEX), line=idx)

    verify_expect = _hex_expect(
        VERIFY_TRUE_FRAME.hex(" ").upper() if kind_spec.family == "full" else VERIFY_PATTERN
    )

    if kind_spec.family == "netflix":
        long_chunks = chunk_long(content, 255)
        count, remainder = split_long_info(content, 255)
        add("内容信息", 0x11, bytes([count, remainder]), _hex_expect(ACK_HEX))
        for idx, chunk in enumerate(long_chunks):
            add_frame(
                "内容",
                0x12,
                build_long_frame(kind_spec.cmd, 0x12, idx, chunk),
                _hex_expect(ACK_HEX),
                line=idx,
            )
        add_stream("MD5信息", "MD5", 0x0E, 0x0F, md5_digest, md5_chunks)
        add(
            "MD5校验烧录",
            0x10,
            bytes([0x00, 0x00]),
            _hex_expect(VERIFY_PATTERN),
            note="返回 true 为成功、false 为失败",
        )
    else:
        add_stream("name信息", "name传输", 0x00, 0x02, name_bytes, name_chunks)
        if kind_spec.long_content:
            long_chunks = chunk_long(content, 255)
            count, remainder = split_long_info(content, 255)
            add("内容信息", 0x01, bytes([count, remainder]), _hex_expect(ACK_HEX))
            for idx, chunk in enumerate(long_chunks):
                add_frame(
                    "内容",
                    0x03,
                    build_long_frame(kind_spec.cmd, 0x03, idx, chunk),
                    _hex_expect(ACK_HEX),
                    line=idx,
                )
        else:
            content_chunks = chunk6(content)
            add_stream("内容信息", "内容", 0x01, 0x03, content, content_chunks)
        add_stream("MD5信息", "MD5", 0x04, 0x05, md5_digest, md5_chunks)
        burn_value = kind_spec.burn_type if burn_type is None else int(burn_type)
        add(
            "MD5校验烧录",
            kind_spec.verify_sub,
            bytes([burn_value]),
            verify_expect,
            note="返回 true 为成功、false 为失败",
        )

    return KeySequence(
        kind=kind_spec,
        file_name=name,
        content=content,
        md5_digest=md5_digest,
        frames=frames,
        raw_size=len(raw),
        content_format=content_format,
    )
