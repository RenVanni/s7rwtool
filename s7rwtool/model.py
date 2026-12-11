"""Watch-table model: Name | Address | Format | Monitor value | Modify value."""

from __future__ import annotations

import itertools
from dataclasses import dataclass, field

from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt, Signal
from PySide6.QtGui import QColor, QFont

from .address import AddressError, Tag, default_format, normalize_format, parse

COL_NAME, COL_ADDR, COL_FMT, COL_VALUE, COL_WRITE, COL_ACTION = range(6)
HEADERS = ["Name", "Address", "Display format", "Monitor value", "Modify value", ""]

_ids = itertools.count(1)

# Semi-transparent so they read well in light and dark palettes.
_BG_INVALID = QColor(220, 50, 50, 70)
_BG_CHANGED = QColor(240, 190, 0, 90)
_BG_WRITE = QColor(60, 140, 255, 45)
_BG_INJECT = QColor(40, 170, 90, 60)
_FG_ERROR = QColor(210, 40, 40)


@dataclass
class Row:
    name: str = ""
    address: str = ""
    fmt: str = ""
    write: str = ""
    value: str = ""
    error: str = ""          # read/write error for this row
    changed: bool = False    # value differs from the previous read
    id: int = field(default_factory=lambda: next(_ids))
    tag: Tag | None = None
    parse_error: str = ""
    inject: str = ""         # signal injection status; non-empty while one runs

    def is_blank(self) -> bool:
        return not (self.name.strip() or self.address.strip() or self.write.strip())

    def resolve(self) -> None:
        self.tag, self.parse_error = None, ""
        if not self.address.strip():
            return
        try:
            self.tag = parse(self.address, self.fmt or None)
        except AddressError as e:
            self.parse_error = str(e)


