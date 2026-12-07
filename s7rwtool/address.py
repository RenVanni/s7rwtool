"""Absolute S7 address parsing plus value decoding/encoding.

Supported address forms (case-insensitive, English or German mnemonics):

    DB1.DBX0.0  DB1.DBB2  DB1.DBW4  DB1.DBD8     (also "DB1.X0.0", "DB1,B2")
    M10.3  MB10  MW10  MD10
    I0.0 / E0.0   IB0 / EB0   IW0 / EW0   ID0 / ED0
    Q0.0 / A0.0   QB0 / AB0   QW0 / AW0   QD0 / AD0

The address tells *where* the data lives (area, DB, byte, bit) and its width
(X = bit, B = 1 byte, W = 2 bytes, D = 4 bytes). The *format* tells how to
interpret those bytes (INT vs. WORD vs. HEX, REAL vs. DINT, ...).
"""

from __future__ import annotations

import re
import struct
from dataclasses import dataclass

from snap7 import Area


class AddressError(ValueError):
    """Raised for malformed addresses, incompatible formats or bad write values."""


# --------------------------------------------------------------------------- formats

# name -> (width letter it is valid with, byte size, struct code or None)
_FORMATS: dict[str, tuple[str, int, str | None]] = {
    "BOOL": ("X", 1, None),
    "BYTE": ("B", 1, "B"),
    "CHAR": ("B", 1, None),
    "SINT": ("B", 1, "b"),
    "USINT": ("B", 1, "B"),
    "WORD": ("W", 2, "H"),
    "INT": ("W", 2, "h"),
    "UINT": ("W", 2, "H"),
    "DWORD": ("D", 4, "I"),
    "DINT": ("D", 4, "i"),
    "UDINT": ("D", 4, "I"),
    "REAL": ("D", 4, "f"),
    # display-only variants, valid with any of B/W/D
    "HEX": ("BWD", 0, None),
    "BIN": ("BWD", 0, None),
}

#: Formats offered in the UI drop-down (STRING[n] is typed by the user).
FORMAT_CHOICES = [
    "BOOL", "BYTE", "WORD", "DWORD", "HEX", "BIN",
    "SINT", "USINT", "INT", "UINT", "DINT", "UDINT",
    "REAL", "CHAR", "STRING[20]",
]

#: Default format for each width letter (mirrors TIA's defaults closely enough).
DEFAULT_FORMAT = {"X": "BOOL", "B": "BYTE", "W": "INT", "D": "REAL"}

_WIDTH_BYTES = {"B": 1, "W": 2, "D": 4}
_UNSIGNED_STRUCT = {1: "B", 2: "H", 4: "I"}

_STRING_RE = re.compile(r"^STRING\s*\[\s*(\d{1,3})\s*\]$")


def normalize_format(fmt: str) -> str:
    fmt = fmt.strip().upper()
    m = _STRING_RE.match(fmt)
    if m:
        n = int(m.group(1))
        if not 1 <= n <= 254:
            raise AddressError("STRING length must be 1..254")
        return f"STRING[{n}]"
    if fmt == "STRING":
        return "STRING[254]"
    if fmt not in _FORMATS:
        raise AddressError(f"Unknown format '{fmt}'")
    return fmt


# --------------------------------------------------------------------------- addresses

_AREA_NAMES = {
    "M": Area.MK,
    "I": Area.PE, "E": Area.PE,
    "Q": Area.PA, "A": Area.PA,
}

_DB_RE = re.compile(
    r"^DB\s*(\d+)\s*[.,]\s*(?:DB)?\s*([XBWD])\s*(\d+)(?:\.(\d+))?$"
)
_AREA_RE = re.compile(r"^([MIEQA])\s*([XBWD]?)\s*(\d+)(?:\.(\d+))?$")


@dataclass(frozen=True)
class Tag:
    """A fully resolved, readable/writable PLC variable."""

    area: Area
    db: int          # DB number (0 for non-DB areas)
    byte: int        # start byte
    bit: int         # bit 0..7 (only meaningful for BOOL)
    size: int        # number of bytes occupied
    fmt: str         # normalized format
    width: str       # X / B / W / D

    @property
    def end(self) -> int:
        return self.byte + self.size


def _parse_location(address: str) -> tuple[Area, int, str, int, int]:
    """Return (area, db, width, byte, bit) from an address string."""
    text = address.strip().upper().replace(" ", "")
    if not text:
        raise AddressError("Empty address")

    m = _DB_RE.match(text)
    if m:
        db, width, byte, bit = int(m.group(1)), m.group(2), int(m.group(3)), m.group(4)
        area = Area.DB
        if db < 1 or db > 65535:
            raise AddressError("DB number must be 1..65535")
    else:
        m = _AREA_RE.match(text)
        if not m:
            raise AddressError(f"Cannot parse address '{address.strip()}'")
        area = _AREA_NAMES[m.group(1)]
        db = 0
        width = m.group(2) or "X"
        byte, bit = int(m.group(3)), m.group(4)

    if width == "X":
        if bit is None:
            raise AddressError("Bit address needs a bit number, e.g. M10.3")
        bit = int(bit)
        if not 0 <= bit <= 7:
            raise AddressError("Bit number must be 0..7")
    else:
        if bit is not None:
            raise AddressError(f"{width} address cannot have a bit number")
        bit = 0
    if byte > 65535:
        raise AddressError("Byte offset too large")
    return area, db, width, byte, bit


def default_format(address: str) -> str:
    """Best-guess format for an address (raises AddressError if unparseable)."""
    return DEFAULT_FORMAT[_parse_location(address)[2]]


