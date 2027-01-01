# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec: The Agency -> dist-installer/Agency/Agency.exe (onedir).

Onedir (not onefile) is deliberate: the supervisor re-execs itself per
service (``Agency.exe --serve api|butler|pilot``), which is slow and fragile
with onefile's temp extraction. Entry point is the stdlib-only supervisor
``src/agency/desktop_app.py``; all agency.* service modules are collected
because the pilot/API import large parts of the tree lazily at runtime.

Console: windowed (console=False) by default. For debugging rebuild with
``AGENCY_CONSOLE=1`` (or build_installer.ps1 -Console) to get a console exe
whose supervisor messages and Ctrl+C handling are visible.

No API key (or any secret) is packaged: first run creates a template .env
under %LOCALAPPDATA%\\TheAgency and prompts for the key there.
"""

import os
import re
import tomllib
from pathlib import Path

from PyInstaller.config import CONF

from PyInstaller.utils.hooks import collect_submodules

ROOT = os.path.abspath(os.path.join(SPECPATH, ".."))
SRC = os.path.join(ROOT, "src")
CONSOLE = os.environ.get("AGENCY_CONSOLE") == "1"

version = tomllib.loads((Path(ROOT) / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
    raise ValueError("Expected a three-part release version")
version_file = Path(CONF["workpath"]) / "agency-version.txt"
template = (Path(SPECPATH) / "version_info.txt").read_text(encoding="utf-8")
version_file.write_text(
    template.format(version=version, numbers=tuple(map(int, version.split("."))) + (0,)),
    encoding="utf-8",
)

datas = [
    # Built GUI static assets (prototype UI, pilot UI, Mission Control SPA).
    (os.path.join(SRC, "agency", "prototype", "static"), "agency/prototype/static"),
    # Built-in factory prompts.
    (
        os.path.join(SRC, "agency", "factory", "prompts_builtin"),
        "agency/factory/prompts_builtin",
    ),
    # Runtime-referenced config (Butler templates resolve via parents[3]/config).
    (os.path.join(ROOT, "config"), "config"),
]

hiddenimports = (
    collect_submodules("agency")
    + collect_submodules("uvicorn")
    + [
        "agency.api.server",
        "agency.butler.server",
        "agency.prototype.pilot_launcher",
        # Frozen ``--serve telegram`` runs the top-level poller via
        # runpy.run_module("telegram_bot") -- a bare string static analysis
        # cannot see. src/telegram_bot.py rides in via pathex=[SRC]; its
        # agency.telegram.* imports are already collected above, and its
        # own imports (httpx/structlog/dotenv/...) follow from this entry.
        "telegram_bot",
        "aiosqlite",
        "httptools",
        "uvicorn.lifespan.on",
        "uvicorn.protocols.http.auto",
        "uvicorn.protocols.websockets.auto",
        "websockets",
    ]
)

a = Analysis(
    [os.path.join(SRC, "agency", "desktop_app.py")],
    pathex=[SRC],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    # Dev/test tooling must not bloat the frozen app.
    excludes=["pytest", "_pytest", "mypy", "ruff", "IPython", "matplotlib"],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="Agency",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=CONSOLE,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    version=str(version_file),
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="Agency",
)