class WatchModel(QAbstractTableModel):
    """Always keeps one trailing empty row, like TIA's "<Add new>"."""

    tagsChanged = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.rows: list[Row] = [Row()]

    # ------------------------------------------------------------------ Qt API

    def rowCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() else len(HEADERS)

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if role != Qt.DisplayRole:
            return None
        if orientation == Qt.Horizontal:
            return HEADERS[section]
        return str(section + 1)

    def flags(self, index):
        f = Qt.ItemIsEnabled | Qt.ItemIsSelectable
        c = index.column()
        if c in (COL_NAME, COL_ADDR, COL_FMT) or (c == COL_WRITE and not self.rows[index.row()].inject):
            f |= Qt.ItemIsEditable
        return f

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid():
            return None
        r, c = self.rows[index.row()], index.column()

        if role in (Qt.DisplayRole, Qt.EditRole):
            if c == COL_NAME:
                return r.name
            if c == COL_ADDR:
                return r.address
            if c == COL_FMT:
                return r.fmt or (r.tag.fmt if r.tag else "")
            if c == COL_VALUE:
                return r.error if r.error else r.value
            if c == COL_WRITE:
                return r.inject if (r.inject and role == Qt.DisplayRole) else r.write

        if role == Qt.BackgroundRole:
            if c in (COL_ADDR, COL_FMT) and r.parse_error:
                return _BG_INVALID
            if c == COL_VALUE and r.changed and not r.error:
                return _BG_CHANGED
            if c == COL_WRITE and r.inject:
                return _BG_INJECT
            if c == COL_WRITE and r.write.strip():
                return _BG_WRITE

        if role == Qt.ForegroundRole and c == COL_VALUE and r.error:
            return _FG_ERROR

        if role == Qt.FontRole and c in (COL_ADDR, COL_VALUE, COL_WRITE):
            f = QFont("monospace")
            f.setStyleHint(QFont.Monospace)
            return f

        if role == Qt.ToolTipRole:
            if c in (COL_ADDR, COL_FMT) and r.parse_error:
                return r.parse_error
            if c == COL_VALUE and r.error:
                return r.error
            if c == COL_WRITE and r.inject:
                return "Signal injection running — right-click → Stop injection"
            if c == COL_ACTION and r.tag is not None:
                tip = "Write: send this row's Modify value"
                if r.tag.fmt == "BOOL":
                    tip += "\nToggle: read the bit from the PLC and write the opposite value"
                return tip

        if role == Qt.TextAlignmentRole and c in (COL_VALUE, COL_WRITE):
            return int(Qt.AlignRight | Qt.AlignVCenter)
        return None

    def setData(self, index, value, role=Qt.EditRole):
        if role != Qt.EditRole or not index.isValid():
            return False
        r, c = self.rows[index.row()], index.column()
        text = str(value) if value is not None else ""
        tag_affecting = False

        if c == COL_NAME:
            r.name = text
        elif c == COL_ADDR:
            r.address = text.strip().upper()
            # Keep the user's format if it still fits, otherwise re-default.
            if r.fmt:
                try:
                    parse(r.address, r.fmt)
                except AddressError:
                    r.fmt = ""
            if not r.fmt:
                try:
                    r.fmt = default_format(r.address)
                except AddressError:
                    pass
            tag_affecting = True
        elif c == COL_FMT:
            try:
                r.fmt = normalize_format(text) if text.strip() else ""
            except AddressError:
                r.fmt = text.strip().upper()
            tag_affecting = True
        elif c == COL_WRITE:
            if r.inject:
                return False
            r.write = text.strip()
        else:
            return False

        if tag_affecting:
            r.resolve()
            r.value, r.error, r.changed = "", "", False
        left, right = self.index(index.row(), 0), self.index(index.row(), len(HEADERS) - 1)
        self.dataChanged.emit(left, right)
        self._ensure_trailing_blank()
        if tag_affecting:
            self.tagsChanged.emit()
        return True

    # ------------------------------------------------------------------ helpers

    def _ensure_trailing_blank(self) -> None:
        if not self.rows or not self.rows[-1].is_blank():
            n = len(self.rows)
            self.beginInsertRows(QModelIndex(), n, n)
            self.rows.append(Row())
            self.endInsertRows()

    def insert_row(self, at: int) -> None:
        at = max(0, min(at, len(self.rows)))
        self.beginInsertRows(QModelIndex(), at, at)
        self.rows.insert(at, Row())
        self.endInsertRows()

    def remove_rows(self, indices: list[int]) -> None:
        for i in sorted(set(indices), reverse=True):
            if 0 <= i < len(self.rows):
                self.beginRemoveRows(QModelIndex(), i, i)
                del self.rows[i]
                self.endRemoveRows()
        self._ensure_trailing_blank()
        self.tagsChanged.emit()

    def clear_write_values(self, indices: list[int] | None = None) -> None:
        targets = range(len(self.rows)) if indices is None else indices
        for i in targets:
            self.rows[i].write = ""
        self._emit_all()

    def set_inject_text(self, row_id: int, text: str) -> None:
        for i, r in enumerate(self.rows):
            if r.id == row_id:
                r.inject = text
                ix = self.index(i, COL_WRITE)
                self.dataChanged.emit(ix, ix)
                return

    def row_by_id(self, row_id: int) -> Row | None:
        return next((r for r in self.rows if r.id == row_id), None)

    def readable_items(self) -> list[tuple[int, Tag]]:
        return [(r.id, r.tag) for r in self.rows if r.tag is not None]

    def apply_results(self, results: dict) -> None:
        """results: row_id -> (value, error)"""
        for r in self.rows:
            if r.id in results:
                value, error = results[r.id]
                if error:
                    r.error, r.changed = error, False
                else:
                    r.changed = bool(r.value) and value != r.value and not r.error
                    r.value, r.error = value, ""
        self._emit_column(COL_VALUE)

    def clear_values(self) -> None:
        for r in self.rows:
            r.value, r.error, r.changed = "", "", False
        self._emit_column(COL_VALUE)

    def _emit_column(self, col: int) -> None:
        if self.rows:
            self.dataChanged.emit(self.index(0, col), self.index(len(self.rows) - 1, col))

    def _emit_all(self) -> None:
        if self.rows:
            self.dataChanged.emit(self.index(0, 0), self.index(len(self.rows) - 1, len(HEADERS) - 1))

    # ------------------------------------------------------------------ persistence

    def to_list(self) -> list[dict]:
        return [
            {"name": r.name, "address": r.address, "format": r.fmt, "write": r.write}
            for r in self.rows
            if not r.is_blank()
        ]

    def load_list(self, items: list[dict]) -> None:
        self.beginResetModel()
        self.rows = []
        for it in items:
            r = Row(
                name=str(it.get("name", "")),
                address=str(it.get("address", "")).strip().upper(),
                fmt=str(it.get("format", "")).strip().upper(),
                write=str(it.get("write", "")),
            )
            if r.fmt:
                try:
                    r.fmt = normalize_format(r.fmt)
                except AddressError:
                    pass
            elif r.address:
                try:
                    r.fmt = default_format(r.address)
                except AddressError:
                    pass
            r.resolve()
            self.rows.append(r)
        self.rows.append(Row())
        self.endResetModel()
        self.tagsChanged.emit()
