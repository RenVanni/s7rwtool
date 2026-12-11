"""Recorded signals for injection: InfluxDB CSV loading and per-sample encoding.

The loader reads the CSV that the InfluxDB Web UI (Data Explorer → CSV) exports:
Flux "annotated CSV" with ``#group``/``#datatype``/``#default`` lines, a header
row, then one row per sample. Only the ``_time`` and ``_value`` columns are used,
found by name. The file must hold exactly one series (one ``result``/``table``).

Samples keep their own timestamps (they are often unevenly spaced) and are
played back with zero-order hold: the output is the latest sample at or before
the current time.

Pure Python, no Qt.
"""

from __future__ import annotations

import bisect
import calendar
import csv
import math
import re
import statistics
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from .address import AddressError, Tag, encode

#: Formats a numeric signal can be written to.
INJECTABLE_FORMATS = (
    "BOOL", "BYTE", "WORD", "DWORD", "HEX", "BIN",
    "SINT", "USINT", "INT", "UINT", "DINT", "UDINT",
    "REAL", "TIME",
)

#: Shortest time between two writes of the injector (seconds).
MIN_WRITE_INTERVAL = 0.05

_NUMERIC_TYPES = ("double", "long", "unsignedLong", "boolean")

_TIME_RE = re.compile(
    r"^(\d{4})-(\d\d)-(\d\d)[T ](\d\d):(\d\d):(\d\d)(?:\.(\d{1,9}))?(Z|[+-]\d\d:?\d\d)?$"
)


class SignalError(ValueError):
    """Raised for files that cannot be used as a signal."""


@dataclass(frozen=True)
class SignalData:
    """One recorded signal. ``times`` are seconds from the first sample."""

    times: tuple[float, ...]
    values: tuple[float, ...]
    label: str = ""             # e.g. "demo.value (Module=M1, ...)"
    value_type: str = ""        # InfluxDB #datatype of _value, if annotated
    blanks: int = 0             # empty _value cells (held at the previous value)
    duplicates: int = 0         # repeated timestamps (the last one is kept)

    @property
    def count(self) -> int:
        return len(self.times)

    @property
    def duration(self) -> float:
        return self.times[-1]

    @property
    def spacing(self) -> tuple[float, float, float]:
        """(min, median, max) time between samples, seconds."""
        gaps = [b - a for a, b in zip(self.times, self.times[1:])]
        return min(gaps), statistics.median(gaps), max(gaps)

    @property
    def period(self) -> float:
        """Loop length: the recording plus one typical sample gap."""
        return self.duration + self.spacing[1]

    @property
    def loop_jump(self) -> float:
        """Step from the last value back to the first when looping."""
        return self.values[0] - self.values[-1]

    def transformed(self, scale: float = 1.0, offset: float = 0.0) -> tuple[float, ...]:
        return tuple(v * scale + offset for v in self.values)

    def index_at(self, t: float) -> int:
        """Index of the sample that holds at ``t`` seconds (within one pass)."""
        return max(bisect.bisect_right(self.times, t) - 1, 0)


# --------------------------------------------------------------------------- loading

def load_influx_csv(path: str | Path) -> SignalData:
    """Load an InfluxDB Web UI CSV export holding a single series."""
    try:
        with open(path, newline="", encoding="utf-8-sig") as f:
            return parse_influx_csv(f)
    except UnicodeDecodeError:
        raise SignalError("Not a text CSV file (UTF-8 expected)") from None


