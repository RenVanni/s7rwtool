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
2. Type addresses in the table. A new empty row appears automatically.
   The *Display format* defaults from the address width (X→BOOL, B→BYTE, W→INT, D→REAL)
   and can be changed with the drop-down.
3. **Read once** (F5), or **Read cyclic** (F6) with the chosen poll rate.
   Values that changed since the previous read are highlighted.
4. Enter *Modify values* and press **Write** (F9). This writes every row that has a modify value.
   Right-click → *Write selected rows* writes only the selection.
   If any modify value is invalid, **nothing** is written.
5. **Save…/Open…** stores the table as JSON (including connection settings) or CSV
   (columns `name,address,format,write`). It's editable in Excel. Ctrl+C / Ctrl+V copy and
   paste cells as tab-separated text. The last session is restored on start.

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

## Remote access through an SSH gateway

When the PLCs (`192.168.0.0/16`) are only reachable on site, the tool can connect through an
on-site Linux server over SSH. The server's own sshd forwards TCP port 102 to the PLC. Nothing is
installed on the server except one `authorized_keys` line and an `sshd_config` `Match` block.

1. **Gateway…** → enter the server's host, SSH port and user (default `plcproxy`), then press
   **Generate key…**. This creates an ed25519 key pair in the app config folder
   (`%APPDATA%\s7rwtool\` or `~/.config/s7rwtool/`). The private key never leaves the laptop.
   A passphrase is optional. If you set one, the app asks for it on connect and keeps it only
   in memory. Keys from an SSH agent (Windows OpenSSH agent, Pageant) are tried first.
2. **Copy server text** and apply it on the server as root. It contains:
   - `useradd -m -s /usr/sbin/nologin plcproxy`
   - the `authorized_keys` line: `restrict,port-forwarding ssh-ed25519 AAAA… s7rwtool@<host> <date>`
   - a `Match User plcproxy` block with `AllowTcpForwarding local`, `PermitOpen *:102`,
     `ForceCommand /usr/sbin/nologin` and no TTY, X11 or agent forwarding.
     Put it at the **end** of `sshd_config`, after all global settings.
   - `sshd -t`, a reload, and an `sshd -T -C user=plcproxy,…` command to check that it applies.
3. Tick **via gateway** and press **Connect** as usual. On first use the app shows the server's
   host key fingerprint. Compare it with `ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub` on the
   server before you accept. The key is then pinned in the app's own `known_hosts`. A changed
   key is refused. **Gateway… → Forget host key** clears it.

Switching PLCs reuses the same SSH session. Each connect opens a local `127.0.0.1` port that
forwards to `<PLC IP>:102`.

> **The address range is enforced only by the app.** OpenSSH can't limit forwarding to a
> CIDR, so the server allows port 102 on any host it can reach. The app only accepts literal
> IPs inside the *Allowed PLC range* (default `192.168.0.0/16`). Hostnames are refused because
> the server would resolve them. The network firewall still limits what the server can reach.

QSettings stores only the host, port, user, key path, range and the agent option. It never
stores passphrases.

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

`tests/test_integration.py` runs against python-snap7's built-in S7 server, so no hardware is needed.
`tests/test_gateway.py` adds a paramiko test sshd in front of it to test the SSH gateway end to end.
That simulator ignores the bit offset of bit-level writes. You can only verify that writing a BOOL
leaves the neighbouring bits alone on a real CPU.
