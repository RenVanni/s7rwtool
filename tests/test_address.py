import struct

import pytest
from snap7 import Area

from s7rwtool.address import AddressError, decode, default_format, encode, parse
from s7rwtool.plc import plan_blocks


@pytest.mark.parametrize(
    "addr, area, db, byte, bit, width",
    [
        ("DB1.DBX0.0", Area.DB, 1, 0, 0, "X"),
        ("db10.dbx3.7", Area.DB, 10, 3, 7, "X"),
        ("DB1.DBB2", Area.DB, 1, 2, 0, "B"),
        ("DB1.DBW4", Area.DB, 1, 4, 0, "W"),
        ("DB100.DBD8", Area.DB, 100, 8, 0, "D"),
        ("DB1.X0.1", Area.DB, 1, 0, 1, "X"),
        ("DB1,W6", Area.DB, 1, 6, 0, "W"),
        ("M10.3", Area.MK, 0, 10, 3, "X"),
        ("MB10", Area.MK, 0, 10, 0, "B"),
        ("MW20", Area.MK, 0, 20, 0, "W"),
        ("MD30", Area.MK, 0, 30, 0, "D"),
        ("I0.0", Area.PE, 0, 0, 0, "X"),
        ("E1.2", Area.PE, 0, 1, 2, "X"),
        ("IW64", Area.PE, 0, 64, 0, "W"),
        ("ED4", Area.PE, 0, 4, 0, "D"),
        ("Q0.5", Area.PA, 0, 0, 5, "X"),
        ("A0.5", Area.PA, 0, 0, 5, "X"),
        ("AW2", Area.PA, 0, 2, 0, "W"),
        ("QB3", Area.PA, 0, 3, 0, "B"),
    ],
)
def test_parse_ok(addr, area, db, byte, bit, width):
    t = parse(addr)
    assert (t.area, t.db, t.byte, t.bit, t.width) == (area, db, byte, bit, width)


@pytest.mark.parametrize(
    "addr", ["", "DB1.DBX0", "DB1.DBX0.8", "M10", "MW10.1", "X1", "DB0.DBB0", "DB1.DBQ0", "MB"]
)
def test_parse_bad(addr):
    with pytest.raises(AddressError):
        parse(addr)


def test_defaults_and_format_fit():
    assert default_format("M0.0") == "BOOL"
    assert default_format("MB0") == "BYTE"
    assert default_format("MW0") == "INT"
    assert default_format("MD0") == "REAL"
    assert parse("MD0", "dint").fmt == "DINT"
    assert parse("DB1.DBB10", "string[20]").size == 22
    assert parse("MW0", "hex").size == 2
    for addr, fmt in [("MW0", "REAL"), ("MD0", "INT"), ("M0.0", "BYTE"), ("MB0", "BOOL"), ("MW0", "STRING[4]")]:
        with pytest.raises(AddressError):
            parse(addr, fmt)


@pytest.mark.parametrize(
    "addr, fmt, text, raw, shown",
    [
        ("MB0", "BYTE", "16#A5", b"\xa5", "16#A5"),
        ("MB0", "BYTE", "255", b"\xff", "16#FF"),
        ("MB0", "SINT", "-5", b"\xfb", "-5"),
        ("MB0", "USINT", "200", b"\xc8", "200"),
        ("MB0", "CHAR", "A", b"A", "'A'"),
        ("MB0", "BIN", "2#1010_0101", b"\xa5", "2#1010_0101"),
        ("MW0", "INT", "-1234", b"\xfb\x2e", "-1234"),
        ("MW0", "INT", "16#FFFF", b"\xff\xff", "-1"),
        ("MW0", "UINT", "65535", b"\xff\xff", "65535"),
        ("MW0", "WORD", "0x1234", b"\x12\x34", "16#1234"),
        ("MD0", "DINT", "-100000", b"\xff\xfe\x79\x60", "-100000"),
        ("MD0", "UDINT", "4000000000", b"\xee\x6b\x28\x00", "4000000000"),
        ("MD0", "DWORD", "16#DEADBEEF", b"\xde\xad\xbe\xef", "16#DEADBEEF"),
        ("MD0", "REAL", "1.5", b"\x3f\xc0\x00\x00", "1.5"),
        ("MD0", "REAL", "2,25", b"\x40\x10\x00\x00", "2.25"),
        ("DB1.DBB0", "STRING[4]", "ab", b"\x04\x02ab\x00\x00", "'ab'"),
        ("DB1.DBB0", "STRING[4]", "'abcd'", b"\x04\x04abcd", "'abcd'"),
    ],
)
def test_roundtrip(addr, fmt, text, raw, shown):
    t = parse(addr, fmt)
    assert encode(t, text) == raw
    assert decode(t, raw) == shown


def test_bool():
    t = parse("M0.3")
    assert encode(t, "true") == b"\x01"
    assert encode(t, "0") == b"\x00"
    assert decode(t, b"\x08") == "TRUE"
    assert decode(t, b"\xf7") == "FALSE"
    with pytest.raises(AddressError):
        encode(t, "2")


