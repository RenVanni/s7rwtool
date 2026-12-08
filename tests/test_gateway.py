"""SSH gateway: key generation, host key pinning and the forwarder end to end.

The end-to-end tests run a paramiko ``ServerInterface`` as a stand-in for the site's sshd.
It accepts ``direct-tcpip`` to any destination (like ``PermitOpen *:102``), records what was
requested, and connects the channel to snap7's built-in ``Server`` instead.
"""

import io
import logging
import socket
import struct
import sys
import threading

import paramiko
import pytest
from snap7 import Server, SrvArea

from s7rwtool import gateway as gw
from s7rwtool.address import parse
from s7rwtool.plc import ConnectionLost, PlcClient


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# ====================================================================== pure helpers


def test_generate_key_plain(tmp_path):
    path = tmp_path / "sub" / "id"
    line = gw.generate_key(path, comment="s7rwtool@test 2026-12-08")
    assert line.startswith("ssh-ed25519 AAAA") and line.endswith("s7rwtool@test 2026-12-08")
    assert gw.read_public_key(path) == line
    key = paramiko.Ed25519Key.from_private_key_file(str(path))
    assert line.split()[1] == key.get_base64()
    if sys.platform != "win32":  # Windows has no POSIX modes; the profile folder's ACL applies
        assert (path.stat().st_mode & 0o777) == 0o600
    with pytest.raises(gw.GatewayError):
        gw.generate_key(path)  # never overwrite


def test_generate_key_passphrase(tmp_path):
    path = tmp_path / "id"
    gw.generate_key(path, passphrase="s3cret")
    with pytest.raises(paramiko.PasswordRequiredException):
        paramiko.Ed25519Key.from_private_key_file(str(path))
    assert paramiko.Ed25519Key.from_private_key_file(str(path), password="s3cret").get_name() == "ssh-ed25519"


def test_authorized_keys_line():
    line = gw.authorized_keys_line("ssh-ed25519 AAAAkey s7rwtool@x")
    assert line == "restrict,port-forwarding ssh-ed25519 AAAAkey s7rwtool@x"
    assert "\n" not in line


def test_fingerprint_matches_openssh_format(tmp_path):
    gw.generate_key(tmp_path / "id")
    k = paramiko.PKey.from_path(tmp_path / "id")
    fp = gw.fingerprint(k)
    assert fp.startswith("SHA256:") and not fp.endswith("=") and len(fp) == 7 + 43
    assert fp == k.fingerprint  # paramiko's own SHA256 form agrees


def test_host_label():
    assert gw.host_label("gw", 22) == "gw"
    assert gw.host_label("gw", 2222) == "[gw]:2222"


# ====================================================================== test sshd


class _Iface(paramiko.ServerInterface):
    def __init__(self, sshd):
        self.sshd = sshd

    def get_allowed_auths(self, username):
        return "publickey"

    def check_auth_publickey(self, username, key):
        if username == self.sshd.user and key.asbytes() in self.sshd.authorized:
            return paramiko.AUTH_SUCCESSFUL
        return paramiko.AUTH_FAILED

    def check_channel_request(self, kind, chanid):
        return paramiko.OPEN_FAILED_ADMINISTRATIVELY_PROHIBITED

    def check_channel_direct_tcpip_request(self, chanid, origin, destination):
        self.sshd.requested.append(destination)
        if destination[1] != 102:  # PermitOpen *:102
            return paramiko.OPEN_FAILED_ADMINISTRATIVELY_PROHIBITED
        return paramiko.OPEN_SUCCEEDED