def parse_influx_csv(lines: Iterable[str]) -> SignalData:
    header: list[str] | None = None
    datatype_row: list[str] | None = None
    cols: dict[str, int] = {}
    value_type = ""
    series: dict[tuple, str] = {}   # (result, table) -> label
    samples: list[tuple[int, float | None]] = []  # (time ns, value or None)

    for line_no, row in enumerate(csv.reader(lines), start=1):
        if not any(c.strip() for c in row):
            header = None          # a blank line ends a block; a new header may follow
            continue
        first = row[0].strip()
        if first.startswith("#"):
            if first == "#datatype":
                datatype_row = row
            continue

        if header is None:
            header = [c.strip() for c in row]
            cols = {name: i for i, name in enumerate(header) if name}
            if "_time" not in cols or "_value" not in cols:
                raise SignalError(
                    f"Line {line_no}: no _time/_value columns. "
                    "Export the query result as CSV from the InfluxDB Data Explorer."
                )
            value_type = _column_type(datatype_row, cols["_value"])
            datatype_row = None
            if value_type and value_type not in _NUMERIC_TYPES:
                raise SignalError(f"_value is of type '{value_type}'; a numeric or boolean field is needed")
            continue

        key = (_cell(row, cols.get("result")), _cell(row, cols.get("table")))
        if key not in series:
            series[key] = _series_label(header, row)

        t_text = _cell(row, cols["_time"])
        if not t_text:
            raise SignalError(f"Line {line_no}: empty _time")
        t_ns = _parse_time_ns(t_text, line_no)
        v_text = _cell(row, cols["_value"])
        samples.append((t_ns, _parse_value(v_text, value_type, line_no) if v_text else None))

    if len(series) > 1:
        listed = "; ".join(series.values())
        raise SignalError(
            f"The file holds {len(series)} series ({listed}). Export a query that returns only one."
        )
    if not samples:
        raise SignalError("No samples found")

    # Sort by time (stable), keep the last value for repeated timestamps.
    samples.sort(key=lambda s: s[0])
    merged: list[tuple[int, float | None]] = []
    duplicates = 0
    for s in samples:
        if merged and merged[-1][0] == s[0]:
            duplicates += 1
            merged[-1] = s
        else:
            merged.append(s)

    # Empty cells hold the previous value; leading empties are dropped.
    blanks = 0
    times: list[float] = []
    values: list[float] = []
    t0: int | None = None
    for t_ns, v in merged:
        if v is None:
            blanks += 1
            if not values:
                continue
            v = values[-1]
        if t0 is None:
            t0 = t_ns
        times.append((t_ns - t0) / 1e9)
        values.append(v)

    if len(values) < 2:
        raise SignalError("A signal needs at least 2 samples with a value")
    return SignalData(
        times=tuple(times),
        values=tuple(values),
        label=next(iter(series.values()), ""),
        value_type=value_type,
        blanks=blanks,
        duplicates=duplicates,
    )


def _cell(row: list[str], i: int | None) -> str:
    return row[i].strip() if i is not None and i < len(row) else ""


def _column_type(datatype_row: list[str] | None, i: int) -> str:
    if datatype_row is None or i >= len(datatype_row):
        return ""
    return datatype_row[i].strip()


def _series_label(header: list[str], row: list[str]) -> str:
    def get(name: str) -> str:
        return _cell(row, header.index(name)) if name in header else ""

    name = ".".join(p for p in (get("_measurement"), get("_field")) if p) or "series"
    tags = [
        f"{h}={_cell(row, i)}"
        for i, h in enumerate(header)
        if h and not h.startswith("_") and h not in ("result", "table") and _cell(row, i)
    ]
    table = get("table")
    suffix = f" table {table}" if table else ""
    return f"{name}{suffix}" + (f" ({', '.join(tags)})" if tags else "")


def _parse_time_ns(text: str, line_no: int) -> int:
    """RFC 3339 timestamp → integer nanoseconds since the epoch."""
    m = _TIME_RE.match(text)
    if not m:
        raise SignalError(f"Line {line_no}: '{text}' is not an RFC 3339 time")
    y, mo, d, h, mi, s = (int(g) for g in m.groups()[:6])
    frac = (m.group(7) or "").ljust(9, "0")
    tz = m.group(8) or "Z"
    offset = 0
    if tz != "Z":
        sign = -1 if tz[0] == "-" else 1
        digits = tz[1:].replace(":", "")
        offset = sign * (int(digits[:2]) * 3600 + int(digits[2:]) * 60)
    try:
        secs = calendar.timegm((y, mo, d, h, mi, s, 0, 0, 0)) - offset
    except (ValueError, OverflowError):
        raise SignalError(f"Line {line_no}: '{text}' is not a valid time") from None
    return secs * 1_000_000_000 + int(frac)


def _parse_value(text: str, value_type: str, line_no: int) -> float:
    low = text.lower()
    if value_type == "boolean" or low in ("true", "false"):
        if low not in ("true", "false"):
            raise SignalError(f"Line {line_no}: '{text}' is not a boolean")
        return 1.0 if low == "true" else 0.0
    try:
        v = float(text)
    except ValueError:
        raise SignalError(f"Line {line_no}: '{text}' is not a number") from None
    if not math.isfinite(v):
        raise SignalError(f"Line {line_no}: '{text}' is not a finite number")
    return v


# --------------------------------------------------------------------------- encoding

