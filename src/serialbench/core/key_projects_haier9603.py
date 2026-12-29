from __future__ import annotations

"""海尔 9603 Key 文件生成项目 Provider。"""

from pathlib import Path

from . import haier9603 as hc
from .key_projects import (
    KeyFrameCheck,
    KeyGeneration,
    KeyOptionSpec,
    KeyProject,
    KeyTypeSpec,
    LoadedKeySource,
    register_key_project,
)

STAGE_ORDER = {
    "name信息": 1,
    "name传输": 2,
    "内容信息": 3,
    "内容": 4,
    "MD5信息": 5,
    "MD5": 6,
    "MD5校验烧录": 7,
}

NAME_OPTION = KeyOptionSpec(
    key="name",
    label="名称（名称帧）",
    placeholder="默认取文件名",
    tooltip="名称帧内容，UTF-8 编码，按 6 字节/行传输",
    stretch=True,
    required=True,
)
BURN_OPTION = KeyOptionSpec(
    key="burn_type",
    label="烧录类型 value1",
    default="00",
    placeholder="00~FF",
    tooltip="单字节 HEX 值 00~FF（MAC 校验烧录帧 value1）",
    width=64,
)

HELP_TEXT = """海尔 9603 / 603C1 Key 烧录指令生成规则

1. 生成顺序
- MAC / HDCP / CI：name信息 → name传输 → 内容信息 → 内容 → MD5信息 → MD5 → MD5校验烧录
- Netflix 无 name 阶段：内容信息 → 内容 → MD5信息 → MD5 → MD5校验烧录

2. 帧格式与校验
- 短帧 12 字节：55 CMD SUB D1..D7 CS FE，每数据位 0~255，6 字节/行，line 从 0 开始
- 长帧：55 CMD SUB line len data[len] CS FE（单帧 1~255 字节，总长 7 + len）
- 全流程校验为累加取补：sum(55 与 FE 之间除 CS 外的字节) + CS ≡ 0 (mod 256)
- line 从 0 开始；MD5 为 16 字节原始摘要分 3 行；信息帧余数 0 表示整除

3. 各 Key 类型
- MAC：内容必须为 6 字节二进制；ASCII 文本会自动按 HEX 解析（如 A8:21:3A:00:53:C3）
- HDCP1.4 / HDCP2.2 / CI1.4 / CI2.0：内容使用 55 98 03 长帧（255 字节/段）；
  name/MD5/校验烧录仍为 12 字节短帧；校验烧录 value1 = 01/02/03/04 对应四种类型
- Netflix：始终按文件原始字节发送（含末尾换行，不做 ASCII HEX 转换）；内容使用 55 9A 12 长帧；
  支持旧单文件 idfile，或 9603lite 目录 ESNID + KpeKph（ESNID 后加单个 LF 0x0A，再原样拼接 KpeKph）

4. 文件内容识别（非 Netflix 类型）
- 文件全部为可打印 ASCII/空白时按 ASCII HEX 文本解析为字节；非 ASCII 时按原始字节发送
- ASCII 文本不是合法 HEX 时报错并阻止生成，指令库旧批次保持不变

5. 保存与导出
- 生成结果按项目分组自动保存到指令库；同一 Key 类型更换文件重新生成时整批替换该类型旧指令
- 仅生成并入库指令，不自动通过串口发送；可复制帧 HEX 或导出 YAML"""