class FakeSshd:
    """Minimal sshd: public key auth + direct-tcpip, every channel goes to ``backend``."""

    def __init__(self, backend: tuple[str, int], user="plcproxy"):
        self.backend = backend
        self.user = user
        self.authorized: set[bytes] = set()
        self.requested: list[tuple[str, int]] = []
        self.host_key = paramiko.Ed25519Key.from_private_key(io.StringIO(_new_pem()))
        self.transports: list[paramiko.Transport] = []
        self.sock = socket.socket()
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(8)
        self.port = self.sock.getsockname()[1]
        self._stop = False
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        while not self._stop:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._session, args=(conn,), daemon=True).start()

    def _session(self, conn):
        t = paramiko.Transport(conn)
        self.transports.append(t)
        t.add_server_key(self.host_key)
        try:
            t.start_server(server=_Iface(self))
        except Exception:
            return
        while t.is_active():
            chan = t.accept(timeout=0.5)
            if chan is None:
                continue
            threading.Thread(target=self._bridge, args=(chan,), daemon=True).start()

    def _bridge(self, chan):
        up = socket.create_connection(self.backend)
        gw._pump(up, chan, threading.Event())
        up.close()

    def drop_sessions(self):
        for t in self.transports:
            t.close()

    def close(self):
        self._stop = True
        self.sock.close()
        self.drop_sessions()


def _new_pem() -> str:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    return Ed25519PrivateKey.generate().private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.OpenSSH, serialization.NoEncryption()
    ).decode()


@pytest.fixture()
def site(tmp_path):
    """snap7 Server + fake sshd + a generated client key; host key not pinned yet."""
    logging.getLogger("snap7").setLevel(logging.CRITICAL)
    logging.getLogger("paramiko").setLevel(logging.CRITICAL)
    s7_port = _free_port()
    srv = Server(log=False)
    db1 = bytearray(64)
    srv.register_area(SrvArea.DB, 1, db1)
    srv.start(tcp_port=s7_port)

    sshd = FakeSshd(("127.0.0.1", s7_port))
    key_path = tmp_path / "gateway_ed25519"
    line = gw.generate_key(key_path)
    sshd.authorized.add(paramiko.PKey.from_path(key_path).asbytes())
    cfg = gw.GatewayConfig(
        host="127.0.0.1", port=sshd.port, key_path=str(key_path),
        known_hosts=str(tmp_path / "known_hosts"),
    )
    yield cfg, sshd, db1, line
    sshd.close()
    srv.stop()


def _pinned(cfg, sshd):
    gw.pin_host_key(cfg, sshd.host_key)
    return cfg


# ====================================================================== end to end


def test_unknown_host_key_then_pin(site):
    cfg, sshd, _, _ = site
    g = gw.Gateway(cfg)
    with pytest.raises(gw.HostKeyUnknown) as ei:
        g.connect()
    assert gw.fingerprint(ei.value.key) == gw.fingerprint(sshd.host_key)
    assert sshd.authorized and not g.alive  # nothing authenticated yet
    gw.pin_host_key(cfg, ei.value.key)
    known = open(cfg.known_hosts).read()
    assert f"[127.0.0.1]:{cfg.port} ssh-ed25519 " in known
    g.connect()
    assert g.alive
    g.close()
    assert not g.alive


def test_host_key_mismatch_refused(site):
    cfg, sshd, _, _ = site
    other = paramiko.Ed25519Key.from_private_key(io.StringIO(_new_pem()))
    gw.pin_host_key(cfg, other)
    with pytest.raises(gw.HostKeyMismatch):
        gw.Gateway(cfg).connect()


def test_forget_host_key(site):
    cfg, sshd, _, _ = site
    _pinned(cfg, sshd)
    assert gw.pinned_key(cfg) is not None
    assert gw.forget_host_key(cfg) is True
    assert gw.pinned_key(cfg) is None
    assert gw.forget_host_key(cfg) is False