def value_text(tag: Tag, value: float) -> str:
    """The write text for one sample, in the syntax ``address.encode`` accepts."""
    if tag.fmt == "BOOL":
        return "1" if value >= 0.5 else "0"
    if tag.fmt == "REAL":
        return repr(float(value))
    return str(round(value))   # integers, HEX/BIN, TIME (milliseconds)


def prepare(tag: Tag, values: Iterable[float]) -> list[bytes]:
    """Encode every sample up front, so a bad value stops the injection before
    anything is written. Raises ``SignalError`` naming the first bad sample."""
    if tag.fmt not in INJECTABLE_FORMATS:
        raise SignalError(f"A signal cannot be written to a {tag.fmt} address")
    out: list[bytes] = []
    cache: dict[str, bytes] = {}
    for i, v in enumerate(values):
        text = value_text(tag, v)
        data = cache.get(text)
        if data is None:
            try:
                data = encode(tag, text)
            except AddressError as e:
                raise SignalError(f"Sample {i + 1} ({v:g}): {e}") from None
            cache[text] = data
        out.append(data)
    return out


# --------------------------------------------------------------------------- playback

#: Consecutive failed writes after which the playback gives up.
MAX_WRITE_ERRORS = 5


@dataclass(frozen=True)
class Progress:
    index: int          # sample index within the pass
    loop: int           # pass number, from 0
    elapsed: float      # signal time played so far, seconds
    skipped: int        # samples skipped because writes fell behind


def play(
    plc,
    key,
    tag: Tag,
    times: tuple[float, ...],
    payloads: list[bytes],
    period: float,
    stop_event,
    *,
    loop: bool = True,
    speed: float = 1.0,
    end_payload: bytes | None = None,
    on_progress=None,
    progress_every: float = 0.1,
    min_interval: float = MIN_WRITE_INTERVAL,
    clock=None,
) -> str:
    """Write ``payloads`` to ``tag`` on the schedule given by ``times``.

    Runs until the signal ends (``loop=False``), ``stop_event`` is set, or
    MAX_WRITE_ERRORS writes in a row fail. The schedule is fixed against the
    start time, so it does not drift; if writes fall behind, playback jumps to
    the sample that is due and counts the ones it skipped. ``end_payload`` is
    written when playback ends normally (finished or stopped), not after
    errors. ``plc.write`` raising ``ConnectionLost`` propagates.

    Returns a short description of why playback ended.
    """
    import time

    clock = clock or time.monotonic
    n = len(times)
    if n == 0 or len(payloads) != n:
        raise ValueError("times and payloads must be non-empty and the same length")
    if speed <= 0 or (loop and period <= 0):
        raise ValueError("speed and period must be positive")

    t0 = clock()
    last_abs: int | None = None   # absolute sample number last written
    last_write = -math.inf
    last_emit = -math.inf
    skipped = 0
    errors = 0
    reason = "Stopped"

    while not stop_event.is_set():
        # A tiny tolerance so waking a hair before a due time still picks that sample.
        v = (clock() - t0) * speed + 1e-6
        wrote = False
        if loop:
            lp, rel = divmod(v, period)
            lp = int(lp)
        else:
            lp, rel = 0, v
        k = max(bisect.bisect_right(times, rel) - 1, 0)
        abs_no = lp * n + k

        if abs_no != last_abs:
            if last_abs is not None:
                skipped += max(abs_no - last_abs - 1, 0)
            err = plc.write([(key, tag, payloads[k])]).get(key)
            last_write = clock()
            last_abs = abs_no
            wrote = True
            if err:
                errors += 1
                if errors >= MAX_WRITE_ERRORS:
                    return f"Stopped after {errors} failed writes: {err}"
            else:
                errors = 0
            if on_progress and (last_write - last_emit >= progress_every or k == n - 1):
                last_emit = last_write
                on_progress(Progress(k, lp, v, skipped))

        if k + 1 < n:
            due_v = lp * period + times[k + 1]
        elif loop:
            due_v = (lp + 1) * period
        else:
            reason = "Finished"
            break
        due = t0 + due_v / speed
        wait = max(due, last_write + min_interval) - clock()
        if wait <= 0 and not wrote:
            wait = 0.001  # never spin without writing
        if wait > 0:
            stop_event.wait(wait)

    if end_payload is not None:
        err = plc.write([(key, tag, end_payload)]).get(key)
        if err:
            return f"{reason}; the end value was not written: {err}"
    return reason
