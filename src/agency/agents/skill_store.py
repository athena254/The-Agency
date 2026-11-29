"""Hermes-style skill runtime shared by every Agency domain agent.

Three levels, mirroring Hermes' progressive disclosure:
  Level 0  list_entries()/catalog()   -> name, description, category only
  Level 1  view_skill(name)           -> full SKILL.md body and metadata
  Level 2  view_reference(name, path) -> one supporting file

Skills are plain Markdown with YAML frontmatter. The runtime writes, patches
and creates them on the fly with a named actor, an optional approval gate,
dangerous-content quarantine, an append-only event log, usage tracking and a
non-destructive curator. It never imports or executes skill code.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import yaml  # type: ignore[import-untyped]

MAX_SKILLS = 500
MAX_LIST_CHARS = 3000
MAX_BODY_CHARS = 20_000
MAX_REF_CHARS = 20_000
MAX_DESC_CHARS = 60
MAX_FIELD_CHARS = 200
MAX_EVENTS = 1000
MAX_USAGE_ENTRIES = 500
NAME_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,63}\Z")
_DANGEROUS = re.compile(
    r"(ignore (all )?previous|disregard (all )?instructions|exfiltrat"
    r"|curl[^\n]*(token|key)|sk-[A-Za-z0-9]{8,}|AKIA[0-9A-Z]{8,}"
    r"|rm\s+-rf|display\s*:\s*none)",
    re.IGNORECASE,
)
_GENERIC_ACTORS = frozenset({"", "agent", "auto", "system", "bot", "ci"})


@dataclass(frozen=True)
class SkillEntry:
    name: str
    description: str
    category: str = "general"
    tags: tuple[str, ...] = ()
    version: str = "0.1.0"


@dataclass(frozen=True)
class SkillDocument:
    entry: SkillEntry
    body: str


@dataclass(frozen=True)
class SkillEvent:
    action: str
    name: str
    actor: str
    at: str
    approved_by: str = ""


def _safe_actor(value: str, *, field_name: str = "actor") -> str:
    text = str(value or "").strip()
    if text.casefold() in _GENERIC_ACTORS:
        raise ValueError(f"{field_name} must be a named, non-generic identity")
    if len(text) > MAX_FIELD_CHARS:
        raise ValueError(f"{field_name} exceeds {MAX_FIELD_CHARS} characters")
    return text


def _dangerous(text: str) -> bool:
    return bool(_DANGEROUS.search(text))


def _parse_skill(text: str) -> tuple[SkillEntry, str]:
    if not text.startswith("---\n"):
        raise ValueError("skill must start with YAML frontmatter")
    remainder = text[4:]
    end = remainder.find("\n---\n")
    if end < 0:
        raise ValueError("skill frontmatter is not closed")
    meta = yaml.safe_load(remainder[:end]) or {}
    if not isinstance(meta, dict):
        raise ValueError("skill frontmatter must be a mapping")  # noqa: TRY004
    name = str(meta.get("name", "")).strip()
    if not NAME_RE.fullmatch(name):
        raise ValueError("invalid skill name")
    description = str(meta.get("description", "")).strip()
    if not description or len(description) > MAX_DESC_CHARS:
        raise ValueError(f"description must be 1..{MAX_DESC_CHARS} characters")
    tags = meta.get("tags", ())
    if not isinstance(tags, (list, tuple)):
        raise ValueError("tags must be a list")  # noqa: TRY004
    entry = SkillEntry(
        name=name,
        description=description,
        category=str(meta.get("category", "general")).strip()[:MAX_FIELD_CHARS] or "general",
        tags=tuple(str(tag)[:MAX_FIELD_CHARS] for tag in tags)[:20],
        version=str(meta.get("version", "0.1.0")).strip()[:32] or "0.1.0",
    )
    body = remainder[end + 5 :].strip()
    if not body or len(body) > MAX_BODY_CHARS:
        raise ValueError(f"skill body must be 1..{MAX_BODY_CHARS} characters")
    return entry, body


def _render_skill(entry: SkillEntry, body: str) -> str:
    meta = {
        "name": entry.name,
        "description": entry.description,
        "category": entry.category,
        "tags": list(entry.tags),
        "version": entry.version,
    }
    dumped = str(yaml.safe_dump(meta, sort_keys=True))
    return "---\n" + dumped + "---\n\n" + body.strip() + "\n"


class AgentSkillRuntime:
    """One skill system per agent, backed by a plain directory."""

    def __init__(
        self,
        root: str | Path | None = None,
        *,
        registry: Any | None = None,
        write_approval: bool = False,
        actor: str = "",
    ) -> None:
        self.root = (
            Path(root)
            if root is not None
            else Path(os.environ.get("AGENCY_SKILLS_DIR", "data/agent-skills"))
        )
        self.registry = registry
        self.write_approval = bool(write_approval)
        self.actor = actor

    def _dir(self, name: str) -> Path:
        if not NAME_RE.fullmatch(str(name)):
            raise ValueError("invalid skill name")
        return self.root / str(name)

    def _path(self, name: str) -> Path:
        return self._dir(name) / "SKILL.md"

    def _read(self, name: str) -> tuple[SkillEntry, str]:
        path = self._path(name)
        if not path.is_file():
            raise FileNotFoundError(f"skill not found: {name}")
        if path.stat().st_size > MAX_BODY_CHARS + 4096:
            raise ValueError(f"skill too large: {name}")
        text = path.read_text(encoding="utf-8")
        if _dangerous(text):
            raise ValueError(f"skill quarantined by safety scan: {name}")
        return _parse_skill(text)

    def _log(self, event: SkillEvent) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        path = self.root / ".events.jsonl"
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(event.__dict__, sort_keys=True) + "\n")

    def list_entries(self) -> tuple[SkillEntry, ...]:
        if not self.root.is_dir():
            return ()
        entries: list[SkillEntry] = []
        for path in sorted(self.root.glob("*/SKILL.md"))[:MAX_SKILLS]:
            try:
                entry, _ = self._read(path.parent.name)
            except (ValueError, OSError, FileNotFoundError):
                continue
            entries.append(entry)
        return tuple(entries)

    def catalog(self) -> str:
        lines = [f"- {e.name}: {e.description} [{e.category}]" for e in self.list_entries()]
        return "\n".join(lines)[:MAX_LIST_CHARS]

    def view_skill(self, name: str) -> SkillDocument:
        entry, body = self._read(name)
        self.record_usage(name)
        return SkillDocument(entry=entry, body=body)

    def view_reference(self, name: str, path: str) -> str:
        base = self._dir(name).resolve()
        target = (base / str(path)).resolve()
        if base not in target.parents or not target.is_file():
            raise ValueError("reference must be a file inside the skill directory")
        if target.stat().st_size > MAX_REF_CHARS:
            raise ValueError("reference too large")
        text = target.read_text(encoding="utf-8")
        if _dangerous(text):
            raise ValueError("reference quarantined by safety scan")
        return text[:MAX_REF_CHARS]

    def record_usage(self, name: str) -> None:
        self._dir(name)  # validate name only
        path = self.root / ".usage.json"
        data: dict[str, Any] = {}
        if path.is_file():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                data = {}
        now = datetime.now(UTC).isoformat()
        row = data.get(name, {"count": 0, "last_used": now})
        row["count"] = int(row.get("count", 0)) + 1
        row["last_used"] = now
        data[name] = row
        trimmed = dict(sorted(data.items())[-MAX_USAGE_ENTRIES:])
        self.root.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(trimmed, sort_keys=True), encoding="utf-8")

    def curate(self, *, stale_days: int = 30) -> tuple[str, ...]:
        """Return stale candidates only. Never deletes without human action."""
        path = self.root / ".usage.json"
        if not path.is_file():
            return ()
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return ()
        cutoff = datetime.now(UTC) - timedelta(days=stale_days)
        stale: list[str] = []
        for name, row in sorted(data.items()):
            try:
                used = datetime.fromisoformat(str(row.get("last_used", "")))
            except ValueError:
                continue
            if used < cutoff:
                stale.append(name)
        return tuple(stale[:MAX_SKILLS])

    def _sync_registry(self, entry: SkillEntry) -> None:
        if self.registry is None:
            return
        from agency.skills.registry import SkillSpec, SkillStatus

        spec = SkillSpec(
            skill_id=entry.name,
            version=entry.version,
            name=entry.name,
            description=entry.description,
            provenance="agent_skill_runtime",
            status=SkillStatus.DRAFT,
        )
        try:
            self.registry.register(spec)
        except ValueError:
            pass  # already registered; promotion stays an explicit human act

    def skill_manage(self, action: str, **kwargs: Any) -> SkillEntry:
        """Create, patch, delete or write a reference file for one skill."""
        approved_by = str(kwargs.get("approved_by", "") or "").strip()
        if self.write_approval:
            _safe_actor(approved_by, field_name="approved_by")
        actor = _safe_actor(kwargs.get("actor", self.actor))
        action = str(action).strip().lower()
        if action not in {"create", "patch", "delete", "write_file"}:
            raise ValueError(f"unknown skill action: {action!r}")
        name = str(kwargs.get("name", "") or "")
        entry: SkillEntry | None = None
        if action == "create":
            entry = SkillEntry(
                name=name,
                description=str(kwargs.get("description", "") or "").strip(),
                category=str(kwargs.get("category", "general") or "general").strip(),
                tags=tuple(str(tag) for tag in kwargs.get("tags", ()))[:20],
            )
            body = str(kwargs.get("content", "") or "")
            if _dangerous(body) or _dangerous(entry.description):
                raise ValueError("skill rejected by safety scan")
            _parse_skill(_render_skill(entry, body))  # validate before write
            path = self._path(name)
            if path.exists():
                raise FileExistsError(f"skill already exists: {name}")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(_render_skill(entry, body), encoding="utf-8")
            self._sync_registry(entry)
        elif action == "patch":
            entry, body = self._read(name)
            old = str(kwargs.get("old_string", "") or "")
            new = str(kwargs.get("new_string", "") or "")
            if not old or old not in body:
                raise ValueError("old_string not found in skill")
            updated = body.replace(old, new, 1)
            if _dangerous(updated):
                raise ValueError("skill rejected by safety scan")
            _parse_skill(_render_skill(entry, updated))
            self._path(name).write_text(_render_skill(entry, updated), encoding="utf-8")
            self._sync_registry(entry)
        elif action == "delete":
            self._dir(name)  # validate
            path = self._path(name)
            if not path.is_file():
                raise FileNotFoundError(f"skill not found: {name}")
            path.unlink()
        else:
            base = self._dir(name)
            rel = str(kwargs.get("file_path", "") or "")
            target = (base.resolve() / rel).resolve()
            if base.resolve() not in target.parents or not rel:
                raise ValueError("reference must be inside the skill directory")
            content = str(kwargs.get("file_content", "") or "")
            if _dangerous(content):
                raise ValueError("reference rejected by safety scan")
            if len(content) > MAX_REF_CHARS:
                raise ValueError("reference too large")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
        self._log(SkillEvent(action, name, actor, datetime.now(UTC).isoformat(), approved_by))
        if entry is None:
            return SkillEntry(name=name, description="skill file written")
        return entry


__all__ = [
    "MAX_DESC_CHARS",
    "MAX_LIST_CHARS",
    "MAX_SKILLS",
    "AgentSkillRuntime",
    "SkillDocument",
    "SkillEntry",
    "SkillEvent",
]
