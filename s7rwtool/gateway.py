"""SSH gateway: reach PLCs through an on-site Linux server by SSH local forwarding.

The server's sshd does the forwarding (``direct-tcpip`` to ``<ip>:102``). The server only
has an ``authorized_keys`` line and an ``sshd_config`` ``Match`` block with
``PermitOpen *:102``. OpenSSH cannot express a CIDR there, so **the allowed PLC range is
enforced only here**, in :func:`check_target`, before any channel is opened.

snap7 owns its socket, so each forward is a ``127.0.0.1:<ephemeral>`` listener bridged to an
SSH channel; ``PlcClient.connect("127.0.0.1", rack, slot, port=fwd.local_port)`` uses it.

No Qt in this module.
"""

from __future__ import annotations

import base64
import hashlib
import ipaddress
import os
import socket
import socketserver
import sys
import threading
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import paramiko
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

DEFAULT_RANGE = "192.168.0.0/16"
DEFAULT_USER = "plcproxy"
S7_PORT = 102
KEEPALIVE_S = 30
CONNECT_TIMEOUT_S = 10.0


# ====================================================================== errors


class GatewayError(Exception):
    """Base class for gateway problems shown to the user."""


class TargetNotAllowed(GatewayError):
    """The PLC address is not a literal IP inside the allowed range."""


class HostKeyUnknown(GatewayError):
    """The server's host key is not pinned yet; the user must confirm it."""

    def __init__(self, host: str, port: int, key: paramiko.PKey) -> None:
        self.host, self.port, self.key = host, port, key
        super().__init__(f"Unknown host key for {host_label(host, port)}: {fingerprint(key)}")


class HostKeyMismatch(GatewayError):
    """The server presented a different key than the pinned one."""


class PassphraseRequired(GatewayError):
    """The private key is encrypted and no agent key was accepted."""


# ====================================================================== paths


def config_dir() -> Path:
    """Per-user app config folder (``%APPDATA%\\s7rwtool``, ``~/.config/s7rwtool``)."""
    if sys.platform == "win32" and os.environ.get("APPDATA"):
        base = Path(os.environ["APPDATA"])
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return base / "s7rwtool"


def default_key_path() -> Path:
    return config_dir() / "gateway_ed25519"


def default_known_hosts() -> Path:
    return config_dir() / "known_hosts"


# ====================================================================== config


@dataclass
class GatewayConfig:
    host: str = ""
    port: int = 22
    user: str = DEFAULT_USER
    key_path: str = ""
    allowed_range: str = DEFAULT_RANGE
    known_hosts: str = ""
    #: Try keys from an SSH agent (Windows OpenSSH agent / Pageant / ssh-agent) first.
    allow_agent: bool = True

    def key_file(self) -> Path:
        return Path(self.key_path) if self.key_path else default_key_path()

    def known_hosts_file(self) -> Path:
        return Path(self.known_hosts) if self.known_hosts else default_known_hosts()


def parse_range(allowed_range: str) -> ipaddress.IPv4Network:
    try:
        net = ipaddress.ip_network(allowed_range.strip(), strict=True)
    except ValueError as e:
        raise GatewayError(f"Invalid allowed range {allowed_range!r}: {e}") from None
    if not isinstance(net, ipaddress.IPv4Network):
        raise GatewayError("The allowed range must be an IPv4 network")
    return net


def check_target(ip: str, allowed_range: str = DEFAULT_RANGE) -> str:
    """Return the normalised IP if it may be reached through the gateway.

    Hostnames are refused: the server would resolve them, so they could point anywhere.
    """
    net = parse_range(allowed_range)
    try:
        addr = ipaddress.ip_address(ip.strip())
    except ValueError:
        raise TargetNotAllowed(f"{ip!r} is not an IP address (hostnames are not allowed via the gateway)") from None
    if addr not in net:
        raise TargetNotAllowed(f"{addr} is outside the allowed gateway range {net}")
    return str(addr)


# ====================================================================== keys


