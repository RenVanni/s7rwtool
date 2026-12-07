# PyInstaller one-file build:  pyinstaller s7rwtool.spec
# Build on the target OS (a Windows .exe must be built on Windows).
from PyInstaller.utils.hooks import collect_all

datas, binaries, hiddenimports = collect_all("snap7")

a = Analysis(
    ["s7rwtool/__main__.py"],
    pathex=["."],
    datas=datas,
    binaries=binaries,
    hiddenimports=hiddenimports,
    excludes=["tkinter", "PySide6.QtWebEngineCore", "PySide6.Qt3DCore", "PySide6.QtQuick", "PySide6.QtQml"],
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    name="s7rwtool",
    console=False,
    upx=False,
)
