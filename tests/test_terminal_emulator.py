from serialbench.core.terminal_emulator import MAX_CSI_PARAMS, Attr, TerminalEmulator, char_width


def _emu(cols=40, rows=8, scrollback=100, encoding="utf-8"):
    return TerminalEmulator(cols=cols, rows=rows, scrollback_lines=scrollback, encoding=encoding)


def test_console_prompt_and_typed_echo_stay_on_same_line():
    emu = _emu()
    emu.feed(b"\r\n\r\nconsole:/ $ ")
    emu.feed(b"l")
    emu.feed(b"o")
    emu.feed(b"gcat")
    lines = emu.text_lines()
    assert lines[emu.cursor[0]] == "console:/ $ logcat"
    assert lines[2] == "console:/ $ logcat"
    assert emu.cursor[1] == len("console:/ $ logcat")


def test_cr_backspace_tab_and_wrap():
    emu = _emu(cols=10, rows=4)
    emu.feed(b"hello\rHI")
    assert emu.text_lines()[0] == "HIllo"
    emu = _emu(cols=10, rows=4)
    emu.feed(b"abc\b\bX")
    assert emu.text_lines()[0] == "aXc"
    emu = _emu(cols=20, rows=4)
    emu.feed(b"A\tB")
    assert emu.text_lines()[0] == "A       B"
    emu = _emu(cols=10, rows=4)
    emu.feed(b"0123456789AB")
    assert emu.text_lines()[0] == "0123456789"
    assert emu.text_lines()[1] == "AB"


def test_scroll_and_scrollback_limit():
    emu = _emu(cols=10, rows=3, scrollback=2)
    emu.feed(b"1\r\n2\r\n3\r\n4")
    assert emu.text_lines() == ["1", "2", "3", "4"]
    assert emu.scrollback_len == 1
    emu.feed(b"\r\n5\r\n6")
    assert emu.scrollback_len == 2
    assert emu.text_lines() == ["2", "3", "4", "5", "6"]


def test_cursor_movement_and_erase():
    emu = _emu(cols=20, rows=6)
    emu.feed(b"hello\x1b[2;4HX")
    assert emu.text_lines()[0] == "hello"
    assert emu.text_lines()[1] == "   X"
    emu = _emu(cols=10, rows=4)
    emu.feed(b"abcdef\x1b[3G\x1b[K")
    assert emu.text_lines()[0] == "ab"
    emu.feed(b"\x1b[2J\x1b[H")
    assert all(not line for line in emu.text_lines())
    emu = _emu(cols=10, rows=4)
    emu.feed(b"abcdef\x1b[1;3H\x1b[1K")
    assert emu.text_lines()[0] == "   def"


def test_edit_sequences_dch_ich_il_dl():
    emu = _emu(cols=8, rows=3)
    emu.feed(b"abcdef\x1b[1;2H\x1b[2P")
    assert emu.text_lines()[0] == "adef"
    emu.feed(b"\x1b[1;1H\x1b[2@")
    assert emu.text_lines()[0] == "  adef"
    emu = _emu(cols=8, rows=4)
    emu.feed(b"1\r\n2\r\n3\r\n4\x1b[2;1H\x1b[1L")
    assert emu.text_lines()[:3] == ["1", "", "2"]
    emu.feed(b"\x1b[2;1H\x1b[1M")
    assert emu.text_lines()[:3] == ["1", "2", "3"]


def test_sgr_attributes_and_colors_reset():
    emu = _emu()
    emu.feed(b"\x1b[1;31;44mR\x1b[0mN")
    row = emu.display_lines()[0]
    attr_r = row[0][1]
    assert attr_r.bold and attr_r.fg == 1 and attr_r.bg == 4
    assert row[1][0] == "N" and row[1][1] == Attr()
    emu.feed(b"\x1b[4;7;38;5;196mA\x1b[38;2;1;2;3mB\x1b[0m")
    row = emu.display_lines()[0]
    assert row[2][1].underline and row[2][1].reverse and row[2][1].fg == 196
    assert row[3][1].fg == (1, 2, 3)
    emu.feed(b"\x1b[91;102mC")
    assert row[4][1].fg == 9 and row[4][1].bg == 10


