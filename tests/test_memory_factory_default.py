"""The memory factory always builds the AMS-backed adapter."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import cast

from agency.config.settings import AgencySettings
from agency.memory.factory import build_memory_backend
from agency.memory.service.adapter import AMSMemoryAdapter


class HonchoSelectingSettings:
    """Settings-shaped object that asks for the removed Honcho backend."""

    memory_backend = "honcho"
    honcho_enabled = True
    honcho_url = "http://localhost:8000"
    honcho_workspace = "w"
    honcho_api_key = "k"


def test_factory_always_returns_ams_adapter(tmp_path: Path) -> None:
    db_path = str(tmp_path / "memory.db")
    selecting = cast(AgencySettings, HonchoSelectingSettings())
    cases = (None, AgencySettings(), selecting)
    for settings in cases:
        store = build_memory_backend(db_path, settings=settings)
        assert type(store) is AMSMemoryAdapter


def test_factory_never_imports_honcho(tmp_path: Path) -> None:
    build_memory_backend(
        str(tmp_path / "memory.db"),
        settings=cast(AgencySettings, HonchoSelectingSettings()),
    )
    leaked = [
        name for name in sys.modules if name == "honcho" or name.startswith("agency.memory.honcho")
    ]
    assert leaked == []
