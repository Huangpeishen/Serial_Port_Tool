from __future__ import annotations

"""响应匹配器：包含、相等、正则、HEX、JSON、CRC、静默、字节数。"""

import json
import re
from dataclasses import dataclass, field

from . import checksum as cks
from .payload import decode, parse_hex

HEX_TOKEN_RE = re.compile(r"[0-9a-fA-F]{2}|\?\?|\*\*")


@dataclass
class MatchResult:
    matched: bool
    start: int = 0
    end: int = 0
    captures: dict[str, str] = field(default_factory=dict)
    detail: str = ""
    matched_text: str = ""

    @property
    def length(self) -> int:
        return max(0, self.end - self.start)


@dataclass
class ExpectSpec:
    """一个 expect 块的规范化描述。"""

    matchers: list["Matcher"] = field(default_factory=list)
    timeout_ms: int = 1000
    first_byte_ms: int | None = None
    consume: bool = True
    capture: dict[str, str | int] = field(default_factory=dict)
    on_fail: str = "fail"


def _byte_len(text: str, encoding: str) -> int:
    return len(text.encode(encoding or "utf-8", errors="replace"))


class Matcher:
    type = "base"

    def match(self, buf: bytes, encoding: str = "utf-8") -> MatchResult:
        raise NotImplementedError

    def validate(self) -> list[str]:
        return []

    @property
    def describe(self) -> str:
        return self.type

    # 静默匹配需要时间维度，由会话处理
    @property
    def is_silence(self) -> bool:
        return False


class ContainsMatcher(Matcher):
    type = "contains"

    def __init__(self, text: str, case_sensitive: bool = False, trim: bool = True) -> None:
        self.text = text
        self.case_sensitive = case_sensitive
        self.trim = trim

    @property
    def describe(self) -> str:
        return f"包含 {self.text!r}"

    def match(self, buf: bytes, encoding: str = "utf-8") -> MatchResult:
        text = decode(buf, encoding)
        needle = self.text
        hay = text
        if self.trim:
            hay = text.strip()
            needle = needle.strip()
        if not self.case_sensitive:
            hay = hay.lower()
            needle = needle.lower()
        idx = hay.find(needle)
        if idx < 0:
            return MatchResult(False, detail=f"未找到 {self.text!r}")
        return MatchResult(True, 0, len(buf), detail=f"命中 {self.text!r}", matched_text=self.text)


class EqualsMatcher(Matcher):
    type = "equals"

    def __init__(self, text: str, ignore_case: bool = False, strip: bool = True) -> None:
        self.text = text
        self.ignore_case = ignore_case
        self.strip = strip

    @property
    def describe(self) -> str:
        return f"等于 {self.text!r}"

    def match(self, buf: bytes, encoding: str = "utf-8") -> MatchResult:
        value = decode(buf, encoding)
        expected = self.text
        if self.strip:
            value = value.strip().strip("\r\n")
            expected = expected.strip().strip("\r\n")
        if self.ignore_case:
            ok = value.lower() == expected.lower()
        else:
            ok = value == expected
        return MatchResult(ok, 0, len(buf), detail=("响应与期望一致" if ok else f"期望 {expected!r}，实际 {value!r}"), matched_text=value)


class RegexMatcher(Matcher):
    type = "regex"

    def __init__(self, pattern: str, flags: str | int = 0, capture: dict[str, str | int] | None = None) -> None:
        if isinstance(flags, str):
            f = 0
            if "i" in flags:
                f |= re.IGNORECASE
            if "m" in flags:
                f |= re.MULTILINE
            if "s" in flags:
                f |= re.DOTALL
            flags = f
        self.pattern = pattern
        self.flags = flags
        self.capture = capture or {}
        try:
            self._rx = re.compile(pattern, flags)
        except re.error as exc:
            raise ValueError(f"正则表达式无效：{exc}") from exc

    @property
    def describe(self) -> str:
        return f"正则 {self.pattern}"

    def validate(self) -> list[str]:
        errors = []
        if not self.pattern:
            errors.append("regex 模式为空")
        if self.capture:
            names = set(self._rx.groupindex.keys())
            groups = self._rx.groups
            for var, ref in self.capture.items():
                if isinstance(ref, int):
                    if ref < 0 or ref > groups:
                        errors.append(f"捕获组 {ref} 不存在（正则共 {groups} 组）")
                elif ref not in names:
                    errors.append(f"命名捕获组 {ref!r} 不存在")
        return errors

    def match(self, buf: bytes, encoding: str = "utf-8") -> MatchResult:
        text = decode(buf, encoding)
        m = self._rx.search(text)
        end_chars = m.end() if m else 0
        if not m and not (self.flags & re.DOTALL):
            # 串口文本匹配默认按「单行」语义：逐行尝试 ^...$ 模式（先剥离行尾）
            pos = 0
            for line in text.splitlines(keepends=True):
                m = self._rx.search(line.rstrip("\r\n"))
                if m:
                    end_chars = pos + m.end()
                    break
                pos += len(line)
            if m is None:
                m = self._rx.search(text.rstrip("\r\n"))
                if m:
                    end_chars = m.end()
        if not m:
            return MatchResult(False, detail=f"正则未命中：{self.pattern}")
        captured: dict[str, str] = {}
        for var, ref in self.capture.items():
            try:
                value = m.group(ref)
            except (IndexError, re.error):
                return MatchResult(False, detail=f"捕获组 {ref!r} 不存在")
            captured[var] = value if value is not None else ""
        # 用匹配到的前缀估算字节位置（多字节编码下按实际编码长度）
        prefix = text[:end_chars]
        end = min(len(buf), _byte_len(prefix, encoding))
        return MatchResult(True, 0, end, captured, f"命中：{m.group(0)!r}", m.group(0))