def test_scroll_region_confines_scrolling():
    emu = _emu(cols=8, rows=5)
    for r, ch in enumerate("12345", start=1):
        emu.feed(f"\x1b[{r};1H{ch}".encode())
    emu.feed(b"\x1b[2;4r")  # rows 2..4 (1-based)
    emu.feed(b"\x1b[4;1H\n")
    lines = emu.text_lines()
    assert lines[0] == "1"
    assert lines[1] == "3"
    assert lines[2] == "4"
    assert lines[3] == ""
    assert lines[4] == "5"


def test_alternate_screen_save_restore():
    emu = _emu(cols=20, rows=4)
    emu.feed(b"MAIN\x1b[?1049hALT")
    assert emu.alt_active
    assert emu.text_lines()[0] == "ALT"
    emu.feed(b"\x1b[?1049l")
    assert not emu.alt_active
    assert emu.text_lines()[0] == "MAIN"
    assert emu.cursor[1] == 4


def test_save_restore_cursor_and_application_mode():
    emu = _emu(cols=20, rows=4)
    emu.feed(b"AB\x1b7\x1b[2;5HX\x1b8Y")
    lines = emu.text_lines()
    assert lines[0] == "ABY"
    assert lines[1] == "    X"
    assert not emu.application_cursor_keys
    emu.feed(b"\x1b[?1h")
    assert emu.application_cursor_keys
    emu.feed(b"\x1b[?1l")
    assert not emu.application_cursor_keys


def test_escape_sequence_and_multibyte_split_across_chunks():
    emu = _emu(cols=20, rows=4)
    emu.feed(b"\x1b[31")
    emu.feed(b"mRED")
    assert emu.display_lines()[0][0][1].fg == 1
    assert emu.text_lines()[0] == "RED"
    emu = _emu(cols=20, rows=4)
    raw = "中文".encode("utf-8")
    emu.feed(raw[:1])
    emu.feed(raw[1:3])
    emu.feed(raw[3:])
    assert emu.text_lines()[0] == "中文"
    assert emu.cursor[1] == 4
    row = emu.display_lines()[0]
    assert row[0][0] == "中" and row[1][0] == "" and row[2][0] == "文"
    emu = _emu(cols=20, rows=4, encoding="gbk")
    raw = "中文".encode("gbk")
    emu.feed(raw[:1])
    emu.feed(raw[1:])
    assert emu.text_lines()[0] == "中文"


def test_osc_dcs_unknown_sequences_are_ignored():
    emu = _emu()
    emu.feed(b"\x1b]0;window title\x07OK\x1bPq#0\x1b\\!\x1b[?9999h")
    assert emu.text_lines()[0] == "OK!"
    assert emu.text_lines()[0].find("\x1b") == -1


def test_resize_grow_shrink_and_wide_repair():
    emu = _emu(cols=10, rows=4)
    emu.feed(b"0123456789\r\nAB")
    emu.resize(5, 5)
    assert emu.cols == 5 and emu.rows == 5
    assert emu.text_lines()[0] == "01234"
    assert emu.cursor[0] == 1 and emu.cursor[1] == 2
    emu.feed(b"\x1b[2J\x1b[H" + "中文".encode("utf-8"))
    emu.feed(b"\x1b[1;2HX")
    assert emu.text_lines()[0] == " X文"
    emu.feed(b"\x1b[1;1H" + "中".encode("utf-8"))
    assert emu.text_lines()[0] == "中文"
    emu.resize(20, 6)
    assert len(emu.display_lines()) >= 6


def test_resize_grow_expands_default_scroll_region():
    emu = _emu(cols=20, rows=4, scrollback=20)
    emu.resize(20, 8)
    assert (emu._scroll_top, emu._scroll_bottom) == (0, 7)
    emu.feed(b"\r\n".join(str(i).encode() for i in range(1, 11)))
    assert emu.text_lines()[-1] == "10"
    assert emu.cursor[0] == 7


