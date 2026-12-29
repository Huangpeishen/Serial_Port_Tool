from __future__ import annotations

"""SecureCRT/VT100 风格按键翻译，供日志表格与终端视图共用。"""

from PySide6.QtCore import QEvent, QObject, Qt, Signal

TERMINAL_KEY_SEQUENCES: dict[int, bytes] = {
    Qt.Key_Backspace: b"\x08",
    Qt.Key_Tab: b"\x09",
    Qt.Key_Backtab: b"\x1b[Z",
    Qt.Key_Delete: b"\x7f",
    Qt.Key_Up: b"\x1b[A",
    Qt.Key_Down: b"\x1b[B",
    Qt.Key_Right: b"\x1b[C",
    Qt.Key_Left: b"\x1b[D",
    Qt.Key_Home: b"\x1b[H",
    Qt.Key_End: b"\x1b[F",
    Qt.Key_PageUp: b"\x1b[5~",
    Qt.Key_PageDown: b"\x1b[6~",
    Qt.Key_Insert: b"\x1b[2~",
    Qt.Key_F1: b"\x1bOP",
    Qt.Key_F2: b"\x1bOQ",
    Qt.Key_F3: b"\x1bOR",
    Qt.Key_F4: b"\x1bOS",
    Qt.Key_F5: b"\x1b[15~",
    Qt.Key_F6: b"\x1b[17~",
    Qt.Key_F7: b"\x1b[18~",
    Qt.Key_F8: b"\x1b[19~",
    Qt.Key_F9: b"\x1b[20~",
    Qt.Key_F10: b"\x1b[21~",
    Qt.Key_F11: b"\x1b[23~",
    Qt.Key_F12: b"\x1b[24~",
}

APPLICATION_ARROW_KEYS: dict[int, bytes] = {
    Qt.Key_Up: b"\x1bOA",
    Qt.Key_Down: b"\x1bOB",
    Qt.Key_Right: b"\x1bOC",
    Qt.Key_Left: b"\x1bOD",
}


class TerminalKeyController(QObject):
    text_typed = Signal(str)
    alt_text_typed = Signal(str)
    bytes_typed = Signal(bytes)
    control_typed = Signal(int)
    special_pressed = Signal(int)
    special_released = Signal(int)
    enter_pressed = Signal()
    copy_requested = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.enabled = False
        self.application_cursor_keys = False

    def set_enabled(self, enabled: bool) -> None:
        self.enabled = bool(enabled)

    @staticmethod
    def control_code(key: int) -> int | None:
        if Qt.Key_A <= key <= Qt.Key_Z:
            return key - Qt.Key_A + 1
        return {
            Qt.Key_Space: 0x00,
            Qt.Key_BracketLeft: 0x1B,
            Qt.Key_Backslash: 0x1C,
            Qt.Key_BracketRight: 0x1D,
            Qt.Key_AsciiCircum: 0x1E,
            Qt.Key_Underscore: 0x1F,
            Qt.Key_Question: 0x7F,
        }.get(key)

    def handles_key(self, event) -> bool:
        mods = event.modifiers()
        key = event.key()
        text = event.text()
        if mods & (Qt.AltModifier | Qt.MetaModifier):
            return bool(text and text.isprintable())
        if mods & Qt.ControlModifier:
            if (mods & Qt.ShiftModifier) and key == Qt.Key_C:
                return True
            return self.control_code(key) is not None
        if key in (Qt.Key_Escape, Qt.Key_Space, Qt.Key_Return, Qt.Key_Enter, Qt.Key_Tab):
            return True
        if key in TERMINAL_KEY_SEQUENCES:
            return True
        return bool(text and text.isprintable())

    def event_override(self, event) -> bool:
        if (
            self.enabled
            and event.type() == QEvent.ShortcutOverride
            and self.handles_key(event)
        ):
            event.accept()
            return True
        return False

    def handle_key_press(self, event) -> bool:
        if not self.enabled:
            return False
        mods = event.modifiers()
        key = event.key()
        text = event.text()
        if mods & (Qt.AltModifier | Qt.MetaModifier):
            if mods & Qt.ControlModifier:
                # Windows AltGr（Ctrl+Alt）保持字符输入，不走 Meta 前缀
                if text and text.isprintable():
                    self.text_typed.emit(text)
                    return True
                return False
            if text and text.isprintable():
                self.alt_text_typed.emit(text)
                return True
            return False
        if mods & Qt.ControlModifier:
            if (mods & Qt.ShiftModifier) and key == Qt.Key_C:
                self.copy_requested.emit()
                return True
            code = self.control_code(key)
            if code is not None:
                self.control_typed.emit(code)
                return True
            return False
        if key in (Qt.Key_Escape, Qt.Key_Space):
            if not event.isAutoRepeat():
                self.special_pressed.emit(key)
            return True
        if key in (Qt.Key_Return, Qt.Key_Enter):
            self.enter_pressed.emit()
            return True
        if key == Qt.Key_Tab and (mods & Qt.ShiftModifier):
            self.bytes_typed.emit(b"\x1b[Z")
            return True
        if self.application_cursor_keys and key in APPLICATION_ARROW_KEYS:
            self.bytes_typed.emit(APPLICATION_ARROW_KEYS[key])
            return True
        seq = TERMINAL_KEY_SEQUENCES.get(key)
        if seq is not None:
            self.bytes_typed.emit(seq)
            return True
        if text and text.isprintable():
            self.text_typed.emit(text)
            return True
        return False

    def handle_key_release(self, event) -> bool:
        if self.enabled and not event.isAutoRepeat() and event.key() in (Qt.Key_Escape, Qt.Key_Space):
            self.special_released.emit(event.key())
            return True
        return False

    def handle_ime(self, event) -> bool:
        if not self.enabled:
            return False
        commit = event.commitString()
        if commit:
            self.text_typed.emit(commit)
        event.accept()
        return True