def generate_key(path: Path, passphrase: str | None = None, comment: str | None = None) -> str:
    """Create an ed25519 key pair in OpenSSH format; return the public key line.

    The private key file is created with mode 0600 (on Windows it inherits the ACL of the
    user's profile folder). Existing files are never overwritten.
    """
    path = Path(path)
    pub_path = path.with_name(path.name + ".pub")
    if path.exists() or pub_path.exists():
        raise GatewayError(f"{path} already exists")
    path.parent.mkdir(parents=True, exist_ok=True)
    key = Ed25519PrivateKey.generate()
    enc = (
        serialization.BestAvailableEncryption(passphrase.encode())
        if passphrase
        else serialization.NoEncryption()
    )
    private = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.OpenSSH, enc)
    public = key.public_key().public_bytes(serialization.Encoding.OpenSSH, serialization.PublicFormat.OpenSSH)
    if comment is None:
        comment = f"s7rwtool@{socket.gethostname()} {date.today().isoformat()}"
    line = f"{public.decode()} {comment}".strip()

    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(private)
    pub_path.write_text(line + "\n", encoding="ascii")
    return line


def read_public_key(path: Path) -> str:
    """The public key line saved next to the private key by :func:`generate_key`."""
    pub_path = Path(path).with_name(Path(path).name + ".pub")
    return pub_path.read_text(encoding="ascii").strip()


def server_setup_text(public_line: str, user: str = DEFAULT_USER) -> str:
    """Text the admin pastes on the gateway server. Nothing else is installed there."""
    return f"""\
# 1. Create the gateway user (no shell):
sudo useradd -m -s /usr/sbin/nologin {user}
sudo install -d -m 700 -o {user} -g {user} /home/{user}/.ssh

# 2. /home/{user}/.ssh/authorized_keys (owner {user}, mode 600) — one line:
restrict,port-forwarding {public_line}

# 3. At the END of /etc/ssh/sshd_config (after all global settings):
Match User {user}
    AllowTcpForwarding local
    PermitOpen *:{S7_PORT}
    PermitTTY no
    X11Forwarding no
    AllowAgentForwarding no
    ForceCommand /usr/sbin/nologin

# 4. Check and reload:
sudo sshd -t && sudo systemctl reload sshd    # Debian/Ubuntu: ssh instead of sshd
sudo sshd -T -C user={user},host=x,addr=1.2.3.4 | grep -iE 'permitopen|allowtcpforwarding'
#    expected: allowtcpforwarding local / permitopen *:{S7_PORT}

# Note: sshd allows port {S7_PORT} on any host the server can reach. The range limit
# ({DEFAULT_RANGE} by default) is enforced by S7 R/W Tool, not by the server.
"""


def fingerprint(key: paramiko.PKey) -> str:
    """OpenSSH-style ``SHA256:...`` fingerprint."""
    digest = hashlib.sha256(key.asbytes()).digest()
    return "SHA256:" + base64.b64encode(digest).decode().rstrip("=")


# ====================================================================== host keys


def host_label(host: str, port: int) -> str:
    """known_hosts entry name: ``host`` for port 22, else ``[host]:port``."""
    return host if port == 22 else f"[{host}]:{port}"


def _load_known_hosts(path: Path) -> paramiko.HostKeys:
    hk = paramiko.HostKeys()
    if path.exists():
        hk.load(str(path))
    return hk


def pinned_key(cfg: GatewayConfig) -> paramiko.PKey | None:
    entry = _load_known_hosts(cfg.known_hosts_file()).lookup(host_label(cfg.host, cfg.port))
    if not entry:
        return None
    return next(iter(entry.values()), None)


def fetch_host_key(cfg: GatewayConfig, timeout: float = CONNECT_TIMEOUT_S) -> paramiko.PKey:
    """Do a key exchange only (no auth) and return the server's host key."""
    sock = socket.create_connection((cfg.host, cfg.port), timeout=timeout)
    t = paramiko.Transport(sock)
    try:
        t.start_client(timeout=timeout)
        return t.get_remote_server_key()
    finally:
        t.close()


