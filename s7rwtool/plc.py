"""Thread-safe wrapper around snap7.Client for absolute-address reads/writes."""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import Hashable, Iterable

from snap7 import Client, WordLen
from snap7.error import S7ConnectionError, S7Error, S7TimeoutError

from .address import Tag, decode

#: Gap (bytes) up to which two neighbouring tags are fetched in one request.
MERGE_GAP = 32

S7_PORT = 102


def split_host_port(text: str) -> tuple[str, int]:
    """'192.168.0.1' -> (ip, 102); '127.0.0.1:112' -> (ip, 112); '[::1]:112' for IPv6."""
    t = text.strip()
    host, port_text = t, None
    if t.startswith("["):
        end = t.find("]")
        if end < 0:
            raise ValueError("Missing ']' in the address")
        host, rest = t[1:end], t[end + 1:]
        if rest:
            if not rest.startswith(":"):
                raise ValueError(f"Unexpected text after ']': {rest}")
            port_text = rest[1:]
    elif t.count(":") == 1:
        host, port_text = t.split(":")
    host = host.strip()
    if not host:
        raise ValueError("Enter the PLC IP address")
    if port_text is None:
        return host, S7_PORT
    if not port_text.strip().isdigit() or not 1 <= int(port_text) <= 65535:
        raise ValueError(f"Port must be 1..65535, not '{port_text}'")
    return host, int(port_text)


class ConnectionLost(Exception):
    """The PLC link dropped; the caller should go to the disconnected state."""


@dataclass
class Block:
    area: object
    db: int
    start: int
    end: int
    members: list[tuple[Hashable, Tag]] = field(default_factory=list)

    @property
    def size(self) -> int:
        return self.end - self.start


def plan_blocks(items: Iterable[tuple[Hashable, Tag]], max_len: int, gap: int = MERGE_GAP) -> list[Block]:
    """Merge tags of the same area/DB into as few contiguous reads as possible."""
    groups: dict[tuple, list[tuple[Hashable, Tag]]] = {}
    for key, tag in items:
        groups.setdefault((tag.area, tag.db), []).append((key, tag))

    blocks: list[Block] = []
    for (area, db), members in groups.items():
        members.sort(key=lambda kt: kt[1].byte)
        cur: Block | None = None
        for key, tag in members:
            if (
                cur is not None
                and tag.byte <= cur.end + gap
                and max(cur.end, tag.end) - cur.start <= max_len
            ):
                cur.end = max(cur.end, tag.end)
                cur.members.append((key, tag))
            else:
                cur = Block(area, db, tag.byte, tag.end, [(key, tag)])
                blocks.append(cur)
    return blocks


@dataclass
class ConnectInfo:
    pdu: int
    cpu_state: str


class PlcClient:
    def __init__(self) -> None:
        self._client = Client()
        self._lock = threading.RLock()
        self._pdu = 240

    # ------------------------------------------------------------------ connection

    def connect(self, ip: str, rack: int, slot: int, port: int = S7_PORT) -> ConnectInfo:
        with self._lock:
            try:
                self._client.disconnect()
            except Exception:
                pass
            self._client = Client()
            self._client.connect(ip, rack, slot, port)
            self._pdu = self._client.get_pdu_length() or 240
            try:
                state = self._client.get_cpu_state()
            except Exception:
                state = "unknown"
            return ConnectInfo(self._pdu, _pretty_state(state))

    def disconnect(self) -> None:
        with self._lock:
            try:
                self._client.disconnect()
            except Exception:
                pass

    @property
    def connected(self) -> bool:
        with self._lock:
            try:
                return bool(self._client.get_connected())
            except Exception:
                return False

    # ------------------------------------------------------------------ read

    def read(self, items: list[tuple[Hashable, Tag]]) -> dict[Hashable, tuple[str | None, str | None]]:
        """Read all tags. Returns key -> (value, error)."""
        results: dict[Hashable, tuple[str | None, str | None]] = {}
        if not items:
            return results
        with self._lock:
            # S7 read response overhead is 18 bytes of the PDU.
            for block in plan_blocks(items, max(self._pdu - 18, 1)):
                try:
                    data = self._read_area(block.area, block.db, block.start, block.size)
                except _RecoverableError:
                    # Block failed (e.g. one tag beyond DB end): retry per tag
                    # so only the bad rows are flagged.
                    for key, tag in block.members:
                        try:
                            buf = self._read_area(tag.area, tag.db, tag.byte, tag.size)
                            results[key] = (decode(tag, buf), None)
                        except _RecoverableError as e:
                            results[key] = (None, _short_error(e.__cause__ or e))
                    continue
                for key, tag in block.members:
                    try:
                        results[key] = (decode(tag, data, tag.byte - block.start), None)
                    except Exception as e:  # decode error
                        results[key] = (None, str(e))
        return results

    def _read_area(self, area, db: int, start: int, size: int) -> bytearray:
        try:
            return self._client.read_area(area, db, start, size)
        except (S7ConnectionError, S7TimeoutError, OSError) as e:
            raise ConnectionLost(_short_error(e)) from e
        except S7Error as e:
            self._check_alive(e)
            raise _RecoverableError() from e

    # ------------------------------------------------------------------ write

    def write(self, items: list[tuple[Hashable, Tag, bytes]]) -> dict[Hashable, str]:
        """Write pre-encoded values; returns key -> error for failed rows.

        BOOLs use bit-level access so the neighbouring bits in the same byte
        are never touched (no read-modify-write race with the PLC program).
        """
        errors: dict[Hashable, str] = {}
        with self._lock:
            for key, tag, data in items:
                try:
                    if tag.fmt == "BOOL":
                        self._client.write_area(
                            tag.area, tag.db, tag.byte * 8 + tag.bit, bytearray(data), WordLen.Bit
                        )
                    else:
                        self._client.write_area(tag.area, tag.db, tag.byte, bytearray(data))
                except (S7ConnectionError, S7TimeoutError, OSError) as e:
                    raise ConnectionLost(_short_error(e)) from e
                except S7Error as e:
                    self._check_alive(e)
                    errors[key] = _short_error(e)
        return errors

    def _check_alive(self, e: Exception) -> None:
        try:
            alive = self._client.get_connected()
        except Exception:
            alive = False
        if not alive:
            raise ConnectionLost(_short_error(e)) from e


class _RecoverableError(Exception):
    pass


def _short_error(e: BaseException) -> str:
    msg = str(e).strip() or type(e).__name__
    for prefix in ("Read operation failed: ", "Write operation failed: "):
        if msg.startswith(prefix):
            msg = msg[len(prefix):]
    return msg


def _pretty_state(state: str) -> str:
    s = str(state)
    if s.startswith("S7CpuStatus"):
        s = s[len("S7CpuStatus"):]
    return s.upper()
