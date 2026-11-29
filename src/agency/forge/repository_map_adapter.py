"""Private loopback adapter around the pinned Graphify CLI.

Fixed argv, scrubbed environment, bounded output and generic errors. Raw
commands, local paths and provider values never appear in an error message.
The real process is only reached when the config is explicitly enabled.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

from agency.forge.repository_map_config import RepositoryMapConfig

_UNAVAILABLE = "repository map extractor is unavailable"
_OUTPUT_MISSING = "repository map extractor output is missing"
_OUTPUT_TOO_LARGE = "repository map extractor output exceeds size cap"

# Only the minimum ambient keys needed to launch a local process. Everything
# else (credentials, interpreter paths, unrelated provider settings) is dropped
# before the safe GRAPHIFY_* values are added.
_ALLOWED_ENV_KEYS = frozenset(
    {
        "PATH",
        "SYSTEMROOT",
        "PATHEXT",
        "TEMP",
        "TMP",
        "TMPDIR",
        "HOME",
        "USERPROFILE",
        "APPDATA",
        "LOCALAPPDATA",
        "XDG_CACHE_HOME",
    }
)


class RepositoryMapUnavailable(RuntimeError):
    """Extraction could not produce a usable graph; no raw detail is kept."""


def _scrubbed_env(config: RepositoryMapConfig, scratch: Path) -> dict[str, str]:
    env = {key: value for key, value in os.environ.items() if key.upper() in _ALLOWED_ENV_KEYS}
    home, tmp, cache = scratch / "home", scratch / "tmp", scratch / "cache"
    for directory in (home, tmp, cache):
        directory.mkdir(parents=True, exist_ok=True)
    env.update(
        {
            "GRAPHIFY_BACKEND": "none",
            "GRAPHIFY_VIZ_NODE_LIMIT": "0",
            "GRAPHIFY_MAX_GRAPH_BYTES": str(config.max_graph_bytes),
            "HOME": str(home),
            "USERPROFILE": str(home),
            "APPDATA": str(home),
            "LOCALAPPDATA": str(home),
            "TEMP": str(tmp),
            "TMP": str(tmp),
            "TMPDIR": str(tmp),
            "XDG_CACHE_HOME": str(cache),
        }
    )
    return env


def _validated_paths(snapshot: Path, scratch: Path) -> tuple[Path, Path]:
    snap, work = Path(snapshot), Path(scratch)
    if not snap.is_absolute() or not work.is_absolute():
        raise RepositoryMapUnavailable("repository map paths must be absolute")
    if not snap.is_dir():
        raise RepositoryMapUnavailable("repository map snapshot is unavailable")
    if snap == work or snap in work.parents or work in snap.parents:
        raise RepositoryMapUnavailable("repository map paths overlap")
    if work.exists() and (not work.is_dir() or any(work.iterdir())):
        raise RepositoryMapUnavailable("repository map scratch must be empty")
    return snap, work


def extract_raw(
    config: RepositoryMapConfig,
    snapshot: Path,
    scratch: Path,
    *,
    runner: Callable[..., Any] | None = None,
) -> bytes:
    """Return raw ``graph.json`` bytes from one bounded extraction attempt."""
    if not config.enabled:
        raise RepositoryMapUnavailable("repository map is disabled")
    snap, work = _validated_paths(snapshot, scratch)
    if not config.executable or not Path(config.executable).is_absolute():
        raise RepositoryMapUnavailable("repository map executable is unavailable")

    env = _scrubbed_env(config, work)
    argv = [
        config.executable,
        "extract",
        str(snap),
        "--code-only",
        "--max-workers",
        str(config.max_workers),
        "--out",
        str(work),
    ]
    invoke: Callable[..., Any] = subprocess.run if runner is None else runner
    try:
        result = invoke(
            argv,
            env=env,
            capture_output=True,
            text=True,
            timeout=config.timeout_s,
            check=False,
        )
        if result.returncode != 0:
            raise RepositoryMapUnavailable(_UNAVAILABLE)
        graph = work / "graphify-out" / "graph.json"
        if not graph.is_file():
            raise RepositoryMapUnavailable(_OUTPUT_MISSING)
        if graph.stat().st_size > config.max_graph_bytes:
            raise RepositoryMapUnavailable(_OUTPUT_TOO_LARGE)
        raw = graph.read_bytes()
        if len(raw) > config.max_graph_bytes:
            raise RepositoryMapUnavailable(_OUTPUT_TOO_LARGE)
    except (subprocess.TimeoutExpired, OSError):
        raise RepositoryMapUnavailable(_UNAVAILABLE) from None
    except RepositoryMapUnavailable:
        raise
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return raw


__all__ = ["RepositoryMapUnavailable", "extract_raw"]
