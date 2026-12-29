"""轻量 VT100/ANSI 终端屏幕模型（无 Qt 依赖）。

用于 SerialBench 的终端视图：将设备原始 RX 字节流解码并应用到字符网格，
支持 CR/LF/BS/Tab、光标移动、擦除、SGR 颜色、滚动区域、备用屏幕与回滚历史。
"""

from __future__ import annotations

import codecs
import unicodedata
from collections import deque
from dataclasses import dataclass, replace
from typing import Any


@dataclass(frozen=True, slots=True)
class Attr:
    fg: Any = None  # None 默认；0..255 调色板；tuple(r,g,b) 真彩色
    bg: Any = None
    bold: bool = False
    dim: bool = False
    underline: bool = False
    reverse: bool = False


DEFAULT_ATTR = Attr()
BLANK = (" ", DEFAULT_ATTR)
Cell = tuple[str, Attr]
MAX_CSI_PARAMS = 4096

# DEC Special Graphics (ESC ( 0) 0x60..0x7E
_DEC_GRAPHICS = {
    "`": "◆",
    "a": "▒",
    "b": "␉",
    "c": "␌",
    "d": "␍",
    "e": "␊",
    "f": "°",
    "g": "±",
    "h": "␤",
    "i": "␋",
    "j": "┘",
    "k": "┐",
    "l": "┌",
    "m": "└",
    "n": "┼",
    "o": "⎺",
    "p": "⎻",
    "q": "─",
    "r": "⎼",
    "s": "⎽",
    "t": "├",
    "u": "┤",
    "v": "┴",
    "w": "┬",
    "x": "│",
    "y": "≤",
    "z": "≥",
    "{": "π",
    "|": "≠",
    "}": "£",
    "~": "·",
}


def char_width(ch: str) -> int:
    if not ch:
        return 0
    if unicodedata.combining(ch):
        return 0
    cat = unicodedata.category(ch)
    if cat in ("Mn", "Me", "Cf"):
        return 0
    if unicodedata.east_asian_width(ch) in ("W", "F"):
        return 2
    return 1


