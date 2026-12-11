"""Signal loading (InfluxDB CSV), per-sample encoding and the playback schedule."""

import io
import struct
from pathlib import Path

import pytest

from s7rwtool.address import parse
from s7rwtool.plc import ConnectionLost
from s7rwtool.injection import (
    MAX_WRITE_ERRORS,
    SignalError,
    load_influx_csv,
    parse_influx_csv,
    play,
    prepare,
)

DATA = Path(__file__).parent / "data"
REAL_EXPORT = Path(__file__).parent / "influxdb_example_data.csv"  # local only, git-ignored

ANNOT = (
    "#group,false,false,true,true,false,false,true,true\n"
    "#datatype,string,long,dateTime:RFC3339,dateTime:RFC3339,dateTime:RFC3339,{vt},string,string\n"
    "#default,mean,,,,,,,\n"
    ",result,table,_start,_stop,_time,_value,_field,_measurement\n"
)


def _csv(rows, vt="double", table="0", result=""):
    body = "".join(
        f",{result},{table},2026-01-01T00:00:00Z,2026-01-01T01:00:00Z,{t},{v},value,demo\n" for t, v in rows
    )
    return ANNOT.format(vt=vt) + body


def _load(text):
    return parse_influx_csv(io.StringIO(text, newline=""))


# --------------------------------------------------------------------------- loading

def test_fixture_from_web_ui_export():
    sig = load_influx_csv(DATA / "influx_sample.csv")
    assert sig.count == 40
    assert sig.times[0] == 0.0
    assert sig.duration == pytest.approx(9.7)
    assert sig.values[0] == pytest.approx(47.296)
    assert sig.value_type == "double"
    assert sig.label.startswith("demo.value table 0")
    assert "Module=M1" in sig.label
    lo, med, hi = sig.spacing
    assert lo == pytest.approx(0.2) and hi == pytest.approx(0.3)
    assert sig.period == pytest.approx(sig.duration + med)


@pytest.mark.skipif(not REAL_EXPORT.exists(), reason="real export is kept local only")
def test_real_export_if_present():
    sig = load_influx_csv(REAL_EXPORT)
    assert sig.count == 3342
    assert sig.duration == pytest.approx(839.7)


def test_lf_line_endings_and_no_trailing_blank():
    sig = _load(_csv([("2026-01-01T00:00:00Z", 1), ("2026-01-01T00:00:01Z", 2)]))
    assert sig.times == (0.0, 1.0) and sig.values == (1.0, 2.0)


def test_without_annotation_lines():
    text = "_time,_value\n2026-01-01T00:00:00Z,1\n2026-01-01T00:00:00.5Z,3\n"
    sig = _load(text)
    assert sig.times == (0.0, 0.5) and sig.values == (1.0, 3.0)
    assert sig.value_type == ""


def test_columns_found_by_name_in_any_order():
    text = "_value,extra,_time\n5,x,2026-01-01T00:00:00Z\n6,y,2026-01-01T00:00:02Z\n"
    assert _load(text).values == (5.0, 6.0)


def test_multiple_tables_rejected():
    text = _csv([("2026-01-01T00:00:00Z", 1), ("2026-01-01T00:00:01Z", 2)], table="0") + _csv(
        [("2026-01-01T00:00:00Z", 1), ("2026-01-01T00:00:01Z", 2)], table="1"
    ).split("\n", 4)[4]
    with pytest.raises(SignalError, match="2 series"):
        _load(text)


def test_multiple_result_blocks_rejected():
    a = _csv([("2026-01-01T00:00:00Z", 1), ("2026-01-01T00:00:01Z", 2)], result="a")
    b = _csv([("2026-01-01T00:00:00Z", 1), ("2026-01-01T00:00:01Z", 2)], result="b")
    with pytest.raises(SignalError, match="2 series"):
        _load(a + "\n" + b)


def test_string_field_rejected():
    with pytest.raises(SignalError, match="string"):
        _load(_csv([("2026-01-01T00:00:00Z", "on")], vt="string"))


