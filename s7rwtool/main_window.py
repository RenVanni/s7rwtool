"""The single application window."""

from __future__ import annotations

import csv
import io
import json
from pathlib import Path

from PySide6.QtCore import QSettings, Qt
from PySide6.QtGui import QAction, QKeySequence
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QStyledItemDelegate,
    QTableView,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from . import __version__
from . import gateway as gw
from .address import FORMAT_CHOICES, AddressError, encode
from .gateway_dialog import GatewayDialog, load_gateway_config
from .inject_dialog import InjectDialog, InjectionPlan
from .model import COL_ACTION, COL_ADDR, COL_FMT, COL_NAME, COL_VALUE, COL_WRITE, WatchModel
from .row_actions import TOGGLE, WRITE, RowActionDelegate
from .plc import S7_PORT, ConnectionLost, PlcClient, split_host_port
from .injection import INJECTABLE_FORMATS, Progress, value_text
from .worker import Injector, Poller, run_in_background

ABOUT_TEXT = f"""<h3>S7 R/W Tool {__version__}</h3>
<p>Minimal watch table for Siemens S7 PLCs over PUT/GET (snap7), using absolute addresses.</p>
<p><b>Address examples</b><br>
<code>DB1.DBX0.0 &nbsp; DB1.DBB2 &nbsp; DB1.DBW4 &nbsp; DB1.DBD8</code><br>
<code>M10.3 &nbsp; MB10 &nbsp; MW10 &nbsp; MD10</code><br>
<code>I0.0/E0.0 &nbsp; IW0/EW0 &nbsp; Q0.0/A0.0 &nbsp; QW0/AW0</code><br>
STRING: byte address + format <code>STRING[n]</code>, e.g. <code>DB1.DBB10</code>.</p>
<p><b>Write value syntax</b><br>
BOOL: TRUE/FALSE/1/0 · integers: <code>123</code>, <code>16#FF</code>, <code>2#1010</code> ·
REAL: <code>1.5</code> · TIME: <code>T#1H_30M_5S</code> · S5TIME: <code>S5T#2S_500MS</code> ·
CHAR: <code>A</code> · STRING: <code>text</code></p>
<p><b>PLC prerequisites</b><br>
S7-1200/1500: enable <i>Permit access with PUT/GET communication</i> in the CPU
protection settings and use <b>non-optimized</b> DBs (optimized DBs have no absolute addresses).
Typical rack/slot: S7-1200/1500 → 0/1 (or 0/0), S7-300 → 0/2, S7-400 → see hardware config.</p>
<p><b>SSH gateway</b><br>
Tick <i>via gateway</i> to reach PLCs through an on-site Linux server over SSH (port 102).
<i>Gateway…</i> generates the key and shows the line for the server's authorized_keys.</p>
<p><b>Signal injection</b><br>
Right-click a row → <i>Inject signal…</i> plays a CSV exported from the InfluxDB Data Explorer
(one series) into that address, on the recorded timestamps, optionally scaled and looped.</p>
<p style="color:#c33"><b>Warning:</b> writing to a running PLC changes the process.
Make sure it is safe before pressing Write.</p>
"""


class FormatDelegate(QStyledItemDelegate):
    """Editable combo box for the Display format column."""

    def createEditor(self, parent, option, index):
        cb = QComboBox(parent)
        cb.setEditable(True)
        cb.addItems(FORMAT_CHOICES)
        return cb

    def setEditorData(self, editor, index):
        editor.setCurrentText(index.data(Qt.EditRole) or "")

    def setModelData(self, editor, model, index):
        model.setData(index, editor.currentText(), Qt.EditRole)


