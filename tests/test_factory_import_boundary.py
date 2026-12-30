"""Factory modules must not import cycle-prone capability modules at import time."""

from __future__ import annotations

import ast
from pathlib import Path


def test_factory_has_no_module_level_capability_imports() -> None:
    root = Path(__file__).resolve().parents[1] / "src" / "agency" / "factory"
    offenders: list[str] = []
    for path in root.glob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in tree.body:
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [node.module or ""]
            else:
                continue
            if any(
                name in {"agency.capability.adapters", "agency.capability.resolver"}
                for name in names
            ):
                offenders.append(f"{path.name}:{node.lineno}")
    assert offenders == []