def test_boolean_field():
    sig = _load(_csv([("2026-01-01T00:00:00Z", "true"), ("2026-01-01T00:00:01Z", "false")], vt="boolean"))
    assert sig.values == (1.0, 0.0)


def test_blank_values_hold_previous_and_leading_blank_dropped():
    sig = _load(_csv([
        ("2026-01-01T00:00:00Z", ""),
        ("2026-01-01T00:00:01Z", 4),
        ("2026-01-01T00:00:02Z", ""),
        ("2026-01-01T00:00:03Z", 6),
    ]))
    assert sig.times == (0.0, 1.0, 2.0)
    assert sig.values == (4.0, 4.0, 6.0)
    assert sig.blanks == 2


def test_unsorted_rows_and_duplicates():
    sig = _load(_csv([
        ("2026-01-01T00:00:02Z", 3),
        ("2026-01-01T00:00:00Z", 1),
        ("2026-01-01T00:00:01Z", 2),
        ("2026-01-01T00:00:01Z", 9),
    ]))
    assert sig.values == (1.0, 9.0, 3.0)
    assert sig.duplicates == 1


def test_time_zones_and_nanoseconds():
    sig = _load(_csv([
        ("2026-01-01T01:00:00.000000001+01:00", 1),
        ("2026-01-01T00:00:00.500000001Z", 2),
    ]))
    assert sig.times == (0.0, 0.5)


@pytest.mark.parametrize("text, match", [
    ("a,b\n1,2\n", "_time/_value"),
    (ANNOT.format(vt="double"), "No samples"),
    (_csv([("2026-01-01T00:00:00Z", 1)]), "at least 2"),
    (_csv([("yesterday", 1)]), "RFC 3339"),
    (_csv([("2026-01-01T00:00:00Z", "abc")]), "not a number"),
    (_csv([("2026-01-01T00:00:00Z", "nan")]), "finite"),
])
def test_bad_files(text, match):
    with pytest.raises(SignalError, match=match):
        _load(text)


def test_binary_file_rejected(tmp_path):
    p = tmp_path / "x.csv"
    p.write_bytes(b"\xff\xfe\x00\x81garbage")
    with pytest.raises(SignalError):
        load_influx_csv(p)


# --------------------------------------------------------------------------- encoding

def test_prepare_int_rounds_and_checks_range():
    tag = parse("DB1.DBW0", "INT")
    assert prepare(tag, [1.4, 1.6, -2.0]) == [struct.pack(">h", v) for v in (1, 2, -2)]
    with pytest.raises(SignalError, match=r"Sample 2 \(40000\)"):
        prepare(tag, [1, 40000])


def test_prepare_real_and_bool_and_time():
    assert prepare(parse("DB1.DBD0"), [1.5]) == [struct.pack(">f", 1.5)]
    assert prepare(parse("DB1.DBX0.0"), [0.2, 0.5, 1]) == [b"\x00", b"\x01", b"\x01"]
    assert prepare(parse("DB1.DBD0", "TIME"), [1500]) == [struct.pack(">i", 1500)]


def test_prepare_real_overflow_and_unsigned_negative():
    with pytest.raises(SignalError):
        prepare(parse("DB1.DBD0"), [1e40])
    with pytest.raises(SignalError):
        prepare(parse("DB1.DBW0", "HEX"), [-1])


@pytest.mark.parametrize("addr, fmt", [("DB1.DBB0", "STRING[10]"), ("DB1.DBB0", "CHAR"), ("DB1.DBW0", "S5TIME")])
def test_prepare_rejects_non_numeric_formats(addr, fmt):
    with pytest.raises(SignalError, match="cannot be written"):
        prepare(parse(addr, fmt), [1])


# --------------------------------------------------------------------------- playback

class FakeClock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


class FakeEvent:
    """stop_event whose wait() advances the fake clock; can trip after N waits."""

    def __init__(self, clock, stop_at=None):
        self.clock, self.stop_at, self._set = clock, stop_at, False

    def is_set(self):
        return self._set or (self.stop_at is not None and self.clock.t >= self.stop_at)

    def set(self):
        self._set = True

    def wait(self, d):
        self.clock.t += d


