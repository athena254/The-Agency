"""Build one single-host release artifact from the built wheel.

The archive bundles the wheel (which carries the packaged Mission Control
assets), those assets extracted from the wheel, a thin wrapper around the
existing owner pilot launcher, operator instructions and a checksum manifest.

This only packages build output: it never installs or syncs dependencies,
reads credentials, publishes or tags.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import re
import shutil
import tarfile
import tempfile
import tomllib
import zipfile
from pathlib import Path
from typing import Any

TARGETS = ("linux", "windows")
VERSION_RE = re.compile(r"^\d+\.\d+\.\d+$")
WHEEL_NAME_RE = re.compile(r"^theagency-(\d+\.\d+\.\d+)-py3-none-any\.whl$")
MC_PREFIX = "agency/prototype/static/mission-control/"

START_LINUX = """#!/usr/bin/env bash
# Thin wrapper around the supported owner pilot launcher.
set -euo pipefail
exec python3 -m agency.prototype.pilot_launcher "$@"
"""

START_WINDOWS = """@echo off
rem Thin wrapper around the supported owner pilot launcher.
python -m agency.prototype.pilot_launcher %*
exit /b %ERRORLEVEL%
"""

README_TEMPLATE = """# The Agency {version} — {target} single-host artifact

Install the wheel into the environment that will run the service:

    python -m pip install dist/{wheel_name}

Create a private data directory containing `owner.json`, then start the
loopback service. Arguments are passed to the existing
`agency.prototype.pilot_launcher` module:

    {start_command} --data-dir <absolute-dir> --config <absolute-dir>/owner.json

`--check` is read-only preflight. The first start creates `owner.token`; keep
the data directory private. Mission Control is served at
http://127.0.0.1:47110/mission-control.

`mission-control/` is the packaged console asset set extracted from the wheel.
`SHA256SUMS` covers every other file in this archive. No credentials, runtime
databases or provider keys are bundled.
"""


def read_version(root: Path) -> str:
    """Read the release version from pyproject, the single source of truth."""
    data = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    version = data["project"]["version"]
    if not isinstance(version, str) or VERSION_RE.fullmatch(version) is None:
        raise ValueError("invalid project version")
    return version


def _asset_path(name: str) -> str:
    """Return a safe path relative to the packaged asset prefix."""
    relative = name[len(MC_PREFIX) :]
    if not relative or relative.startswith("/") or "\\" in relative or ".." in relative.split("/"):
        raise ValueError("unsafe Mission Control asset path")
    return relative


def verify_wheel(wheel: Path, version: str) -> tuple[str, ...]:
    """Prove the wheel matches the release version and carries the console."""
    match = WHEEL_NAME_RE.fullmatch(wheel.name)
    if match is None or match.group(1) != version:
        raise ValueError("wheel filename does not match project version")
    with zipfile.ZipFile(wheel) as archive:
        names = archive.namelist()
        metadata = next((name for name in names if name.endswith(".dist-info/METADATA")), None)
        if metadata is None:
            raise ValueError("wheel missing METADATA")
        text = archive.read(metadata).decode("utf-8")
        if re.search(rf"^Version: {re.escape(version)}$", text, re.MULTILINE) is None:
            raise ValueError("wheel metadata version mismatch")
        assets = tuple(
            sorted(
                _asset_path(name)
                for name in names
                if name.startswith(MC_PREFIX) and not name.endswith("/")
            )
        )
    if "index.html" not in assets:
        raise ValueError("wheel missing packaged Mission Control assets")
    if not any(asset.startswith("assets/") and asset.endswith(".js") for asset in assets):
        raise ValueError("wheel missing Mission Control JavaScript bundle")
    if not any(asset.startswith("assets/") and asset.endswith(".css") for asset in assets):
        raise ValueError("wheel missing Mission Control CSS bundle")
    return assets


def build_artifact(root: Path, wheel: Path, target: str, out: Path) -> dict[str, Any]:
    """Create a deterministic linux tar.gz or windows zip release artifact."""
    if target not in TARGETS:
        raise ValueError("unsupported target")
    version = read_version(root)
    assets = verify_wheel(wheel, version)
    top = f"theagency-{version}-{target}"

    with tempfile.TemporaryDirectory(prefix="theagency-artifact-") as tmp:
        base = Path(tmp) / top
        (base / "dist").mkdir(parents=True)
        shutil.copyfile(wheel, base / "dist" / wheel.name)

        with zipfile.ZipFile(wheel) as archive:
            for asset in assets:
                destination = base / "mission-control" / asset
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_bytes(archive.read(MC_PREFIX + asset))

        start_name = "start.sh" if target == "linux" else "start.cmd"
        (base / start_name).write_text(
            START_LINUX if target == "linux" else START_WINDOWS, encoding="utf-8", newline="\n"
        )
        (base / "README.md").write_text(
            README_TEMPLATE.format(
                version=version,
                target=target,
                wheel_name=wheel.name,
                start_command="./start.sh" if target == "linux" else "start.cmd",
            ),
            encoding="utf-8",
        )

        files = sorted(path for path in base.rglob("*") if path.is_file())
        sums = [
            f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.relative_to(base).as_posix()}"
            for path in files
        ]
        (base / "SHA256SUMS").write_text("\n".join(sums) + "\n", encoding="utf-8")

        out.parent.mkdir(parents=True, exist_ok=True)
        if target == "linux":
            _write_tar(base, top, out)
        else:
            _write_zip(base, top, out)

    return {
        "version": version,
        "target": target,
        "wheel": wheel.name,
        "mission_control_files": len(assets),
        "artifact": out.name,
        "sha256": hashlib.sha256(out.read_bytes()).hexdigest(),
    }


def _write_tar(base: Path, top: str, out: Path) -> None:
    """Write a reproducible tar.gz with no host identity or timestamps."""
    with (
        out.open("wb") as raw,
        gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0) as compressed,
        tarfile.open(fileobj=compressed, mode="w", format=tarfile.USTAR_FORMAT) as tar,
    ):
        for path in sorted(base.rglob("*")):
            relative = path.relative_to(base).as_posix()
            info = tar.gettarinfo(str(path), arcname=f"{top}/{relative}")
            info.mtime = 0
            info.uid = 0
            info.gid = 0
            info.uname = ""
            info.gname = ""
            info.mode = 0o755 if path.is_dir() or relative == "start.sh" else 0o644
            if path.is_file():
                with path.open("rb") as stream:
                    tar.addfile(info, stream)
            else:
                tar.addfile(info)


def _write_zip(base: Path, top: str, out: Path) -> None:
    """Write a reproducible zip with fixed timestamps and permissions."""
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(p for p in base.rglob("*") if p.is_file()):
            relative = path.relative_to(base).as_posix()
            info = zipfile.ZipInfo(f"{top}/{relative}", date_time=(1980, 1, 1, 0, 0, 0))
            info.external_attr = 0o644 << 16
            archive.writestr(info, path.read_bytes())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--root",
        type=Path,
        default=Path(__file__).resolve().parents[1],
        help="repository root holding pyproject.toml",
    )
    parser.add_argument("--wheel", type=Path, required=True, help="built theagency wheel")
    parser.add_argument("--target", choices=TARGETS, required=True)
    parser.add_argument("--out", type=Path, required=True, help="archive to write")
    args = parser.parse_args(argv)
    manifest = build_artifact(args.root, args.wheel, args.target, args.out)
    print(json.dumps(manifest, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