class WatchTable(QTableView):
    """Table with Delete-to-clear and Excel-friendly copy/paste."""

    EDITABLE = (COL_NAME, COL_ADDR, COL_FMT, COL_WRITE)

    def keyPressEvent(self, event):
        if event.matches(QKeySequence.Copy):
            self._copy()
        elif event.matches(QKeySequence.Paste):
            self._paste()
        elif event.key() == Qt.Key_Delete and self.state() != QAbstractItemView.EditingState:
            for idx in self.selectedIndexes():
                if idx.column() in self.EDITABLE:
                    self.model().setData(idx, "", Qt.EditRole)
        else:
            super().keyPressEvent(event)

    def _copy(self):
        idxs = sorted(self.selectedIndexes(), key=lambda i: (i.row(), i.column()))
        if not idxs:
            return
        rows: dict[int, dict[int, str]] = {}
        for i in idxs:
            rows.setdefault(i.row(), {})[i.column()] = str(i.data(Qt.DisplayRole) or "")
        cols = sorted({i.column() for i in idxs})
        text = "\n".join("\t".join(r.get(c, "") for c in cols) for r in rows.values())
        QApplication.clipboard().setText(text)

    def _paste(self):
        text = QApplication.clipboard().text()
        cur = self.currentIndex()
        if not text or not cur.isValid():
            return
        model = self.model()
        lines = text.rstrip("\r\n").splitlines()
        for dr, line in enumerate(lines):
            for dc, cell in enumerate(line.split("\t")):
                row, col = cur.row() + dr, cur.column() + dc
                if col >= model.columnCount() or col not in self.EDITABLE:
                    continue
                # Model grows its trailing blank row as we fill it.
                if row < model.rowCount():
                    model.setData(model.index(row, col), cell, Qt.EditRole)


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("S7 R/W Tool")
        self.resize(980, 640)

        self.plc = PlcClient()
        self.poller: Poller | None = None
        self.injector: Injector | None = None
        self._inject_plan: InjectionPlan | None = None
        self.connected = False
        self.busy = False
        self.current_file: Path | None = None
        # SSH gateway: the session is kept across PLC connects; the forward is per connect.
        self.gateway: gw.Gateway | None = None
        self.forward: gw.Forward | None = None
        self._gw_passphrase: str | None = None  # memory only, never saved

        self.model = WatchModel(self)
        self.model.tagsChanged.connect(self._push_items_to_poller)
        self.model.tagsChanged.connect(self._check_injection_target)

        self._build_ui()
        self._restore_session()
        self._update_state()

    # ================================================================== UI

    def _build_ui(self) -> None:
        central = QWidget()
        root = QVBoxLayout(central)
        root.setContentsMargins(8, 8, 8, 4)

        # --- connection bar
        conn = QHBoxLayout()
        self.ip_edit = QLineEdit("192.168.0.1")
        self.ip_edit.setPlaceholderText("PLC IP address")
        self.ip_edit.setToolTip("PLC IP address. Add :port for a non-standard port, e.g. 127.0.0.1:112")
        self.ip_edit.setMaximumWidth(160)
        self.rack_spin = QSpinBox(); self.rack_spin.setRange(0, 7)
        self.slot_spin = QSpinBox(); self.slot_spin.setRange(0, 31); self.slot_spin.setValue(1)
        self.connect_btn = QPushButton("Connect")
        self.connect_btn.setMinimumWidth(100)
        self.connect_btn.clicked.connect(self._toggle_connect)
        self.ip_edit.returnPressed.connect(self._toggle_connect)
        self.led = QLabel("●")
        self.status_lbl = QLabel("Disconnected")
        conn.addWidget(QLabel("IP:")); conn.addWidget(self.ip_edit)
        conn.addWidget(QLabel("Rack:")); conn.addWidget(self.rack_spin)
        conn.addWidget(QLabel("Slot:")); conn.addWidget(self.slot_spin)
        self.gw_check = QCheckBox("via gateway")
        self.gw_check.setToolTip("Connect through the SSH gateway server (set it up with Gateway…)")
        self.gw_btn = QToolButton(); self.gw_btn.setText("Gateway…")
        self.gw_btn.setToolTip("SSH gateway settings, key and server setup text")
        self.gw_btn.clicked.connect(self._gateway_settings)
        conn.addWidget(self.gw_check); conn.addWidget(self.gw_btn)
        conn.addWidget(self.connect_btn)
        conn.addSpacing(8); conn.addWidget(self.led); conn.addWidget(self.status_lbl)
        conn.addStretch(1)
        about_btn = QToolButton(); about_btn.setText("?")
        about_btn.setToolTip("Help / PLC prerequisites")
        about_btn.clicked.connect(lambda: QMessageBox.about(self, "About S7 R/W Tool", ABOUT_TEXT))
        conn.addWidget(about_btn)
        root.addLayout(conn)

        # --- action bar
        act = QHBoxLayout()
        self.read_btn = QPushButton("Read once")
        self.read_btn.setShortcut("F5")
        self.read_btn.setToolTip("Read all rows once (F5)")
        self.read_btn.clicked.connect(self._read_once)
        self.cyclic_btn = QPushButton("Read cyclic")
        self.cyclic_btn.setCheckable(True)
        self.cyclic_btn.setToolTip("Monitor all rows continuously (F6)")
        self.cyclic_btn.setShortcut("F6")
        self.cyclic_btn.toggled.connect(self._toggle_cyclic)
        self.rate_spin = QSpinBox()
        self.rate_spin.setRange(50, 60000)
        self.rate_spin.setSingleStep(100)
        self.rate_spin.setValue(500)
        self.rate_spin.setSuffix(" ms")
        self.rate_spin.setToolTip("Poll rate for cyclic reading")
        self.rate_spin.valueChanged.connect(lambda v: self.poller and self.poller.set_interval(v))
        self.write_btn = QPushButton("Write")
        self.write_btn.setShortcut("F9")
        self.write_btn.setToolTip("Write every row that has a Modify value (F9)")
        self.write_btn.clicked.connect(lambda: self._write(None))
        act.addWidget(self.read_btn)
        act.addWidget(self.cyclic_btn)
        act.addWidget(QLabel("Poll rate:"))
        act.addWidget(self.rate_spin)
        act.addSpacing(16)
        act.addWidget(self.write_btn)
        self.stop_inject_btn = QPushButton("Stop injection")
        self.stop_inject_btn.setToolTip("Stop the running signal injection")
        self.stop_inject_btn.clicked.connect(lambda: self._stop_injection())
        act.addWidget(self.stop_inject_btn)
        act.addStretch(1)
        for text, tip, slot in (
            ("Insert row", "Insert an empty row above the selection", self._insert_row),
            ("Delete rows", "Delete the selected rows", self._delete_rows),
            ("Clear modify", "Clear all Modify values", lambda: self.model.clear_write_values()),
            ("Open…", "Load a table (.json or .csv)", self._open),
            ("Save…", "Save the table (.json or .csv)", self._save),
        ):
            b = QPushButton(text); b.setToolTip(tip); b.clicked.connect(slot)
            act.addWidget(b)
        root.addLayout(act)

        # --- table
        self.table = WatchTable()
        self.table.setModel(self.model)
        self.table.setItemDelegateForColumn(COL_FMT, FormatDelegate(self.table))
        self.actions = RowActionDelegate(lambda: self.model.rows, self._row_action_enabled, self.table)
        self.actions.clicked.connect(self._row_action)
        self.table.setItemDelegateForColumn(COL_ACTION, self.actions)
        self.table.setSelectionBehavior(QAbstractItemView.SelectItems)
        self.table.setEditTriggers(
            QAbstractItemView.DoubleClicked | QAbstractItemView.EditKeyPressed | QAbstractItemView.AnyKeyPressed
        )
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().setDefaultSectionSize(24)
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(QHeaderView.Interactive)
        hh.setSectionResizeMode(COL_WRITE, QHeaderView.Stretch)
        hh.setSectionResizeMode(COL_ACTION, QHeaderView.Fixed)
        hh.setStretchLastSection(False)
        for col, w in ((COL_NAME, 220), (COL_ADDR, 140), (COL_FMT, 120), (COL_VALUE, 200), (COL_ACTION, 136)):
            self.table.setColumnWidth(col, w)
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._context_menu)
        root.addWidget(self.table, 1)

        self.setCentralWidget(central)
        self.statusBar().showMessage("Ready")

        save_act = QAction(self); save_act.setShortcut(QKeySequence.Save)
        save_act.triggered.connect(self._save); self.addAction(save_act)
        open_act = QAction(self); open_act.setShortcut(QKeySequence.Open)
        open_act.triggered.connect(self._open); self.addAction(open_act)

    def _context_menu(self, pos) -> None:
        rows = self._selected_rows()
        m = QMenu(self)
        a = m.addAction("Write selected rows", lambda: self._write(rows))
        a.setEnabled(self.connected and not self.busy and bool(rows))
        a = m.addAction("Read once", self._read_once)
        a.setEnabled(self.connected and not self.busy)
        m.addSeparator()
        if self.injector is None:
            a = m.addAction("Inject signal…", self._start_injection)
            a.setEnabled(self.connected and len(rows) == 1 and self.model.rows[rows[0]].tag is not None)
        else:
            m.addAction("Stop injection", lambda: self._stop_injection())
        m.addSeparator()
        m.addAction("Insert row", self._insert_row)
        m.addAction("Delete rows", self._delete_rows).setEnabled(bool(rows))
        m.addAction("Clear modify values of selection", lambda: self.model.clear_write_values(rows))
        m.exec(self.table.viewport().mapToGlobal(pos))

    def _selected_rows(self) -> list[int]:
        return sorted({i.row() for i in self.table.selectedIndexes()})

    def _update_state(self) -> None:
        online = self.connected and not self.busy
        self.read_btn.setEnabled(online)
        self.write_btn.setEnabled(online)
        self.cyclic_btn.setEnabled(self.connected)
        self.stop_inject_btn.setEnabled(self.injector is not None)
        for w in (self.ip_edit, self.rack_spin, self.slot_spin, self.gw_check, self.gw_btn):
            w.setEnabled(not self.connected and not self.busy)
        self.connect_btn.setEnabled(not (self.busy and not self.connected))
        self.connect_btn.setText("Disconnect" if self.connected else "Connect")
        color = "#2a2" if self.connected else ("#d90" if self.busy else "#888")
        self.led.setStyleSheet(f"color: {color}; font-size: 16px;")
        self.table.viewport().update()  # row Write/Toggle buttons follow this state

    # ================================================================== connection

    def _toggle_connect(self) -> None:
        if self.connected:
            self._disconnect("Disconnected")
            return
        if self.busy:
            return
        ip, rack, slot = self.ip_edit.text().strip(), self.rack_spin.value(), self.slot_spin.value()
        if not ip:
            self.statusBar().showMessage("Enter the PLC IP address")
            return
        try:
            ip, port = split_host_port(ip)
        except ValueError as e:
            self.statusBar().showMessage(str(e))
            return
        self._connect(ip, rack, slot, self.gw_check.isChecked(), port)

    def _connect(self, ip: str, rack: int, slot: int, via_gateway: bool, port: int = S7_PORT) -> None:
        target = ip if port == S7_PORT else (f"[{ip}]:{port}" if ":" in ip else f"{ip}:{port}")
        if via_gateway:
            try:
                job = self._gateway_job(ip, rack, slot, port)
                where = f" via {self.gateway.cfg.host}"
            except gw.GatewayError as e:
                self.statusBar().showMessage(f"Gateway: {e}")
                return
        else:
            job, where = (lambda: (self.plc.connect(ip, rack, slot, port=port), None)), ""

        self.busy = True
        self.status_lbl.setText(f"Connecting to {target}{where} …")
        self._update_state()

        def done(result):
            info, self.forward = result
            self.busy = False
            self.connected = True
            self.status_lbl.setText(
                f"Connected to {target}{where} (R{rack}/S{slot}) · CPU {info.cpu_state} · PDU {info.pdu}"
            )
            self.statusBar().showMessage("Connected", 3000)
            self._update_state()

        def fail(e):
            self.busy = False
            self.connected = False
            self.status_lbl.setText("Disconnected")
            self._update_state()
            retry = lambda: self._connect(ip, rack, slot, via_gateway, port)  # noqa: E731
            if isinstance(e, gw.HostKeyUnknown):
                if self._confirm_host_key(e):
                    retry()
                else:
                    self.statusBar().showMessage("Host key not confirmed — not connected")
            elif isinstance(e, gw.PassphraseRequired):
                self._gw_passphrase = None
                pw, ok = QInputDialog.getText(
                    self, "Gateway key passphrase", f"{e}\n\nPassphrase:", QLineEdit.Password
                )
                if ok and pw:
                    self._gw_passphrase = pw
                    retry()
                else:
                    self.statusBar().showMessage("No passphrase — not connected")
            elif isinstance(e, gw.HostKeyMismatch):
                self.statusBar().showMessage("Gateway host key mismatch — not connected")
                QMessageBox.critical(self, "Gateway host key changed", str(e))
            else:
                self.statusBar().showMessage(f"Connection failed: {e}")

        run_in_background(job, done, fail)

    def _gateway_job(self, ip: str, rack: int, slot: int, port: int = S7_PORT):
        """Prepare a background job that connects the PLC through the SSH gateway."""
        cfg = load_gateway_config()
        if self.gateway is None or self.gateway.cfg != cfg:
            self._close_gateway()
            self.gateway = gw.Gateway(cfg)
        gateway, passphrase, plc = self.gateway, self._gw_passphrase, self.plc

        def job():
            gateway.connect(passphrase)  # no-op while the session is alive
            fwd = gateway.open_forward(ip, port)
            try:
                return plc.connect("127.0.0.1", rack, slot, port=fwd.local_port), fwd
            except BaseException:
                fwd.close()
                raise

        return job

    def _confirm_host_key(self, e: gw.HostKeyUnknown) -> bool:
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Question)
        box.setWindowTitle("Confirm gateway host key")
        box.setText(
            f"First connection to <b>{gw.host_label(e.host, e.port)}</b>.<br><br>"
            f"Server key ({e.key.get_name()}):<br><code>{gw.fingerprint(e.key)}</code><br><br>"
            "Compare it with the server's own fingerprint before trusting it:<br>"
            "<code>ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub</code><br><br>"
            "Trust and pin this key?"
        )
        box.setStandardButtons(QMessageBox.Yes | QMessageBox.No)
        box.setDefaultButton(QMessageBox.No)
        if box.exec() != QMessageBox.Yes:
            return False
        gw.pin_host_key(self.gateway.cfg, e.key)
        return True

    def _gateway_settings(self) -> None:
        dlg = GatewayDialog(load_gateway_config(), self)
        if dlg.exec() and self.gateway is not None and self.gateway.cfg != load_gateway_config():
            self._close_gateway()

    def _close_gateway(self) -> None:
        if self.gateway is not None:
            self.gateway.close()
            self.gateway = None
        self._gw_passphrase = None

    def _close_forward(self) -> None:
        if self.forward is not None:
            self.forward.close()
            self.forward = None

    def _disconnect(self, message: str) -> None:
        self._stop_injection()
        self._stop_poller()
        self.cyclic_btn.blockSignals(True)
        self.cyclic_btn.setChecked(False)
        self.cyclic_btn.blockSignals(False)
        self.plc.disconnect()
        self._close_forward()
        self.connected = False
        self.busy = False
        self.status_lbl.setText(message)
        self._update_state()

    def _connection_lost(self, msg: str) -> None:
        via_gateway = self.forward is not None
        self._disconnect("Connection lost")
        if via_gateway and not (self.gateway and self.gateway.alive):
            msg = f"SSH gateway session dropped ({msg})"
        self.statusBar().showMessage(f"Connection lost: {msg} — press Connect to retry")

    # ================================================================== reading

    def _read_once(self) -> None:
        if not self.connected or self.busy:
            return
        items = self.model.readable_items()
        if not items:
            self.statusBar().showMessage("No valid addresses to read", 3000)
            return
        self.busy = True
        self._update_state()

        def done(res):
            self.busy = False
            self.model.apply_results(res)
            n_err = sum(1 for _, e in res.values() if e)
            self.statusBar().showMessage(
                f"Read {len(res)} value(s)" + (f", {n_err} error(s)" if n_err else ""), 4000
            )
            self._update_state()

        def fail(e):
            self.busy = False
            self._update_state()
            if isinstance(e, ConnectionLost):
                self._connection_lost(str(e))
            else:
                self.statusBar().showMessage(f"Read failed: {e}")

        run_in_background(lambda: self.plc.read(items), done, fail)

    def _toggle_cyclic(self, on: bool) -> None:
        if on:
            if not self.connected:
                self.cyclic_btn.setChecked(False)
                return
            self.poller = Poller(self.plc, self.rate_spin.value(), self)
            self.poller.set_items(self.model.readable_items())
            self.poller.results.connect(self._on_poll_results)
            self.poller.lost.connect(self._connection_lost)
            self.poller.failed.connect(self._on_poll_failed)
            self.poller.start()
            self.cyclic_btn.setText("Stop cyclic")
            self.statusBar().showMessage("Monitoring…")
        else:
            self._stop_poller()
            self.statusBar().showMessage("Monitoring stopped", 3000)

    def _stop_poller(self) -> None:
        if self.poller is not None:
            self.poller.stop()
            self.poller.wait(5000)
            self.poller.deleteLater()
            self.poller = None
        self.cyclic_btn.setText("Read cyclic")

    def _push_items_to_poller(self) -> None:
        if self.poller is not None:
            self.poller.set_items(self.model.readable_items())

    def _on_poll_results(self, res, ms: float) -> None:
        self.model.apply_results(res)
        n_err = sum(1 for _, e in res.values() if e)
        self.statusBar().showMessage(
            f"Monitoring · {len(res)} value(s) · cycle {ms:.0f} ms" + (f" · {n_err} error(s)" if n_err else "")
        )

    def _on_poll_failed(self, msg: str) -> None:
        self.cyclic_btn.setChecked(False)
        self.statusBar().showMessage(f"Monitoring stopped: {msg}")

    # ================================================================== writing

    def _write(self, rows: list[int] | None) -> None:
        if not self.connected or self.busy:
            return
        candidates = [
            r for i, r in enumerate(self.model.rows)
            if (rows is None or i in rows) and r.write.strip()
        ]
        if not candidates:
            self.statusBar().showMessage("Nothing to write — enter a Modify value first", 4000)
            return

        items, problems = [], {}
        for r in candidates:
            if r.inject:
                problems[r.id] = "Signal injection running on this row"
                continue
            if r.tag is None:
                problems[r.id] = r.parse_error or "No valid address"
                continue
            try:
                items.append((r.id, r.tag, encode(r.tag, r.write)))
            except AddressError as e:
                problems[r.id] = f"Modify value: {e}"
        if problems:
            # All-or-nothing: do not send anything if any row is invalid.
            self.statusBar().showMessage(f"Nothing written: {len(problems)} invalid row(s)")
            self._report_rows("Nothing written", "Fix these rows first — no value was sent to the PLC:", problems)
            return

        self.busy = True
        self._update_state()

        def done(errors):
            self.busy = False
            self._update_state()
            if errors:
                self.statusBar().showMessage(
                    f"Wrote {len(items) - len(errors)} of {len(items)} value(s), {len(errors)} failed"
                )
            else:
                self.statusBar().showMessage(f"Wrote {len(items)} value(s)", 4000)
            if self.poller is None:
                self._read_once()
            if errors:
                self._report_rows("Write errors", "The PLC rejected these writes:", errors)

        def fail(e):
            self.busy = False
            self._update_state()
            if isinstance(e, ConnectionLost):
                self._connection_lost(str(e))
            else:
                self.statusBar().showMessage(f"Write failed: {e}")

        run_in_background(lambda: self.plc.write(items), done, fail)

    # ------------------------------------------------------------------ per-row buttons

    def _row_action_enabled(self, row, action: str) -> bool:
        if row is None or row.tag is None or row.inject or not self.connected or self.busy:
            return False
        if action == WRITE:
            return bool(row.write.strip())
        return action == TOGGLE and row.tag.fmt == "BOOL"

    def _row_action(self, row_id: int, action: str) -> None:
        idx = next((i for i, r in enumerate(self.model.rows) if r.id == row_id), None)
        if idx is None:
            return
        if action == WRITE:
            self._write([idx])
        elif action == TOGGLE:
            self._toggle_bool(row_id)

    def _toggle_bool(self, row_id: int) -> None:
        """Read the bit fresh, then write the opposite with a bit-level write."""
        row = self.model.row_by_id(row_id)
        if not self.connected or self.busy or row is None or row.tag is None or row.inject:
            return
        if row.tag.fmt != "BOOL":
            return
        tag, label = row.tag, row.address + (f" ({row.name})" if row.name.strip() else "")
        plc = self.plc

        def job():
            value, err = plc.read([(row_id, tag)])[row_id]
            if err:
                raise RuntimeError(f"read failed: {err}")
            new = "FALSE" if value == "TRUE" else "TRUE"
            errors = plc.write([(row_id, tag, encode(tag, new))])
            if errors:
                raise RuntimeError(f"write failed: {errors[row_id]}")
            return value, plc.read([(row_id, tag)])

        def done(result):
            old, readback = result
            self.busy = False
            self.model.apply_results(readback)
            self._update_state()
            now, err = readback[row_id]
            self.statusBar().showMessage(f"{label}: {old} → {now or err}", 6000)

        def fail(e):
            self.busy = False
            self._update_state()
            if isinstance(e, ConnectionLost):
                self._connection_lost(str(e))
            else:
                self.statusBar().showMessage(f"Toggle {label}: {e}")
                QMessageBox.warning(self, "Toggle failed", f"{label}: {e}")

        self.busy = True
        self._update_state()
        run_in_background(job, done, fail)

    def _report_rows(self, title: str, intro: str, problems: dict) -> None:
        lines = []
        for i, r in enumerate(self.model.rows, start=1):
            if r.id in problems:
                label = f"{r.address or '(no address)'}" + (f" ({r.name})" if r.name.strip() else "")
                lines.append(f"Row {i}: {label} — {problems[r.id]}")
        QMessageBox.warning(self, title, intro + "\n\n" + "\n".join(lines))

    # ================================================================== signal injection

    def _start_injection(self) -> None:
        rows = self._selected_rows()
        if not self.connected or self.injector is not None or len(rows) != 1:
            return
        row = self.model.rows[rows[0]]
        if row.tag is None:
            return
        if row.tag.fmt not in INJECTABLE_FORMATS:
            QMessageBox.warning(self, "Inject signal", f"A signal cannot be written to a {row.tag.fmt} address.")
            return
        target = row.address + (f" ({row.name})" if row.name.strip() else "")
        plc_label = self.ip_edit.text().strip() + (" (via gateway)" if self.forward else "")
        dlg = InjectDialog(target, row.tag, plc_label, self)
        if not dlg.exec() or dlg.plan is None:
            return
        # The row may have changed while the dialog was open.
        row = self.model.row_by_id(row.id)
        if row is None or row.tag != dlg.tag or not self.connected:
            self.statusBar().showMessage("Injection not started: the row or connection changed")
            return

        plan = dlg.plan
        inj = Injector(
            self.plc, row.id, row.tag, plan.signal.times, plan.payloads, plan.signal.period,
            loop=plan.loop, speed=plan.speed, end_payload=plan.end_payload, parent=self,
        )
        inj.progress.connect(lambda p, inj=inj: self._on_injection_progress(inj, p))
        inj.ended.connect(lambda reason, inj=inj: self._injection_done(inj, reason))
        inj.failed.connect(lambda msg, inj=inj: self._injection_done(inj, msg))
        inj.lost.connect(lambda msg, inj=inj: self._on_injection_lost(inj, msg))
        self.injector, self._inject_plan = inj, plan
        self.model.set_inject_text(row.id, f"▶ {plan.path.name} starting…")
        inj.start()
        hint = "" if self.poller else " — turn on Read cyclic to see the read-back"
        self.statusBar().showMessage(f"Injecting {plan.path.name} into {row.address}{hint}")
        self._update_state()

    def _stop_injection(self, why: str = "") -> None:
        """Stop synchronously (the end value, if any, is written first)."""
        inj = self.injector
        if inj is None:
            return
        inj.stop()
        inj.wait(5000)
        reason = inj.outcome or "Stopped (still writing; it ends after the current write)"
        self._injection_done(inj, f"{reason} — {why}" if why else reason)

    def _injection_done(self, inj: Injector, reason: str) -> None:
        if inj is not self.injector:
            return  # already handled (e.g. a queued signal after a synchronous stop)
        self.injector, self._inject_plan = None, None
        self.model.set_inject_text(inj.key, "")
        if inj.isFinished():
            inj.deleteLater()
        else:  # pragma: no cover - a write hung past the wait timeout
            inj.finished.connect(inj.deleteLater)
        self.statusBar().showMessage(f"Signal injection ended: {reason}")
        self._update_state()

    def _on_injection_lost(self, inj: Injector, msg: str) -> None:
        if inj is not self.injector:
            return
        self._injection_done(inj, f"connection lost ({msg})")
        self._connection_lost(msg)

    def _on_injection_progress(self, inj: Injector, p: Progress) -> None:
        plan = self._inject_plan
        if inj is not self.injector or plan is None:
            return
        sig = plan.signal
        pos = p.elapsed - p.loop * sig.period
        written = value_text(inj.tag, plan.values[p.index])
        if inj.tag.fmt == "REAL":
            written = f"{plan.values[p.index]:.7g}"
        text = f"▶ {plan.path.name} · {pos:.1f} / {sig.duration:.1f} s · {written}"
        if plan.loop:
            text += f" · pass {p.loop + 1}"
        if p.skipped:
            text += f" · {p.skipped} skipped"
        self.model.set_inject_text(inj.key, text)

    def _check_injection_target(self) -> None:
        inj = self.injector
        if inj is None:
            return
        row = self.model.row_by_id(inj.key)
        if row is None or row.tag != inj.tag:
            self._stop_injection("the target row was changed or removed")

    # ================================================================== rows

    def _insert_row(self) -> None:
        rows = self._selected_rows()
        self.model.insert_row(rows[0] if rows else len(self.model.rows) - 1)

    def _delete_rows(self) -> None:
        rows = self._selected_rows()
        if rows:
            self.model.remove_rows(rows)

    # ================================================================== files

    def _session_dict(self) -> dict:
        return {
            "connection": {
                "ip": self.ip_edit.text().strip(),
                "rack": self.rack_spin.value(),
                "slot": self.slot_spin.value(),
                "poll_ms": self.rate_spin.value(),
            },
            "rows": self.model.to_list(),
        }

    def _apply_session(self, data: dict) -> None:
        c = data.get("connection") or {}
        if c.get("ip"):
            self.ip_edit.setText(str(c["ip"]))
        if "rack" in c:
            self.rack_spin.setValue(int(c["rack"]))
        if "slot" in c:
            self.slot_spin.setValue(int(c["slot"]))
        if "poll_ms" in c:
            self.rate_spin.setValue(int(c["poll_ms"]))
        self.model.load_list(data.get("rows") or [])

    def _open(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Open watch table", str(self.current_file or ""), "Watch tables (*.json *.csv);;All files (*)"
        )
        if not path:
            return
        p = Path(path)
        # Read the file first, so a bad file never costs the connection.
        try:
            if p.suffix.lower() == ".csv":
                with p.open(newline="", encoding="utf-8-sig") as f:
                    sample = f.read(2048); f.seek(0)
                    dialect = csv.Sniffer().sniff(sample, delimiters=",;\t") if sample else csv.excel
                    rows = [
                        {k.strip().lower(): (v or "") for k, v in row.items() if k}
                        for row in csv.DictReader(f, dialect=dialect)
                    ]
                data = None
            else:
                data = json.loads(p.read_text(encoding="utf-8"))
                if not isinstance(data, dict):
                    raise ValueError("not a watch table (expected a JSON object)")
        except Exception as e:
            QMessageBox.warning(self, "Open failed", f"Could not load {path}:\n{e}")
            return
        if not self._release_connection_for_load(p.name):
            return
        try:
            if data is None:
                self.model.load_list(rows)
            else:
                self._apply_session(data)
            self.current_file = p
            self.setWindowTitle(f"S7 R/W Tool — {p.name}")
            self.statusBar().showMessage(f"Loaded {p}", 4000)
        except Exception as e:
            QMessageBox.warning(self, "Open failed", f"Could not load {path}:\n{e}")

    def _release_connection_for_load(self, name: str) -> bool:
        """A loaded table replaces the rows and (JSON) the connection settings, so it
        must not stay attached to the current PLC. Ask, then disconnect."""
        if self.busy and not self.connected:
            self.statusBar().showMessage("Connecting… wait until it finishes before opening a table")
            return False
        if not self.connected:
            return True
        what = "Cyclic reading, the signal injection and the connection" if self.injector else (
            "Cyclic reading and the connection" if self.poller else "The connection")
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Question)
        box.setWindowTitle("Open watch table")
        box.setText(
            f"Connected to <b>{self.ip_edit.text().strip()}</b>.<br><br>"
            f"Opening <b>{name}</b> replaces the table and may change the PLC address. "
            f"{what} will be stopped first.<br><br>Disconnect and open?"
        )
        box.setStandardButtons(QMessageBox.Yes | QMessageBox.No)
        box.setDefaultButton(QMessageBox.No)
        if box.exec() != QMessageBox.Yes:
            self.statusBar().showMessage("Not opened — still connected", 4000)
            return False
        self._disconnect("Disconnected (table opened)")
        return True

    def _save(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self, "Save watch table", str(self.current_file or "watchtable.json"),
            "JSON (*.json);;CSV (*.csv)",
        )
        if not path:
            return
        try:
            p = Path(path)
            if p.suffix.lower() == ".csv":
                buf = io.StringIO()
                w = csv.DictWriter(buf, fieldnames=["name", "address", "format", "write"])
                w.writeheader()
                w.writerows(self.model.to_list())
                p.write_text(buf.getvalue(), encoding="utf-8-sig")
            else:
                if not p.suffix:
                    p = p.with_suffix(".json")
                p.write_text(json.dumps(self._session_dict(), indent=2), encoding="utf-8")
            self.current_file = p
            self.setWindowTitle(f"S7 R/W Tool — {p.name}")
            self.statusBar().showMessage(f"Saved {p}", 4000)
        except Exception as e:
            QMessageBox.warning(self, "Save failed", f"Could not save {path}:\n{e}")

    def _restore_session(self) -> None:
        s = QSettings()
        raw = s.value("session")
        if raw:
            try:
                self._apply_session(json.loads(raw))
            except Exception:
                pass
        self.gw_check.setChecked(s.value("gateway/enabled", False, type=bool))
        geo = s.value("geometry")
        if geo is not None:
            self.restoreGeometry(geo)

    def closeEvent(self, event) -> None:
        self._stop_injection()
        self._stop_poller()
        self.plc.disconnect()
        self._close_forward()
        self._close_gateway()
        s = QSettings()
        s.setValue("gateway/enabled", self.gw_check.isChecked())
        s.setValue("session", json.dumps(self._session_dict()))
        s.setValue("geometry", self.saveGeometry())
        super().closeEvent(event)
