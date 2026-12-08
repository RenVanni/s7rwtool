# CLAUDE.md

S7 R/W Tool is a single-window PySide6 app that reads and writes Siemens S7 PLC data by **absolute
address** over PUT/GET using python-snap7. It works like the TIA watch table, with no symbolic access.
Background and decisions: `SESSION_NOTES.md`. User-facing documentation: `README.md`.

## Commands (Linux/WSL)
- Python: use `.venv/bin/python`. The venv runs 3.12. System `python3` is 3.6 and too old.
  Recreate with `python3.12 -m venv .venv && .venv/bin/pip install -e '.[dev]'`.
- Run the app: `.venv/bin/python -m s7rwtool`.
- Tests: `.venv/bin/python -m pytest -q`. These include integration tests against snap7's
  built-in `Server`, so no PLC is needed.
- Headless GUI runs: set `QT_QPA_PLATFORM=offscreen`. Stub `QMessageBox.warning`, since modal
  dialogs block.

## Windows build
- The Windows clone is at `C:\Users\renato.vanni\dev\s7rwtool` (`/mnt/c/...` from WSL). It has its
  own `.venv` made from `C:\Users\renato.vanni\AppData\Local\Programs\Python\Python312`.
- To update and build: `git pull`, then
  `.venv\Scripts\pyinstaller --noconfirm s7rwtool.spec` → `dist\s7rwtool.exe`.
- Run these from WSL by calling `.venv/Scripts/*.exe` with that folder as the working directory.
- Build from the clone, never from the WSL path.

## Layout
- `s7rwtool/address.py`: address parsing (`parse` → `Tag`), the `FORMAT_CHOICES` list, and
  `decode`/`encode` per format. Pure Python with no Qt, unit-tested in `tests/test_address.py`.
- `s7rwtool/plc.py`: `PlcClient` wraps `snap7.Client` behind an RLock.
  - `read()` merges tags into blocks with `plan_blocks`. If a block fails, it retries each tag alone.
  - `write()` returns a `{key: error}` dict.
  - Raises `ConnectionLost` when the link drops.
- `s7rwtool/worker.py`: the `Poller` QThread for cyclic reads, and `run_in_background` for
  one-shot jobs whose callbacks run on the GUI thread.
- `s7rwtool/model.py`: `WatchModel` table model. It always keeps an empty last row. Rows are
  keyed by `Row.id`, not by index, because rows can change while polling runs.
- `s7rwtool/main_window.py`: the UI, connect/read/write flows, JSON/CSV save/load, and
  session restore through QSettings.

## Conventions and gotchas
- **Adding a format:** add it to `_FORMATS` (the width letter it accepts, its byte size, and a
  struct code or None) and to `FORMAT_CHOICES`. Add `decode`/`encode` branches if no struct code
  covers it. Add round-trip tests.
- Display strings follow TIA style: `16#..`, `2#...._....`, `T#1H_2M`, `S5T#..`, `'text'`.
- **Never block the GUI thread on PLC I/O.** Go through `run_in_background` or the `Poller`.
- **Signals that carry dicts with int keys must be typed `Signal(object)`.** `Signal(dict)`
  turns into a QVariantMap and silently drops the int keys.
- **BOOL writes must stay bit-level** (`WordLen.Bit`, start = byte*8+bit). Never use
  read-modify-write.
- **Writes are all-or-nothing:** validate every row before sending anything.
- The snap7 test server ignores the bit offset of bit writes. Don't write tests that expect
  neighbouring bits to be preserved.
- Never commit saved watch tables (`*.json`/`*.csv` from the app). They hold real plant addresses and IPs.
