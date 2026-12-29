from __future__ import annotations

"""载荷编解码：HEX 语法、转义、行尾、安全解码。"""

import re

LINE_ENDINGS: dict[str, bytes] = {
    "none": b"",
    "lf": b"\n",
    "cr": b"\r",
    "crlf": b"\r\n",
}

LINE_ENDING_LABELS = {"none": "无", "lf": "LF", "cr": "CR", "crlf": "CRLF"}

ENCODINGS = ["utf-8", "gbk", "latin-1", "ascii"]


def parse_hex(text: str) -> bytes:
    """解析宽松 HEX：忽略空格/逗号/连字符/0x 前缀。非法输入抛 ValueError。"""
    cleaned = re.sub(r"0[xX]", "", text or "")
    cleaned = re.sub(r"[\s,;\-_:]+", "", cleaned)
    if not cleaned:
        return b""
    if len(cleaned) % 2:
        raise ValueError(f"HEX 长度为奇数（{len(cleaned)} 个字符），每个字节需 2 个十六进制字符")
    bad = re.search(r"[^0-9a-fA-F]", cleaned)
    if bad:
        raise ValueError(f"HEX 含非法字符 {bad.group(0)!r}（位置 {bad.start() + 1}）")
    try:
        return bytes.fromhex(cleaned)
    except ValueError as exc:  # pragma: no cover
        raise ValueError(f"HEX 解析失败: {exc}") from exc


def format_hex(data: bytes, sep: str = " ", upper: bool = True) -> str:
    if not data:
        return ""
    h = data.hex(sep)
    return h.upper() if upper else h


def hex_dump_lines(data: bytes, width: int = 16, base: int = 0) -> list[str]:
    lines = []
    for i in range(0, len(data), width):
        chunk = data[i : i + width]
        hex_part = " ".join(f"{b:02X}" for b in chunk)
        hex_part = hex_part[: 8 * 3] + "  " + hex_part[8 * 3 :] if len(chunk) > 8 else hex_part
        ascii_part = "".join(chr(b) if 32 <= b < 127 else "." for b in chunk)
        lines.append(f"{base + i:08X}  {hex_part:<48}  {ascii_part}")
    return lines


def unescape(text: str) -> str:
    """处理 \\r \\n \\t \\0 \\\\ \\xNN（保留其它反斜杠组合原样）。"""
    out: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch != "\\" or i + 1 >= n:
            out.append(ch)
            i += 1
            continue
        nxt = text[i + 1]
        if nxt == "r":
            out.append("\r")
            i += 2
        elif nxt == "n":
            out.append("\n")
            i += 2
        elif nxt == "t":
            out.append("\t")
            i += 2
        elif nxt == "0":
            out.append("\x00")
            i += 2
        elif nxt == "\\":
            out.append("\\")
            i += 2
        elif nxt == "x" and i + 3 < n:
            try:
                out.append(chr(int(text[i + 2 : i + 4], 16)))
                i += 4
            except ValueError:
                out.append(ch)
                i += 1
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def escape_bytes(data: bytes) -> str:
    out = []
    for b in data:
        if b == 0x0D:
            out.append("\\r")
        elif b == 0x0A:
            out.append("\\n")
        elif b == 0x09:
            out.append("\\t")
        elif b == 0x00:
            out.append("\\0")
        elif b == 0x5C:
            out.append("\\\\")
        elif 32 <= b < 127:
            out.append(chr(b))
        else:
            out.append(f"\\x{b:02x}")
    return "".join(out)


def apply_line_ending(data: bytes, ending: str = "crlf") -> bytes:
    """附加行尾；若数据已以相同行尾结束则不重复叠加。"""
    suffix = LINE_ENDINGS.get(ending, b"\r\n")
    if not suffix:
        return data
    if data.endswith(suffix):
        return data
    return data + suffix


def add_line_ending_if_missing(text: str, ending: str) -> str:
    suffix = LINE_ENDINGS.get(ending, b"")
    if not suffix:
        return text
    # 文本中可能有 \r\n 字面转义，先解码检查
    raw = unescape(text).encode("utf-8", "replace")
    if raw.endswith(suffix):
        return text
    return text + suffix.decode("latin-1")


def decode(data: bytes, encoding: str = "utf-8") -> str:
    enc = encoding or "utf-8"
    try:
        return data.decode(enc)
    except (UnicodeDecodeError, LookupError):
        try:
            return data.decode(enc, errors="replace")
        except LookupError:
            return data.decode("utf-8", errors="replace")


def encode(text: str, encoding: str = "utf-8") -> bytes:
    try:
        return text.encode(encoding or "utf-8")
    except LookupError:
        return text.encode("utf-8")
    except UnicodeEncodeError:
        return text.encode(encoding, errors="replace")


def printable_text(data: bytes, encoding: str = "utf-8") -> str:
    """用于日志行显示：换行转义可见，其它非法字节显示为中点。"""
    text = decode(data, encoding)
    text = text.replace("\r\n", "\\r\\n").replace("\r", "\\r").replace("\n", "\\n").replace("\t", "\\t")
    return text.replace("\x00", "\\0")


def build_payload(
    payload_type: str,
    payload: str,
    encoding: str = "utf-8",
    line_ending: str = "none",
    checksum_algo: str | None = None,
    checksum_placement: str = "append",
    checksum_endian: str = "little",
) -> bytes:
    """由载荷生成最终发送字节（与引擎一致，供预览复用）。"""
    from . import checksum as cks

    if payload_type == "hex":
        data = parse_hex(payload)
    elif payload_type == "file":
        with open(payload, "rb") as fh:
            data = fh.read()
    else:
        text = unescape(payload)
        if text == "":
            data = b""
        else:
            data = encode(text, encoding)
            data = apply_line_ending(data, line_ending)
    if checksum_algo:
        data, _ = cks.apply(data, checksum_algo, checksum_placement, checksum_endian)
    return data