def pin_host_key(cfg: GatewayConfig, key: paramiko.PKey) -> None:
    """Store the confirmed host key in the app's own known_hosts file."""
    path = cfg.known_hosts_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    hk = _load_known_hosts(path)
    label = host_label(cfg.host, cfg.port)
    hk.pop(label, None)
    hk.add(label, key.get_name(), key)
    hk.save(str(path))


def forget_host_key(cfg: GatewayConfig) -> bool:
    path = cfg.known_hosts_file()
    hk = _load_known_hosts(path)
    if hk.pop(host_label(cfg.host, cfg.port), None) is None:
        return False
    hk.save(str(path))
    return True


# ====================================================================== forwarding


class Forward:
    """``127.0.0.1:<local_port>`` listener; every accepted socket gets its own channel."""

    def __init__(self, transport: paramiko.Transport, dest: tuple[str, int]) -> None:
        self._transport = transport
        self._dest = dest
        self._closed = threading.Event()
        self._conns: set = set()
        self._lock = threading.Lock()
        # Open the first channel now so "administratively prohibited" / "connect failed"
        # is reported here, instead of as an anonymous socket error inside snap7.
        self._pending: paramiko.Channel | None = self._open_channel(("127.0.0.1", 0))

        fwd = self

        class Handler(socketserver.BaseRequestHandler):
            def handle(self) -> None:
                fwd._serve(self.request)

        class Server(socketserver.ThreadingTCPServer):
            daemon_threads = True
            allow_reuse_address = False

        self._server = Server(("127.0.0.1", 0), Handler)
        self.local_port: int = self._server.server_address[1]
        threading.Thread(target=self._server.serve_forever, daemon=True, name="gw-forward").start()

    def _open_channel(self, src: tuple[str, int]) -> paramiko.Channel:
        try:
            return self._transport.open_channel("direct-tcpip", self._dest, src, timeout=CONNECT_TIMEOUT_S)
        except paramiko.ChannelException as e:
            raise GatewayError(
                f"Gateway refused {self._dest[0]}:{self._dest[1]}: {e.text or e}"
            ) from e
        except paramiko.SSHException as e:
            raise GatewayError(f"Gateway channel to {self._dest[0]}:{self._dest[1]} failed: {e}") from e

    def _serve(self, sock: socket.socket) -> None:
        if self._closed.is_set():
            return
        with self._lock:
            chan, self._pending = self._pending, None
        try:
            if chan is None:
                chan = self._open_channel(sock.getpeername())
        except GatewayError:
            return  # socket is closed by socketserver; snap7 sees a connection error
        with self._lock:
            self._conns.add((sock, chan))
        try:
            _pump(sock, chan, self._closed)
        finally:
            with self._lock:
                self._conns.discard((sock, chan))
            chan.close()

    def close(self) -> None:
        if self._closed.is_set():
            return
        self._closed.set()
        self._server.shutdown()
        self._server.server_close()
        with self._lock:
            if self._pending is not None:
                self._pending.close()
                self._pending = None
            conns = list(self._conns)
        for sock, chan in conns:
            chan.close()
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass


def _pump(sock: socket.socket, chan: paramiko.Channel, closed: threading.Event) -> None:
    """Copy both directions until either side closes."""

    def chan_to_sock() -> None:
        try:
            while True:
                data = chan.recv(65536)
                if not data:
                    break
                sock.sendall(data)
        except OSError:
            pass
        finally:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    t = threading.Thread(target=chan_to_sock, daemon=True, name="gw-pump")
    t.start()
    try:
        while not closed.is_set():
            data = sock.recv(65536)
            if not data:
                break
            chan.sendall(data)
    except OSError:
        pass
    finally:
        chan.close()
    t.join(timeout=2)


# ====================================================================== gateway


def _load_key(path: Path, passphrase: str | None) -> paramiko.PKey:
    """Load any OpenSSH private key; raise PassphraseRequired if it is encrypted."""
    try:
        return paramiko.PKey.from_path(path, password=passphrase.encode() if passphrase else None)
    except (TypeError, paramiko.PasswordRequiredException) as e:
        # cryptography: "Key is password-protected, but password was not provided."
        raise PassphraseRequired(str(e)) from e


