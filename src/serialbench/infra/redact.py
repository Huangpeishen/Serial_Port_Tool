from __future__ import annotations

"""诊断包与导出文本的脱敏处理。"""

import re

DEFAULT_PATTERN = r"(?i)(password|pwd|token)\s*=\s*(?:\"[^\"]*\"|'[^']*'|\S+)"


def redact_text(text: str, patterns: list[str] | tuple[str, ...] | None = None) -> str:
    """按正则列表脱敏敏感字段；无效正则跳过，保留原文本。"""
    out = text or ""
    if isinstance(patterns, str):
        patterns = [patterns]
    for pattern in patterns or [DEFAULT_PATTERN]:
        if not pattern:
            continue
        try:
            rx = re.compile(pattern)
        except re.error:
            continue

        def _replace(match: re.Match) -> str:
            if rx.groups >= 1 and match.group(1) is not None:
                return f"{match.group(1)} = \"***\""
            return "***"

        out = rx.sub(_replace, out)
    return out
