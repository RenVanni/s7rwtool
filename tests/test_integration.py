"""End-to-end against python-snap7's built-in S7 server (no hardware needed)."""

import logging
import socket
import struct

import pytest
from snap7 import Server, SrvArea

from s7rwtool.address import encode, parse
from s7rwtool.plc import ConnectionLost, PlcClient


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture()
def sim():
    logging.getLogger("snap7").setLevel(logging.CRITICAL)
    port = _free_port()
    srv = Server(log=False)
    db1 = bytearray(64)
    mk = bytearray(32)
    srv.register_area(SrvArea.DB, 1, db1)
    srv.register_area(SrvArea.MK, 0, mk)
    srv.start(tcp_port=port)
    plc = PlcClient()
    info = plc.connect("127.0.0.1", 0, 1, port)
    yield plc, db1, mk, info, srv
    plc.disconnect()
    srv.stop()


def test_connect_info(sim):
    plc, _, _, info, _ = sim
    assert info.pdu > 0
    assert info.cpu_state == "RUN"
    assert plc.connected


def test_read_mixed(sim):
    plc, db1, mk, _, _ = sim
    db1[0:2] = struct.pack(">h", -42)
    db1[4:8] = struct.pack(">f", 3.25)
    db1[10] = 0b0000_1000
    db1[20:26] = b"\x04\x03abc\x00"
    mk[2:4] = b"\x12\x34"
    items = [
        ("int", parse("DB1.DBW0")),
        ("real", parse("DB1.DBD4")),
        ("bit", parse("DB1.DBX10.3")),
        ("bit0", parse("DB1.DBX10.0")),
        ("str", parse("DB1.DBB20", "STRING[4]")),
        ("mw", parse("MW2", "WORD")),
    ]
    res = plc.read(items)
    assert res["int"] == ("-42", None)
    assert res["real"] == ("3.25", None)
    assert res["bit"] == ("TRUE", None)
    assert res["bit0"] == ("FALSE", None)
    assert res["str"] == ("'abc'", None)
    assert res["mw"] == ("16#1234", None)


def test_bad_rows_are_isolated(sim):
    plc, _, _, _, _ = sim
    res = plc.read([("ok", parse("DB1.DBW0")), ("missing", parse("DB99.DBW0")), ("ok2", parse("MW0"))])
    assert res["ok"][1] is None
    assert res["ok2"][1] is None
    assert res["missing"][0] is None and res["missing"][1]


def test_write_values(sim):
    plc, db1, mk, _, _ = sim
    rows = [
        ("i", parse("DB1.DBW0"), "-1234"),
        ("r", parse("DB1.DBD4", "REAL"), "1.5"),
        ("s", parse("DB1.DBB20", "STRING[6]"), "hello"),
        ("m", parse("MD4", "DINT"), "123456"),
    ]
    errors = plc.write([(k, t, encode(t, v)) for k, t, v in rows])
    assert errors == {}
    assert struct.unpack(">h", db1[0:2])[0] == -1234
    assert struct.unpack(">f", db1[4:8])[0] == 1.5
    assert db1[20:28] == b"\x06\x05hello\x00"
    assert struct.unpack(">i", mk[4:8])[0] == 123456
    res = plc.read([(k, t) for k, t, _ in rows])
    assert [res[k][0] for k, _, _ in rows] == ["-1234", "1.5", "'hello'", "123456"]


def test_bool_write_reaches_target_byte(sim):
    # NOTE: the bundled simulator ignores the bit offset of bit-level writes
    # (it writes the whole byte), so neighbouring-bit preservation can only be
    # checked on a real CPU. Here we verify the write lands in the right byte.
    plc, db1, _, _, _ = sim
    t = parse("DB1.DBX12.0")
    assert plc.write([("b", t, encode(t, "TRUE"))]) == {}
    assert db1[12] & 1 == 1
    assert db1[11] == 0 and db1[13] == 0


def test_write_to_missing_db_reports_row_error(sim):
    plc, _, _, _, _ = sim
    t = parse("DB99.DBW0")
    errors = plc.write([("x", t, encode(t, "1"))])
    assert "x" in errors


def test_connection_lost(sim):
    plc, _, _, _, srv = sim
    srv.stop()
    with pytest.raises(ConnectionLost):
        for _ in range(3):
            plc.read([("a", parse("DB1.DBW0"))])