class HexMatcher(Matcher):
    type = "hex"

    def __init__(self, pattern: str = "", mask: str = "", wildcard: bool = True) -> None:
        self.pattern = pattern or ""
        self.mask = mask or ""
        self._tokens: list[int | None | str] = []
        self._error = ""
        self._parse()

    def _parse(self) -> None:
        if self.mask:
            try:
                mask_bytes = parse_hex(self.mask)
                body = parse_hex(self.pattern)
            except ValueError as exc:
                self._error = str(exc)
                return
            if len(mask_bytes) != len(body):
                self._error = "mask 与 pattern 长度不一致"
                return
            tokens: list[int | None | str] = []
            for b, m in zip(body, mask_bytes):
                tokens.append(b if m == 0xFF else None)
            self._tokens = tokens
            return
        tokens: list[int | None | str] = []
        text = self.pattern.strip()
        if not text:
            self._error = "hex pattern 为空"
            return
        found = HEX_TOKEN_RE.findall(text)
        cleaned = HEX_TOKEN_RE.sub("", text)
        if cleaned.strip(" ,;:-_"):
            self._error = f"hex pattern 含非法字符 {cleaned.strip()!r}"
            return
        stars = 0
        for tok in found:
            if tok == "??":
                tokens.append(None)
            elif tok == "**":
                # 连续出现的 ** 等价于一个（文档示例使用 "** **" 表示尾部任意）
                if tokens and tokens[-1] == "**":
                    continue
                tokens.append("**")
                stars += 1
            else:
                tokens.append(int(tok, 16))
        if stars > 1:
            self._error = "通配符 '**' 只能出现一次（连续书写视为一个）"
        self._tokens = tokens

    @property
    def describe(self) -> str:
        return f"HEX {self.pattern or self.mask}"

    def validate(self) -> list[str]:
        return [self._error] if self._error else []

    def match(self, buf: bytes, encoding: str = "utf-8") -> MatchResult:
        if self._error:
            return MatchResult(False, detail=self._error)
        tokens = self._tokens
        if not tokens:
            return MatchResult(False, detail="空 HEX 模式")
        star_idx = tokens.index("**") if "**" in tokens else -1
        if star_idx < 0:
            size = len(tokens)
            for offset in range(0, max(0, len(buf) - size + 1)):
                if self._match_at(buf, offset, tokens, 0):
                    return MatchResult(True, offset, offset + size, detail="HEX 命中")
            return MatchResult(False, detail="HEX 模式未命中")
        prefix = tokens[:star_idx]
        suffix = tokens[star_idx + 1 :]
        # 前缀固定位置搜索
        for offset in range(0, max(0, len(buf) - len(prefix) + 1)):
            if not self._match_at(buf, offset, prefix, 0):
                continue
            body_start = offset + len(prefix)
            for tail in range(body_start, len(buf) - len(suffix) + 1):
                if self._match_at(buf, tail, suffix, 0):
                    return MatchResult(True, offset, tail + len(suffix), detail="HEX 命中（含通配）")
        return MatchResult(False, detail="HEX 模式未命中")

    @staticmethod
    def _match_at(buf: bytes, offset: int, tokens: list, _start: int) -> bool:
        if offset + len(tokens) > len(buf):
            return False
        for i, tok in enumerate(tokens):
            if tok is None or tok == "**":
                continue
            if buf[offset + i] != tok:
                return False
        return True


