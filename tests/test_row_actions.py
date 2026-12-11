"""Per-row Write / Toggle buttons: model column, delegate layout, and the
toggle/write flows in the real window against snap7's server."""

import logging
import socket
import struct
import time

import pytest
from PySide6.QtCore import QRect, Qt
from PySide6.QtWidgets import QMessageBox

from s7rwtool.model import COL_ACTION, WatchModel
from s7rwtool.row_actions import TOGGLE, WRITE, RowActionDelegate


@pytest.fixture()
def app(qapp):
    return qapp


def _model():
    m = WatchModel()
    m.load_list([
        {"address": "DB1.DBX0.0", "format": "BOOL"},
        {"address": "DB1.DBW2", "format": "INT", "write": "5"},
        {"address": "DB1.XYZ"},
    ])
    return m


def test_action_column_is_not_editable(app):
    m = _model()
    for i in range(m.rowCount()):
        assert not (m.flags(m.index(i, COL_ACTION)) & Qt.ItemIsEditable)
        assert not m.setData(m.index(i, COL_ACTION), "x")


def test_buttons_per_row(app):
    m = _model()
    d = RowActionDelegate(lambda: m.rows, lambda row, a: True)
    assert d.actions(m.rows[0]) == [WRITE, TOGGLE]
    assert d.actions(m.rows[1]) == [WRITE]
    assert d.actions(m.rows[2]) == []       # invalid address
    assert d.actions(m.rows[3]) == []       # trailing blank row
    rects = d.button_rects(QRect(0, 0, 136, 24), m.rows[0])
    assert rects[WRITE].right() < rects[TOGGLE].left()
    assert all(QRect(0, 0, 136, 24).contains(r) for r in rects.values())


@pytest.fixture()
def window(app):
    import s7rwtool.main_window as mw
    from snap7 import Server, SrvArea

    logging.getLogger("snap7").setLevel(logging.CRITICAL)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    db1 = bytearray(16)
    srv = Server(log=False)
    srv.register_area(SrvArea.DB, 1, db1)
    srv.start(tcp_port=port)
    orig_warning = QMessageBox.warning
    QMessageBox.warning = staticmethod(lambda *a, **k: None)
    w = mw.MainWindow()
    w.gw_check.setChecked(False)
    w.model.load_list([
        {"name": "run", "address": "DB1.DBX0.0", "format": "BOOL", "write": ""},
        {"name": "sp", "address": "DB1.DBW2", "format": "INT", "write": "123"},
        {"name": "other", "address": "DB1.DBW4", "format": "INT", "write": "9"},
    ])
    w.ip_edit.setText(f"127.0.0.1:{port}")
    w._toggle_connect()
    _wait(app, lambda: w.connected)
    yield w, db1
    w._disconnect("x")
    w.close()
    QMessageBox.warning = orig_warning
    srv.stop()


def _wait(app, cond, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        app.processEvents()
        if cond():
            return
        time.sleep(0.01)
    raise AssertionError("timed out")


def test_toggle_reads_then_writes_opposite(app, window):
    w, db1 = window
    run_id = w.model.rows[0].id
    assert w._row_action_enabled(w.model.rows[0], TOGGLE)
    w._row_action(run_id, TOGGLE)
    _wait(app, lambda: not w.busy)
    assert db1[0] & 1 == 1
    assert w.model.rows[0].value == "TRUE"
    db1[0] = 0  # the PLC changed it meanwhile: toggle must use the fresh value
    w._row_action(run_id, TOGGLE)
    _wait(app, lambda: not w.busy)
    assert db1[0] & 1 == 1


def test_row_write_sends_only_that_row(app, window):
    w, db1 = window
    assert not w._row_action_enabled(w.model.rows[0], WRITE)   # no Modify value
    w._row_action(w.model.rows[1].id, WRITE)
    _wait(app, lambda: struct.unpack(">h", db1[2:4])[0] == 123)
    assert struct.unpack(">h", db1[4:6])[0] == 0


def test_buttons_disabled_offline_and_while_injecting(app, window):
    w, _ = window
    r = w.model.rows[1]
    r.inject = "▶ x"
    assert not w._row_action_enabled(r, WRITE)
    r.inject = ""
    w._disconnect("x")
    assert not w._row_action_enabled(r, WRITE)
    assert not w._row_action_enabled(w.model.rows[0], TOGGLE)
