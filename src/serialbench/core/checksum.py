from __future__ import annotations

"""校验和算法与附加规则。"""

import zlib

ALGORITHMS = {
    "sum8": "sum8",
    "xor8": "xor8",
    "crc8": "crc8",
    "crc16_modbus": "crc16_modbus",
    "crc16_ccitt_false": "crc16_ccitt_false",
    "crc32": "crc32",
}

LABELS = {
    "sum8": "SUM8",
    "xor8": "XOR8",
    "crc8": "CRC8",
    "crc16_modbus": "CRC16-Modbus",
    "crc16_ccitt_false": "CRC16-CCITT",
    "crc32": "CRC32",
}


def sum8(data: bytes) -> bytes:
    return bytes([sum(data) & 0xFF])


def xor8(data: bytes) -> bytes:
    v = 0
    for b in data:
        v ^= b
    return bytes([v])


def _crc8_table() -> tuple[int, ...]:
    table = []
    for i in range(256):
        crc = i
        for _ in range(8):
            crc = ((crc << 1) ^ 0x07) & 0xFF if crc & 0x80 else (crc << 1) & 0xFF
        table.append(crc)
    return tuple(table)


def _crc16_table(poly: int, reflected: bool) -> tuple[int, ...]:
    table = []
    for i in range(256):
        crc = i if reflected else i << 8
        for _ in range(8):
            if reflected:
                crc = (crc >> 1) ^ poly if crc & 1 else crc >> 1
            else:
                crc = ((crc << 1) ^ poly) & 0xFFFF if crc & 0x8000 else (crc << 1) & 0xFFFF
        table.append(crc & 0xFFFF)
    return tuple(table)


_CRC8_TABLE = _crc8_table()
_CRC16_MODBUS_TABLE = _crc16_table(0xA001, True)
_CRC16_CCITT_TABLE = _crc16_table(0x1021, False)


def crc8(data: bytes) -> bytes:
    """CRC-8/ATM（poly 0x07，init 0x00）。"""
    crc = 0x00
    table = _CRC8_TABLE
    for b in data:
        crc = table[crc ^ b]
    return bytes([crc])


def crc16_modbus(data: bytes) -> bytes:
    crc = 0xFFFF
    table = _CRC16_MODBUS_TABLE
    for b in data:
        crc = (crc >> 8) ^ table[(crc ^ b) & 0xFF]
    return bytes([crc & 0xFF, (crc >> 8) & 0xFF])


def crc16_ccitt_false(data: bytes) -> bytes:
    crc = 0xFFFF
    table = _CRC16_CCITT_TABLE
    for b in data:
        crc = ((crc << 8) & 0xFFFF) ^ table[((crc >> 8) ^ b) & 0xFF]
    return bytes([(crc >> 8) & 0xFF, crc & 0xFF])


def crc32(data: bytes) -> bytes:
    v = zlib.crc32(data) & 0xFFFFFFFF
    return v.to_bytes(4, "little")


CALCULATORS = {
    "sum8": sum8,
    "xor8": xor8,
    "crc8": crc8,
    "crc16_modbus": crc16_modbus,
    "crc16_ccitt_false": crc16_ccitt_false,
    "crc32": crc32,
}


def compute(data: bytes, algorithm: str = "crc16_modbus") -> bytes:
    algo = parse_algorithm(algorithm)
    fn = CALCULATORS.get(algo)
    if not fn:
        raise ValueError(f"未知校验和算法: {algorithm}")
    return fn(data)


def apply(
    data: bytes,
    algorithm: str = "crc16_modbus",
    placement: str = "append",
    endian: str = "little",
) -> tuple[bytes, bytes]:
    """返回 (最终字节, 校验和字节)。"""
    algo = parse_algorithm(algorithm)
    value = compute(data, algo)
    value = _swap(value, algo, endian)
    if placement == "prepend":
        return value + data, value
    return data + value, value


def _swap(value: bytes, algorithm: str, endian: str) -> bytes:
    if algorithm in ("sum8", "xor8") or len(value) == 1:
        return value
    if endian == "big":
        return value[::-1]
    return value


_WIDTHS = {"sum8": 1, "xor8": 1, "crc8": 1, "crc32": 4}


def verify(frame: bytes, algorithm: str = "crc16_modbus", endian: str = "little") -> bool:
    """校验整帧（校验和位于末尾）。"""
    algo = parse_algorithm(algorithm)
    size = _WIDTHS.get(algo, 2)
    if len(frame) < size + 1:
        return False
    body, tail = frame[:-size], frame[-size:]
    expected = _swap(compute(body, algo), algo, endian)
    return expected == tail


def parse_algorithm(name: str) -> str:
    n = str(name or "").lower()
    aliases = {
        "modbus": "crc16_modbus",
        "crc16-modbus": "crc16_modbus",
        "crc16": "crc16_ccitt_false",
        "ccitt": "crc16_ccitt_false",
        "crc16-ccitt": "crc16_ccitt_false",
    }
    n = aliases.get(n, n)
    if n not in CALCULATORS:
        raise ValueError(f"未知校验和算法: {name}")
    return n