@pytest.mark.parametrize(
    "addr, fmt, text",
    [
        ("MB0", "BYTE", "256"), ("MB0", "SINT", "128"), ("MW0", "INT", "40000"),
        ("MW0", "UINT", "-1"), ("MD0", "REAL", "abc"), ("MB0", "CHAR", "AB"),
        ("DB1.DBB0", "STRING[2]", "abc"), ("MW0", "INT", ""),
    ],
)
def test_encode_errors(addr, fmt, text):
    with pytest.raises(AddressError):
        encode(parse(addr, fmt), text)


def test_plan_blocks_merges_and_splits():
    items = [
        (1, parse("DB1.DBW0")),
        (2, parse("DB1.DBD4")),
        (3, parse("DB1.DBX10.1")),
        (4, parse("DB1.DBW200")),   # too far -> new block
        (5, parse("DB2.DBW0")),     # other DB -> new block
        (6, parse("MW0")),
    ]
    blocks = plan_blocks(items, max_len=200)
    spans = sorted((b.area, b.db, b.start, b.end) for b in blocks)
    assert (Area.DB, 1, 0, 11) in spans
    assert (Area.DB, 1, 200, 202) in spans
    assert (Area.DB, 2, 0, 2) in spans
    assert (Area.MK, 0, 0, 2) in spans
    assert len(blocks) == 4

    # Respect the PDU limit even for adjacent tags.
    blocks = plan_blocks([(i, parse(f"DB1.DBD{i * 4}")) for i in range(10)], max_len=16)
    assert all(b.size <= 16 for b in blocks)
    assert sum(len(b.members) for b in blocks) == 10


@pytest.mark.parametrize(
    "raw, shown",
    [
        (0, "T#0MS"),
        (1500, "T#1S_500MS"),
        (90_061_001, "T#1D_1H_1M_1S_1MS"),
        (-5000, "T#-5S"),
        (2**31 - 1, "T#24D_20H_31M_23S_647MS"),
        (-(2**31), "T#-24D_20H_31M_23S_648MS"),
    ],
)
def test_time_decode(raw, shown):
    assert decode(parse("MD0", "TIME"), struct.pack(">i", raw)) == shown


@pytest.mark.parametrize(
    "text, ms",
    [
        ("T#1S_500MS", 1500), ("t#1s500ms", 1500), ("TIME#2M", 120_000), ("1h30m", 5_400_000),
        ("2.5s", 2500), ("250", 250), ("T#-5S", -5000), ("-T#5s", -5000), ("T#1D_1H_1M_1S_1MS", 90_061_001),
    ],
)
def test_time_encode(text, ms):
    t = parse("DB1.DBD0", "TIME")
    assert encode(t, text) == struct.pack(">i", ms)


@pytest.mark.parametrize("text", ["T#", "T#5X", "T#1S5", "T#25D", "abc", "S5T#1S"])
def test_time_encode_errors(text):
    with pytest.raises(AddressError):
        encode(parse("MD0", "TIME"), text)


@pytest.mark.parametrize(
    "raw, shown",
    [
        (b"\x00\x00", "S5T#0MS"),
        (b"\x01\x50", "S5T#1S_500MS"),      # base 10ms, 150
        (b"\x12\x50", "S5T#25S"),           # base 100ms, 250
        (b"\x29\x99", "S5T#16M_39S"),       # base 1s, 999
        (b"\x39\x99", "S5T#2H_46M_30S"),    # base 10s, 999 (max)
        (b"\xC1\x50", "S5T#1S_500MS"),      # unused top bits ignored
        (b"\x00\x0A", "16#000A (invalid BCD)"),
    ],
)
def test_s5time_decode(raw, shown):
    assert decode(parse("MW0", "S5TIME"), raw) == shown


@pytest.mark.parametrize(
    "text, raw",
    [
        ("S5T#0MS", b"\x00\x00"),
        ("S5T#1S_500MS", b"\x01\x50"),     # fits base 10ms
        ("S5T#9S_990MS", b"\x09\x99"),
        ("S5T#10S", b"\x11\x00"),          # needs base 100ms
        ("S5TIME#25S", b"\x12\x50"),
        ("S5T#2M", b"\x21\x20"),           # 120 s -> base 1s
        ("S5T#2H_46M_30S", b"\x39\x99"),
        ("S5T#10S_15MS", b"\x11\x00"),     # below resolution: truncated
        ("1500", b"\x01\x50"),
    ],
)
def test_s5time_encode(text, raw):
    t = parse("MW0", "S5TIME")
    assert encode(t, text) == raw
    # and decoding the result gives a value we can re-encode identically
    assert encode(t, decode(t, raw)) == raw


@pytest.mark.parametrize("text", ["S5T#2H_46M_31S", "S5T#-1S", "T#1X"])
def test_s5time_encode_errors(text):
    with pytest.raises(AddressError):
        encode(parse("MW0", "S5TIME"), text)


def test_time_formats_need_right_width():
    with pytest.raises(AddressError):
        parse("MW0", "TIME")
    with pytest.raises(AddressError):
        parse("MD0", "S5TIME")