class FakePlc:
    def __init__(self, clock, cost=0.0, fail=None, lost_after=None):
        self.clock, self.cost, self.fail, self.lost_after = clock, cost, fail, lost_after
        self.writes = []

    def write(self, items):
        (key, tag, data), = items
        if self.lost_after is not None and len(self.writes) >= self.lost_after:
            raise ConnectionLost("gone")
        self.writes.append((round(self.clock.t - 100.0, 6), data))
        self.clock.t += self.cost
        return {key: self.fail} if self.fail else {}


TAG = parse("DB1.DBW0", "INT")
TIMES = (0.0, 0.2, 0.5, 0.7)
PAY = [b"a", b"b", b"c", b"d"]


def _play(clock, plc, ev, **kw):
    return play(plc, "k", TAG, TIMES, PAY, 1.0, ev, clock=clock, **kw)


def test_play_once_on_recorded_timestamps():
    clock = FakeClock()
    plc = FakePlc(clock)
    assert _play(clock, plc, FakeEvent(clock), loop=False) == "Finished"
    assert plc.writes == [(0.0, b"a"), (0.2, b"b"), (0.5, b"c"), (0.7, b"d")]


def test_play_once_writes_end_value():
    clock = FakeClock()
    plc = FakePlc(clock)
    _play(clock, plc, FakeEvent(clock), loop=False, end_payload=b"Z")
    assert plc.writes[-1] == (0.7, b"Z")


def test_play_loops_on_period_until_stopped():
    clock = FakeClock()
    plc = FakePlc(clock)
    reason = _play(clock, plc, FakeEvent(clock, stop_at=100.0 + 2.1), loop=True, end_payload=b"Z")
    assert reason == "Stopped"
    assert b"".join(d for _, d in plc.writes) == b"abcdabcdaZ"
    assert [t for t, _ in plc.writes[:9]] == pytest.approx([0, .2, .5, .7, 1.0, 1.2, 1.5, 1.7, 2.0])


def test_play_speed():
    clock = FakeClock()
    plc = FakePlc(clock)
    _play(clock, plc, FakeEvent(clock), loop=False, speed=2.0, min_interval=0.0)
    assert [t for t, _ in plc.writes] == pytest.approx([0, .1, .25, .35])


def test_play_min_interval_skips_samples_that_are_too_close():
    clock = FakeClock()
    plc = FakePlc(clock)
    progress = []
    _play(clock, plc, FakeEvent(clock), loop=False, speed=4.0, min_interval=0.1,
          on_progress=progress.append, progress_every=0)
    # Samples due at 0, 0.05, 0.125, 0.175 s with at least 0.1 s between writes.
    assert plc.writes == [(0.0, b"a"), (0.1, b"b"), (0.2, b"d")]
    assert progress[-1].skipped == 1 and progress[-1].index == 3


def test_play_slow_writes_do_not_drift():
    clock = FakeClock()
    plc = FakePlc(clock, cost=0.45)
    _play(clock, plc, FakeEvent(clock), loop=False, min_interval=0.0)
    # Writes take 0.45 s: playback stays on the recorded time base and skips "c".
    assert plc.writes == [(0.0, b"a"), (0.45, b"b"), (0.9, b"d")]


def test_play_gives_up_after_repeated_write_errors():
    clock = FakeClock()
    plc = FakePlc(clock, fail="Address out of range")
    reason = _play(clock, plc, FakeEvent(clock), loop=True, end_payload=b"Z")
    assert reason.startswith(f"Stopped after {MAX_WRITE_ERRORS} failed writes")
    assert len(plc.writes) == MAX_WRITE_ERRORS  # no end value after errors


def test_play_connection_lost_propagates():
    clock = FakeClock()
    with pytest.raises(ConnectionLost):
        _play(clock, FakePlc(clock, lost_after=2), FakeEvent(clock), loop=True)


def test_play_stop_before_start_writes_only_end_value():
    clock = FakeClock()
    plc = FakePlc(clock)
    ev = FakeEvent(clock)
    ev.set()
    assert _play(clock, plc, ev, end_payload=b"Z") == "Stopped"
    assert plc.writes == [(0.0, b"Z")]