def test_resize_shrink_then_grow_keeps_full_scroll_region():
    emu = _emu(cols=20, rows=8)
    emu.resize(20, 3)
    assert (emu._scroll_top, emu._scroll_bottom) == (0, 2)
    emu.resize(20, 9)
    assert (emu._scroll_top, emu._scroll_bottom) == (0, 8)


def test_resize_preserves_custom_scroll_region():
    emu = _emu(cols=8, rows=4, scrollback=20)
    emu.feed(b"\x1b[1;3r")
    assert (emu._scroll_top, emu._scroll_bottom) == (0, 2)
    emu.resize(8, 8)
    assert (emu._scroll_top, emu._scroll_bottom) == (0, 2)


def test_alt_screen_resize_extending_saved_main_region():
    emu = _emu(cols=12, rows=4, scrollback=20)
    emu.feed(b"MAIN\x1b[?1049hALT")
    assert emu.alt_active
    emu.resize(12, 8)
    assert (emu._scroll_top, emu._scroll_bottom) == (0, 7)
    emu.feed(b"\x1b[?1049l")
    assert not emu.alt_active
    assert (emu._scroll_top, emu._scroll_bottom) == (0, 7)
    emu.feed(b"\r\n".join(str(i).encode() for i in range(1, 11)))
    assert emu.text_lines()[-1] == "10"


def test_selection_text_and_char_width():
    emu = _emu(cols=10, rows=3)
    emu.feed(b"hello\r\nworld")
    assert emu.selection_text(0, 1, 1, 3) == "ello\nwor"
    assert emu.selection_text(0, 1, 0, 3) == "el"
    assert emu.selection_text(1, 3, 0, 1) == "ello\nwor"
    assert char_width("中") == 2
    assert char_width("A") == 1
    assert char_width("\u0301") == 0


def test_large_logcat_feed_performance_and_line_cap():
    emu = _emu(cols=120, rows=40, scrollback=500)
    line = b"\x1b[0;32m[INFO][cpu:0] some log line 0123456789 abcdefghij\x1b[0m\r\n"
    data = line * 2000
    emu.feed(data)
    assert emu.scrollback_len == 500
    assert "some log line" in emu.text_lines()[-2]
    assert len(emu.display_lines()) == 540
    assert emu.display_line_count == len(emu.display_lines())


def test_unterminated_csi_is_bounded_and_recovers():
    emu = _emu()
    emu.feed(b"\x1b[")
    payload = b"0" * 97
    for _ in range((MAX_CSI_PARAMS + 500) // len(payload) + 1):
        emu.feed(payload)
    assert emu._state == "csi_ignore"
    assert len(emu._csi_buf) <= MAX_CSI_PARAMS
    emu.feed(b"m\x1b[31mRED")
    assert emu._state == "normal"
    assert emu.text_lines()[0] == "RED"
    assert emu.display_lines()[0][0][1].fg == 1


def test_csi_can_sub_and_escape_abort_cleanly():
    for cancel in (b"\x18", b"\x1a", b"\x1b[31m"):
        emu = _emu()
        emu.feed(b"\x1b[" + b"0" * 100 + cancel)
        if cancel.startswith(b"\x1b"):
            emu.feed(b"GREEN")
        else:
            emu.feed(b"\x1b[32mGREEN")
        assert emu._state == "normal"
        assert emu.text_lines()[0] == "GREEN"
        assert emu.display_lines()[0][0][1].fg in (1, 2)


def test_oversized_scroll_up_is_bounded_and_preserves_outside_region():
    emu = _emu(cols=8, rows=3, scrollback=20)
    emu.feed(b"1\r\n2\r\n3")
    emu.feed(b"\x1b[999999S")
    assert emu.scrollback_len == 3
    assert emu.display_line_count == len(emu.display_lines()) == 6
    assert emu.text_lines() == ["1", "2", "3", "", "", ""]

    emu = _emu(cols=8, rows=4, scrollback=20)
    emu.feed(b"1\r\n2\r\n3\r\n4")
    emu.feed(b"\x1b[1;3r\x1b[999S")
    assert emu.text_lines() == ["1", "2", "3", "", "", "", "4"]
    assert emu.scrollback_len == 3
