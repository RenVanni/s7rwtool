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
    "TIME": ("D", 4, None),     # signed 32-bit milliseconds
    "S5TIME": ("W", 2, None),   # 2-bit time base + 3-digit BCD
    # display-only variants, valid with any of B/W/D
    "HEX": ("BWD", 0, None),
    "BIN": ("BWD", 0, None),
}

#: Formats offered in the UI drop-down (STRING[n] is typed by the user).
FORMAT_CHOICES = [
    "BOOL", "BYTE", "WORD", "DWORD", "HEX", "BIN",
    "SINT", "USINT", "INT", "UINT", "DINT", "UDINT",
    "REAL", "TIME", "S5TIME", "CHAR", "STRING[20]",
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
    if fmt == "TIME":
        return format_time(struct.unpack(">i", raw)[0])
    if fmt == "S5TIME":
        return format_s5time(raw)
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


# --------------------------------------------------------------------------- durations

_DURATION_UNITS = (("D", 86_400_000), ("H", 3_600_000), ("M", 60_000), ("S", 1000), ("MS", 1))
_DURATION_PART = re.compile(r"(\d+(?:\.\d+)?)(MS|D|H|M|S)")
_S5_BASES = (10, 100, 1000, 10_000)  # ms per count for time base 0..3
S5TIME_MAX_MS = 999 * 10_000         # S5T#2H_46M_30S


def _format_duration(ms: int) -> str:
    """1d2h3m4s5ms -> '1D_2H_3M_4S_5MS' (TIA style), 0 -> '0MS'."""
    parts = []
    for unit, size in _DURATION_UNITS:
        n, ms = divmod(ms, size)
        if n:
            parts.append(f"{n}{unit}")
    return "_".join(parts) or "0MS"


def format_time(ms: int) -> str:
    return ("T#-" if ms < 0 else "T#") + _format_duration(abs(ms))


def format_s5time(raw: bytes) -> str:
    word = int.from_bytes(raw[:2], "big")
    base = (word >> 12) & 0x3
    digits = (word >> 8 & 0xF, word >> 4 & 0xF, word & 0xF)
    if any(d > 9 for d in digits):
        return f"16#{word:04X} (invalid BCD)"
    count = digits[0] * 100 + digits[1] * 10 + digits[2]
    return "S5T#" + _format_duration(count * _S5_BASES[base])


def parse_duration(text: str, prefixes: tuple[str, ...]) -> int:
    """Parse 'T#1h2m3s4ms', '1H_30M', '2.5s', '-T#5s' or plain integer ms."""
    t = text.strip().upper().replace("_", "").replace(" ", "")
    neg = t.startswith("-")
    t = t.lstrip("-")
    for p in prefixes:
        if t.startswith(p):
            t = t[len(p):]
            break
    if t.startswith("-"):
        neg, t = True, t[1:]
    if not t:
        raise AddressError("Empty duration")
    if t.isdigit():
        ms = int(t)
    else:
        pos, ms = 0, 0.0
        sizes = dict(_DURATION_UNITS)
        for m in _DURATION_PART.finditer(t):
            if m.start() != pos:
                break
            ms += float(m.group(1)) * sizes[m.group(2)]
            pos = m.end()
        if pos != len(t):
            raise AddressError(f"'{text.strip()}' is not a duration (e.g. T#1H_30M_5S_250MS)")
        ms = round(ms)
    return -ms if neg else ms


def encode_s5time(ms: int) -> bytes:
    """Pick the finest time base that fits (like the Siemens converters);
    the remainder below that base's resolution is truncated."""
    if ms < 0:
        raise AddressError("S5TIME cannot be negative")
    if ms > S5TIME_MAX_MS:
        raise AddressError("S5TIME maximum is S5T#2H_46M_30S")
    for base, size in enumerate(_S5_BASES):
        count = ms // size
        if count <= 999:
            bcd = int(f"{count:03d}", 16)
            return ((base << 12) | bcd).to_bytes(2, "big")
    raise AssertionError("unreachable")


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

    if fmt == "TIME":
        ms = parse_duration(text, ("TIME#", "T#"))
        try:
            return struct.pack(">i", ms)
        except struct.error:
            raise AddressError("TIME range is T#-24D_20H_31M_23S_648MS .. T#24D_20H_31M_23S_647MS") from None

    if fmt == "S5TIME":
        return encode_s5time(parse_duration(text, ("S5TIME#", "S5T#")))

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
