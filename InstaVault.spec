# -*- mode: python ; coding: utf-8 -*-
from pathlib import Path

assets = Path(SPECPATH) / "instavault" / "resources"
a = Analysis(
    ["desktop.py"], pathex=[SPECPATH],
    datas=[(str(assets / f), "instavault/resources") for f in ("vault.ico", "style.qss")]
          + [("LICENSE", "."), ("README-DESKTOP.md", ".")],
    hiddenimports=[], excludes=["tkinter", "PySide6.QtWebEngineCore", "unittest"],
)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="Synthyx InstaVault",
          console=False, icon=str(assets/"vault.ico"), upx=False)
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name="Synthyx InstaVault")
