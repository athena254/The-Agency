"""Hermetic tests for the single-host release artifact builder.

No wheel is built, no dependency is installed and no network is used: a small
synthetic wheel stands in for ``uv build`` output.
"""

from __future__ import annotations

import hashlib
import importlib.util
import tarfile
import zipfile
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PATH = ROOT / "scripts" / "build_release_artifact.py"
VERSION = "0.3.5"


@pytest.fixture
def builder() -> ModuleType:
    spec = importlib.util.spec_from_file_location("build_release_artifact", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _root(tmp_path: Path, version: str = VERSION) -> Path:
    (tmp_path / "pyproject.toml").write_text(
        f'[project]\nname = "theagency"\nversion = "{version}"\n', encoding="utf-8"
    )
    return tmp_path


def _wheel(
    tmp_path: Path,
    *,
    version: str = VERSION,
    assets: bool = True,
    traversal: bool = False,
    name_version: str | None = None,
) -> Path:
    wheel = tmp_path / f"theagency-{name_version or version}-py3-none-any.whl"
    prefix = "agency/prototype/static/mission-control/"
    with zipfile.ZipFile(wheel, "w") as archive:
        archive.writestr(
            f"theagency-{version}.dist-info/METADATA",
            f"Metadata-Version: 2.1\nName: theagency\nVersion: {version}\n",
        )
        if assets:
            archive.writestr(f"{prefix}index.html", "<html>mission control</html>")
            archive.writestr(f"{prefix}assets/index-abc.js", "console.log('ready')")
            archive.writestr(f"{prefix}assets/index-abc.css", "body { color: #fff }")
        if traversal:
            archive.writestr(f"{prefix}../../outside.txt", "must not be shipped")
    return wheel


def _tar_members(archive: Path) -> dict[str, bytes]:
    with tarfile.open(archive, "r:gz") as bundle:
        return {
            member.name: bundle.extractfile(member).read()
            for member in bundle.getmembers()
            if member.isfile()
        }


def _zip_members(archive: Path) -> dict[str, bytes]:
    with zipfile.ZipFile(archive) as bundle:
        return {name: bundle.read(name) for name in bundle.namelist()}


def test_linux_artifact_contains_wheel_assets_and_reused_launcher(
    builder: ModuleType, tmp_path: Path
) -> None:
    wheel = _wheel(tmp_path)
    out = tmp_path / "dist" / "artifact.tar.gz"

    manifest = builder.build_artifact(_root(tmp_path), wheel, "linux", out)

    members = _tar_members(out)
    top = f"theagency-{VERSION}-linux"
    assert f"{top}/dist/{wheel.name}" in members
    assert members[f"{top}/mission-control/index.html"] == b"<html>mission control</html>"
    assert f"{top}/mission-control/assets/index-abc.js" in members
    assert f"{top}/mission-control/assets/index-abc.css" in members
    assert "agency.prototype.pilot_launcher" in members[f"{top}/start.sh"].decode()
    assert "start.sh" in members[f"{top}/README.md"].decode()
    with tarfile.open(out, "r:gz") as archive:
        assert archive.getmember(f"{top}/start.sh").mode == 0o755
        assert archive.getmember(f"{top}/README.md").mode == 0o644
    assert manifest["version"] == VERSION
    assert manifest["target"] == "linux"
    assert manifest["mission_control_files"] == 3
    assert manifest["sha256"] == hashlib.sha256(out.read_bytes()).hexdigest()


def test_windows_artifact_uses_zip_and_cmd_wrapper(builder: ModuleType, tmp_path: Path) -> None:
    wheel = _wheel(tmp_path)
    out = tmp_path / "dist" / "artifact.zip"

    manifest = builder.build_artifact(_root(tmp_path), wheel, "windows", out)

    members = _zip_members(out)
    top = f"theagency-{VERSION}-windows"
    assert f"{top}/dist/{wheel.name}" in members
    assert f"{top}/mission-control/index.html" in members
    assert "agency.prototype.pilot_launcher" in members[f"{top}/start.cmd"].decode()
    assert manifest["target"] == "windows"


@pytest.mark.parametrize("target,extension", [("linux", "tar.gz"), ("windows", "zip")])
def test_checksums_cover_every_other_file(
    builder: ModuleType, tmp_path: Path, target: str, extension: str
) -> None:
    wheel = _wheel(tmp_path)
    out = tmp_path / f"artifact.{extension}"

    builder.build_artifact(_root(tmp_path), wheel, target, out)

    members = _tar_members(out) if target == "linux" else _zip_members(out)
    top = f"theagency-{VERSION}-{target}"
    sums = members[f"{top}/SHA256SUMS"].decode().splitlines()
    covered = {line.split("  ", 1)[1] for line in sums}
    assert covered == {
        name.removeprefix(f"{top}/") for name in members if not name.endswith("SHA256SUMS")
    }
    for line in sums:
        digest, relative = line.split("  ", 1)
        assert digest == hashlib.sha256(members[f"{top}/{relative}"]).hexdigest()


@pytest.mark.parametrize("target,extension", [("linux", "tar.gz"), ("windows", "zip")])
def test_artifact_bytes_are_reproducible(
    builder: ModuleType, tmp_path: Path, target: str, extension: str
) -> None:
    wheel = _wheel(tmp_path)
    first = tmp_path / f"first.{extension}"
    second = tmp_path / f"second.{extension}"

    builder.build_artifact(_root(tmp_path), wheel, target, first)
    builder.build_artifact(_root(tmp_path), wheel, target, second)

    assert first.read_bytes() == second.read_bytes()


def test_missing_console_assets_are_rejected(builder: ModuleType, tmp_path: Path) -> None:
    wheel = _wheel(tmp_path, assets=False)

    with pytest.raises(ValueError, match="Mission Control assets"):
        builder.build_artifact(_root(tmp_path), wheel, "linux", tmp_path / "artifact.tar.gz")


def test_wheel_version_must_match_project(builder: ModuleType, tmp_path: Path) -> None:
    wheel = _wheel(tmp_path, name_version="0.3.4")

    with pytest.raises(ValueError, match="wheel filename"):
        builder.build_artifact(_root(tmp_path), wheel, "linux", tmp_path / "artifact.tar.gz")


def test_unsafe_asset_paths_are_rejected(builder: ModuleType, tmp_path: Path) -> None:
    wheel = _wheel(tmp_path, traversal=True)

    with pytest.raises(ValueError, match="unsafe Mission Control asset path"):
        builder.build_artifact(_root(tmp_path), wheel, "linux", tmp_path / "artifact.tar.gz")


def test_unsupported_target_is_rejected(builder: ModuleType, tmp_path: Path) -> None:
    wheel = _wheel(tmp_path)

    with pytest.raises(ValueError, match="unsupported target"):
        builder.build_artifact(_root(tmp_path), wheel, "macos", tmp_path / "artifact.tar.gz")
