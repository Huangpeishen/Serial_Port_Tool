from __future__ import annotations

"""终端日志模型：行组装、20k 显示上限、过滤与暂停。"""

from dataclasses import dataclass, field
from datetime import datetime

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QSortFilterProxyModel, Qt
from PySide6.QtGui import QColor, QFont

from ..core.session import SessionEvent
from . import theme


@dataclass
class LogRow:
    seq: int
    ts: datetime
    direction: str  # rx | tx | notice | error | mark
    data: bytes = b""
    note: str = ""
    text: str = ""
    hex: str = ""
    _search_cache: str | None = field(default=None, init=False, repr=False, compare=False)

    def search_text(self) -> str:
        if self._search_cache is None:
            self._search_cache = f"{self.text} {self.hex} {self.note} {self.direction_text()}".lower()
        return self._search_cache

    @property
    def is_data(self) -> bool:
        return self.direction in ("rx", "tx")

    @property
    def is_error(self) -> bool:
        return self.direction == "error"

    def time_text(self) -> str:
        return self.ts.strftime("%H:%M:%S.") + f"{self.ts.microsecond // 1000:03d}"

    def direction_text(self) -> str:
        return {"rx": "↓ RX", "tx": "↑ TX", "notice": "· 提示", "error": "! 错误", "mark": "◆ 标记"}.get(self.direction, self.direction)

    def size_text(self) -> str:
        return f"{len(self.data)} B" if self.is_data else ""


def decode_text(data: bytes, encoding: str) -> str:
    try:
        text = data.decode(encoding)
    except (UnicodeDecodeError, LookupError):
        try:
            text = data.decode(encoding, errors="replace")
        except LookupError:
            text = data.decode("utf-8", errors="replace")
    return (
        text.replace("\r\n", "")
        .replace("\r", "\\r")
        .replace("\n", "\\n")
        .replace("\t", "\\t")
        .replace("\x00", "\\0")
    )


def format_hex(data: bytes) -> str:
    return data.hex(" ").upper()


