"""VT100/ANSI 终端视图控件：固定字符网格渲染、回滚、选择复制与键盘输入。"""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QGuiApplication, QPainter
from PySide6.QtWidgets import QScrollBar, QWidget

from ..core.terminal_emulator import Attr, BLANK, Cell, TerminalEmulator, char_width
from . import theme
from .terminal_keys import TerminalKeyController

PADDING = 6.0


class TerminalScreenWidget(QWidget):
    """按 VT100 网格绘制 TerminalEmulator 的终端屏幕。"""

    text_typed = Signal(str)
    alt_text_typed = Signal(str)
    bytes_typed = Signal(bytes)
    control_typed = Signal(int)
    special_pressed = Signal(int)
    special_released = Signal(int)
    focus_lost = Signal()
    enter_pressed = Signal()
    follow_changed = Signal(bool)
    new_lines = Signal(int)

    def __init__(self, emulator: TerminalEmulator, parent=None) -> None:
        super().__init__(parent)
        self.emulator = emulator
        self.setFocusPolicy(Qt.StrongFocus)
        self.setAttribute(Qt.WA_InputMethodEnabled, True)
        self.setAttribute(Qt.WA_OpaquePaintEvent, True)
        self.setMinimumSize(240, 120)
        self._keys = TerminalKeyController(self)
        self._keys.text_typed.connect(self.text_typed.emit)
        self._keys.alt_text_typed.connect(self.alt_text_typed.emit)
        self._keys.bytes_typed.connect(self.bytes_typed.emit)
        self._keys.control_typed.connect(self.control_typed.emit)
        self._keys.special_pressed.connect(self.special_pressed.emit)
        self._keys.special_released.connect(self.special_released.emit)
        self._keys.enter_pressed.connect(self.enter_pressed.emit)
        self._keys.copy_requested.connect(self.copy_selection)

        self._vbar = QScrollBar(Qt.Vertical, self)
        self._vbar.setSingleStep(1)
        self._vbar.valueChanged.connect(self._on_scroll_value)

        self._font_size = 13
        self._font = theme.mono_font(self._font_size)
        self._font_bold = QFont(self._font)
        self._font_bold.setBold(True)
        self._set_metrics()
        self._colors = theme.terminal_colors()
        self._auto_follow = True
        self._top_logical: int | None = None
        self._sel_anchor: tuple[int, int] | None = None
        self._sel_end: tuple[int, int] | None = None
        self._selecting = False
        self._last_alt = emulator.alt_active
        self._layout_scrollbar()
        self._sync_scrollbar()
        self._recalc_grid()

    # -- 字体/尺寸/滚动 -----------------------------------------------------
    def _set_metrics(self) -> None:
        fm = QFontMetricsF(self._font)
        self._cell_w = max(4.0, fm.horizontalAdvance("M"))
        self._cell_h = max(10.0, fm.height() + 1.0)
        self._ascent = fm.ascent()
        self._fm = fm

    def set_font_size(self, size: int) -> None:
        size = max(9, int(size or 13))
        if size == self._font_size:
            return
        self._font_size = size
        self._font = theme.mono_font(size)
        self._font_bold = QFont(self._font)
        self._font_bold.setBold(True)
        self._set_metrics()
        self._recalc_grid()

    def refresh_theme(self) -> None:
        self._colors = theme.terminal_colors()
        self.update()

    def _layout_scrollbar(self) -> None:
        bar_w = max(8, self._vbar.sizeHint().width())
        self._bar_w = bar_w
        self._vbar.setGeometry(self.width() - bar_w, 0, bar_w, self.height())

    def _view_width(self) -> int:
        return max(1, self.width() - getattr(self, "_bar_w", 0))

    def _recalc_grid(self) -> None:
        cols = max(1, int((self._view_width() - 2 * PADDING) / self._cell_w))
        rows = max(1, int((self.height() - 2 * PADDING) / self._cell_h))
        self.emulator.resize(cols, rows)
        self._sync_scrollbar()
        self.update()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._layout_scrollbar()
        self._recalc_grid()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._recalc_grid()

    def _history_len(self) -> int:
        return self.emulator.history_len

    def _sync_scrollbar(self) -> None:
        history = self._history_len()
        self._vbar.blockSignals(True)
        self._vbar.setRange(0, history)
        self._vbar.setPageStep(max(1, self.emulator.rows))
        if self._auto_follow:
            self._vbar.setValue(history)
        else:
            value = self._vbar.value()
            if self._top_logical is not None:
                value = self._top_logical - self.emulator.scrollback_dropped
            value = max(0, min(history, value))
            self._vbar.setValue(value)
        self._vbar.blockSignals(False)

    def _on_scroll_value(self, value: int) -> None:
        history = self._history_len()
        if value >= history:
            self._auto_follow = True
            self._top_logical = None
        else:
            self._auto_follow = False
            self._top_logical = value + self.emulator.scrollback_dropped
        self.update()
        self.follow_changed.emit(self._auto_follow)

    @property
    def is_following(self) -> bool:
        return self._auto_follow

    def scroll_to_bottom(self) -> None:
        history = self._history_len()
        self._auto_follow = True
        self._top_logical = None
        self._vbar.blockSignals(True)
        self._vbar.setValue(history)
        self._vbar.blockSignals(False)
        self.update()
        self.follow_changed.emit(True)

    def wheelEvent(self, event) -> None:
        delta = event.angleDelta().y()
        if not delta:
            super().wheelEvent(event)
            return
        lines = int(delta / 120) * 3
        self._vbar.setValue(self._vbar.value() - lines)
        event.accept()

    def reset_view(self) -> None:
        """清屏/重置后同步滚动条与选择状态。"""
        self._auto_follow = True
        self._top_logical = None
        self._sel_anchor = None
        self._sel_end = None
        self._selecting = False
        self._keys.application_cursor_keys = self.emulator.application_cursor_keys
        self._last_alt = self.emulator.alt_active
        self._sync_scrollbar()
        self.update()
        self.follow_changed.emit(True)

    # -- 数据输入 -----------------------------------------------------------
    def feed(self, data: bytes) -> None:
        if not data:
            return
        emu = self.emulator
        old_total = emu.display_line_count
        old_dropped = emu.scrollback_dropped
        emu.feed(data)
        self._keys.application_cursor_keys = emu.application_cursor_keys
        if emu.alt_active != self._last_alt or emu.scrollback_dropped < old_dropped:
            self.clear_selection()
            self._last_alt = emu.alt_active
        new_total = emu.display_line_count
        history = self._history_len()
        if self._auto_follow:
            self._vbar.blockSignals(True)
            self._vbar.setRange(0, history)
            self._vbar.setValue(history)
            self._vbar.blockSignals(False)
        else:
            if self._top_logical is not None:
                start = self._top_logical - emu.scrollback_dropped
            else:
                start = self._vbar.value()
            start = max(0, min(history, start))
            self._vbar.blockSignals(True)
            self._vbar.setRange(0, history)
            self._vbar.setValue(start)
            self._vbar.blockSignals(False)
        if not self._auto_follow and (new_total > old_total or emu.scrollback_dropped > old_dropped):
            delta = max(0, new_total - old_total) + max(0, emu.scrollback_dropped - old_dropped)
            self.new_lines.emit(max(1, delta))
        self.update()

    # -- 选择/复制 ----------------------------------------------------------
    def clear_selection(self) -> None:
        self._sel_anchor = None
        self._sel_end = None
        self._selecting = False
        self.update()

    def _cell_from_pos(self, pos) -> tuple[int, int] | None:
        x = pos.x() - PADDING
        y = pos.y() - PADDING
        if x < 0 or y < 0:
            return None
        col = int(x / self._cell_w)
        row = int(y / self._cell_h)
        if col < 0 or col >= self.emulator.cols or row < 0 or row >= self.emulator.rows:
            return None
        start = self._vbar.value()
        lines = self.emulator.display_lines()
        idx = start + row
        if idx < 0 or idx >= len(lines):
            return None
        return idx + self.emulator.scrollback_dropped, min(col, self.emulator.cols - 1)

    def mousePressEvent(self, event) -> None:
        self.setFocus(Qt.MouseFocusReason)
        if event.button() == Qt.LeftButton:
            cell = self._cell_from_pos(event.position())
            if cell is not None:
                self._sel_anchor = cell
                self._sel_end = None
                self._selecting = True
                self.update()
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if self._selecting and (event.buttons() & Qt.LeftButton):
            cell = self._cell_from_pos(event.position())
            if cell is not None and self._sel_anchor is not None:
                self._sel_end = cell
                self.update()
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.LeftButton and self._selecting:
            self._selecting = False
            if self._sel_end is None:
                self._sel_anchor = None
            self.update()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:
        if event.button() == Qt.LeftButton:
            cell = self._cell_from_pos(event.position())
            if cell is not None:
                self._select_word(cell)
                event.accept()
                return
        super().mouseDoubleClickEvent(event)

    def _select_word(self, cell: tuple[int, int]) -> None:
        logical, col = cell
        lines = self.emulator.display_lines()
        idx = logical - self.emulator.scrollback_dropped
        if 0 <= idx < len(lines):
            line = lines[idx]
            cols = len(line)
            def is_word(c: int) -> bool:
                if c < 0 or c >= cols:
                    return False
                ch = line[c][0]
                return bool(ch) and (ch.isalnum() or ch in "_./-")
            start = col
            end = col
            while is_word(start - 1):
                start -= 1
            while is_word(end + 1):
                end += 1
            self._sel_anchor = (logical, start)
            self._sel_end = (logical, end)
            self.update()

    def _selection_bounds(self) -> tuple[tuple[int, int], tuple[int, int]] | None:
        if self._sel_anchor is None or self._sel_end is None:
            return None
        a, b = self._sel_anchor, self._sel_end
        if a > b:
            a, b = b, a
        return a, b

    def selected_text(self) -> str:
        bounds = self._selection_bounds()
        if bounds is None:
            return ""
        (a_l, a_c), (b_l, b_c) = bounds
        drop = self.emulator.scrollback_dropped
        lines = self.emulator.display_lines()
        if not lines:
            return ""
        s_idx = max(0, min(len(lines) - 1, a_l - drop))
        e_idx = max(0, min(len(lines) - 1, b_l - drop))
        if (a_l - drop) < 0:
            a_c = 0
        return self.emulator.selection_text(s_idx, a_c, e_idx, b_c + 1)

    def copy_selection(self) -> str:
        text = self.selected_text()
        if text:
            QGuiApplication.clipboard().setText(text)
        return text

    # -- 键盘/IME -----------------------------------------------------------
    def event(self, event) -> bool:
        keys = getattr(self, "_keys", None)
        if keys is not None and keys.event_override(event):
            return True
        return super().event(event)

    def set_direct_enabled(self, enabled: bool) -> None:
        self._keys.set_enabled(bool(enabled))

    def keyPressEvent(self, event) -> None:
        handled = self._keys.handle_key_press(event)
        if handled:
            if not self._auto_follow:
                self.scroll_to_bottom()
            return
        super().keyPressEvent(event)

    def keyReleaseEvent(self, event) -> None:
        if self._keys.handle_key_release(event):
            return
        super().keyReleaseEvent(event)

    def focusOutEvent(self, event) -> None:
        self.focus_lost.emit()
        self.update()
        super().focusOutEvent(event)

    def focusInEvent(self, event) -> None:
        super().focusInEvent(event)
        self.update()

    def inputMethodEvent(self, event) -> None:
        if self._keys.handle_ime(event):
            return
        super().inputMethodEvent(event)

    # -- 绘制 ---------------------------------------------------------------
    def _resolve_colors(self, attr: Attr, colors: dict, default_fg: QColor, default_bg: QColor) -> tuple[QColor, QColor]:
        ansi = colors["ansi"]
        fg = theme.ansi_qcolor(attr.fg, ansi, default_fg)
        bg = theme.ansi_qcolor(attr.bg, ansi, default_bg)
        if attr.reverse:
            fg, bg = bg, fg
        return fg, bg

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        colors = self._colors
        default_bg = colors["bg"]
        default_fg = colors["fg"]
        cursor_bg = colors["cursor"]
        cursor_fg = colors["cursor_text"]
        selection_bg = colors["selection"]
        selection_fg = colors["selection_fg"]
        painter.fillRect(self.rect(), default_bg)

        emu = self.emulator
        cols, rows = emu.cols, emu.rows
        lines = emu.display_lines()
        history = max(0, len(lines) - rows)
        start = self._vbar.value() if history > 0 else 0
        drop = emu.scrollback_dropped
        cur_row, cur_col = emu.cursor
        cur_logical = cur_row + (len(lines) - rows if not emu.alt_active else 0) + drop
        has_cursor = emu.cursor_visible
        sel = self._selection_bounds()
        focused = self.hasFocus()

        for view_row in range(rows):
            line_idx = start + view_row
            line = lines[line_idx] if 0 <= line_idx < len(lines) else []
            logical = line_idx + drop
            y = PADDING + view_row * self._cell_h
            # 选择列范围（包含端点）
            sel_range: tuple[int, int] | None = None
            if sel is not None:
                (a_l, a_c), (b_l, b_c) = sel
                if a_l <= logical <= b_l:
                    if a_l == b_l:
                        sel_range = (a_c, b_c)
                    elif logical == a_l:
                        sel_range = (a_c, cols - 1)
                    elif logical == b_l:
                        sel_range = (0, b_c)
                    else:
                        sel_range = (0, cols - 1)
            cells: list[Cell] = []
            for col in range(cols):
                cell: Cell = line[col] if col < len(line) else BLANK
                cells.append(cell)
                ch, attr = cell
                fg, bg = self._resolve_colors(attr, colors, default_fg, default_bg)
                selected = sel_range is not None and sel_range[0] <= col <= sel_range[1]
                is_cursor = has_cursor and logical == cur_logical and col == cur_col
                if is_cursor:
                    painter.fillRect(
                        QRectF(PADDING + col * self._cell_w, y, self._cell_w, self._cell_h),
                        cursor_bg if focused else QColor(cursor_bg.red(), cursor_bg.green(), cursor_bg.blue(), 110),
                    )
                elif selected:
                    painter.fillRect(
                        QRectF(PADDING + col * self._cell_w, y, self._cell_w, self._cell_h),
                        selection_bg,
                    )
                elif bg != default_bg:
                    painter.fillRect(
                        QRectF(PADDING + col * self._cell_w, y, self._cell_w, self._cell_h),
                        bg,
                    )

            # 文本
            for col, cell in enumerate(cells):
                ch, attr = cell
                if not ch or ch == " ":
                    continue
                fg, bg = self._resolve_colors(attr, colors, default_fg, default_bg)
                selected = sel_range is not None and sel_range[0] <= col <= sel_range[1]
                is_cursor = has_cursor and logical == cur_logical and col == cur_col
                if is_cursor:
                    fg = cursor_fg if focused else fg
                elif selected and attr.fg is None:
                    fg = selection_fg
                if attr.dim:
                    fg = QColor(fg.red(), fg.green(), fg.blue(), 170)
                painter.setFont(self._font_bold if attr.bold else self._font)
                painter.setPen(fg)
                x = PADDING + col * self._cell_w
                painter.drawText(QPointF(x, y + self._ascent), ch)
                if attr.underline:
                    painter.drawLine(
                        QPointF(x, y + self._cell_h - 1.5),
                        QPointF(x + self._cell_w * max(1, char_width(ch)), y + self._cell_h - 1.5),
                    )
        painter.end()
