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
  - `split_host_port` parses the IP field (`ip`, `ip:port`, `[v6]:port`; default port 102).
- `s7rwtool/worker.py`: the `Poller` QThread for cyclic reads, and `run_in_background` for
  one-shot jobs whose callbacks run on the GUI thread.
- `s7rwtool/model.py`: `WatchModel` table model. It always keeps an empty last row. Rows are
  keyed by `Row.id`, not by index, because rows can change while polling runs.
- `s7rwtool/injection.py` (no Qt): signal injection core.
  - `load_influx_csv` reads the InfluxDB Web UI CSV export (annotated or plain). It finds
    `_time`/`_value` by name, and rejects files with more than one series (`result`+`table`).
  - `prepare` encodes every sample up front with `address.encode`.
  - `play` is the write loop, with a fixed schedule on the recorded timestamps, a 50 ms
    minimum write interval and skipping. Tested with a fake clock in `tests/test_injection.py`.
- `s7rwtool/inject_dialog.py`: the Inject signal dialog. `worker.Injector` is the QThread
  around `play`.
- `s7rwtool/row_actions.py`: `RowActionDelegate` paints per-row Write/Toggle buttons in
  `COL_ACTION` and reports clicks by row id. `MainWindow._row_action_enabled` decides when a button
  is enabled.
- `tools/patch_nettoplcsim_port.py`: in-place byte patch of NetToPLCsim 1.2.5.0 to listen on a
  port other than 102, so no admin rights are needed. It changes the `ldc.i4.s 102` operand
  only, so the port is limited to 1..127. It refuses any file whose SHA-256 differs. Not part
  of the app.
- `s7rwtool/main_window.py`: the UI, connect/read/write flows (direct or via the SSH gateway), JSON/CSV save/load, and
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
- Qt tests must use the session `qapp` fixture from `tests/conftest.py` (offscreen). A second
  Qt application object, or a plain `QCoreApplication`, crashes the run when widgets are created.
- The snap7 test server ignores the bit offset of bit writes. Don't write tests that expect
  neighbouring bits to be preserved.
- **Signal injection:** one at a time. It never auto-starts and is never saved in the session.
  It stops on disconnect, on connection loss, on close, and when its row's tag changes. Manual
  writes to that row are refused.
- `tests/influxdb_example_data.csv` is real plant data. It stays local and git-ignored. Tests use
  the anonymized `tests/data/influx_sample.csv`.
- Never commit saved watch tables (`*.json`/`*.csv` from the app). They hold real plant addresses and IPs.

## SSH gateway
Reaches PLCs through an on-site Linux server, using SSH local forwarding to
`<ip>:102` (paramiko, in-process).
- `s7rwtool/gateway.py` (no Qt) contains:
  - `Gateway`: the SSH session, kept across PLC connects
  - `open_forward(ip)` → `Forward`, a `127.0.0.1:<ephemeral>` listener bridged to a `direct-tcpip` channel
  - `generate_key`, `authorized_keys_line`, and the host key pin helpers
- `s7rwtool/gateway_dialog.py`: the settings dialog and QSettings load/save (`gateway/*` keys).
- Flow in `main_window.py`:
  - `Gateway.connect` raises `HostKeyUnknown` or `PassphraseRequired`.
  - The GUI thread asks the user, then retries the background job.
  - The passphrase is kept only in memory.
- Tests: `tests/test_gateway.py` puts a paramiko `ServerInterface` "sshd" in front of snap7's `Server`.
- **Fixed constraints from the user:**
  - Nothing on the server except an `authorized_keys` line and an `sshd_config` `Match` block.
  - No device catalog, no forced-command or relay scripts, no firewall changes.
- **No IP range check in the app** (removed at the user's request, because an app-side-only check
  isn't a real restriction). The server's sshd config and the network firewall decide what is reachable.
- Auth uses only the configured key file. No SSH agent support (removed at the user's request).
- The dialog shows only the `authorized_keys` line. The sshd `Match` block is the server admin's job.
- **The app generates the ed25519 key** in its config folder, never in the repo. Never commit private
  keys.
- The tunnel plugs in through the existing port argument:
  `PlcClient.connect("127.0.0.1", rack, slot, port=<ephemeral>)`. Don't change the snap7 call
  path for it.
- Host key:
  - Confirm it on first use, then pin it in the app's own `known_hosts` and use `RejectPolicy`.
  - Never use `AutoAddPolicy`.
- paramiko 5: `PKey.from_path(path, password=<bytes>)`. An encrypted key without a password raises
  `TypeError`, not `PasswordRequiredException` (handled in `_load_key`).