class Gateway:
    """One SSH session to the gateway server; forwards are opened on demand."""

    def __init__(self, cfg: GatewayConfig) -> None:
        if not cfg.host:
            raise GatewayError("No gateway host configured")
        parse_range(cfg.allowed_range)
        self.cfg = cfg
        self._client: paramiko.SSHClient | None = None
        self._lock = threading.Lock()

    @property
    def alive(self) -> bool:
        t = self._client.get_transport() if self._client else None
        return bool(t and t.is_active())

    def connect(self, passphrase: str | None = None) -> None:
        """Open the SSH session. Must not run on the GUI thread.

        Raises :class:`HostKeyUnknown` if the host key is not pinned yet (the caller asks
        the user, calls :func:`pin_host_key`, then retries), :class:`HostKeyMismatch`, or
        :class:`PassphraseRequired`.
        """
        cfg = self.cfg
        with self._lock:
            if self.alive:
                return
            self._close_client()

            if pinned_key(cfg) is None:
                raise HostKeyUnknown(cfg.host, cfg.port, fetch_host_key(cfg))

            key_file = cfg.key_file()
            pkey: paramiko.PKey | None = None
            encrypted = False
            if key_file.exists():
                try:
                    pkey = _load_key(key_file, passphrase)
                except PassphraseRequired:
                    encrypted = True
                except (paramiko.SSHException, ValueError) as e:
                    if passphrase:
                        raise PassphraseRequired(f"Wrong passphrase for {key_file}") from e
                    raise GatewayError(f"Cannot load key {key_file}: {e}") from e
            elif not cfg.allow_agent:
                raise GatewayError(f"Key file {key_file} not found — generate one in Gateway settings")
            if encrypted and not cfg.allow_agent:
                raise PassphraseRequired(f"Key {key_file} is encrypted — enter its passphrase")

            client = paramiko.SSHClient()
            client.load_host_keys(str(cfg.known_hosts_file()))
            client.set_missing_host_key_policy(paramiko.RejectPolicy())
            try:
                client.connect(
                    cfg.host,
                    port=cfg.port,
                    username=cfg.user,
                    pkey=pkey,
                    allow_agent=cfg.allow_agent,
                    look_for_keys=False,
                    timeout=CONNECT_TIMEOUT_S,
                    banner_timeout=CONNECT_TIMEOUT_S,
                    auth_timeout=CONNECT_TIMEOUT_S,
                )
            except paramiko.BadHostKeyException as e:
                client.close()
                raise HostKeyMismatch(
                    f"Host key of {host_label(cfg.host, cfg.port)} CHANGED: got {fingerprint(e.key)}, "
                    f"pinned {fingerprint(e.expected_key)}. Possible man-in-the-middle; not connecting."
                ) from e
            except paramiko.AuthenticationException as e:
                client.close()
                if encrypted:
                    raise PassphraseRequired(f"Key {key_file} is encrypted — enter its passphrase") from e
                raise GatewayError(f"Gateway authentication failed for {cfg.user}@{cfg.host}: {e}") from e
            except (paramiko.SSHException, OSError) as e:
                client.close()
                raise GatewayError(f"Cannot reach gateway {cfg.host}:{cfg.port}: {e}") from e

            client.get_transport().set_keepalive(KEEPALIVE_S)
            self._client = client

    def open_forward(self, ip: str, port: int = S7_PORT) -> Forward:
        """Check the target against the allowed range, then bridge a local port to it."""
        target = check_target(ip, self.cfg.allowed_range)
        t = self._client.get_transport() if self._client else None
        if not (t and t.is_active()):
            raise GatewayError("Gateway session is not connected")
        return Forward(t, (target, port))

    def _close_client(self) -> None:
        if self._client is not None:
            self._client.close()
            self._client = None

    def close(self) -> None:
        with self._lock:
            self._close_client()