def test_read_write_through_tunnel(site):
    cfg, sshd, db1, _ = site
    g = gw.Gateway(_pinned(cfg, sshd))
    g.connect()
    fwd = g.open_forward("192.168.10.20")
    assert sshd.requested == [("192.168.10.20", 102)]
    plc = PlcClient()
    try:
        info = plc.connect("127.0.0.1", 0, 1, port=fwd.local_port)
        assert info.cpu_state == "RUN"
        db1[0:2] = struct.pack(">h", -42)
        assert plc.read([("a", parse("DB1.DBW0"))])["a"] == ("-42", None)
        assert plc.write([("b", parse("DB1.DBW2"), struct.pack(">h", 1234))]) == {}
        assert struct.unpack(">h", db1[2:4])[0] == 1234
    finally:
        plc.disconnect()
        fwd.close()

    # Switching PLCs reuses the SSH session.
    fwd2 = g.open_forward("192.168.10.21")
    try:
        plc.connect("127.0.0.1", 0, 1, port=fwd2.local_port)
        assert plc.read([("a", parse("DB1.DBW0"))])["a"] == ("-42", None)
        assert sshd.requested[-1] == ("192.168.10.21", 102)
        assert len(sshd.transports) == 1
    finally:
        plc.disconnect()
        fwd2.close()
        g.close()


def test_any_address_is_forwarded_as_given(site):
    """No range check in the app: the server's sshd decides what it may reach."""
    cfg, sshd, _, _ = site
    g = gw.Gateway(_pinned(cfg, sshd))
    g.connect()
    try:
        for ip in ("10.0.0.5", " 172.16.1.2 ", "plc-line3.local"):
            g.open_forward(ip).close()
        assert sshd.requested == [("10.0.0.5", 102), ("172.16.1.2", 102), ("plc-line3.local", 102)]
        with pytest.raises(gw.GatewayError):
            g.open_forward("  ")
    finally:
        g.close()


def test_missing_key_file(site, tmp_path):
    cfg, sshd, _, _ = site
    cfg.key_path = str(tmp_path / "nope")
    with pytest.raises(gw.GatewayError, match="not found"):
        gw.Gateway(_pinned(cfg, sshd)).connect()


def test_server_refusal_is_reported(site):
    cfg, sshd, _, _ = site
    g = gw.Gateway(_pinned(cfg, sshd))
    g.connect()
    try:
        with pytest.raises(gw.GatewayError, match="refused"):
            g.open_forward("192.168.0.1", port=80)  # not in PermitOpen
    finally:
        g.close()


def test_session_drop_raises_connection_lost(site):
    cfg, sshd, _, _ = site
    g = gw.Gateway(_pinned(cfg, sshd))
    g.connect()
    fwd = g.open_forward("192.168.0.1")
    plc = PlcClient()
    try:
        plc.connect("127.0.0.1", 0, 1, port=fwd.local_port)
        sshd.drop_sessions()
        with pytest.raises(ConnectionLost):
            for _ in range(20):  # the drop is noticed on the next request
                plc.read([("a", parse("DB1.DBW0"))])
        assert not g.alive
    finally:
        plc.disconnect()
        fwd.close()
        g.close()


def test_passphrase_required_then_ok(site, tmp_path):
    cfg, sshd, _, _ = site
    key_path = tmp_path / "enc"
    gw.generate_key(key_path, passphrase="pw")
    sshd.authorized = {paramiko.PKey.from_path(key_path, password=b"pw").asbytes()}
    cfg.key_path = str(key_path)
    g = gw.Gateway(_pinned(cfg, sshd))
    with pytest.raises(gw.PassphraseRequired):
        g.connect()
    with pytest.raises(gw.PassphraseRequired, match="Wrong"):
        g.connect(passphrase="nope")
    g.connect(passphrase="pw")
    assert g.alive
    g.close()


def test_unauthorized_key(site):
    cfg, sshd, _, _ = site
    sshd.authorized.clear()
    with pytest.raises(gw.GatewayError, match="authentication failed"):
        gw.Gateway(_pinned(cfg, sshd)).connect()


def test_gateway_requires_host():
    with pytest.raises(gw.GatewayError):
        gw.Gateway(gw.GatewayConfig(host=""))