def format_fits(address: str, fmt: str) -> bool:
    try:
        parse(address, fmt)
        return True
    except AddressError:
        return False


def parse(address: str, fmt: str | None = None) -> Tag:
    """Resolve an address + format into a Tag. ``fmt`` defaults by width."""
    area, db, width, byte, bit = _parse_location(address)
    fmt = normalize_format(fmt) if fmt and fmt.strip() else DEFAULT_FORMAT[width]

    m = _STRING_RE.match(fmt)
    if m:
        if width != "B":
            raise AddressError("STRING needs a byte address, e.g. DB1.DBB10")
        size = int(m.group(1)) + 2
    else:
        allowed, size, _ = _FORMATS[fmt]
        if width not in allowed:
            raise AddressError(f"Format {fmt} does not fit a {width} address")
        if size == 0:  # HEX / BIN take width from the address
            size = _WIDTH_BYTES[width]
    return Tag(area=area, db=db, byte=byte, bit=bit, size=size, fmt=fmt, width=width)


# --------------------------------------------------------------------------- decode

def decode(tag: Tag, buf: bytes | bytearray, offset: int = 0) -> str:
    """Render the tag's value from ``buf`` (which holds tag.byte at ``offset``)."""
    raw = bytes(buf[offset: offset + tag.size])
    if len(raw) < tag.size:
        raise AddressError("Short read")
    fmt = tag.fmt

    if fmt == "BOOL":
        return "TRUE" if (raw[0] >> tag.bit) & 1 else "FALSE"
    if fmt in ("BYTE", "WORD", "DWORD", "HEX"):
        return "16#" + raw.hex().upper()
    if fmt == "BIN":
        bits = "".join(f"{b:08b}" for b in raw)
        return "2#" + "_".join(bits[i:i + 4] for i in range(0, len(bits), 4))
    if fmt == "CHAR":
        return repr_char(raw[0])
    if fmt == "REAL":
        v = struct.unpack(">f", raw)[0]
        return f"{v:.7g}"
    if fmt.startswith("STRING"):
        max_len = tag.size - 2
        cur = min(raw[1], max_len)
        return "'" + raw[2:2 + cur].decode("latin-1") + "'"
    code = _FORMATS[fmt][2]
    return str(struct.unpack(">" + code, raw)[0])


def repr_char(b: int) -> str:
    if 32 <= b < 127 or b >= 160:
        return "'" + chr(b) + "'"
    return f"'${b:02X}'"


# --------------------------------------------------------------------------- encode

def _parse_int(text: str) -> int:
    t = text.strip().upper().replace("_", "")
    try:
        for prefix, base in (("16#", 16), ("0X", 16), ("2#", 2), ("0B", 2), ("8#", 8)):
            if t.startswith(prefix):
                return int(t[len(prefix):], base)
            if t.startswith("-" + prefix):
                return -int(t[len(prefix) + 1:], base)
        return int(t, 10)
    except ValueError:
        raise AddressError(f"'{text.strip()}' is not an integer") from None


def _unquote(text: str) -> str:
    t = text
    if len(t) >= 2 and t[0] == t[-1] and t[0] in "'\"":
        t = t[1:-1]
    return t


def encode(tag: Tag, text: str) -> bytes:
    """Convert a user-typed value into the bytes to write.

    For BOOL the result is a single byte 0/1 meant for a bit-level write.
    """
    fmt = tag.fmt
    if not text.strip():
        raise AddressError("Empty write value")

    if fmt == "BOOL":
        t = text.strip().upper()
        if t in ("1", "TRUE", "T", "ON"):
            return b"\x01"
        if t in ("0", "FALSE", "F", "OFF"):
            return b"\x00"
        raise AddressError("BOOL value must be TRUE/FALSE or 1/0")

    if fmt == "REAL":
        try:
            return struct.pack(">f", float(text.strip().replace(",", ".")))
        except (ValueError, OverflowError):
            raise AddressError(f"'{text.strip()}' is not a REAL") from None

    if fmt == "CHAR":
        t = _unquote(text.strip())
        if len(t) == 3 and t[0] == "$":
            return bytes([_parse_int("16#" + t[1:])])
        if len(t) != 1:
            raise AddressError("CHAR needs exactly one character")
        try:
            return t.encode("latin-1")
        except UnicodeEncodeError:
            raise AddressError("Character not representable in Latin-1") from None

    if fmt.startswith("STRING"):
        max_len = tag.size - 2
        t = _unquote(text.strip())
        try:
            data = t.encode("latin-1")
        except UnicodeEncodeError:
            raise AddressError("Text not representable in Latin-1") from None
        if len(data) > max_len:
            raise AddressError(f"Text longer than STRING[{max_len}]")
        return bytes([max_len, len(data)]) + data.ljust(max_len, b"\x00")

    value = _parse_int(text)
    code = _FORMATS[fmt][2] if fmt not in ("HEX", "BIN") else None
    if code is None:
        code = _UNSIGNED_STRUCT[tag.size]
    # Hex/bin literals are allowed for signed types too (16#FFFF -> -1 for INT).
    if code.islower() and value >= 0 and _is_radix_literal(text):
        signed_bits = 8 * struct.calcsize(code)
        if value >= 1 << (signed_bits - 1) and value < 1 << signed_bits:
            value -= 1 << signed_bits
    try:
        return struct.pack(">" + code, value)
    except struct.error:
        raise AddressError(f"{text.strip()} is out of range for {fmt}") from None


def _is_radix_literal(text: str) -> bool:
    t = text.strip().upper()
    return t.startswith(("16#", "0X", "2#", "0B", "8#"))