class LogModel(QAbstractTableModel):
    HEADERS = ["时间", "方向", "字节", "文本", "HEX"]

    def __init__(self, encoding: str = "utf-8", max_rows: int = 20000, parent=None) -> None:
        super().__init__(parent)
        self.rows: list[LogRow] = []
        self.encoding = encoding
        self.max_rows = max(1000, max_rows)
        self.paused = False
        self.pending: list[LogRow] = []
        self._seq = 0
        self._mono = theme.mono_font(12)
        self._ui_font = QFont("Microsoft YaHei UI")
        self._ui_font.setPixelSize(12)

    # -- Qt 模型接口 ------------------------------------------------------
    def rowCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self.HEADERS)

    def headerData(self, section: int, orientation, role=Qt.DisplayRole):
        if orientation == Qt.Horizontal and role == Qt.DisplayRole:
            return self.HEADERS[section]
        return None

    def data(self, index: QModelIndex, role=Qt.DisplayRole):
        if not index.isValid() or index.row() >= len(self.rows):
            return None
        row = self.rows[index.row()]
        col = index.column()
        t = theme.current()
        if role == Qt.DisplayRole:
            if col == 0:
                return row.time_text()
            if col == 1:
                return row.direction_text()
            if col == 2:
                return row.size_text()
            if col == 3:
                return row.text if row.is_data else row.note
            if col == 4:
                return row.hex if row.is_data else ""
        if role == Qt.ForegroundRole:
            if col == 1:
                return QColor({"rx": t.hex("rx"), "tx": t.hex("tx"), "error": t.hex("danger"), "notice": t.hex("text.tertiary"), "mark": t.hex("warning")}.get(row.direction, t.hex("text.primary")))
            if col == 0:
                return QColor(t.hex("text.tertiary"))
            if col == 2:
                return QColor(t.hex("text.tertiary"))
            if col == 4:
                return QColor(t.hex("text.secondary"))
            if not row.is_data:
                return QColor(t.hex("text.secondary"))
        if role == Qt.FontRole:
            if col in (0, 2, 4):
                return self._mono
            if col == 1:
                f = QFont(self._ui_font)
                f.setWeight(QFont.DemiBold)
                return f
            return self._mono if row.is_data else self._ui_font
        if role == Qt.TextAlignmentRole:
            if col in (1, 2):
                return int(Qt.AlignLeft | Qt.AlignVCenter)
            return int(Qt.AlignLeft | Qt.AlignVCenter)
        if role == Qt.UserRole:
            return row
        if role == Qt.ToolTipRole:
            if row.is_data:
                return f"{row.time_text()}  {row.direction_text()}  {len(row.data)} B"
            return row.note
        return None

    # -- 数据操作 ---------------------------------------------------------
    def set_max_rows(self, max_rows: int) -> None:
        self.max_rows = max(1000, int(max_rows))
        overflow = len(self.rows) - self.max_rows
        if overflow > 0:
            self.beginRemoveRows(QModelIndex(), 0, overflow - 1)
            del self.rows[:overflow]
            self.endRemoveRows()

    def next_seq(self) -> int:
        self._seq += 1
        return self._seq

    def append_rows(self, rows: list[LogRow]) -> None:
        if not rows:
            return
        if self.paused:
            self.pending.extend(rows)
            # 暂停时也限制待显示上限，避免无限增长
            if len(self.pending) > self.max_rows:
                del self.pending[: len(self.pending) - self.max_rows]
            return
        self._insert(rows)

    def _insert(self, rows: list[LogRow]) -> None:
        start = len(self.rows)
        self.beginInsertRows(QModelIndex(), start, start + len(rows) - 1)
        self.rows.extend(rows)
        self.endInsertRows()
        overflow = len(self.rows) - self.max_rows
        if overflow > 0:
            self.beginRemoveRows(QModelIndex(), 0, overflow - 1)
            del self.rows[:overflow]
            self.endRemoveRows()

    def set_paused(self, paused: bool) -> None:
        self.paused = paused
        if not paused and self.pending:
            pending = self.pending
            self.pending = []
            self._insert(pending)

    @property
    def pending_count(self) -> int:
        return len(self.pending)

    def clear(self) -> None:
        self.beginResetModel()
        self.rows.clear()
        self.pending.clear()
        self.endResetModel()

    def row_at(self, row: int) -> LogRow | None:
        if 0 <= row < len(self.rows):
            return self.rows[row]
        return None

    def last_data_row(self, direction: str | None = None) -> LogRow | None:
        for row in reversed(self.rows):
            if row.is_data and (direction is None or row.direction == direction):
                return row
        return None

    def previous_data_row(self, row: LogRow) -> LogRow | None:
        found = False
        for r in reversed(self.rows):
            if found and r.is_data:
                return r
            if r is row:
                found = True
        return None

    def previous_direction_row(self, row: LogRow, direction: str) -> LogRow | None:
        found = False
        for r in reversed(self.rows):
            if found and r.is_data and r.direction == direction:
                return r
            if r is row:
                found = True
        return None

    def next_direction_row(self, row: LogRow, direction: str) -> LogRow | None:
        found = False
        for r in self.rows:
            if found and r.is_data and r.direction == direction:
                return r
            if r is row:
                found = True
        return None


