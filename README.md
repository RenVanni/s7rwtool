# S7 R/W Tool

A minimal watch/modify table for Siemens S7 PLCs, for quick debugging and
configuration when TIA Portal / STEP 7 and the project source are not at hand.
It works like TIA's *Watch table*, but only with **absolute addresses** over
**PUT/GET** (snap7). There's no symbolic access.

Stack: Python 3.10+ · [python-snap7](https://github.com/gijzelaerr/python-snap7) · PySide6 (Qt 6) · paramiko · PyInstaller.

## Run

```bash
python -m venv .venv
.venv/bin/pip install -e .          # Windows: .venv\Scripts\pip install -e .
.venv/bin/python -m s7rwtool
```

## Build a single executable

```bash
.venv/bin/pip install pyinstaller
.venv/bin/pyinstaller s7rwtool.spec   # -> dist/s7rwtool(.exe)
```

Build on the OS you want to run on. A Windows `.exe` has to be built on Windows.

## Usage

1. Enter IP, Rack and Slot, then press **Connect**. The status line shows the CPU state and PDU size.
   For a non-standard port, add it to the IP: `127.0.0.1:112`.
2. Type addresses in the table. A new empty row appears automatically.
   The *Display format* defaults from the address width (X→BOOL, B→BYTE, W→INT, D→REAL)
   and can be changed with the drop-down.
3. **Read once** (F5), or **Read cyclic** (F6) with the chosen poll rate.
   Values that changed since the previous read are highlighted.
4. Enter *Modify values* and press **Write** (F9). This writes every row that has a modify value.
   Right-click → *Write selected rows* writes only the selection.
   If any modify value is invalid, **nothing** is written.
   Each row also has its own **Write** button (enabled when the row has a Modify value), and BOOL
   rows have a **Toggle** button. Toggle reads the bit from the PLC and writes the opposite value
   with a bit-level write, so it never relies on a stale display. Both are disabled while
   disconnected, while another read/write is running, and on a row with a signal injection.
5. **Save…/Open…** stores the table as JSON (including connection settings) or CSV
   (columns `name,address,format,write`). It's editable in Excel. Ctrl+C / Ctrl+V copy and
   paste cells as tab-separated text. The last session is restored on start.
   Opening a table while connected asks first. If you agree, it stops cyclic reading and any
   signal injection and disconnects, because the table can change the PLC address.

### Addresses

| Area | Bit | Byte | Word | DWord |
|---|---|---|---|---|
| Data block | `DB1.DBX0.0` | `DB1.DBB0` | `DB1.DBW0` | `DB1.DBD0` |
| Merker | `M0.0` | `MB0` | `MW0` | `MD0` |
| Inputs | `I0.0` / `E0.0` | `IB0` / `EB0` | `IW0` / `EW0` | `ID0` / `ED0` |
| Outputs | `Q0.0` / `A0.0` | `QB0` / `AB0` | `QW0` / `AW0` | `QD0` / `AD0` |

### Formats and write syntax

| Width | Formats | Write examples |
|---|---|---|
| X | BOOL | `TRUE`, `FALSE`, `1`, `0` |
| B | BYTE, SINT, USINT, CHAR, HEX, BIN, STRING[n] | `16#FF`, `255`, `-5`, `A`, `2#1010_0101`, `text` |
| W | INT, UINT, WORD, S5TIME, HEX, BIN | `-1234`, `16#FFFF`, `0x1234`, `S5T#1S_500MS` |
| D | REAL, DINT, UDINT, DWORD, TIME, HEX, BIN | `1.5`, `-100000`, `16#DEADBEEF`, `T#1H_30M` |

TIME and S5TIME values are shown TIA-style (`T#1D_2H_3M_4S_5MS`, `S5T#2M_30S`). For writing, `T#`/`S5T#`
prefixes, lower case, no underscores (`t#1h30m`), decimals (`2.5s`) and plain milliseconds (`1500`) all work.
S5TIME uses the finest time base that fits (max `S5T#2H_46M_30S`). Anything below that base's
resolution is truncated, as in the Siemens converters.

`STRING[n]` uses the byte address where the string starts and occupies n+2 bytes.

BOOL writes use S7 bit access, so the other bits in the same byte are not touched.

## Signal injection

Plays a recorded signal into one address, for example to simulate a sensor during commissioning.

1. In the InfluxDB Data Explorer, build a query that returns **one series** (one measurement,
   one field, one tag set) over the time range you want, then press **CSV** to download it.
   An aggregate window (e.g. 250 ms, `mean`) keeps the file small and the spacing regular.
2. Connect, right-click the target row → **Inject signal…**, and choose the file. The dialog shows
   the series, sample count, duration, sample spacing, value range and the jump at the loop point.
3. Set the scale and offset (written value = recorded value × scale + offset), playback speed,
   loop, and what to do when it ends: hold the last value, or write a fixed value.
4. **Start injection**. The row's Modify cell shows the progress. Turn on **Read cyclic** to see
   the read-back. Stop with **Stop injection** or right-click → *Stop injection*.

How it behaves:

- Samples are written on their **recorded timestamps** (they may be unevenly spaced). Between
  samples the value is held. A loop lasts the recording plus one typical sample gap.
- Writes are at least 50 ms apart. If the PLC link is slower than the signal, samples are
  skipped to stay on schedule (the count is shown in the row) rather than falling behind.
- Every sample is encoded **before** the first write, so a value out of range for the address
  format (e.g. 40000 into an INT) stops the injection before it starts. Integers are rounded,
  BOOL is TRUE from 0.5 up. Numeric formats, BOOL and TIME (milliseconds) are supported.
- Only one injection runs at a time. While it runs, manual writes to that row are refused.
- It stops on disconnect, connection loss, closing the app, after 5 failed writes in a row,
  or when the row's address or format is changed or the row is deleted. The end value is written
  when it finishes or is stopped, not after a connection loss or write errors.
- Injections are never saved or restored with the session.

Signal files contain real plant data. Don't commit them.

## Testing against PLCSIM (S7-1200, PLCSIM V17) without admin rights

Classic PLCSIM has no TCP/IP access. [NetToPLCsim](https://sourceforge.net/projects/nettoplcsim/files)
bridges it to the network, but needs admin rights to take port 102 from the Siemens
"S7DOS Help Service". `tools/patch_nettoplcsim_port.py` makes a copy of NetToPLCsim **1.2.5.0**
that listens on another port (1..127; default 112), so it runs as a normal user:

```bash
python tools/patch_nettoplcsim_port.py <NetToPLCsim bin folder> <output folder> --port 112
```

It only patches the exact 1.2.5.0 release files (checked by hash) and leaves the originals alone.
In NetToPLCsim, add a station with network IP `127.0.0.1` and the PLCSIM CPU's IP, then start it.
In this app, connect to `127.0.0.1:112`, Rack 0, Slot 1.

## Remote access through an SSH gateway

When the PLCs are only reachable on site, the tool can connect through an on-site Linux server
over SSH. The server's own sshd forwards TCP port 102 to the PLC.

1. **Gateway…** → enter the server's host, SSH port and user (default `plcproxy`), then press
   **Generate key…**. This creates an ed25519 key pair in the app config folder
   (`%APPDATA%\s7rwtool\` or `~/.config/s7rwtool/`). The private key never leaves the laptop.
   A passphrase is optional. If you set one, the app asks for it on connect and keeps it only
   in memory. Only this key file is used; SSH agents are not.
2. **Copy line** and add it to the gateway user's `~/.ssh/authorized_keys` on the server:
   `restrict,port-forwarding ssh-ed25519 AAAA… s7rwtool@<host> <date>`.
   The server's sshd must allow local forwarding to port 102 for that user.
3. Tick **via gateway** and press **Connect** as usual. On first use the app shows the server's
   host key fingerprint. Compare it with `ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub` on the
   server before you accept. The key is then pinned in the app's own `known_hosts`. A changed
   key is refused. **Gateway… → Forget host key** clears it.

Switching PLCs reuses the same SSH session. Each connect opens a local `127.0.0.1` port that
forwards to `<PLC IP>:102`. The app does not restrict which addresses can be reached. The
server's sshd configuration and the network firewall decide that.

QSettings stores only the host, port, user and key path. It never stores passphrases.

## PLC prerequisites

- **S7-1200 / S7-1500:** in the CPU properties, *Protection & Security → Connection mechanisms*,
  enable **Permit access with PUT/GET communication from remote partner**. DBs must have
  **Optimized block access** turned off. Optimized DBs have no absolute addresses.
  Rack 0 / Slot 1 (S7-1200 and S7-1500 also accept Slot 0).
- **S7-300:** Rack 0 / Slot 2. **S7-400:** see the hardware configuration.
- Firewall: TCP port 102.

> ⚠️ Writing to a running PLC changes the process. Make sure that is safe before pressing **Write**.

## Development

```bash
.venv/bin/pip install -e '.[dev]'
.venv/bin/pytest
```

`tests/test_injection.py` covers the InfluxDB CSV loader and the playback schedule (with a fake clock).
`tests/data/influx_sample.csv` is a short anonymized Web UI export.
`tests/test_integration.py` runs against python-snap7's built-in S7 server, so no hardware is needed.
`tests/test_gateway.py` adds a paramiko test sshd in front of it to test the SSH gateway end to end.
That simulator ignores the bit offset of bit-level writes. You can only verify that writing a BOOL
leaves the neighbouring bits alone on a real CPU.
