"""Per-row Write / Toggle buttons, drawn by a delegate in the table's last column.

The buttons are painted, not real widgets, so they follow model resets, row
inserts and polling updates for free. Clicks are reported by row id (rows can
move while a click is in flight) through ``clicked(row_id, action)``.
"""

from __future__ import annotations

from typing import Callable

from PySide6.QtCore import QEvent, QModelIndex, QRect, Qt, Signal
from PySide6.QtGui import QPalette
from PySide6.QtWidgets import QApplication, QStyle, QStyledItemDelegate, QStyleOptionButton

WRITE, TOGGLE = "write", "toggle"
_LABELS = {WRITE: "Write", TOGGLE: "Toggle"}


class RowActionDelegate(QStyledItemDelegate):
    clicked = Signal(int, str)  # row id, action

    def __init__(self, rows: Callable[[], list], enabled: Callable[[object, str], bool], parent=None) -> None:
        """``rows()`` returns the model's Row list; ``enabled(row, action)`` says
        whether a button is clickable right now (connection, busy, row state)."""
        super().__init__(parent)
        self._rows = rows
        self._enabled = enabled
        self._pressed: tuple[int, str] | None = None  # (row id, action) held down

    # ------------------------------------------------------------------ layout

    def actions(self, row) -> list[str]:
        if row is None or row.tag is None:
            return []
        return [WRITE, TOGGLE] if row.tag.fmt == "BOOL" else [WRITE]

    def button_rects(self, rect: QRect, row) -> dict[str, QRect]:
        acts = self.actions(row)
        if not acts:
            return {}
        r = rect.adjusted(2, 2, -2, -2)
        w = (r.width() - 4 * (len(acts) - 1)) // len(acts)
        return {a: QRect(r.left() + i * (w + 4), r.top(), w, r.height()) for i, a in enumerate(acts)}

    def _row(self, index: QModelIndex):
        rows = self._rows()
        return rows[index.row()] if 0 <= index.row() < len(rows) else None

    # ------------------------------------------------------------------ painting

    def paint(self, painter, option, index) -> None:
        # Background and selection as usual, no text.
        super().paint(painter, option, index)
        row = self._row(index)
        style = option.widget.style() if option.widget else QApplication.style()
        for action, rect in self.button_rects(option.rect, row).items():
            enabled = self._enabled(row, action)
            btn = QStyleOptionButton()
            btn.rect = rect
            btn.text = _LABELS[action]
            btn.fontMetrics = option.fontMetrics
            btn.palette = QPalette(option.palette)
            btn.palette.setCurrentColorGroup(QPalette.Active if enabled else QPalette.Disabled)
            btn.state = QStyle.State_Raised
            if enabled:
                btn.state |= QStyle.State_Enabled
            if self._pressed == (row.id, action):
                btn.state |= QStyle.State_Sunken
            style.drawControl(QStyle.CE_PushButton, btn, painter, option.widget)

    def sizeHint(self, option, index):
        hint = super().sizeHint(option, index)
        hint.setWidth(max(hint.width(), 130))
        return hint

    # ------------------------------------------------------------------ clicks

    def editorEvent(self, event, model, option, index) -> bool:
        kind = event.type()
        if kind not in (QEvent.MouseButtonPress, QEvent.MouseButtonRelease, QEvent.MouseButtonDblClick):
            return False
        if event.button() != Qt.LeftButton:
            return False
        row = self._row(index)
        hit = next(
            (a for a, r in self.button_rects(option.rect, row).items() if r.contains(event.position().toPoint())),
            None,
        )
        if kind == QEvent.MouseButtonRelease:
            pressed, self._pressed = self._pressed, None
            if hit and row is not None and pressed == (row.id, hit) and self._enabled(row, hit):
                self.clicked.emit(row.id, hit)
            self._repaint(option)
            return pressed is not None or hit is not None
        # Press or double click: arm the button under the mouse.
        if hit and self._enabled(row, hit):
            self._pressed = (row.id, hit)
            self._repaint(option)
            return True
        return hit is not None  # swallow clicks on disabled buttons

    def _repaint(self, option) -> None:
        w = option.widget
        if w is not None:
            (w.viewport() if hasattr(w, "viewport") else w).update()