class Haier9603KeyProject(KeyProject):
    id = "haier9603"
    label = "海尔9603"
    description = "海尔 9603 / 603C1 串口 Key 烧录协议"
    help_text = HELP_TEXT
    group = "海尔9603"
    generator = "key_file"
    directory_tooltip = "选择含 ESNID + KpeKph 的 9603lite Netflix Key 目录"
    directory_dialog_title = "选择 Key 目录（含 ESNID + KpeKph）"

    def __init__(self) -> None:
        self._kinds = {spec.key: spec for spec in hc.KEY_KINDS}
        self._type_specs = tuple(self._build_type_spec(spec) for spec in hc.KEY_KINDS)

    @staticmethod
    def _build_type_spec(kind: hc.KeyKind) -> KeyTypeSpec:
        options: list[KeyOptionSpec] = []
        if kind.has_name:
            options.append(NAME_OPTION)
        if kind.key == "MAC":
            options.append(BURN_OPTION)
        return KeyTypeSpec(key=kind.key, label=kind.label, options=tuple(options))

    def key_types(self) -> tuple[KeyTypeSpec, ...]:
        return self._type_specs

    def default_kind_key(self) -> str:
        return hc.KEY_KINDS[0].key

    def detect_kind(self, path: Path) -> str | None:
        if path.is_dir() or path.name.casefold() in ("esnid", "kpekph"):
            return "NETFLIX"
        return None

    @staticmethod
    def _find_child(directory: Path, name: str) -> Path | None:
        exact = directory / name
        if exact.is_file():
            return exact
        target = name.casefold()
        try:
            for child in directory.iterdir():
                if child.is_file() and child.name.casefold() == target:
                    return child
        except OSError:
            return None
        return None

    def _load_netflix_source(self, path: Path) -> LoadedKeySource:
        """读取 Netflix 单文件 idfile 或 9603lite 双文件 ESNID+KpeKph（ESNID + LF + KpeKph）。"""
        if path.is_dir():
            esnid = self._find_child(path, "ESNID")
            kpekph = self._find_child(path, "KpeKph")
            if esnid is not None and kpekph is not None:
                esnid_bytes = esnid.read_bytes()
                kpekph_bytes = kpekph.read_bytes()
                content = hc.combine_netflix_key_content(esnid_bytes, kpekph_bytes)
                return LoadedKeySource(content, {"pair_sizes": (len(esnid_bytes), len(kpekph_bytes))})
            idfile = self._find_child(path, "idfile")
            if idfile is not None:
                return LoadedKeySource(idfile.read_bytes())
            missing = []
            if esnid is None:
                missing.append("ESNID")
            if kpekph is None:
                missing.append("KpeKph")
            raise ValueError(f"目录缺少 Netflix Key 文件：{'、'.join(missing)}（或 idfile）")
        if path.name.casefold() in ("esnid", "kpekph"):
            esnid = self._find_child(path.parent, "ESNID")
            kpekph = self._find_child(path.parent, "KpeKph")
            if esnid is None:
                raise ValueError("同目录缺少 ESNID 文件")
            if kpekph is None:
                raise ValueError("同目录缺少 KpeKph 文件")
            esnid_bytes = esnid.read_bytes()
            kpekph_bytes = kpekph.read_bytes()
            content = hc.combine_netflix_key_content(esnid_bytes, kpekph_bytes)
            return LoadedKeySource(content, {"pair_sizes": (len(esnid_bytes), len(kpekph_bytes))})
        return LoadedKeySource(path.read_bytes())

    def load_source(self, path: Path, kind_key: str) -> LoadedKeySource:
        kind = self._kinds.get(kind_key)
        if kind is None:
            raise ValueError(f"未知的 Key 类型：{kind_key}")
        is_pair_input = path.is_dir() or path.name.casefold() in ("esnid", "kpekph")
        if is_pair_input and kind.family != "netflix":
            raise ValueError("ESNID/KpeKph（或目录）是 Netflix 双文件 Key，请将 Key 类型切换为 Netflix")
        if kind.family == "netflix":
            return self._load_netflix_source(path)
        return LoadedKeySource(path.read_bytes())

    def generate(self, source: LoadedKeySource, kind_key: str, options: dict[str, str]) -> KeyGeneration:
        kind = self._kinds.get(kind_key)
        if kind is None:
            raise ValueError(f"未知的 Key 类型：{kind_key}")
        name = str(options.get("name", "") or "").strip()
        burn_type: int | None = None
        if kind.key == "MAC":
            burn_text = str(options.get("burn_type", "") or "").strip() or "00"
            burn_type = hc.parse_byte_text(burn_text)
        seq = hc.generate_key_sequence(source.content, kind.key, name, burn_type)
        pair_sizes = source.meta.get("pair_sizes")
        summary = self._summary(seq, pair_sizes)
        specs = self._command_specs(seq)
        return KeyGeneration(
            project_id=self.id,
            kind_key=seq.kind.key,
            kind_label=seq.kind.label,
            frames=seq.frames,
            summary=summary,
            command_specs=specs,
            sequence=seq,
        )

    @staticmethod
    def _summary(seq: hc.KeySequence, pair_sizes: tuple[int, int] | None) -> str:
        if seq.kind.family == "netflix":
            if pair_sizes is not None:
                source_text = (
                    f"ESNID {pair_sizes[0]} B + KpeKph {pair_sizes[1]} B → 原文 {len(seq.content)} B（长帧）"
                )
            else:
                source_text = f"文件 {seq.raw_size} B → 原文 {len(seq.content)} B（长帧）"
            return (
                f"Key 类型：{seq.kind.label} · {source_text} · "
                f"内容 {seq.content_segments} 段（长帧） · MD5(16B)：{seq.md5_hex} · 共生成 {len(seq.frames)} 帧"
            )
        fmt_label = "ASCII HEX" if seq.content_format == "ascii_hex" else "二进制"
        long_note = "（长帧）" if seq.kind.long_content else ""
        return (
            f"Key 类型：{seq.kind.label} · 文件 {seq.raw_size} B → 内容 {len(seq.content)} B（{fmt_label}） · "
            f"内容 {seq.content_segments} 段{long_note} · MD5(16B)：{seq.md5_hex} · 共生成 {len(seq.frames)} 帧"
        )

    def _command_specs(self, seq: hc.KeySequence):
        specs = seq.to_command_specs(group=self.group)
        frames = seq.frames
        for idx, spec in enumerate(specs):
            proto = dict(spec.protocol or {})
            proto["project_id"] = self.id
            if idx < len(frames):
                gf = frames[idx]
                proto["stage"] = gf.stage
                proto["stage_order"] = STAGE_ORDER.get(gf.stage, 99)
                proto["stage_index"] = gf.line if gf.line is not None else -1
            spec.protocol = proto
        return specs

    def check_frame(self, frame: bytes) -> KeyFrameCheck:
        checked = hc.check_frame(frame)
        return KeyFrameCheck(valid=checked.valid, detail=checked.detail)

    def expect_label(self, expect: dict | None) -> str:
        if not expect:
            return "—"
        pattern = str((expect.get("hex") or {}).get("pattern", ""))
        if pattern.upper() == hc.ACK_HEX:
            return "ACK（55 B0…50 FE）"
        if pattern.upper() in (hc.VERIFY_PATTERN.upper(), hc.VERIFY_TRUE_FRAME.hex(" ").upper()):
            return "true / false"
        if not pattern:
            return "—"
        return pattern if len(pattern) <= 26 else pattern[:23] + "…"


register_key_project(Haier9603KeyProject())