class LogFilterProxy(QSortFilterProxyModel):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.text = ""
        self.use_regex = False
        self.only_rx = False
        self.only_tx = False
        self.only_errors = False
        self._regex = None

    def set_filter(self, text: str, use_regex: bool, only_rx: bool = False, only_tx: bool = False, only_errors: bool = False) -> None:
        text = text or ""
        regex = None
        if use_regex and text:
            import re

            try:
                regex = re.compile(text, re.IGNORECASE)
            except re.error as exc:
                raise ValueError(f"正则表达式无效：{exc}") from exc
        if (
            self.text == text
            and self.use_regex == use_regex
            and self.only_rx == only_rx
            and self.only_tx == only_tx
            and self.only_errors == only_errors
        ):
            return
        if hasattr(self, "beginFilterChange"):
            self.beginFilterChange()
        self.text = text
        self.use_regex = use_regex
        self.only_rx = only_rx
        self.only_tx = only_tx
        self.only_errors = only_errors
        self._regex = regex
        if hasattr(self, "endFilterChange"):
            self.endFilterChange()
        else:
            self.invalidateFilter()

    def filterAcceptsRow(self, source_row: int, source_parent) -> bool:
        model: LogModel = self.sourceModel()
        row = model.row_at(source_row)
        if row is None:
            return False
        if self.only_rx and row.direction != "rx":
            return False
        if self.only_tx and row.direction != "tx":
            return False
        if self.only_errors and not row.is_error:
            return False
        if not self.text:
            return True
        hay = row.search_text()
        if self.use_regex and self._regex is not None:
            return bool(self._regex.search(hay))
        return self.text.lower() in hay


class LogAssembler:
    """把会话事件组装成显示行：按行切分、空闲冲刷、上限控制。"""

    def __init__(self, model: LogModel, framing: str = "raw") -> None:
        self.model = model
        self.framing = framing
        self._buffers: dict[str, bytearray] = {"rx": bytearray(), "tx": bytearray()}
        self._buffer_ts: dict[str, float] = {"rx": 0.0, "tx": 0.0}
        self._last_event = 0.0

    def set_framing(self, framing: str) -> None:
        self.framing = framing

    def feed(self, ev: SessionEvent) -> list[LogRow]:
        import time

        rows: list[LogRow] = []
        if ev.direction in ("rx", "tx"):
            if not ev.data:
                return rows
            self._buffer_ts[ev.direction] = time.monotonic()
            self._last_event = time.monotonic()
            # 显示层始终按行拆分（无换行时由空闲冲刷成一行），与协议匹配无关
            rows.extend(self._split_lines(ev))
        else:
            rows.append(
                LogRow(
                    self.model.next_seq(),
                    ev.wall,
                    "error" if ev.direction == "error" else "notice",
                    b"",
                    ev.note,
                    ev.note,
                    "",
                )
            )
        return rows

    def _split_lines(self, ev: SessionEvent) -> list[LogRow]:
        rows: list[LogRow] = []
        buf = self._buffers[ev.direction]
        buf.extend(ev.data)
        last_nl = buf.rfind(b"\n")
        if last_nl >= 0:
            chunk = bytes(buf[: last_nl + 1])
            del buf[: last_nl + 1]
            for line in chunk.split(b"\n")[:-1]:
                content = line.rstrip(b"\r")
                # 纯行尾（例如按一次 Enter 的 CRLF）只是行分隔符，
                # 不再生成 0 B 的空行；否则 TX 与设备回显会各显示一条空行。
                if not content:
                    continue
                rows.append(self._make_row(ev.wall, ev.direction, content))
        if len(buf) > 65536:
            rows.append(self._make_row(ev.wall, ev.direction, bytes(buf)))
            buf.clear()
        return rows

    def flush_idle(self, max_age: float = 0.02) -> list[LogRow]:
        import time

        if time.monotonic() - self._last_event < max_age:
            return []
        rows: list[LogRow] = []
        now = datetime.now()
        # 按最后到达时间排序，避免同一次收发中 RX/TX 行的显示顺序颠倒
        for direction, buf in sorted(self._buffers.items(), key=lambda kv: self._buffer_ts.get(kv[0], 0.0)):
            if not buf:
                continue
            raw = bytes(buf)
            buf.clear()
            if raw.strip(b"\r\n"):
                rows.append(self._make_row(now, direction, raw))
        return rows

    def _make_row(self, ts: datetime, direction: str, data: bytes) -> LogRow:
        return LogRow(
            self.model.next_seq(),
            ts,
            direction,
            data,
            "",
            decode_text(data, self.model.encoding),
            format_hex(data),
        )
