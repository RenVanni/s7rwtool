# Session notes

## 2026-12-07

### 1. Goal
Build a small standalone tool to read and write Siemens S7 PLC data by **absolute address** over
PUT/GET (snap7), for debugging and configuration without TIA Portal or the project source. It is
modelled on the TIA watch table, all on one screen:
- connection settings: IP, rack, slot
- Connect, Read once, Read cyclic (with a poll rate) and Write buttons
- a table with Name, Address, Current value and Write value

### 2. Decisions (with rationale)
- **Stack: Python + python-snap7 + PySide6 (Qt 6) + PyInstaller.** python-snap7 is the most active
  snap7 binding and its wheels include the native library. Qt's QTableView is closest to the TIA
  watch table. PyInstaller gives a single exe you can copy to a laptop. Rejected: C#/Sharp7
  (Windows-only, more code), Tkinter (table too limited), Electron/web (too heavy).
- **Added a "Display format" column**, beyond the requested columns. Without it there's no way to
  tell REAL from DINT on a `DBD` address, and TIA has the same column. It defaults from the
  address width: X→BOOL, B→BYTE, W→INT, D→REAL.
- **Reads are merged into blocks.** Tags in the same area/DB that are within 32 bytes of each other
  are read in one request, capped at PDU−18 bytes. If a block fails, each tag in it is retried on
  its own so only the bad rows show errors. `read_multi_vars` was rejected because of its ~20-item
  and PDU limits.
- **BOOL writes use bit-level access** (`WordLen.Bit`, start = byte*8+bit). The other choice,
  read-modify-write, could race with the PLC program and change neighbouring bits.
- **Writes are all-or-nothing.** Every modify value is validated first, and nothing is sent if any
  row is invalid. Problems are shown in a dialog, not in the table cell, because cyclic polling
  would overwrite a cell message right away.
- **S5TIME writes pick the finest time base that fits** and truncate below its resolution. This
  matches the Siemens converters.
- **Windows build is done from a clone on the Windows drive** (`C:\Users\renato.vanni\dev\s7rwtool`),
  not from the WSL path, which is slow and unreliable for Windows tools.
- The repo had no commits yet, so the initial commit went straight to `main`.

### 3. Measurements
- Tests: `.venv/bin/python -m pytest -q` → 63 passed (v1), **104 passed** after TIME/S5TIME
  (~1.9 s Linux, 2.35 s on Windows Python 3.12.6).
- snap7 test server: PDU 480, CPU state RUN. Cyclic read of 4 tags: ~0–1 ms per cycle on localhost.
- PyInstaller one-file build: Linux `dist/s7rwtool` = 70,840,120 bytes. Windows
  `dist\s7rwtool.exe` = 48,529,947 bytes, build time ~87 s
  (`.venv\Scripts\pyinstaller --noconfirm s7rwtool.spec`).
- Windows exe start-up check (headless, `QT_QPA_PLATFORM=offscreen`): the launcher is ~9 MB, and
  the app process appears after ~5 s and reaches ~61 MB at ~15 s. This is one-file unpacking.
- Versions: python-snap7 3.7.0, PySide6 6.9.3 (Linux venv) / 6.12.1 (Windows venv),
  PyInstaller 6.22.3, Linux venv Python 3.12 (system python3 is 3.6.8, too old).

### 4. Code changes
- `d05d931`: initial app.
  - `s7rwtool/address.py`: address parser (DB/M/I/E/Q/A) and per-format encode/decode.
  - `s7rwtool/plc.py`: `PlcClient` with a lock, block planner (`plan_blocks`), `ConnectionLost`.
  - `s7rwtool/worker.py`: `Poller` QThread and `run_in_background`.
  - `s7rwtool/model.py`: `WatchModel` table model with an automatic empty last row.
  - `s7rwtool/main_window.py`: the UI, JSON/CSV save/load, session restore via QSettings.
  - Also: `tests/`, `s7rwtool.spec`, `pyproject.toml`, `README.md`.
  - Bug fixed during development: `Poller.results` was `Signal(dict, …)`, which Qt converts to a
    QVariantMap and drops the integer row-id keys. It is now `Signal(object, float)`.
- `a483589`: TIME (D, signed ms) and S5TIME (W, time base + BCD) formats, with TIA-style display,
  flexible write input, and invalid BCD shown as raw hex. Plus 41 new tests, README and help text.

### 5. Open questions / next steps
- **Not checked on a real CPU:** that a BOOL write leaves the other bits in its byte unchanged.
  The snap7 test server ignores the bit offset, so only real hardware can confirm this.
- Not implemented: timers/counters (`T n`, `C n`/`Z n`), LREAL/LINT/LWORD, WSTRING, DATE/TOD/DTL,
  peripheral I/O (`PIW`/`PQW`), and a confirmation option before writes.
- The user's saved `watchtable.json` was kept out of git and moved out of the repo.
- Windows exe is unsigned, so SmartScreen/Defender may warn about it.