class JsonPathMatcher(Matcher):
    type = "json_path"

    def __init__(self, path: str, op: str = "==", value=None) -> None:
        self.path = path
        self.op = op
        self.value = value

    @property
    def describe(self) -> str:
        return f"JSON {self.path} {self.op} {self.value!r}"

    def match(self, buf: bytes, encoding: str = "utf-8") -> MatchResult:
        text = decode(buf, encoding).strip()
        try:
            obj = json.loads(text)
        except json.JSONDecodeError:
            # 尝试截取第一个 JSON 对象
            start = text.find("{")
            end = text.rfind("}")
            if start < 0 or end <= start:
                return MatchResult(False, detail="响应不是合法 JSON")
            try:
                obj = json.loads(text[start : end + 1])
            except json.JSONDecodeError:
                return MatchResult(False, detail="响应不是合法 JSON")
        found, val = resolve_json_path(obj, self.path)
        if self.op == "exists":
            return MatchResult(found, 0, len(buf), detail=("路径存在" if found else f"路径不存在: {self.path}"))
        if not found:
            return MatchResult(False, detail=f"路径不存在: {self.path}")
        ok = compare_values(val, self.op, self.value)
        return MatchResult(ok, 0, len(buf), detail=f"{self.path} = {val!r}（期望 {self.op} {self.value!r}）")


class CrcMatcher(Matcher):
    type = "crc"

    def __init__(self, algorithm: str = "crc16_modbus", frame: str = "last", endian: str = "little") -> None:
        self.algorithm = cks.parse_algorithm(algorithm)
        self.frame = frame
        self.endian = endian

    @property
    def describe(self) -> str:
        return f"CRC {self.algorithm}"

    def match(self, buf: bytes, encoding: str = "utf-8") -> MatchResult:
        data = buf
        if self.frame == "last":
            data = buf.rstrip(b"\r\n")
        ok = cks.verify(data, self.algorithm, self.endian)
        return MatchResult(ok, 0, len(buf), detail=("CRC 校验通过" if ok else f"CRC 校验失败（{self.algorithm}）"))


class ByteCountMatcher(Matcher):
    type = "byte_count"

    def __init__(self, op: str = ">=", value: int = 1) -> None:
        self.op = op
        self.value = int(value)

    @property
    def describe(self) -> str:
        return f"字节数 {self.op} {self.value}"

    def match(self, buf: bytes, encoding: str = "utf-8") -> MatchResult:
        n = len(buf)
        ok = compare_values(n, self.op, self.value)
        return MatchResult(ok, 0, n, detail=f"收到 {n} 字节（期望 {self.op} {self.value}）")


class SilenceMatcher(Matcher):
    type = "silence"

    def __init__(self, duration_ms: int = 200) -> None:
        self.duration_ms = int(duration_ms)

    @property
    def is_silence(self) -> bool:
        return True

    @property
    def describe(self) -> str:
        return f"静默 {self.duration_ms}ms"

    def match(self, buf: bytes, encoding: str = "utf-8") -> MatchResult:
        # 实际判定在会话中完成
        return MatchResult(True, 0, 0, detail=f"静默 {self.duration_ms}ms")


def resolve_json_path(obj, path: str):
    p = path.strip()
    if p.startswith("$"):
        p = p[1:]
    if p.startswith("."):
        p = p[1:]
    cur = obj
    if not p:
        return True, cur
    for part in p.split("."):
        if part == "":
            continue
        if isinstance(cur, dict):
            if part not in cur:
                return False, None
            cur = cur[part]
        elif isinstance(cur, list):
            try:
                cur = cur[int(part)]
            except (ValueError, IndexError):
                return False, None
        else:
            return False, None
    return True, cur


def compare_values(actual, op: str, expected) -> bool:
    if op == "exists":
        return actual is not None
    try:
        if isinstance(actual, (int, float)) and not isinstance(actual, bool):
            expected_num = float(expected)
            return {
                "==": actual == expected_num,
                "!=": actual != expected_num,
                ">": actual > expected_num,
                ">=": actual >= expected_num,
                "<": actual < expected_num,
                "<=": actual <= expected_num,
            }.get(op, False)
    except (TypeError, ValueError):
        pass
    if op == "==":
        return str(actual) == str(expected)
    if op == "!=":
        return str(actual) != str(expected)
    if op in (">", ">=", "<", "<="):
        try:
            a, b = float(actual), float(expected)
        except (TypeError, ValueError):
            return False
        return {">": a > b, ">=": a >= b, "<": a < b, "<=": a <= b}[op]
    return False


