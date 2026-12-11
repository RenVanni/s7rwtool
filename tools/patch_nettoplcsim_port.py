"""Patch NetToPLCsim 1.2.5.0 to listen on a TCP port other than 102.

NetToPLCsim hard-codes the S7 port 102, which the Siemens "S7DOS Help Service"
already holds, so it normally needs admin rights to stop that service. With
another port it can run as a normal user.

The patch replaces the one-byte operand of ``ldc.i4.s 102`` in place, so no
other byte moves. That limits the new port to 1..127 (signed byte). Patched:

  IsoToS7online.dll  IsoToS7online.start()    new TcpServer(m_Provider, 102)
  NetToPLCsim.exe    FormMain.FormMain_Shown  Tools.IsTcpPortAvailable(102)  x2
                     (so startup checks the new port and does not offer to stop
                     the Siemens service)

Only the exact 1.2.5.0 release files are accepted (checked by SHA-256 and by
the bytes around each patch). The originals are not modified.

Usage:  python tools/patch_nettoplcsim_port.py <bin folder> <output folder> [--port 112]

NetToPLCsim is LGPL-3 (Thomas Wiens). Keep the license with patched copies.
"""

from __future__ import annotations

import argparse
import hashlib
import shutil
import sys
from pathlib import Path

ORIGINAL_SHA256 = {
    "IsoToS7online.dll": "16804efa8db1d1e4984f05fbc6c2f1274649351194a51c7b1ecf644704b9b8e4",
    "NetToPLCsim.exe": "ba1acc09eaa1861676e52fca96d945d44428e172398596f4b99e85ef30d0c437",
}

# file -> list of (offset of the 0x1F opcode, bytes expected after the operand)
PATCHES = {
    "IsoToS7online.dll": [
        (0x285F, bytes.fromhex("7335000006")),   # newobj TcpServer::.ctor(provider, port)
    ],
    "NetToPLCsim.exe": [
        (0x175C, bytes.fromhex("28a1000006")),   # call Tools::IsTcpPortAvailable(port)
        (0x17F9, bytes.fromhex("28a1000006")),
    ],
}


def patch(src: Path, dst: Path, port: int) -> None:
    if not 1 <= port <= 127:
        raise SystemExit("Port must be 1..127 (the in-place patch has a one-byte operand)")
    if port == 102:
        raise SystemExit("Port 102 is the original; choose another one")
    if dst.resolve() == src.resolve():
        raise SystemExit("Output folder must differ from the input folder")

    blobs = {}
    for name, sha in ORIGINAL_SHA256.items():
        data = (src / name).read_bytes()
        if hashlib.sha256(data).hexdigest() != sha:
            raise SystemExit(f"{name}: not the NetToPLCsim 1.2.5.0 release file (SHA-256 differs)")
        buf = bytearray(data)
        for off, after in PATCHES[name]:
            if buf[off:off + 2] != b"\x1f\x66" or buf[off + 2:off + 7] != after:
                raise SystemExit(f"{name}: unexpected bytes at {off:#x}")
            buf[off + 1] = port
        blobs[name] = bytes(buf)

    dst.mkdir(parents=True, exist_ok=True)
    for f in src.iterdir():
        if f.is_file() and f.name not in blobs:
            shutil.copy2(f, dst / f.name)
    for name, data in blobs.items():
        (dst / name).write_bytes(data)
        print(f"{name}: port 102 -> {port}  sha256 {hashlib.sha256(data).hexdigest()}")
    print(f"Patched copy in {dst}")


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("src", type=Path, help="NetToPLCsim 1.2.5.0 bin folder")
    ap.add_argument("dst", type=Path, help="output folder for the patched copy")
    ap.add_argument("--port", type=int, default=112, help="new port, 1..127 (default 112)")
    a = ap.parse_args(argv)
    patch(a.src, a.dst, a.port)


if __name__ == "__main__":
    main(sys.argv[1:])