class TerminalEmulator:
    """可增量 feed 的 VT100/ANSI 终端网格。"""

    def __init__(
        self,
        cols: int = 80,
        rows: int = 24,
        scrollback_lines: int = 5000,
        encoding: str = "utf-8",
    ) -> None:
        self.cols = max(1, int(cols))
        self.rows = max(1, int(rows))
        self.scrollback_lines = max(0, int(scrollback_lines))
        self.encoding = encoding or "utf-8"
        self._decoder = self._make_decoder(self.encoding)
        self.revision = 0
        self.bell_count = 0
        self._grid: list[list[Cell]] = []
        self._main_state: tuple | None = None
        self._alt_active = False
        self._scrollback: deque[list[Cell]] = deque(maxlen=self.scrollback_lines)
        self.scrollback_dropped = 0
        self._row = 0
        self._col = 0
        self._attr = DEFAULT_ATTR
        self._saved_cursor: tuple | None = None
        self._scroll_top = 0
        self._scroll_bottom = self.rows - 1
        self._wrap_pending = False
        self.auto_wrap = True
        self.insert_mode = False
        self.application_cursor_keys = False
        self.cursor_visible = True
        self._charset = "B"
        self._state = "normal"
        self._csi_buf = ""
        self._charset_target = ""
        self._reset_content()

    # -- 基础属性 -----------------------------------------------------------
    @staticmethod
    def _make_decoder(encoding: str):
        try:
            return codecs.getincrementaldecoder(encoding or "utf-8")(errors="replace")
        except LookupError:
            return codecs.getincrementaldecoder("utf-8")(errors="replace")

    @property
    def cursor(self) -> tuple[int, int]:
        return self._row, self._col

    @property
    def cursor_attr(self) -> Attr:
        return self._attr

    @property
    def alt_active(self) -> bool:
        return self._alt_active

    @property
    def scrollback_len(self) -> int:
        return len(self._scrollback)

    @property
    def scrollback_enabled(self) -> bool:
        return not self._alt_active and self.scrollback_lines > 0

    @property
    def history_len(self) -> int:
        return 0 if self._alt_active else len(self._scrollback)

    @property
    def display_line_count(self) -> int:
        return self.history_len + self.rows

    def _touch(self) -> None:
        self.revision += 1

    def _blank_row(self) -> list[Cell]:
        return [BLANK] * self.cols

    def _reset_content(self) -> None:
        self._grid = [self._blank_row() for _ in range(self.rows)]
        self._main_state = None
        self._alt_active = False
        self._scrollback.clear()
        self.scrollback_dropped = 0
        self._row = 0
        self._col = 0
        self._attr = DEFAULT_ATTR
        self._saved_cursor = None
        self._scroll_top = 0
        self._scroll_bottom = self.rows - 1
        self._wrap_pending = False
        self.auto_wrap = True
        self.insert_mode = False
        self.application_cursor_keys = False
        self.cursor_visible = True
        self._charset = "B"
        self._state = "normal"
        self._csi_buf = ""
        self._charset_target = ""

    def reset(self) -> None:
        """RIS / 重置终端状态。"""
        self._reset_content()
        self._decoder = self._make_decoder(self.encoding)
        self._touch()

    clear = reset

    def set_encoding(self, encoding: str) -> None:
        self.encoding = encoding or "utf-8"
        self._decoder = self._make_decoder(self.encoding)
        self._touch()

    def resize(self, cols: int, rows: int) -> None:
        cols = max(1, int(cols))
        rows = max(1, int(rows))
        if cols == self.cols and rows == self.rows:
            return

        def adjust(grid: list[list[Cell]], new_rows: int) -> list[list[Cell]]:
            out: list[list[Cell]] = []
            for line in grid[:new_rows]:
                if cols < len(line):
                    line = line[:cols]
                elif cols > len(line):
                    line = line + [BLANK] * (cols - len(line))
                self._repair_row(line)
                out.append(line)
            while len(out) < new_rows:
                out.append([BLANK] * cols)
            return out

        self._grid = adjust(self._grid, rows)
        if self._alt_active and self._main_state is not None:
            main_grid, mr, mc, mwrap, mtop, mbot, msaved, mattr, mcharset = self._main_state
            main_grid = adjust(main_grid, rows)
            mr = min(mr, rows - 1)
            mc = min(mc, cols - 1)
            mtop = min(mtop, rows - 1)
            mbot = min(max(mbot, mtop), rows - 1)
            self._main_state = (main_grid, mr, mc, mwrap, mtop, mbot, msaved, mattr, mcharset)
        elif self._main_state is not None:
            main_grid, mr, mc, mwrap, mtop, mbot, msaved, mattr, mcharset = self._main_state
            main_grid = adjust(main_grid, rows)
            mr = min(mr, rows - 1)
            mc = min(mc, cols - 1)
            mtop = min(mtop, rows - 1)
            mbot = min(max(mbot, mtop), rows - 1)
            self._main_state = (main_grid, mr, mc, mwrap, mtop, mbot, msaved, mattr, mcharset)
        self.cols = cols
        self.rows = rows
        self._row = min(self._row, rows - 1)
        self._col = min(self._col, cols - 1)
        self._scroll_top = min(self._scroll_top, rows - 1)
        self._scroll_bottom = min(max(self._scroll_bottom, self._scroll_top), rows - 1)
        if self._scroll_bottom - self._scroll_top < 1:
            self._scroll_top = 0
            self._scroll_bottom = rows - 1
        self._wrap_pending = False
        self._touch()

    # -- 行/宽字符辅助 -------------------------------------------------------
    @staticmethod
    def _is_wide_cell(cell: Cell) -> bool:
        ch = cell[0]
        return bool(ch) and char_width(ch) == 2

    def _repair_row(self, line: list[Cell]) -> None:
        cols = len(line)
        for i in range(cols):
            ch, attr = line[i]
            if ch == "":
                if i == 0 or not self._is_wide_cell(line[i - 1]):
                    line[i] = (" ", attr)
            elif self._is_wide_cell((ch, attr)):
                if i + 1 >= cols or line[i + 1][0] != "":
                    line[i] = (" ", attr)

    def _clear_wide_at(self, line: list[Cell], col: int) -> None:
        cols = len(line)
        if not (0 <= col < cols):
            return
        ch, attr = line[col]
        if ch == "":
            if col > 0 and self._is_wide_cell(line[col - 1]):
                line[col - 1] = (" ", line[col - 1][1])
            line[col] = (" ", attr)
        elif self._is_wide_cell((ch, attr)):
            line[col] = (" ", attr)
            if col + 1 < cols and line[col + 1][0] == "":
                line[col + 1] = (" ", attr)

    def _erase_attr(self) -> Attr:
        return Attr(bg=self._attr.bg)

    # -- 回滚/滚动 -----------------------------------------------------------
    def _scroll_up(self, n: int, top: int, bottom: int) -> None:
        height = bottom - top + 1
        if n <= 0 or height <= 0:
            return
        n = min(n, height)
        if top == 0 and not self._alt_active and self.scrollback_lines > 0:
            for _ in range(n):
                if len(self._scrollback) >= self.scrollback_lines:
                    self.scrollback_dropped += 1
                self._scrollback.append(self._grid.pop(0))
                self._grid.insert(bottom, self._blank_row())
        else:
            for _ in range(n):
                del self._grid[top]
                self._grid.insert(bottom, self._blank_row())

    def _scroll_down(self, n: int, top: int, bottom: int) -> None:
        if n <= 0:
            return
        height = bottom - top + 1
        for _ in range(min(n, height)):
            self._grid.insert(top, self._blank_row())
            del self._grid[bottom + 1]
        if self._row >= top:
            self._row = min(self.rows - 1, self._row)

    def _linefeed(self) -> None:
        bottom = self._scroll_bottom if self._scroll_top <= self._row <= self._scroll_bottom else self.rows - 1
        if self._row >= bottom:
            top = self._scroll_top if self._scroll_top <= self._row <= self._scroll_bottom else 0
            self._scroll_up(1, top, bottom)
        else:
            self._row += 1

    def _reverse_index(self) -> None:
        top = self._scroll_top if self._scroll_top <= self._row <= self._scroll_bottom else 0
        if self._row <= top:
            bottom = self._scroll_bottom if top == self._scroll_top else self.rows - 1
            self._scroll_down(1, top, bottom)
        else:
            self._row -= 1

    # -- 输出 ---------------------------------------------------------------
    def _write(self, ch: str, width: int) -> None:
        row = self._grid[self._row]
        if self.insert_mode and width > 0:
            for _ in range(width):
                row.insert(self._col, BLANK)
                row.pop()
            self._repair_row(row)
        self._clear_wide_at(row, self._col)
        if width == 2:
            if self._col + 1 < self.cols:
                self._clear_wide_at(row, self._col + 1)
                row[self._col] = (ch, self._attr)
                row[self._col + 1] = ("", self._attr)
            else:
                row[self._col] = (" ", self._attr)
                return
        else:
            row[self._col] = (ch, self._attr)
        if self.insert_mode:
            self._repair_row(row)

    def _put_char(self, ch: str) -> None:
        if not ch:
            return
        width = char_width(ch)
        if width == 0:
            # 组合字符：附加到左侧可见单元格
            line = self._grid[self._row]
            idx = self._col if self._wrap_pending else self._col - 1
            if idx >= self.cols:
                idx = self.cols - 1
            while idx >= 0 and line[idx][0] == "":
                idx -= 1
            if idx >= 0:
                base, attr = line[idx]
                line[idx] = (base + ch, attr)
                self._touch()
            return
        if self._wrap_pending and self.auto_wrap:
            self._col = 0
            self._linefeed()
            self._wrap_pending = False
        if width == 2:
            if self.cols == 1:
                width = 1
            elif self._col >= self.cols - 1:
                if self.auto_wrap:
                    self._col = 0
                    self._linefeed()
                    self._wrap_pending = False
                else:
                    self._col = self.cols - 2
        self._write(ch, width)
        if width == 2:
            if self._col + 2 >= self.cols:
                self._col = self.cols - 1
                self._wrap_pending = self.auto_wrap
            else:
                self._col += 2
        else:
            if self._col >= self.cols - 1:
                self._col = self.cols - 1
                self._wrap_pending = self.auto_wrap
            else:
                self._col += 1
        self._touch()

    # -- 流式解析 -----------------------------------------------------------
    def feed(self, data: bytes) -> None:
        if not data:
            return
        text = self._decoder.decode(data)
        if not text:
            return
        for ch in text:
            code = ord(ch)
            if self._state == "normal":
                if code == 0x1B:
                    self._state = "esc"
                elif code == 0x0D:
                    self._col = 0
                    self._wrap_pending = False
                elif code in (0x0A, 0x0B, 0x0C):
                    self._linefeed()
                    self._wrap_pending = False
                elif code == 0x08:
                    if self._col > 0:
                        self._col -= 1
                    self._wrap_pending = False
                elif code == 0x09:
                    self._col = min(self.cols - 1, (self._col // 8 + 1) * 8)
                    self._wrap_pending = False
                elif code == 0x07:
                    self.bell_count += 1
                elif code == 0x7F or code < 0x20:
                    continue
                else:
                    if self._charset == "0" and "`" <= ch <= "~":
                        ch = _DEC_GRAPHICS.get(ch, ch)
                    self._put_char(ch)
            elif self._state == "esc":
                self._state = "normal"
                if ch == "[":
                    self._state = "csi"
                    self._csi_buf = ""
                elif ch == "]":
                    self._state = "osc"
                elif ch in ("P", "_", "^", "X"):
                    self._state = "string"
                elif ch in ("(", ")", "*", "+"):
                    self._state = "charset"
                    self._charset_target = ch
                elif ch == "7":
                    self._save_cursor()
                elif ch == "8":
                    self._restore_cursor()
                elif ch == "D":
                    self._linefeed()
                    self._wrap_pending = False
                elif ch == "E":
                    self._col = 0
                    self._linefeed()
                    self._wrap_pending = False
                elif ch == "M":
                    self._reverse_index()
                    self._wrap_pending = False
                elif ch == "c":
                    self.reset()
                elif ch == "H":
                    # HTS：记录制表位（使用默认 8 列制表位，忽略自定义）
                    pass
                elif ch == "\\":
                    pass
                # 其余 ESC 单字符指令（=、> 等）忽略
            elif self._state == "csi":
                if code == 0x1B:
                    self._csi_buf = ""
                    self._state = "esc"
                elif code in (0x18, 0x1A):  # CAN / SUB：中止异常序列
                    self._csi_buf = ""
                    self._state = "normal"
                elif 0x20 <= code <= 0x3F:
                    if len(self._csi_buf) < MAX_CSI_PARAMS:
                        self._csi_buf += ch
                    else:
                        self._csi_buf = ""
                        self._state = "csi_ignore"
                elif 0x40 <= code <= 0x7E:
                    self._state = "normal"
                    body = self._csi_buf
                    self._csi_buf = ""
                    self._handle_csi(body, ch)
                elif code < 0x20:
                    # 其他控制字符中止当前 CSI，不把不完整参数当成有效指令
                    self._csi_buf = ""
                    self._state = "normal"
                # 其余 DEL 等忽略
            elif self._state == "csi_ignore":
                if code == 0x1B:
                    self._state = "esc"
                elif code in (0x18, 0x1A) or 0x40 <= code <= 0x7E:
                    self._state = "normal"
            elif self._state == "charset":
                self._state = "normal"
                if ch in ("0", "B"):
                    if self._charset_target == "(":
                        self._charset = ch
            elif self._state in ("osc", "string"):
                if ch == "\x07" and self._state == "osc":
                    self._state = "normal"
                elif ch == "\x1b":
                    self._state = "osc_esc" if self._state == "osc" else "string_esc"
            elif self._state in ("osc_esc", "string_esc"):
                if ch == "\\":
                    self._state = "normal"
                elif ch == "\x1b":
                    pass
                else:
                    self._state = "osc" if self._state == "osc_esc" else "string"
        self._touch()

    # -- CSI 处理 -----------------------------------------------------------
    def _handle_csi(self, body: str, final: str) -> None:
        if final == "\x00":
            return
        private = ""
        if body[:1] in ("?", "<", "=", ">"):
            private = body[0]
            body = body[1:]
        raw = body.split(";") if body else []

        def arg(index: int, default: int) -> int:
            if index >= len(raw) or raw[index] == "":
                return default
            try:
                return int(raw[index].split(":")[0])
            except ValueError:
                return default

        if final == "m":
            vals = []
            if body == "":
                vals = [0]
            else:
                for part in body.split(";"):
                    try:
                        vals.append(int(part.split(":")[0]) if part else 0)
                    except ValueError:
                        vals.append(0)
            self._apply_sgr(vals)
            return

        if private == "?":
            if final in ("h", "l"):
                for i in range(len(raw)):
                    mode = arg(i, 0)
                    self._set_private_mode(mode, final == "h")
            return

        if final == "A":  # CUU
            n = arg(0, 1)
            top = self._scroll_top if self._scroll_top <= self._row <= self._scroll_bottom else 0
            self._row = max(top, self._row - max(1, n))
            self._wrap_pending = False
        elif final == "B":  # CUD
            n = arg(0, 1)
            bottom = self._scroll_bottom if self._scroll_top <= self._row <= self._scroll_bottom else self.rows - 1
            self._row = min(bottom, self._row + max(1, n))
            self._wrap_pending = False
        elif final == "C":  # CUF
            self._col = min(self.cols - 1, self._col + max(1, arg(0, 1)))
            self._wrap_pending = False
        elif final == "D":  # CUB
            self._col = max(0, self._col - max(1, arg(0, 1)))
            self._wrap_pending = False
        elif final == "E":  # CNL
            self._row = min(self.rows - 1, self._row + max(1, arg(0, 1)))
            self._col = 0
            self._wrap_pending = False
        elif final == "F":  # CPL
            self._row = max(0, self._row - max(1, arg(0, 1)))
            self._col = 0
            self._wrap_pending = False
        elif final == "G":  # CHA
            self._col = max(0, min(self.cols - 1, arg(0, 1) - 1))
            self._wrap_pending = False
        elif final == "d":  # VPA
            self._row = max(0, min(self.rows - 1, arg(0, 1) - 1))
            self._wrap_pending = False
        elif final in ("H", "f"):  # CUP/HVP
            self._row = max(0, min(self.rows - 1, arg(0, 1) - 1))
            self._col = max(0, min(self.cols - 1, arg(1, 1) - 1))
            self._wrap_pending = False
        elif final == "J":  # ED
            self._erase_display(arg(0, 0))
        elif final == "K":  # EL
            self._erase_line(arg(0, 0))
        elif final == "X":  # ECH
            self._erase_chars(max(1, arg(0, 1)))
        elif final == "P":  # DCH
            self._delete_chars(max(1, arg(0, 1)))
        elif final == "@":  # ICH
            self._insert_chars(max(1, arg(0, 1)))
        elif final == "L":  # IL
            self._insert_lines(max(1, arg(0, 1)))
        elif final == "M":  # DL
            self._delete_lines(max(1, arg(0, 1)))
        elif final == "S":  # SU
            top = self._scroll_top
            bottom = self._scroll_bottom
            self._scroll_up(max(1, arg(0, 1)), top, bottom)
        elif final == "T":  # SD
            self._scroll_down(max(1, arg(0, 1)), self._scroll_top, self._scroll_bottom)
        elif final == "r":  # DECSTBM
            top = max(1, arg(0, 1)) - 1
            bottom = min(self.rows, arg(1, self.rows)) - 1
            if bottom - top < 1:
                top, bottom = 0, self.rows - 1
            self._scroll_top = top
            self._scroll_bottom = bottom
            self._row = 0
            self._col = 0
            self._wrap_pending = False
        elif final == "s":  # SCOSC
            self._save_cursor()
        elif final == "u":  # SCORC
            self._restore_cursor()
        elif final in ("h", "l"):
            if final == "h" and arg(0, 0) == 4:
                self.insert_mode = True
            elif final == "l" and arg(0, 0) == 4:
                self.insert_mode = False
        elif final == "g":  # TBC（忽略自定义制表位）
            pass
        elif final == "n":  # DSR 不自动回复
            pass
        elif final == "c":  # DA 不自动回复
            pass
        else:
            return
        self._touch()

    def _apply_sgr(self, vals: list[int]) -> None:
        attr = self._attr
        i = 0
        while i < len(vals):
            code = vals[i]
            if code == 0:
                attr = DEFAULT_ATTR
            elif code == 1:
                attr = replace(attr, bold=True)
            elif code == 2:
                attr = replace(attr, dim=True)
            elif code == 4:
                attr = replace(attr, underline=True)
            elif code == 7:
                attr = replace(attr, reverse=True)
            elif code == 22:
                attr = replace(attr, bold=False, dim=False)
            elif code == 24:
                attr = replace(attr, underline=False)
            elif code == 27:
                attr = replace(attr, reverse=False)
            elif 30 <= code <= 37:
                attr = replace(attr, fg=code - 30)
            elif code == 39:
                attr = replace(attr, fg=None)
            elif 40 <= code <= 47:
                attr = replace(attr, bg=code - 40)
            elif code == 49:
                attr = replace(attr, bg=None)
            elif 90 <= code <= 97:
                attr = replace(attr, fg=8 + code - 90)
            elif 100 <= code <= 107:
                attr = replace(attr, bg=8 + code - 100)
            elif code in (38, 48):
                is_fg = code == 38
                if i + 2 < len(vals) and vals[i + 1] == 5:
                    idx = max(0, min(255, vals[i + 2]))
                    attr = replace(attr, **({"fg": idx} if is_fg else {"bg": idx}))
                    i += 2
                elif i + 4 < len(vals) and vals[i + 1] == 2:
                    rgb = (
                        max(0, min(255, vals[i + 2])),
                        max(0, min(255, vals[i + 3])),
                        max(0, min(255, vals[i + 4])),
                    )
                    attr = replace(attr, **({"fg": rgb} if is_fg else {"bg": rgb}))
                    i += 4
                else:
                    i = len(vals)
                    break
            i += 1
        self._attr = attr

    def _set_private_mode(self, mode: int, enabled: bool) -> None:
        if mode == 1:
            self.application_cursor_keys = enabled
        elif mode == 4:
            self.insert_mode = enabled
        elif mode == 7:
            self.auto_wrap = enabled
        elif mode == 25:
            self.cursor_visible = enabled
        elif mode in (47, 1047, 1049):
            if enabled:
                self._enter_alt(clear=(mode == 1049 or mode == 47))
            else:
                self._leave_alt()

    # -- 擦除/编辑 -----------------------------------------------------------
    def _erase_display(self, mode: int) -> None:
        erase = Attr(bg=self._attr.bg)
        if mode == 0:
            self._erase_line(0)
            for r in range(self._row + 1, self.rows):
                self._grid[r] = [(" ", erase)] * self.cols
        elif mode == 1:
            for r in range(0, self._row):
                self._grid[r] = [(" ", erase)] * self.cols
            self._erase_line(1)
        elif mode == 2:
            self._grid = [[(" ", erase)] * self.cols for _ in range(self.rows)]
        elif mode == 3:
            self._grid = [[(" ", erase)] * self.cols for _ in range(self.rows)]
            self._scrollback.clear()
            self.scrollback_dropped = 0

    def _erase_line(self, mode: int) -> None:
        erase = Attr(bg=self._attr.bg)
        line = self._grid[self._row]
        if mode == 0:
            line[self._col :] = [(" ", erase)] * (self.cols - self._col)
        elif mode == 1:
            line[: self._col + 1] = [(" ", erase)] * (self._col + 1)
        elif mode == 2:
            line[:] = [(" ", erase)] * self.cols
        self._repair_row(line)

    def _erase_chars(self, n: int) -> None:
        line = self._grid[self._row]
        end = min(self.cols, self._col + n)
        erase = Attr(bg=self._attr.bg)
        line[self._col : end] = [(" ", erase)] * (end - self._col)
        self._repair_row(line)

    def _delete_chars(self, n: int) -> None:
        line = self._grid[self._row]
        n = min(n, self.cols - self._col)
        if n <= 0:
            return
        del line[self._col : self._col + n]
        line.extend([BLANK] * n)
        self._repair_row(line)

    def _insert_chars(self, n: int) -> None:
        line = self._grid[self._row]
        n = min(n, self.cols - self._col)
        if n <= 0:
            return
        for _ in range(n):
            line.insert(self._col, BLANK)
        del line[self.cols :]
        self._repair_row(line)

    def _insert_lines(self, n: int) -> None:
        if not (self._scroll_top <= self._row <= self._scroll_bottom):
            return
        n = min(n, self._scroll_bottom - self._row + 1)
        for _ in range(n):
            self._grid.insert(self._row, self._blank_row())
            del self._grid[self._scroll_bottom + 1]

    def _delete_lines(self, n: int) -> None:
        if not (self._scroll_top <= self._row <= self._scroll_bottom):
            return
        n = min(n, self._scroll_bottom - self._row + 1)
        for _ in range(n):
            del self._grid[self._row]
            self._grid.insert(self._scroll_bottom, self._blank_row())

    # -- 光标保存/恢复、备用屏幕 ---------------------------------------------
    def _save_cursor(self) -> None:
        self._saved_cursor = (self._row, self._col, self._attr, self._charset)

    def _restore_cursor(self) -> None:
        if self._saved_cursor is None:
            return
        row, col, attr, charset = self._saved_cursor
        self._row = min(row, self.rows - 1)
        self._col = min(col, self.cols - 1)
        self._attr = attr
        self._charset = charset
        self._wrap_pending = False

    def _enter_alt(self, clear: bool = True) -> None:
        if self._alt_active:
            if clear:
                self._grid = [self._blank_row() for _ in range(self.rows)]
                self._row = 0
                self._col = 0
                self._wrap_pending = False
            return
        self._main_state = (
            self._grid,
            self._row,
            self._col,
            self._wrap_pending,
            self._scroll_top,
            self._scroll_bottom,
            self._saved_cursor,
            self._attr,
            self._charset,
        )
        self._alt_active = True
        self._grid = [self._blank_row() for _ in range(self.rows)]
        self._row = 0
        self._col = 0
        self._wrap_pending = False
        self._scroll_top = 0
        self._scroll_bottom = self.rows - 1
        self._saved_cursor = None

    def _leave_alt(self) -> None:
        if not self._alt_active or self._main_state is None:
            return
        (
            self._grid,
            self._row,
            self._col,
            self._wrap_pending,
            self._scroll_top,
            self._scroll_bottom,
            self._saved_cursor,
            self._attr,
            self._charset,
        ) = self._main_state
        self._alt_active = False
        self._main_state = None

    # -- 对外快照/读取 -------------------------------------------------------
    def display_lines(self) -> list[list[Cell]]:
        """渲染用行列表：主屏幕含回滚历史，备用屏幕仅当前屏。"""
        if self._alt_active:
            return self._grid
        if not self._scrollback:
            return self._grid
        return list(self._scrollback) + self._grid

    def text_lines(self) -> list[str]:
        out: list[str] = []
        for line in self.display_lines():
            chars = [ch for ch, _attr in line[: self.cols] if ch != ""]
            out.append("".join(chars).rstrip())
        return out

    def cursor_abs(self) -> tuple[int, int]:
        """返回 (绝对行号, 列)，主屏幕含回滚历史。"""
        base = 0 if self._alt_active else len(self._scrollback)
        return base + self._row, self._col

    def selection_text(
        self,
        start_line: int,
        start_col: int,
        end_line: int,
        end_col: int,
    ) -> str:
        lines = self.display_lines()
        if not lines:
            return ""
        if (start_line, start_col) > (end_line, end_col):
            start_line, start_col, end_line, end_col = end_line, end_col, start_line, start_col
        start_line = max(0, min(len(lines) - 1, start_line))
        end_line = max(0, min(len(lines) - 1, end_line))
        out: list[str] = []
        for line_idx in range(start_line, end_line + 1):
            line = lines[line_idx]
            cols = len(line)
            c1 = max(0, min(cols, start_col if line_idx == start_line else 0))
            c2 = max(0, min(cols, end_col if line_idx == end_line else cols))
            if c2 < c1:
                c1, c2 = c2, c1
            text = "".join(ch for ch, _attr in line[c1:c2] if ch != "")
            out.append(text.rstrip())
        result = "\n".join(out)
        return result