def build_matcher(spec: dict) -> Matcher:
    if not isinstance(spec, dict):
        raise ValueError(f"匹配器必须是对象，收到 {type(spec).__name__}")
    t = (spec.get("type") or "").lower()
    if not t:
        raise ValueError("匹配器缺少 type")
    if t == "contains":
        return ContainsMatcher(str(spec.get("text", "")), bool(spec.get("case_sensitive", False)), bool(spec.get("trim", True)))
    if t == "equals":
        return EqualsMatcher(str(spec.get("text", "")), bool(spec.get("ignore_case", False)), bool(spec.get("strip", True)))
    if t == "regex":
        return RegexMatcher(str(spec.get("pattern", "")), spec.get("flags", 0), spec.get("capture"))
    if t == "hex":
        return HexMatcher(str(spec.get("pattern", "")), str(spec.get("mask", "")))
    if t == "json_path":
        return JsonPathMatcher(str(spec.get("path", "")), str(spec.get("op", "==")), spec.get("value"))
    if t == "crc":
        return CrcMatcher(str(spec.get("algorithm", "crc16_modbus")), str(spec.get("frame", "last")), str(spec.get("endian", "little")))
    if t == "byte_count":
        return ByteCountMatcher(str(spec.get("op", ">=")), int(spec.get("value", 1)))
    if t == "silence":
        return SilenceMatcher(int(spec.get("duration_ms", 200)))
    raise ValueError(f"未知匹配器类型: {t}")


SHORTHAND_KEYS = {
    "contains": "contains",
    "equals": "equals",
    "regex": "regex",
    "hex": "hex",
    "json_path": "json_path",
    "crc": "crc",
    "silence": "silence",
    "byte_count": "byte_count",
}


_EXPECT_CONTROL_KEYS = {"timeout_ms", "first_byte_ms", "consume", "capture", "on_fail", "port"}


def _validate_expect_spec(spec: ExpectSpec) -> ExpectSpec:
    errors = [error for matcher in spec.matchers for error in matcher.validate()]
    if errors:
        raise ValueError("；".join(errors))
    return spec


def parse_expect(expect: dict | None, default_timeout: int = 1000) -> ExpectSpec:
    """把 YAML/GUI 的 expect 描述解析为 ExpectSpec（简写与完整写法等价）。"""
    if not expect:
        return ExpectSpec([], default_timeout)
    if not isinstance(expect, dict):
        raise ValueError("expect 必须是对象")
    timeout = int(expect.get("timeout_ms", default_timeout) or default_timeout)
    spec = ExpectSpec(
        timeout_ms=timeout,
        first_byte_ms=int(expect["first_byte_ms"]) if expect.get("first_byte_ms") else None,
        consume=bool(expect.get("consume", True)),
        capture=expect.get("capture") or {},
        on_fail=str(expect.get("on_fail", "fail")),
    )
    shorthand_keys = [key for key in SHORTHAND_KEYS if key in expect]
    has_matchers = "matchers" in expect
    has_type = "type" in expect
    unknown = set(expect) - _EXPECT_CONTROL_KEYS - set(SHORTHAND_KEYS) - {"matchers", "type"}
    if unknown and not has_type:
        raise ValueError(f"expect 含未知字段：{'、'.join(sorted(unknown))}")
    if has_matchers + has_type + (1 if shorthand_keys else 0) > 1 or len(shorthand_keys) > 1:
        raise ValueError("expect 不能同时使用 matchers、type 与简写匹配器")
    if has_matchers:
        raw_matchers = expect["matchers"]
        if not isinstance(raw_matchers, list):
            raise ValueError("expect.matchers 必须是数组")
        for m in raw_matchers:
            spec.matchers.append(build_matcher(m))
        if not spec.matchers:
            raise ValueError("expect.matchers 不能为空")
        if spec.capture:
            for m in spec.matchers:
                if isinstance(m, RegexMatcher) and not m.capture:
                    m.capture = dict(spec.capture)
        return _validate_expect_spec(spec)
    if has_type:
        spec.matchers.append(build_matcher(expect))
        return _validate_expect_spec(spec)
    if shorthand_keys:
        key = shorthand_keys[0]
        mtype = SHORTHAND_KEYS[key]
        value = expect[key]
        if isinstance(value, dict):
            d = dict(value)
            d.setdefault("type", mtype)
            if key == "regex" and "pattern" not in d:
                d["pattern"] = ""
            if key == "regex" and spec.capture and "capture" not in d:
                d["capture"] = spec.capture
            spec.matchers.append(build_matcher(d))
        else:
            if key == "contains":
                spec.matchers.append(ContainsMatcher(str(value)))
            elif key == "equals":
                spec.matchers.append(EqualsMatcher(str(value)))
            elif key == "regex":
                spec.matchers.append(RegexMatcher(str(value), 0, dict(spec.capture) or None))
            elif key == "hex":
                spec.matchers.append(HexMatcher(str(value)))
            elif key == "crc":
                spec.matchers.append(CrcMatcher(str(value)))
            elif key == "silence":
                spec.matchers.append(SilenceMatcher(int(value)))
            elif key == "byte_count":
                spec.matchers.append(ByteCountMatcher(">=", int(value)))
            elif key == "json_path":
                spec.matchers.append(JsonPathMatcher(str(value)))
        return _validate_expect_spec(spec)
    raise ValueError("expect 未配置匹配器")
