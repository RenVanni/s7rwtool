"""Gateway settings dialog: server, key generation and the text to paste on the server."""

from __future__ import annotations

from PySide6.QtCore import QSettings
from PySide6.QtGui import QFontDatabase
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
)

from . import gateway as gw


def load_gateway_config() -> gw.GatewayConfig:
    """Only host, port, user, key path, range and the agent flag are stored; never secrets."""
    s = QSettings()
    d = gw.GatewayConfig()
    return gw.GatewayConfig(
        host=str(s.value("gateway/host", d.host)),
        port=int(s.value("gateway/port", d.port)),
        user=str(s.value("gateway/user", d.user)),
        key_path=str(s.value("gateway/key_path", d.key_path)),
        allowed_range=str(s.value("gateway/allowed_range", d.allowed_range)),
        allow_agent=s.value("gateway/allow_agent", d.allow_agent, type=bool),
    )


def save_gateway_config(cfg: gw.GatewayConfig) -> None:
    s = QSettings()
    s.setValue("gateway/host", cfg.host)
    s.setValue("gateway/port", cfg.port)
    s.setValue("gateway/user", cfg.user)
    s.setValue("gateway/key_path", cfg.key_path)
    s.setValue("gateway/allowed_range", cfg.allowed_range)
    s.setValue("gateway/allow_agent", cfg.allow_agent)


class GatewayDialog(QDialog):
    def __init__(self, cfg: gw.GatewayConfig, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("SSH gateway")
        self.resize(720, 560)

        self.host_edit = QLineEdit(cfg.host)
        self.host_edit.setPlaceholderText("gateway server name or IP")
        self.port_spin = QSpinBox(); self.port_spin.setRange(1, 65535); self.port_spin.setValue(cfg.port)
        self.user_edit = QLineEdit(cfg.user)
        self.key_edit = QLineEdit(cfg.key_path)
        self.key_edit.setPlaceholderText(str(gw.default_key_path()))
        browse = QPushButton("Browse…"); browse.clicked.connect(self._browse_key)
        self.range_edit = QLineEdit(cfg.allowed_range)
        self.range_edit.setToolTip(
            "PLC addresses allowed through the gateway. The server allows port 102 on any host,\n"
            "so this check in the app is the only range limit."
        )
        self.agent_check = QCheckBox("Try SSH agent keys first (Windows OpenSSH agent / Pageant)")
        self.agent_check.setChecked(cfg.allow_agent)

        key_row = QHBoxLayout(); key_row.addWidget(self.key_edit, 1); key_row.addWidget(browse)
        form = QFormLayout()
        form.addRow("Host:", self.host_edit)
        form.addRow("SSH port:", self.port_spin)
        form.addRow("User:", self.user_edit)
        form.addRow("Private key:", key_row)
        form.addRow("Allowed PLC range:", self.range_edit)
        form.addRow("", self.agent_check)

        self.gen_btn = QPushButton("Generate key…"); self.gen_btn.clicked.connect(self._generate)
        forget_btn = QPushButton("Forget host key"); forget_btn.clicked.connect(self._forget)
        forget_btn.setToolTip("Remove the pinned server key; the next connect asks to confirm it again")
        copy_btn = QPushButton("Copy server text"); copy_btn.clicked.connect(self._copy)
        btn_row = QHBoxLayout()
        for b in (self.gen_btn, forget_btn): btn_row.addWidget(b)
        btn_row.addStretch(1); btn_row.addWidget(copy_btn)

        self.setup_text = QPlainTextEdit(); self.setup_text.setReadOnly(True)
        self.setup_text.setFont(QFontDatabase.systemFont(QFontDatabase.FixedFont))
        self.setup_text.setLineWrapMode(QPlainTextEdit.NoWrap)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)

        lay = QVBoxLayout(self)
        lay.addLayout(form)
        lay.addLayout(btn_row)
        lay.addWidget(QLabel("Server setup (paste on the gateway server as root):"))
        lay.addWidget(self.setup_text, 1)
        lay.addWidget(buttons)

        self.key_edit.textChanged.connect(self._refresh)
        self.user_edit.textChanged.connect(self._refresh)
        self._refresh()

    # ------------------------------------------------------------------

    def config(self) -> gw.GatewayConfig:
        return gw.GatewayConfig(
            host=self.host_edit.text().strip(),
            port=self.port_spin.value(),
            user=self.user_edit.text().strip() or gw.DEFAULT_USER,
            key_path=self.key_edit.text().strip(),
            allowed_range=self.range_edit.text().strip(),
            allow_agent=self.agent_check.isChecked(),
        )

    def _refresh(self) -> None:
        cfg = self.config()
        key = cfg.key_file()
        self.gen_btn.setEnabled(not key.exists())
        try:
            line = gw.read_public_key(key)
        except OSError:
            self.setup_text.setPlainText(
                f"No public key at {key}.pub.\nPress \"Generate key…\" to create one."
            )
            return
        self.setup_text.setPlainText(gw.server_setup_text(line, cfg.user))

    def _browse_key(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Private key", str(self.config().key_file().parent))
        if path:
            self.key_edit.setText(path)

    def _generate(self) -> None:
        key = self.config().key_file()
        pw, ok = QInputDialog.getText(
            self, "Key passphrase",
            "Passphrase for the new key (leave empty for none).\n"
            "It is asked on connect and kept only in memory:",
            QLineEdit.Password,
        )
        if not ok:
            return
        if pw:
            again, ok = QInputDialog.getText(self, "Key passphrase", "Repeat the passphrase:", QLineEdit.Password)
            if not ok:
                return
            if again != pw:
                QMessageBox.warning(self, "Key passphrase", "The passphrases do not match. No key was created.")
                return
        try:
            gw.generate_key(key, pw or None)
        except Exception as e:
            QMessageBox.warning(self, "Generate key", f"Could not create {key}:\n{e}")
            return
        self._refresh()
        QMessageBox.information(
            self, "Generate key",
            f"Created {key}.\nThe private key never leaves this computer. "
            "Copy the server text below to the gateway server.",
        )

    def _forget(self) -> None:
        cfg = self.config()
        if not cfg.host:
            return
        if gw.forget_host_key(cfg):
            QMessageBox.information(self, "Host key", f"Forgot the host key of {gw.host_label(cfg.host, cfg.port)}.")
        else:
            QMessageBox.information(self, "Host key", "No pinned host key for this server.")

    def _copy(self) -> None:
        QApplication.clipboard().setText(self.setup_text.toPlainText())

    def _accept(self) -> None:
        try:
            gw.parse_range(self.range_edit.text())
        except gw.GatewayError as e:
            QMessageBox.warning(self, "SSH gateway", str(e))
            return
        save_gateway_config(self.config())
        self.accept()
