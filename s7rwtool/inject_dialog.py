"""Dialog that loads a recorded signal and sets up its injection into one tag."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QSettings
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from .address import AddressError, Tag, encode
from .injection import MIN_WRITE_INTERVAL, SignalData, SignalError, load_influx_csv, prepare, value_text


@dataclass
class InjectionPlan:
    path: Path
    signal: SignalData
    values: tuple[float, ...]    # after scale/offset
    payloads: list[bytes]
    loop: bool
    speed: float
    end_payload: bytes | None
    end_text: str                # "" = hold the last value


class InjectDialog(QDialog):
    def __init__(self, target: str, tag: Tag, plc_label: str, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Inject signal")
        self.setMinimumWidth(560)
        self.tag = tag
        self.plc_label = plc_label
        self.signal: SignalData | None = None
        self.path: Path | None = None
        self.plan: InjectionPlan | None = None

        form = QFormLayout()
        form.addRow("Target:", QLabel(f"<b>{target}</b> ({tag.fmt}) on {plc_label}"))

        file_row = QHBoxLayout()
        self.file_edit = QLineEdit(); self.file_edit.setReadOnly(True)
        self.file_edit.setPlaceholderText("InfluxDB CSV export (Data Explorer → CSV), one series")
        browse = QPushButton("Browse…"); browse.clicked.connect(self._browse)
        file_row.addWidget(self.file_edit, 1); file_row.addWidget(browse)
        form.addRow("Signal file:", _wrap(file_row))

        self.info_lbl = QLabel("No file loaded")
        self.info_lbl.setWordWrap(True)
        form.addRow("", self.info_lbl)

        self.scale_spin = _double_spin(1.0)
        self.offset_spin = _double_spin(0.0)
        form.addRow("Scale:", self.scale_spin)
        form.addRow("Offset:", self.offset_spin)
        form.addRow("", QLabel("Written value = recorded value × scale + offset"))

        self.speed_spin = QDoubleSpinBox()
        self.speed_spin.setRange(0.1, 100.0); self.speed_spin.setDecimals(2)
        self.speed_spin.setSingleStep(0.5); self.speed_spin.setValue(1.0); self.speed_spin.setSuffix(" ×")
        form.addRow("Playback speed:", self.speed_spin)

        self.loop_check = QCheckBox("Repeat the signal until stopped"); self.loop_check.setChecked(True)
        form.addRow("Loop:", self.loop_check)

        end_row = QHBoxLayout()
        self.end_combo = QComboBox(); self.end_combo.addItems(["Hold the last value", "Write this value:"])
        self.end_edit = QLineEdit(); self.end_edit.setPlaceholderText("e.g. 0")
        end_row.addWidget(self.end_combo); end_row.addWidget(self.end_edit, 1)
        form.addRow("When it ends:", _wrap(end_row))

        self.summary_lbl = QLabel(); self.summary_lbl.setWordWrap(True)

        self.buttons = QDialogButtonBox(QDialogButtonBox.Cancel)
        self.start_btn = self.buttons.addButton("Start injection", QDialogButtonBox.AcceptRole)
        self.buttons.accepted.connect(self._accept)
        self.buttons.rejected.connect(self.reject)

        warn = QLabel(
            "<span style='color:#c33'><b>Warning:</b> the signal is written to the running PLC "
            "until it ends or you press Stop injection.</span>"
        )
        warn.setWordWrap(True)

        root = QVBoxLayout(self)
        root.addLayout(form)
        root.addWidget(self.summary_lbl)
        root.addWidget(warn)
        root.addWidget(self.buttons)

        for w in (self.scale_spin, self.offset_spin, self.speed_spin):
            w.valueChanged.connect(self._validate)
        self.loop_check.toggled.connect(self._validate)
        self.end_combo.currentIndexChanged.connect(self._validate)
        self.end_edit.textChanged.connect(self._validate)
        self._validate()

    # ------------------------------------------------------------------ actions

    def _browse(self) -> None:
        s = QSettings()
        start = str(self.path or s.value("inject/last_dir", ""))
        path, _ = QFileDialog.getOpenFileName(self, "Open signal", start, "CSV files (*.csv);;All files (*)")
        if path:
            s.setValue("inject/last_dir", str(Path(path).parent))
            self.load(path)

    def load(self, path: str | Path) -> None:
        self.path = Path(path)
        self.file_edit.setText(str(self.path))
        try:
            self.signal = load_influx_csv(self.path)
        except (OSError, SignalError) as e:
            self.signal = None
            self.info_lbl.setText(f"<span style='color:#c33'>{e}</span>")
        else:
            sig = self.signal
            lo, med, hi = sig.spacing
            notes = []
            if sig.blanks:
                notes.append(f"{sig.blanks} empty value(s) hold the previous value")
            if sig.duplicates:
                notes.append(f"{sig.duplicates} repeated timestamp(s), last kept")
            self.info_lbl.setText(
                f"{sig.label}<br>{sig.count} samples over {sig.duration:.1f} s · "
                f"spacing {lo:g} / {med:g} / {hi:g} s (min / median / max)<br>"
                f"recorded range {min(sig.values):g} … {max(sig.values):g} · "
                f"jump at loop {sig.loop_jump:+g}"
                + ("<br>" + "; ".join(notes) if notes else "")
            )
        self._validate()

    def _validate(self) -> None:
        self.end_edit.setEnabled(self.end_combo.currentIndex() == 1)
        self.plan = None
        self.start_btn.setEnabled(False)
        if self.signal is None:
            self.summary_lbl.setText("")
            return
        sig = self.signal
        values = sig.transformed(self.scale_spin.value(), self.offset_spin.value())
        try:
            payloads = prepare(self.tag, values)
            end_payload, end_text = None, ""
            if self.end_combo.currentIndex() == 1:
                end_text = self.end_edit.text().strip()
                try:
                    end_payload = encode(self.tag, end_text)
                except AddressError as e:
                    raise SignalError(f"End value: {e}") from None
        except SignalError as e:
            self.summary_lbl.setText(f"<span style='color:#c33'>Cannot inject: {e}</span>")
            return

        speed = self.speed_spin.value()
        loop = self.loop_check.isChecked()
        lo_txt = value_text(self.tag, min(values))
        hi_txt = value_text(self.tag, max(values))
        text = (
            f"Will write values {lo_txt} … {hi_txt} to the target, one every "
            f"~{sig.spacing[1] / speed:g} s, "
            + (f"repeating every {sig.period / speed:.1f} s." if loop else f"for {sig.duration / speed:.1f} s.")
        )
        if sig.spacing[0] / speed < MIN_WRITE_INTERVAL:
            text += (
                f"<br><span style='color:#d90'>Some samples are closer than "
                f"{MIN_WRITE_INTERVAL * 1000:.0f} ms and will be skipped.</span>"
            )
        self.summary_lbl.setText(text)
        self.plan = InjectionPlan(self.path, sig, values, payloads, loop, speed, end_payload, end_text)
        self.start_btn.setEnabled(True)

    def _accept(self) -> None:
        if self.plan is not None:
            self.accept()


def _double_spin(value: float) -> QDoubleSpinBox:
    w = QDoubleSpinBox()
    w.setRange(-1e9, 1e9)
    w.setDecimals(6)
    w.setValue(value)
    return w


def _wrap(layout) -> QWidget:
    w = QWidget()
    layout.setContentsMargins(0, 0, 0, 0)
    w.setLayout(layout)
    return w
