"""Governed Agent Factory v1: versioned blueprints to runtime identities.

Bounded slice per docs/SPEC_AGENT_FACTORY_V1.md. SQLite-backed versioned
blueprint records keyed by (blueprint_id, version); metadata only, no
executable code, credentials, model selection, evaluation, sandboxing, or
deployment. No LLM calls; deterministic validation only.

Injected trust boundaries: authorizer(actor, permission) for agent.approve,
is_skill_published / is_workflow_published callbacks for exact pinned
references, plus the existing kernel and runtime registries. Missing
callbacks for requested references fail closed. Activated identities use
TrustLevel.UNKNOWN with L0-only claims; this module never issues Permission.

Restart limitation (fail closed): kernel and runtime registries are ephemeral,
so a restart loses live identities while SQLite retains ACTIVE provenance.
The factory never auto-recreates them; rollout needs a new version and approval.
Activation and revocation serialize via SQLite write transactions before
reading state; failed activation revokes any registered identity.
"""

from __future__ import annotations

import copy
import json
import re
import sqlite3
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING, Any

import structlog

from agency.capability.contract import CapabilityManifest, CapabilityType, verify_manifest_digest
from agency.factory.compose import compose_system_prompt
from agency.factory.prompts import (
    REAP_SAFETY_PROMPT_ID,
    PromptResolver,
    reap_packs_missing_safety,
)
from agency.kernel.identity import (
    Agent,
    Capability,
    IdentitySource,
    Role,
    TaskBinding,
    TrustLevel,
    parse_identity_source,
    parse_role,
    validate_agent_role,
)
from agency.kernel.identity_admission import require_admissible
from agency.kernel.policies import ActionClass

if TYPE_CHECKING:
    from agency.lattice.resource_guard import ResourceGuard

logger = structlog.get_logger(__name__)

APPROVE_PERMISSION = "agent.approve"
CLASSIFY_PERMISSION = "agent.classify"
RECOVER_PERMISSION = "agent.recover"
SINGLETON_ROLES = frozenset({Role.BUTLER, Role.BLACKSMITH})

_VERSION_RE = re.compile(r"^\d+\.\d+\.\d+$")
_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
_CAP_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]*$")
_TOOL_RE = re.compile(r"^[a-z][a-z0-9_-]*$")
_PARAM_KEY_RE = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")

MAX_ID_LEN = 128
MAX_NAME_LEN = 200
MAX_EVIDENCE_LEN = 4096
MAX_CAPS = 32
MAX_REFS = 32
MAX_TOOL_REQUIREMENTS = 32
MAX_JSON_BYTES = 64 * 1024
MAX_PROMPT_PARAMS_BYTES = 8 * 1024
MAX_PROMPT_PARAM_VALUE_LEN = 512
MAX_PROMPT_OVERRIDE_LEN = 4096


class BlueprintStatus(str, Enum):
    """Lifecycle states for a versioned agent blueprint."""

    DRAFT = "DRAFT"
    APPROVED = "APPROVED"
    ACTIVE = "ACTIVE"
    REVOKED = "REVOKED"


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _is_nonblank(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _check_id(value: str, kind: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{kind} must be a nonblank string.")
    value = value.strip()
    if len(value) > MAX_ID_LEN:
        raise ValueError(f"{kind} exceeds {MAX_ID_LEN} chars.")
    if _ID_RE.match(value) is None:
        raise ValueError(f"invalid {kind} {value!r}.")
    return value


def _check_name(value: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("name must be a nonblank string.")
    value = value.strip()
    if len(value) > MAX_NAME_LEN:
        raise ValueError(f"name exceeds {MAX_NAME_LEN} chars.")
    return value


def _check_version(value: str) -> str:
    if not isinstance(value, str) or _VERSION_RE.match(value) is None:
        raise ValueError(f"invalid version {value!r}: must be exact X.Y.Z.")
    return value


def _check_evidence(value: str, kind: str = "evidence") -> str:
    if not _is_nonblank(value):
        raise ValueError(f"{kind} must be a nonblank reference.")
    value = value.strip()
    if len(value) > MAX_EVIDENCE_LEN:
        raise ValueError(f"{kind} exceeds {MAX_EVIDENCE_LEN} chars.")
    return value


def _normalize_caps(caps: Any, allowed: frozenset[str] | None) -> tuple[str, ...]:
    if caps is None:
        return ()
    if isinstance(caps, (str, Capability)):
        caps = [caps]
    if not isinstance(caps, (list, tuple)):
        raise TypeError("capabilities must be a list of names.")
    if len(caps) > MAX_CAPS:
        raise ValueError(f"too many capabilities: {len(caps)} > {MAX_CAPS}.")
    out: list[str] = []
    for entry in caps:
        if isinstance(entry, Capability):
            if entry.max_level != ActionClass.L0_OBSERVATION:
                raise ValueError(f"capability {entry.name!r} exceeds L0 (L0 only).")
            name = entry.name.strip().lower()
        elif isinstance(entry, str):
            name = entry.strip().lower()
        else:
            raise TypeError("capability entries must be strings or Capability.")
        if not name or _CAP_RE.match(name) is None:
            raise ValueError(f"invalid capability {entry!r}.")
        if allowed is not None and name not in allowed:
            raise ValueError(f"unrecognized capability: {name!r}.")
        if name not in out:
            out.append(name)
    return tuple(out)


def _normalize_ceilings(value: Any, allowed_caps: tuple[str, ...]) -> tuple[tuple[str, str], ...]:
    """Normalize (capability, ActionClass value) ceilings; fail closed."""
    if value is None:
        return ()
    if not isinstance(value, (list, tuple)):
        raise TypeError("capability_ceilings must be a list of (name, value) pairs.")
    out: list[tuple[str, str]] = []
    seen: set[str] = set()
    for entry in value:
        name: object
        ceiling: object
        if isinstance(entry, dict):
            name = entry.get("name", entry.get("capability"))
            ceiling = entry.get("value", entry.get("level", entry.get("max_level")))
        elif isinstance(entry, (list, tuple)) and len(entry) == 2:
            name, ceiling = entry
        else:
            raise ValueError(f"invalid ceiling entry {entry!r}: use (name, value).")
        if not isinstance(name, str) or not isinstance(ceiling, str):
            raise TypeError(f"invalid ceiling entry {entry!r}: name and value must be strings.")
        normalized = name.strip().lower()
        if normalized not in allowed_caps:
            raise ValueError(f"ceiling capability {normalized!r} is not in capabilities.")
        try:
            action = ActionClass(ceiling)
        except ValueError:
            raise ValueError(f"invalid ceiling value {ceiling!r}.") from None
        if action.level > ActionClass.L2_CONTROLLED_TESTING.level:
            raise ValueError(f"ceiling {ceiling!r} exceeds L2_CONTROLLED_TESTING (v1 hard cap).")
        if normalized in seen:
            raise ValueError(f"duplicate ceiling for capability {normalized!r}.")
        seen.add(normalized)
        out.append((normalized, action.value))
    return tuple(out)


def _normalize_tool_requirements(value: Any) -> tuple[str, ...]:
    """Normalize declared tool names; pure declaration, no catalog check here.

    Fail closed: names are lowercase kebab/snake, bounded, duplicate-free.
    Resolution against registries/catalogs happens at provisioning time.
    """
    if value is None:
        return ()
    if not isinstance(value, (list, tuple)):
        raise TypeError("tool_requirements must be a list of tool names.")
    if len(value) > MAX_TOOL_REQUIREMENTS:
        raise ValueError(f"too many tool requirements: {len(value)} > {MAX_TOOL_REQUIREMENTS}.")
    out: list[str] = []
    for entry in value:
        if not isinstance(entry, str):
            raise TypeError("tool requirement entries must be strings.")
        name = entry.strip()
        if not name:
            raise ValueError("tool requirement entries must be nonblank strings.")
        if _TOOL_RE.match(name) is None:
            raise ValueError(f"invalid tool requirement {entry!r}.")
        if name in out:
            raise ValueError(f"duplicate tool requirement {name!r}.")
        out.append(name)
    return tuple(out)


def _normalize_refs(value: Any, kind: str) -> tuple[tuple[str, str], ...]:
    """Normalize pinned (id, version) refs; unpinned refs raise ValueError."""
    if value is None:
        return ()
    if not isinstance(value, (list, tuple)):
        raise TypeError(f"{kind}_refs must be a list of pinned (id, version).")
    if len(value) > MAX_REFS:
        raise ValueError(f"too many {kind} refs: {len(value)} > {MAX_REFS}.")
    out: list[tuple[str, str]] = []
    for entry in value:
        rid: object
        ver: object
        if isinstance(entry, str):
            if "@" not in entry:
                raise ValueError(f"unpinned {kind} ref {entry!r}: use id@X.Y.Z.")
            rid, _, ver = entry.partition("@")
        elif isinstance(entry, (list, tuple)) and len(entry) == 2:
            rid, ver = entry
        elif isinstance(entry, dict):
            rid = entry.get("id", entry.get(kind + "_id"))
            ver = entry.get("version")
            if rid is None or ver is None:
                raise ValueError(f"unpinned {kind} ref {entry!r}: id+version needed.")
        else:
            raise ValueError(f"invalid {kind} ref {entry!r}: pin id and version.")
        if not isinstance(rid, str) or not isinstance(ver, str):
            raise TypeError(f"invalid {kind} ref {entry!r}: pin id and version.")
        out.append((_check_id(rid, kind + " id"), _check_version(ver)))
    seen: set[tuple[str, str]] = set()
    deduped: list[tuple[str, str]] = []
    for ref in out:
        if ref not in seen:
            seen.add(ref)
            deduped.append(ref)
    return tuple(deduped)


def _check_json_bounded(payload: Any) -> None:
    try:
        text = json.dumps(payload, sort_keys=True, ensure_ascii=False)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"value is not JSON serializable: {exc}") from None
    if len(text.encode("utf-8")) > MAX_JSON_BYTES:
        raise ValueError(f"blueprint payload exceeds {MAX_JSON_BYTES} bytes.")


def _serialize_json_field(value: Any, label: str) -> str:
    """Serialize and bound a JSON mapping field with one shared discipline."""
    if isinstance(value, CapabilityManifest):
        value = value.to_dict()
    if value is None:
        text = ""
    elif isinstance(value, str):
        text = value
    elif isinstance(value, Mapping):
        text = json.dumps(dict(value), sort_keys=True, ensure_ascii=False)
    else:
        raise TypeError(f"{label} must be a mapping or JSON string")
    if len(text.encode("utf-8")) > MAX_JSON_BYTES:
        raise ValueError(f"{label} exceeds 64KB serialized cap")
    if not text:
        return ""
    try:
        parsed = json.loads(text)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"invalid {label} JSON: {exc}") from exc
    if not isinstance(parsed, dict):
        raise TypeError(f"{label} must encode a mapping")
    return text


def _normalize_manifest(value: Any, label: str = "capability manifest") -> str:
    text = _serialize_json_field(value, label)
    if not text:
        return ""
    try:
        CapabilityManifest.from_dict(json.loads(text))
    except (TypeError, ValueError, KeyError) as exc:
        raise ValueError(f"invalid {label}: {exc}") from exc
    return text


def _normalize_prompt_params(value: Any) -> dict[str, str]:
    """Normalize bounded ``{{SLOT}}`` parameters; values must be strings."""
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise TypeError("prompt_params must be a mapping of SLOT name to string.")
    out: dict[str, str] = {}
    for key, raw in value.items():
        if not isinstance(key, str) or _PARAM_KEY_RE.match(key) is None:
            raise ValueError(f"invalid prompt param name {key!r}.")
        if not isinstance(raw, str):
            raise TypeError("prompt param values must be strings.")
        if len(raw) > MAX_PROMPT_PARAM_VALUE_LEN:
            raise ValueError(f"prompt param {key!r} exceeds {MAX_PROMPT_PARAM_VALUE_LEN} chars.")
        out[key] = raw
    encoded = json.dumps(out, sort_keys=True, ensure_ascii=False)
    if len(encoded.encode("utf-8")) > MAX_PROMPT_PARAMS_BYTES:
        raise ValueError(f"prompt params exceed {MAX_PROMPT_PARAMS_BYTES} bytes.")
    return out


def _check_prompt_override(value: Any) -> str:
    if not isinstance(value, str):
        raise TypeError("prompt_override must be a string.")
    if len(value) > MAX_PROMPT_OVERRIDE_LEN:
        raise ValueError(f"prompt_override exceeds {MAX_PROMPT_OVERRIDE_LEN} chars.")
    return value


@dataclass(frozen=True)
class Blueprint:
    """Immutable snapshot of one versioned agent blueprint."""

    blueprint_id: str
    version: str
    name: str
    domain: str
    capabilities: tuple[str, ...] = ()
    capability_ceilings: tuple[tuple[str, str], ...] = ()
    tool_requirements: tuple[str, ...] = ()
    skill_refs: tuple[tuple[str, str], ...] = ()
    workflow_refs: tuple[tuple[str, str], ...] = ()
    prompt_refs: tuple[tuple[str, str], ...] = ()
    prompt_params: dict[str, str] = field(default_factory=dict)
    prompt_override: str = ""
    creator: str = ""
    status: BlueprintStatus = BlueprintStatus.DRAFT
    approver: str | None = None
    evidence: str = ""
    runtime_agent_id: str | None = None
    created_at: str = ""
    updated_at: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)
    role: Role = Role.UNCLASSIFIED
    owner_id: str = ""
    parent_id: str | None = None
    identity_source: IdentitySource = IdentitySource.UNKNOWN
    task_binding: TaskBinding | None = None
    #: Serialized approved profile resolution (pins, digests, provenance).
    skill_profile_json: str = ""
    #: Serialized resolved capability manifest (exact pins, graph digests).
    capability_manifest_json: str = ""

    def to_dict(self) -> dict[str, Any]:
        """Return a defensive deep copy as plain data."""
        return {
            "blueprint_id": self.blueprint_id,
            "version": self.version,
            "name": self.name,
            "domain": self.domain,
            "capabilities": list(self.capabilities),
            "capability_ceilings": [list(r) for r in self.capability_ceilings],
            "tool_requirements": list(self.tool_requirements),
            "skill_refs": [list(r) for r in self.skill_refs],
            "workflow_refs": [list(r) for r in self.workflow_refs],
            "prompt_refs": [list(r) for r in self.prompt_refs],
            "prompt_params": dict(self.prompt_params),
            "prompt_override": self.prompt_override,
            "creator": self.creator,
            "status": self.status.value,
            "approver": self.approver,
            "evidence": self.evidence,
            "runtime_agent_id": self.runtime_agent_id,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "metadata": copy.deepcopy(self.metadata),
            "role": self.role.value,
            "owner_id": self.owner_id,
            "parent_id": self.parent_id,
            "identity_source": self.identity_source.value,
            "task_binding": self.task_binding.model_dump(mode="json")
            if self.task_binding
            else None,
            "skill_profile_json": self.skill_profile_json,
            "capability_manifest_json": self.capability_manifest_json,
        }


class AgentFactory:
    """SQLite-backed governed factory for agent identities (bounded v1).

    An optional guard checks factory.create, factory.approve and
    factory.classify before persisting changes. It also checks
    factory.activate, factory.reversion or factory.recover before registration.
    Each receives the normalized blueprint without volatile timestamps.
    """

    def __init__(
        self,
        db_path: str,
        *,
        authorizer: Callable[[str, str], bool] | None = None,
        is_skill_published: Callable[[str, str], bool] | None = None,
        is_workflow_published: Callable[[str, str], bool] | None = None,
        is_prompt_published: Callable[[str, str], bool] | None = None,
        prompt_resolver: PromptResolver | None = None,
        prompt_param_provider: Callable[[Blueprint], Mapping[str, str]] | None = None,
        kernel_registry: Any | None = None,
        runtime_registry: Any | None = None,
        allowed_capabilities: frozenset[str] | set[str] | None = None,
        resource_guard: ResourceGuard | None = None,
    ) -> None:
        self._db_path = db_path
        self._resource_guard = resource_guard
        self._authorizer = authorizer
        self._is_skill_published = is_skill_published
        self._is_workflow_published = is_workflow_published
        self._is_prompt_published = is_prompt_published
        self._prompt_resolver = prompt_resolver
        self._prompt_param_provider = prompt_param_provider
        if kernel_registry is None:
            from agency.kernel.registry import AgentRegistry as KernelRegistry

            kernel_registry = KernelRegistry()
        if runtime_registry is None:
            from agency.agents.registry import AgentRegistry as RuntimeRegistry

            runtime_registry = RuntimeRegistry()
        self._kernels = kernel_registry
        self._runtimes = runtime_registry
        self._allowed = frozenset(c.strip().lower() for c in (allowed_capabilities or ()))
        if db_path != ":memory:":
            parent = Path(db_path).parent
            if str(parent) and not parent.exists():
                parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(db_path)
        # WAL so readers don't block the writer; one writer connection per
        # process (gaps.md #9).
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._conn.execute(
            "CREATE TABLE IF NOT EXISTS blueprints ("
            "blueprint_id TEXT NOT NULL, version TEXT NOT NULL, "
            "name TEXT NOT NULL, domain TEXT NOT NULL, "
            "capabilities_json TEXT NOT NULL, "
            "capability_ceilings_json TEXT NOT NULL DEFAULT '[]', "
            "tools_json TEXT NOT NULL DEFAULT '[]', "
            "skills_json TEXT NOT NULL, "
            "workflows_json TEXT NOT NULL, prompts_json TEXT NOT NULL DEFAULT '[]', "
            "prompt_params_json TEXT NOT NULL DEFAULT '{}', "
            "prompt_override TEXT NOT NULL DEFAULT '', "
            "creator TEXT NOT NULL, "
            "status TEXT NOT NULL, approver TEXT, evidence TEXT NOT NULL, "
            "runtime_agent_id TEXT, created_at TEXT NOT NULL, "
            "updated_at TEXT NOT NULL, "
            "role TEXT NOT NULL DEFAULT 'unclassified', "
            "owner_id TEXT NOT NULL DEFAULT '', parent_id TEXT DEFAULT NULL, "
            "identity_source TEXT NOT NULL DEFAULT 'unknown', "
            "task_binding_json TEXT NOT NULL DEFAULT '', "
            "skill_profile_json TEXT NOT NULL DEFAULT '', "
            "capability_manifest_json TEXT NOT NULL DEFAULT '', "
            "PRIMARY KEY (blueprint_id, version))"
        )
        self._conn.execute(
            "CREATE TABLE IF NOT EXISTS factory_events ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, blueprint_id TEXT NOT NULL, "
            "version TEXT NOT NULL, from_status TEXT NOT NULL, "
            "to_status TEXT NOT NULL, actor TEXT NOT NULL, "
            "evidence TEXT NOT NULL, at TEXT NOT NULL)"
        )
        self._migrate_blueprints()
        self._conn.commit()

    def _migrate_blueprints(self) -> None:
        """Add prompt/tool columns to blueprint tables created before this slice."""
        columns = {row[1] for row in self._conn.execute("PRAGMA table_info(blueprints)")}
        additions = {
            "capability_ceilings_json": "TEXT NOT NULL DEFAULT '[]'",
            "tools_json": "TEXT NOT NULL DEFAULT '[]'",
            "prompts_json": "TEXT NOT NULL DEFAULT '[]'",
            "prompt_params_json": "TEXT NOT NULL DEFAULT '{}'",
            "prompt_override": "TEXT NOT NULL DEFAULT ''",
            "role": "TEXT NOT NULL DEFAULT 'unclassified'",
            "owner_id": "TEXT NOT NULL DEFAULT ''",
            "parent_id": "TEXT DEFAULT NULL",
            "identity_source": "TEXT NOT NULL DEFAULT 'unknown'",
            "task_binding_json": "TEXT NOT NULL DEFAULT ''",
            "skill_profile_json": "TEXT NOT NULL DEFAULT ''",
            "capability_manifest_json": "TEXT NOT NULL DEFAULT ''",
        }
        for name, ddl in additions.items():
            if name not in columns:
                self._conn.execute(f"ALTER TABLE blueprints ADD COLUMN {name} {ddl}")

    @staticmethod
    def _normalize_binding(value: Any) -> TaskBinding | None:
        if value is None:
            return None
        if isinstance(value, TaskBinding):
            return value
        if isinstance(value, dict):
            return TaskBinding.model_validate(value)
        raise TypeError("task_binding must be a TaskBinding or mapping.")

    def _parent_blueprint(self, parent_id: str) -> Blueprint | None:
        versions = self.list_versions(parent_id)
        active = [bp for bp in versions if bp.status is BlueprintStatus.ACTIVE]
        if active:
            return active[-1]
        if any(bp.status is BlueprintStatus.REVOKED for bp in versions):
            raise ValueError("parent identity is revoked; child issuance refused.")
        return None

    @staticmethod
    def _typed_metadata(bp: Blueprint) -> dict[str, Any]:
        metadata: dict[str, Any] = {
            "blueprint_id": bp.blueprint_id,
            "blueprint_version": bp.version,
            "factory": "agent-factory-v1",
            "role": bp.role.value,
            "owner_id": bp.owner_id,
            "parent_id": bp.parent_id,
            "identity_source": bp.identity_source.value,
            "task_binding": bp.task_binding.model_dump(mode="json") if bp.task_binding else None,
            "skill_refs": [list(ref) for ref in bp.skill_refs],
            "workflow_refs": [list(ref) for ref in bp.workflow_refs],
        }
        # Phase 4 projection: the capability view reads "skills"; the legacy
        # execute_skill pin check reads "skill_refs". Both are written here so
        # no issued identity can show one contract and enforce another.
        metadata["skills"] = []
        metadata["skill_profile"] = None
        metadata["approved_profiles"] = []
        if bp.skill_profile_json:
            try:
                profile = json.loads(bp.skill_profile_json)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"corrupt skill profile record: {exc}") from exc
            if not isinstance(profile, dict):
                raise ValueError("corrupt skill profile record: expected mapping")
            pins = profile.get("pins", [])
            if not isinstance(pins, list):
                raise ValueError("corrupt skill profile record: pins must be a list")
            metadata["skills"] = pins
            metadata["skill_profile"] = {
                key: profile.get(key)
                for key in (
                    "profile_id",
                    "version",
                    "role",
                    "profile_digest",
                    "suggestions",
                    "ignored_suggestions",
                )
            }
            ref = f"{profile.get('profile_id')}@{profile.get('version')}"
            metadata["approved_profiles"] = [ref]
        metadata["capability_manifest"] = None
        if bp.capability_manifest_json:
            try:
                manifest = CapabilityManifest.from_dict(json.loads(bp.capability_manifest_json))
            except (TypeError, ValueError, KeyError) as exc:
                raise ValueError(f"corrupt capability manifest record: {exc}") from exc
            metadata["capability_manifest"] = {
                "digest": manifest.digest,
                "profile_ref": manifest.profile_ref,
                "graph_digests": list(manifest.graph_digests),
                "resolved_refs": [ref.to_dict() for ref in manifest.resolved_refs],
            }
        return metadata

    def _expected_metadata(self, bp: Blueprint) -> dict[str, Any]:
        """Metadata an issued identity for ``bp`` must carry (H-2b).

        One composition path shared by activate/recover/reversion/classify:
        typed metadata, plus — when prompt refs are pinned — the composed
        system prompt, its refs/sha and params. Prompt-pinned blueprints
        without a resolver fail closed, mirroring activation.
        """
        metadata: dict[str, Any] = self._typed_metadata(bp)
        if bp.prompt_refs:
            if self._prompt_resolver is None:
                raise ValueError(
                    "prompt refs pinned but no prompt resolver configured (fail closed)."
                )
            params = self._resolve_prompt_params(bp)
            composed = compose_system_prompt(
                bp.prompt_refs,
                resolver=self._prompt_resolver,
                params=params,
                override=bp.prompt_override,
            )
            metadata["system_prompt"] = composed.text
            metadata["prompt_refs"] = [list(ref) for ref in composed.prompt_refs]
            metadata["prompt_composed_sha256"] = composed.sha256
            if params:
                metadata["prompt_params"] = params
        return metadata

    def _agent_from_blueprint(
        self, bp: Blueprint, *, metadata: dict[str, Any] | None = None, agent_id: str | None = None
    ) -> Agent:
        ceilings: dict[str, ActionClass] = {}
        for name, value in bp.capability_ceilings:
            action = ActionClass(value)
            if action.level > ActionClass.L2_CONTROLLED_TESTING.level:
                raise ValueError("factory ceiling exceeds L2_CONTROLLED_TESTING (v1 hard cap).")
            ceilings[name] = action
        fields: dict[str, Any] = {
            "name": bp.name,
            "domain": bp.domain,
            "capabilities": [
                Capability(name=c, max_level=ceilings.get(c, ActionClass.L0_OBSERVATION))
                for c in bp.capabilities
            ],
            "trust_level": TrustLevel.UNKNOWN,
            "metadata": metadata if metadata is not None else self._typed_metadata(bp),
            "role": bp.role,
            "owner_id": bp.owner_id,
            "parent_id": bp.parent_id,
            "identity_source": bp.identity_source,
            "task_binding": bp.task_binding,
        }
        if agent_id is not None:
            fields["id"] = agent_id
        return Agent(**fields)

    def _validate_typed_blueprint(self, bp: Blueprint) -> None:
        if bp.role is Role.UNCLASSIFIED:
            return
        parent = None
        if bp.parent_id:
            parent_bp = self._parent_blueprint(bp.parent_id)
            if parent_bp is None:
                raise ValueError(f"{bp.role.value} requires an active parent blueprint.")
            parent = self._agent_from_blueprint(parent_bp)
        validate_agent_role(self._agent_from_blueprint(bp), parent=parent)

    def _check_singleton_role(self, bp: Blueprint) -> None:
        if bp.role not in SINGLETON_ROLES:
            return
        rows = self._conn.execute(
            "SELECT COUNT(*) FROM blueprints WHERE role = ? AND owner_id = ? "
            "AND status IN ('APPROVED', 'ACTIVE') AND blueprint_id <> ?",
            (bp.role.value, bp.owner_id, bp.blueprint_id),
        ).fetchone()[0]
        if rows:
            raise ValueError(
                f"singleton role {bp.role.value} already approved or active for owner "
                f"{bp.owner_id!r}."
            )

    def allows_capability(self, name: str) -> bool:
        """Whether a caller may pin ``name`` as an L0 capability."""
        if not isinstance(name, str):
            return False
        return name.strip().lower() in self._allowed

    def _revalidate_manifest(self, bp: Blueprint) -> CapabilityManifest | None:
        """One fail-closed revalidation path for approval, activation,
        recovery and rollback (reversion).

        Recomputes the canonical manifest digest, rechecks the requested
        permissions against the current allowlist, and checks every direct and
        transitive pin against the live native publication authority. A retired
        or unverifiable required pin refuses the transition without touching
        the currently active revision.
        """
        if not bp.capability_manifest_json:
            return None
        try:
            manifest = CapabilityManifest.from_dict(json.loads(bp.capability_manifest_json))
        except (TypeError, ValueError, KeyError) as exc:
            raise ValueError(f"corrupt capability manifest record: {exc}") from exc
        verify_manifest_digest(manifest)
        try:
            _normalize_caps(list(manifest.requested_permissions), self._allowed)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"manifest permission revalidation failed: {exc}") from exc
        authorities: dict[CapabilityType, tuple[Any | None, str]] = {
            CapabilityType.SKILL: (self._is_skill_published, "skill"),
            CapabilityType.WORKFLOW: (self._is_workflow_published, "workflow"),
            CapabilityType.PROMPT: (self._is_prompt_published, "prompt"),
        }
        for ref in manifest.direct_refs + manifest.resolved_refs:
            callback, kind = authorities.get(ref.capability_type, (None, ref.capability_type.value))
            if callback is None:
                raise ValueError(f"manifest pin {ref} unverifiable: no {kind} publication callback")
            try:
                eligible = callback(ref.capability_id, ref.version)
            except Exception as exc:
                raise ValueError(f"manifest pin {ref} revalidation failed closed: {exc}") from exc
            if eligible is not True:
                raise ValueError(
                    f"manifest pin {ref} is not published (required dependency unavailable)."
                )
        return manifest

    def _other_active_versions(self, bp: Blueprint) -> list[str]:
        """Other ACTIVE revisions of the same logical profile (blueprint id)."""
        rows = self._conn.execute(
            "SELECT version FROM blueprints WHERE blueprint_id = ? AND status = ?"
            " AND version <> ? ORDER BY version",
            (bp.blueprint_id, BlueprintStatus.ACTIVE.value, bp.version),
        ).fetchall()
        return [str(row[0]) for row in rows]

    def _require_single_active_revision(self, bp: Blueprint) -> None:
        """Race guard: another writer committed an ACTIVE revision meanwhile."""
        active = self._other_active_versions(bp)
        if active:
            raise ValueError(
                f"another ACTIVE revision exists for {bp.blueprint_id}: {active} "
                "(use governed reversion)."
            )

    def close(self) -> None:
        """Close the underlying SQLite connection (idempotent)."""
        conn, self._conn = self._conn, None  # type: ignore[assignment]
        if conn is not None:
            conn.close()

    @property
    def kernel_registry(self) -> Any:
        """Kernel registry this factory registers activated identities into."""
        return self._kernels

    @property
    def runtime_registry(self) -> Any:
        """Runtime registry this factory registers activated workers into."""
        return self._runtimes

    def _guard(self, action: str, bp: Blueprint, **context: Any) -> None:
        if self._resource_guard is not None:
            payload = bp.to_dict()
            del payload["created_at"], payload["updated_at"]
            self._resource_guard(action, {**payload, **context})

    def create(
        self,
        blueprint_id: str,
        version: str,
        name: str,
        *,
        domain: str = "general",
        capabilities: Any = (),
        capability_ceilings: Any = (),
        tool_requirements: Any = (),
        skill_refs: Any = (),
        workflow_refs: Any = (),
        prompt_refs: Any = (),
        prompt_params: Any = None,
        prompt_override: Any = "",
        role: Any = Role.UNCLASSIFIED,
        owner_id: str = "",
        parent_id: str | None = None,
        identity_source: Any = IdentitySource.UNKNOWN,
        task_binding: Any = None,
        skill_profile: Any = None,
        capability_manifest: Any = None,
        creator: str,
    ) -> Blueprint:
        """Store a new blueprint in DRAFT; duplicates raise ValueError."""
        bid = _check_id(blueprint_id, "blueprint_id")
        ver = _check_version(version)
        nm = _check_name(name)
        dom = _check_id(domain, "domain")
        if not _is_nonblank(creator):
            raise ValueError("creator must be a nonblank string.")
        creator = creator.strip()
        if len(creator) > MAX_ID_LEN:
            raise ValueError("creator exceeds 128 chars.")
        caps = _normalize_caps(capabilities, self._allowed)
        ceilings = _normalize_ceilings(capability_ceilings, caps)
        tools = _normalize_tool_requirements(tool_requirements)
        skills = _normalize_refs(skill_refs, "skill")
        workflows = _normalize_refs(workflow_refs, "workflow")
        prompts = _normalize_refs(prompt_refs, "prompt")
        params = _normalize_prompt_params(prompt_params)
        override = _check_prompt_override(prompt_override)
        typed_role = parse_role(role)
        typed_source = parse_identity_source(identity_source)
        binding = self._normalize_binding(task_binding)
        profile_json = _serialize_json_field(skill_profile, "skill_profile")
        manifest_json = _normalize_manifest(capability_manifest)
        if typed_role is not Role.UNCLASSIFIED and typed_source is IdentitySource.UNKNOWN:
            raise ValueError("typed roles require a trusted identity_source.")
        owner = owner_id.strip() if isinstance(owner_id, str) else ""
        if typed_role is not Role.UNCLASSIFIED and not owner:
            raise ValueError(f"{typed_role.value} requires a nonblank owner_id.")
        if (params or override.strip()) and not prompts:
            raise ValueError("prompt params/override require at least one prompt ref.")
        _check_json_bounded(
            {
                "caps": list(caps),
                "cc": ceilings,
                "tr": list(tools),
                "sk": skills,
                "wf": workflows,
                "pr": prompts,
                "pp": params,
                "po": override,
            }
        )
        candidate = Blueprint(
            blueprint_id=bid,
            version=ver,
            name=nm,
            domain=dom,
            capabilities=caps,
            capability_ceilings=ceilings,
            tool_requirements=tools,
            skill_refs=skills,
            workflow_refs=workflows,
            prompt_refs=prompts,
            prompt_params=params,
            prompt_override=override,
            creator=creator,
            role=typed_role,
            owner_id=owner,
            parent_id=parent_id,
            identity_source=typed_source,
            task_binding=binding,
            skill_profile_json=profile_json,
            capability_manifest_json=manifest_json,
        )
        self._validate_typed_blueprint(candidate)
        self._guard("factory.create", candidate)
        now = _now_iso()
        try:
            with self._conn:
                self._conn.execute(
                    "INSERT INTO blueprints (blueprint_id, version, name, domain,"
                    " capabilities_json, capability_ceilings_json, tools_json, skills_json,"
                    " workflows_json, prompts_json,"
                    " prompt_params_json, prompt_override, creator,"
                    " status, approver, evidence, runtime_agent_id,"
                    " created_at, updated_at, role, owner_id, parent_id,"
                    " identity_source, task_binding_json, skill_profile_json,"
                    " capability_manifest_json)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,"
                    " ?, ?, ?, ?, ?, ?, ?)",
                    (
                        bid,
                        ver,
                        nm,
                        dom,
                        json.dumps(list(caps)),
                        json.dumps([list(r) for r in ceilings]),
                        json.dumps(list(tools)),
                        json.dumps([list(r) for r in skills]),
                        json.dumps([list(r) for r in workflows]),
                        json.dumps([list(r) for r in prompts]),
                        json.dumps(params),
                        override,
                        creator,
                        BlueprintStatus.DRAFT.value,
                        None,
                        "",
                        None,
                        now,
                        now,
                        typed_role.value,
                        owner,
                        parent_id,
                        typed_source.value,
                        json.dumps(binding.model_dump(mode="json")) if binding else "",
                        profile_json,
                        manifest_json,
                    ),
                )
                self._conn.execute(
                    "INSERT INTO factory_events (blueprint_id, version,"
                    " from_status, to_status, actor, evidence, at)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (bid, ver, "", BlueprintStatus.DRAFT.value, creator, "", now),
                )
        except sqlite3.IntegrityError as exc:
            raise ValueError(f"duplicate blueprint version: {(bid, ver)!r}.") from exc
        return self.get(bid, ver)

    def validate(self, blueprint_id: str, version: str) -> Blueprint:
        """Validate a blueprint; failures raise ValueError (no state change).

        Checks syntactic bounds plus exact pinned references against the
        injected published callbacks. Missing callbacks for requested
        references fail closed. No LLM involved.
        """
        bp = self.get(blueprint_id, version)
        _check_name(bp.name)
        _check_version(bp.version)
        _normalize_caps(list(bp.capabilities), self._allowed)
        _normalize_ceilings(list(bp.capability_ceilings), bp.capabilities)
        _normalize_tool_requirements(list(bp.tool_requirements))
        self._validate_typed_blueprint(bp)
        self._check_published_refs(bp)
        return bp

    def _check_published_refs(self, bp: Blueprint) -> None:
        for sid, sver in bp.skill_refs:
            if self._is_skill_published is None:
                raise ValueError(f"skill ref {(sid, sver)!r} unverifiable: no skill callback.")
            try:
                ok = self._is_skill_published(sid, sver)
            except Exception as exc:
                raise ValueError(f"skill ref {(sid, sver)!r} failed closed.") from exc
            if ok is not True:
                raise ValueError(f"skill ref {(sid, sver)!r} is not published.")
        for wid, wver in bp.workflow_refs:
            if self._is_workflow_published is None:
                raise ValueError(
                    f"workflow ref {(wid, wver)!r} unverifiable: no workflow callback."
                )
            try:
                ok = self._is_workflow_published(wid, wver)
            except Exception as exc:
                raise ValueError(f"workflow ref {(wid, wver)!r} failed closed.") from exc
            if ok is not True:
                raise ValueError(f"workflow ref {(wid, wver)!r} is not published.")
        for pid, pver in bp.prompt_refs:
            if self._is_prompt_published is None:
                raise ValueError(f"prompt ref {(pid, pver)!r} unverifiable: no prompt callback.")
            try:
                ok = self._is_prompt_published(pid, pver)
            except Exception as exc:
                raise ValueError(f"prompt ref {(pid, pver)!r} failed closed.") from exc
            if ok is not True:
                raise ValueError(f"prompt ref {(pid, pver)!r} is not published.")
        missing = reap_packs_missing_safety({pid for pid, _ in bp.prompt_refs})
        if missing:
            raise ValueError(
                f"REAP prompt packs require {REAP_SAFETY_PROMPT_ID!r} to be pinned: "
                + ", ".join(sorted(missing))
            )

    def approve(
        self,
        blueprint_id: str,
        version: str,
        *,
        approver: str,
        evidence: str,
        capability_manifest: Any = None,
    ) -> Blueprint:
        """Approve a DRAFT blueprint via the trusted authorizer callback.

        Calls authorizer(approver, "agent.approve"); caller-controlled
        permission lists are never consulted. Self-approval is rejected and
        pinned references are re-validated so approval cannot drift.
        """
        if not _is_nonblank(approver):
            raise ValueError("approver must be a nonblank string.")
        approver = approver.strip()
        ev = _check_evidence(evidence, "approval evidence")
        bp = self.get(blueprint_id, version)
        if bp.status is not BlueprintStatus.DRAFT:
            raise ValueError(f"approve requires DRAFT, found {bp.status.value}.")
        self._validate_typed_blueprint(bp)
        self._check_singleton_role(bp)
        if approver == bp.creator:
            raise ValueError("approver must differ from creator (no self-approval).")
        if self._authorizer is None:
            raise PermissionError("no authorizer configured (fail closed).")
        try:
            allowed = self._authorizer(approver, APPROVE_PERMISSION)
        except PermissionError:
            raise
        except Exception as exc:
            raise PermissionError(f"authorizer failed closed: {exc}") from exc
        if allowed is not True:
            raise PermissionError(f"approver {approver!r} denied for agent.approve.")
        self._check_published_refs(bp)
        incoming_manifest = _normalize_manifest(capability_manifest)
        if (
            incoming_manifest
            and bp.capability_manifest_json
            and incoming_manifest != bp.capability_manifest_json
        ):
            raise ValueError("capability manifest drift at approval (fail closed).")
        manifest_json = incoming_manifest or bp.capability_manifest_json
        if manifest_json:
            self._revalidate_manifest(replace(bp, capability_manifest_json=manifest_json))
        self._guard(
            "factory.approve",
            bp,
            approver=approver,
            evidence=ev,
            capability_manifest_json=manifest_json,
        )
        now = _now_iso()
        with self._conn:
            # A legacy draft may have been classified without a status change.
            cur = self._conn.execute(
                "UPDATE blueprints SET status = ?, approver = ?, evidence = ?,"
                " capability_manifest_json = ?, updated_at = ? WHERE blueprint_id = ?"
                " AND version = ? AND status = ? AND role = ?",
                (
                    BlueprintStatus.APPROVED.value,
                    approver,
                    ev,
                    manifest_json,
                    now,
                    bp.blueprint_id,
                    bp.version,
                    BlueprintStatus.DRAFT.value,
                    bp.role.value,
                ),
            )
            if cur.rowcount != 1:
                raise ValueError("approve lost a concurrent transition (fail closed).")
            self._conn.execute(
                "INSERT INTO factory_events (blueprint_id, version, from_status,"
                " to_status, actor, evidence, at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    bp.blueprint_id,
                    bp.version,
                    BlueprintStatus.DRAFT.value,
                    BlueprintStatus.APPROVED.value,
                    approver,
                    ev,
                    now,
                ),
            )
        return self.get(bp.blueprint_id, bp.version)

    def _resolve_prompt_params(self, bp: Blueprint) -> dict[str, str]:
        """Merge blueprint params with provider-supplied params, fail closed.

        The provider (for example the Forge tool-availability adapter) sees the
        blueprint and returns extra slot values. Conflicts with explicitly
        pinned blueprint values are rejected rather than silently overwritten.
        """
        params = dict(bp.prompt_params)
        if self._prompt_param_provider is None:
            return params
        try:
            extra = self._prompt_param_provider(bp)
        except Exception as exc:
            raise ValueError(f"prompt param provider failed closed: {exc}") from exc
        if extra is None:
            return params
        if not isinstance(extra, Mapping):
            raise TypeError("prompt param provider must return a mapping.")
        normalized = _normalize_prompt_params(dict(extra))
        for key, value in normalized.items():
            if key in params and params[key] != value:
                raise ValueError(
                    f"prompt param {key!r} conflicts with the blueprint value (fail closed)."
                )
            params[key] = value
        return _normalize_prompt_params(params)

    def activate(self, blueprint_id: str, version: str) -> Agent:
        """Activate an APPROVED blueprint into a runtime identity.

        Creates an Agent with TrustLevel.UNKNOWN and L0-only claims,
        registers it via kernel then runtime registries, and records the
        runtime id. Issues no Permission. Fails closed unless the row is
        still APPROVED with no recorded runtime id. The write lock covers
        the state read, registration, and audit commit so revoke cannot read
        a stale APPROVED snapshot during registration.
        """
        # One ACTIVE revision per logical profile: a stale caller that
        # activates a newer approved revision goes through the same atomic
        # governed replacement path (reversion) instead of creating a second
        # active identity. The transaction guard below still catches races.
        candidate = self.get(blueprint_id, version)
        if candidate.status is BlueprintStatus.APPROVED and not candidate.runtime_agent_id:
            superseded = self._other_active_versions(candidate)
            if superseded:
                return self.reversion(
                    blueprint_id,
                    version,
                    superseded[-1],
                    evidence=f"Governed activation superseded {superseded[-1]}",
                )
        agent: Agent | None = None
        registration_attempted = False
        try:
            with self._conn:
                self._conn.execute("BEGIN IMMEDIATE")
                bp = self.get(blueprint_id, version)
                if bp.status is not BlueprintStatus.APPROVED:
                    raise ValueError(
                        f"activate requires APPROVED, found {bp.status.value} "
                        "(no pre-approval activation)."
                    )
                if bp.runtime_agent_id:
                    raise ValueError("blueprint already active (race/restart ambiguity).")
                self.validate(bp.blueprint_id, bp.version)
                self._require_single_active_revision(bp)
                self._revalidate_manifest(bp)
                metadata = self._expected_metadata(bp)
                agent = self._agent_from_blueprint(bp, metadata=metadata)
                self._guard("factory.activate", bp)
                registration_attempted = True
                try:
                    self._kernels.register(agent)
                except ValueError as exc:
                    raise ValueError(f"kernel registration failed closed: {exc}") from exc
                try:
                    self._runtimes.register(agent)
                except Exception as exc:
                    raise ValueError(f"runtime registration failed closed: {exc}") from exc
                now = _now_iso()
                cur = self._conn.execute(
                    "UPDATE blueprints SET status = ?, runtime_agent_id = ?,"
                    " updated_at = ? WHERE blueprint_id = ? AND version = ?"
                    " AND status = ? AND runtime_agent_id IS NULL",
                    (
                        BlueprintStatus.ACTIVE.value,
                        agent.id,
                        now,
                        bp.blueprint_id,
                        bp.version,
                        BlueprintStatus.APPROVED.value,
                    ),
                )
                if cur.rowcount != 1:
                    raise ValueError("activate lost a race (fail closed; orphan revoked).")
                self._conn.execute(
                    "INSERT INTO factory_events (blueprint_id, version, from_status,"
                    " to_status, actor, evidence, at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (
                        bp.blueprint_id,
                        bp.version,
                        BlueprintStatus.APPROVED.value,
                        BlueprintStatus.ACTIVE.value,
                        bp.creator,
                        bp.evidence,
                        now,
                    ),
                )
        except Exception:
            if registration_attempted and agent is not None:
                try:
                    self._runtimes.deregister(agent.id)
                finally:
                    try:
                        self._kernels.revoke(agent.id)
                    except KeyError:
                        logger.warning(
                            "factory.kernel_identity_absent_on_rollback", agent_id=agent.id
                        )
            raise
        assert agent is not None
        return agent

    def recover_active(
        self, blueprint_id: str, version: str, *, actor: str, evidence: str
    ) -> Agent:
        """Explicitly rehydrate an ACTIVE identity after registry loss.

        Recovery requires the trusted authorizer to approve ``agent.recover``
        and records evidence. It never runs at startup and never changes the
        ACTIVE blueprint state or grants permissions. Existing matching
        registry entries are treated idempotently; mismatches fail closed.
        """
        if not _is_nonblank(actor):
            raise ValueError("recovery actor must be nonblank.")
        actor = actor.strip()
        ev = _check_evidence(evidence, "recovery evidence")
        if self._authorizer is None:
            raise PermissionError("no authorizer configured (fail closed).")
        try:
            if self._authorizer(actor, "agent.recover") is not True:
                raise PermissionError("recovery denied.")
        except PermissionError:
            raise
        except Exception as exc:
            raise PermissionError("recovery authorizer failed closed.") from exc

        newly_registered = False
        recovery_agent_id: str | None = None
        try:
            with self._conn:
                self._conn.execute("BEGIN IMMEDIATE")
                bp = self.get(blueprint_id, version)
                if bp.status is not BlueprintStatus.ACTIVE or not bp.runtime_agent_id:
                    raise ValueError(
                        "recovery requires an ACTIVE blueprint with a recorded runtime id."
                    )
                self.validate(bp.blueprint_id, bp.version)
                self._revalidate_manifest(bp)
                if bp.role is Role.UNCLASSIFIED:
                    raise ValueError(
                        "legacy ACTIVE blueprint requires approved classification before recovery."
                    )

                expected_metadata = self._expected_metadata(bp)
                self._guard("factory.recover", bp, actor=actor, evidence=ev)

                existing = self._kernels.get(bp.runtime_agent_id)
                runtime_record = self._runtimes.get_agent(bp.runtime_agent_id)
                if existing is not None or runtime_record is not None:
                    if (
                        existing is None
                        or runtime_record is None
                        or existing.id != bp.runtime_agent_id
                        or existing.name != bp.name
                        or existing.domain != bp.domain
                        or existing.trust_level is not TrustLevel.UNKNOWN
                        or existing.revoked
                        or {cap.name for cap in existing.capabilities} != set(bp.capabilities)
                        or existing.role != bp.role
                        or existing.owner_id != bp.owner_id
                        or existing.parent_id != bp.parent_id
                        or existing.identity_source != bp.identity_source
                        or existing.task_binding != bp.task_binding
                        or existing.metadata != expected_metadata
                        or runtime_record.agent is not existing
                    ):
                        raise ValueError(
                            "existing identity conflicts with ACTIVE blueprint; recovery refused."
                        )
                    agent = existing
                else:
                    agent = self._agent_from_blueprint(
                        bp, metadata=expected_metadata, agent_id=bp.runtime_agent_id
                    )
                    if any(
                        cap.max_level is not ActionClass.L0_OBSERVATION
                        for cap in agent.capabilities
                    ):
                        raise ValueError("recovery only permits L0 capability claims.")
                    self._kernels.register(agent)
                    recovery_agent_id = agent.id
                    newly_registered = True
                    try:
                        self._runtimes.register(agent)
                    except Exception:
                        self._kernels.revoke(agent.id)
                        raise

                now = _now_iso()
                self._conn.execute(
                    "INSERT INTO factory_events (blueprint_id, version, from_status,"
                    " to_status, actor, evidence, at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (
                        bp.blueprint_id,
                        bp.version,
                        BlueprintStatus.ACTIVE.value,
                        BlueprintStatus.ACTIVE.value,
                        actor,
                        ev,
                        now,
                    ),
                )
        except Exception:
            if newly_registered and recovery_agent_id is not None:
                self._runtimes.deregister(recovery_agent_id)
                try:
                    self._kernels.revoke(recovery_agent_id)
                except KeyError:
                    logger.warning(
                        "factory.kernel_identity_absent_on_recovery_rollback",
                        agent_id=recovery_agent_id,
                    )
            raise
        return agent

    def revoke(self, blueprint_id: str, version: str, *, evidence: str) -> Blueprint:
        """Revoke a blueprint; idempotent once REVOKED; provenance retained.

        Records revocation evidence, marks the row REVOKED, and revokes the
        recorded runtime identity via the kernel registry when present. A
        missing kernel identity (e.g. after restart) still revokes the row.
        """
        ev = _check_evidence(evidence, "revocation evidence")
        with self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            bp = self.get(blueprint_id, version)
            if bp.status is BlueprintStatus.REVOKED:
                return bp
            now = _now_iso()
            self._conn.execute(
                "UPDATE blueprints SET status = ?, evidence = ?, updated_at = ?"
                " WHERE blueprint_id = ? AND version = ?",
                (BlueprintStatus.REVOKED.value, ev, now, bp.blueprint_id, bp.version),
            )
            self._conn.execute(
                "INSERT INTO factory_events (blueprint_id, version, from_status,"
                " to_status, actor, evidence, at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    bp.blueprint_id,
                    bp.version,
                    bp.status.value,
                    BlueprintStatus.REVOKED.value,
                    bp.creator,
                    ev,
                    now,
                ),
            )
        # Persist the audit and tombstone before mutating ephemeral registries.
        # If either SQL write fails, the existing identity remains intact and
        # the database stays ACTIVE; the caller can retry revocation.
        if bp.runtime_agent_id:
            try:
                self._kernels.revoke(bp.runtime_agent_id)
            except KeyError:
                logger.warning(
                    "factory.kernel_identity_absent_on_revoke", agent_id=bp.runtime_agent_id
                )
            try:
                self._runtimes.deregister(bp.runtime_agent_id)
            except KeyError:
                # Runtime identities do not survive process restarts.
                logger.info(
                    "factory.runtime_identity_absent_on_revoke", agent_id=bp.runtime_agent_id
                )
        return self.get(bp.blueprint_id, bp.version)

    def reversion(
        self, blueprint_id: str, new_version: str, old_version: str, *, evidence: str
    ) -> Agent:
        """Atomically activate ``new_version`` and revoke ``old_version``.

        Both state changes commit in ONE SQLite transaction, so a crash can
        never leave two ACTIVE blueprints or strand the superseded identity
        (gaps.md #3). The new identity is registered inside the transaction
        and rolled back on any failure; the old identity's ephemeral
        registration is removed only after the audit commits, mirroring
        ``revoke``. ``activate``/``revoke`` remain unchanged for other callers.
        """
        ev = _check_evidence(evidence, "revocation evidence")
        agent: Agent | None = None
        registration_attempted = False
        old_runtime_id: str | None = None
        try:
            with self._conn:
                self._conn.execute("BEGIN IMMEDIATE")
                old = self.get(blueprint_id, old_version)
                if old.status is not BlueprintStatus.ACTIVE:
                    raise ValueError(
                        f"reversion requires an ACTIVE old version, found {old.status.value}."
                    )
                bp = self.get(blueprint_id, new_version)
                if bp.status is not BlueprintStatus.APPROVED:
                    raise ValueError(
                        f"reversion requires APPROVED, found {bp.status.value} "
                        "(no pre-approval activation)."
                    )
                if bp.runtime_agent_id:
                    raise ValueError("blueprint already active (race/restart ambiguity).")
                if (
                    bp.role != old.role
                    or bp.owner_id != old.owner_id
                    or bp.parent_id != old.parent_id
                    or bp.identity_source != old.identity_source
                    or bp.domain != old.domain
                ):
                    raise ValueError(
                        "reversion would change the logical identity role/owner/domain; refused."
                    )
                self.validate(bp.blueprint_id, bp.version)
                self._revalidate_manifest(old)
                self._revalidate_manifest(bp)
                metadata = self._expected_metadata(bp)
                agent = self._agent_from_blueprint(bp, metadata=metadata)
                self._guard(
                    "factory.reversion",
                    bp,
                    old_version=old.version,
                    old_runtime_id=old.runtime_agent_id,
                    evidence=ev,
                )
                registration_attempted = True
                try:
                    self._kernels.register(agent)
                except ValueError as exc:
                    raise ValueError(f"kernel registration failed closed: {exc}") from exc
                try:
                    self._runtimes.register(agent)
                except Exception as exc:
                    raise ValueError(f"runtime registration failed closed: {exc}") from exc
                now = _now_iso()
                cur = self._conn.execute(
                    "UPDATE blueprints SET status = ?, runtime_agent_id = ?,"
                    " updated_at = ? WHERE blueprint_id = ? AND version = ?"
                    " AND status = ? AND runtime_agent_id IS NULL",
                    (
                        BlueprintStatus.ACTIVE.value,
                        agent.id,
                        now,
                        bp.blueprint_id,
                        bp.version,
                        BlueprintStatus.APPROVED.value,
                    ),
                )
                if cur.rowcount != 1:
                    raise ValueError("reversion lost a race (fail closed; orphan revoked).")
                self._conn.execute(
                    "INSERT INTO factory_events (blueprint_id, version, from_status,"
                    " to_status, actor, evidence, at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (
                        bp.blueprint_id,
                        bp.version,
                        BlueprintStatus.APPROVED.value,
                        BlueprintStatus.ACTIVE.value,
                        bp.creator,
                        bp.evidence,
                        now,
                    ),
                )
                self._conn.execute(
                    "UPDATE blueprints SET status = ?, evidence = ?, updated_at = ?"
                    " WHERE blueprint_id = ? AND version = ?",
                    (
                        BlueprintStatus.REVOKED.value,
                        ev,
                        now,
                        old.blueprint_id,
                        old.version,
                    ),
                )
                self._conn.execute(
                    "INSERT INTO factory_events (blueprint_id, version, from_status,"
                    " to_status, actor, evidence, at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (
                        old.blueprint_id,
                        old.version,
                        old.status.value,
                        BlueprintStatus.REVOKED.value,
                        old.creator,
                        ev,
                        now,
                    ),
                )
                old_runtime_id = old.runtime_agent_id
        except Exception:
            if registration_attempted and agent is not None:
                try:
                    self._runtimes.deregister(agent.id)
                finally:
                    try:
                        self._kernels.revoke(agent.id)
                    except KeyError:
                        logger.warning(
                            "factory.kernel_identity_absent_on_rollback", agent_id=agent.id
                        )
            raise
        # Persist the audit and tombstone before mutating ephemeral registries
        # (same discipline as revoke): the old row is already REVOKED in
        # SQLite, so a failed kernel revoke cannot strand it ACTIVE.
        if old_runtime_id:
            try:
                self._kernels.revoke(old_runtime_id)
            except KeyError:
                logger.warning("factory.kernel_identity_absent_on_revoke", agent_id=old_runtime_id)
            try:
                self._runtimes.deregister(old_runtime_id)
            except KeyError:
                # Runtime identities do not survive process restarts.
                logger.info("factory.runtime_identity_absent_on_revoke", agent_id=old_runtime_id)
        assert agent is not None
        return agent

    #: Composed-prompt metadata keys a live identity may carry that typed
    #: metadata alone cannot reconstruct without a prompt resolver.
    _COMPOSED_PROMPT_KEYS = (
        "system_prompt",
        "prompt_refs",
        "prompt_composed_sha256",
        "prompt_params",
    )

    def _classify_metadata(self, classified: Blueprint, bp: Blueprint) -> dict[str, Any]:
        """Expected metadata for a classification candidate (H-2b).

        With a resolver, classification recomposes exactly like activation.
        Without one, a prompt-pinned row can only be classified when a live
        (non-revoked) kernel identity exists in this process to preserve its
        already-composed prompt keys from; with no live identity there is
        nothing provably composed to carry over, so it fails closed —
        mirroring activation — instead of silently stripping the prompt.
        """
        if classified.prompt_refs and self._prompt_resolver is None:
            live = self._kernels.get(bp.runtime_agent_id) if bp.runtime_agent_id else None
            if live is None or live.revoked:
                raise ValueError(
                    "prompt refs pinned but no prompt resolver configured (fail closed)."
                )
            metadata = self._typed_metadata(classified)
            for key in self._COMPOSED_PROMPT_KEYS:
                if key in live.metadata:
                    metadata[key] = copy.deepcopy(live.metadata[key])
            return metadata
        return self._expected_metadata(classified)

    def classify(
        self,
        blueprint_id: str,
        version: str,
        *,
        role: Any,
        owner_id: str,
        actor: str,
        evidence: str,
        parent_id: str | None = None,
        identity_source: Any = None,
        task_binding: Any = None,
    ) -> Blueprint:
        """Record an owner-approved classification for a legacy blueprint.

        Only an UNCLASSIFIED row may be typed. An ACTIVE typed row is never
        rewritten beneath a running identity, and the typed result must pass
        the same admission gate as any other live identity. A stale live
        registration for an ACTIVE legacy row is reconciled after the audit
        commits. The candidate carries the same expected metadata as
        activation (see :meth:`_classify_metadata`): composed prompt fields
        are recomposed, or preserved from the live identity when this
        process has no prompt resolver — never silently stripped.
        """
        if not _is_nonblank(actor):
            raise ValueError("classification actor must be nonblank.")
        actor = actor.strip()
        ev = _check_evidence(evidence, "classification evidence")
        if self._authorizer is None:
            raise PermissionError("no authorizer configured (fail closed).")
        try:
            allowed = self._authorizer(actor, CLASSIFY_PERMISSION)
        except PermissionError:
            raise
        except Exception as exc:
            raise PermissionError(f"classification authorizer failed closed: {exc}") from exc
        if allowed is not True:
            raise PermissionError(f"actor {actor!r} denied for agent.classify.")
        typed_role = parse_role(role)
        if typed_role is Role.UNCLASSIFIED:
            raise ValueError("classification requires a typed role.")
        typed_source = (
            parse_identity_source(identity_source)
            if identity_source is not None
            else IdentitySource.FACTORY_BLUEPRINT
        )
        binding = self._normalize_binding(task_binding)
        bp = self.get(blueprint_id, version)
        if bp.role is not Role.UNCLASSIFIED:
            raise ValueError(
                f"{bp.status.value} typed blueprint cannot be reclassified (fail closed)."
            )
        owner = owner_id.strip() if isinstance(owner_id, str) else ""
        if not owner:
            raise ValueError("classification requires a nonblank owner_id.")
        classified = replace(
            bp,
            role=typed_role,
            owner_id=owner,
            parent_id=parent_id,
            identity_source=typed_source,
            task_binding=binding,
        )
        self._validate_typed_blueprint(classified)
        self._check_singleton_role(classified)
        existing = self._kernels.list_agents(include_revoked=True)
        candidate = self._agent_from_blueprint(
            classified,
            metadata=self._classify_metadata(classified, bp),
            agent_id=bp.runtime_agent_id,
        )
        require_admissible(candidate, existing=existing)
        if parent_id:
            parent_identity = next(
                (
                    identity
                    for identity in existing
                    if identity.id == parent_id
                    or identity.metadata.get("blueprint_id") == parent_id
                ),
                None,
            )
            if parent_identity is not None:
                require_admissible(parent_identity, existing=existing)

        self._guard("factory.classify", classified, actor=actor, classification_evidence=ev)
        now = _now_iso()
        with self._conn:
            cur = self._conn.execute(
                "UPDATE blueprints SET role = ?, owner_id = ?, parent_id = ?,"
                " identity_source = ?, task_binding_json = ?, updated_at = ?"
                " WHERE blueprint_id = ? AND version = ? AND status = ?"
                " AND role = 'unclassified'",
                (
                    typed_role.value,
                    owner,
                    parent_id,
                    typed_source.value,
                    json.dumps(binding.model_dump(mode="json")) if binding else "",
                    now,
                    blueprint_id,
                    version,
                    bp.status.value,
                ),
            )
            if cur.rowcount != 1:
                raise ValueError("classification lost a concurrent transition (fail closed).")
            self._conn.execute(
                "INSERT INTO factory_events (blueprint_id, version, from_status,"
                " to_status, actor, evidence, at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (blueprint_id, version, bp.status.value, bp.status.value, actor, ev, now),
            )
        self._reconcile_classified_identity(bp, candidate)
        return self.get(blueprint_id, version)

    def _reconcile_classified_identity(self, bp: Blueprint, candidate: Agent) -> None:
        """Replace a stale live identity for an ACTIVE legacy row in place."""
        if bp.status is not BlueprintStatus.ACTIVE or not bp.runtime_agent_id:
            return
        runtime_id = bp.runtime_agent_id
        kernel_identity = self._kernels.get(runtime_id)
        runtime_record = self._runtimes.get_agent(runtime_id)
        if kernel_identity is None and runtime_record is None:
            return
        stale = (
            kernel_identity is None
            or runtime_record is None
            or kernel_identity.revoked
            or kernel_identity.role != candidate.role
            or kernel_identity.owner_id != candidate.owner_id
            or kernel_identity.parent_id != candidate.parent_id
            or kernel_identity.identity_source != candidate.identity_source
            or kernel_identity.task_binding != candidate.task_binding
            or kernel_identity.metadata != candidate.metadata
            or runtime_record.agent is not kernel_identity
        )
        if not stale:
            return
        if runtime_record is not None:
            self._runtimes.deregister(runtime_id)
        if kernel_identity is not None:
            self._kernels.deregister(runtime_id)
        self._kernels.register(candidate)
        self._runtimes.register(candidate)

    def get(self, blueprint_id: str, version: str) -> Blueprint:
        """Return one blueprint snapshot; unknown raises KeyError."""
        row = self._conn.execute(
            "SELECT blueprint_id, version, name, domain, capabilities_json,"
            " capability_ceilings_json, tools_json, skills_json, workflows_json,"
            " prompts_json, prompt_params_json,"
            " prompt_override, creator, status, approver, evidence,"
            " runtime_agent_id, created_at, updated_at,"
            " role, owner_id, parent_id, identity_source, task_binding_json,"
            " skill_profile_json, capability_manifest_json"
            " FROM blueprints WHERE blueprint_id = ? AND version = ?",
            (blueprint_id, version),
        ).fetchone()
        if row is None:
            raise KeyError(f"unknown blueprint {(blueprint_id, version)!r}.")
        return self._row_to_blueprint(row)

    def list_ids(self) -> list[str]:
        rows = self._conn.execute(
            "SELECT DISTINCT blueprint_id FROM blueprints ORDER BY blueprint_id"
        )
        return [row[0] for row in rows]

    def list_versions(self, blueprint_id: str) -> list[Blueprint]:
        """Return all versions for blueprint_id sorted by semver."""
        rows = self._conn.execute(
            "SELECT blueprint_id, version, name, domain, capabilities_json,"
            " capability_ceilings_json, tools_json, skills_json, workflows_json,"
            " prompts_json, prompt_params_json,"
            " prompt_override, creator, status, approver, evidence,"
            " runtime_agent_id, created_at, updated_at,"
            " role, owner_id, parent_id, identity_source, task_binding_json,"
            " skill_profile_json, capability_manifest_json"
            " FROM blueprints WHERE blueprint_id = ?",
            (blueprint_id,),
        ).fetchall()
        bps = [self._row_to_blueprint(r) for r in rows]
        bps.sort(key=lambda b: tuple(int(p) for p in b.version.split(".")))
        return bps

    def list_events(self, blueprint_id: str, version: str) -> list[dict[str, str]]:
        """Return durable lifecycle evidence in order; unknown raises KeyError."""
        self.get(blueprint_id, version)
        rows = self._conn.execute(
            "SELECT from_status, to_status, actor, evidence, at FROM factory_events"
            " WHERE blueprint_id = ? AND version = ? ORDER BY id",
            (blueprint_id, version),
        ).fetchall()
        return [dict(zip(("from_status", "to_status", "actor", "evidence", "at"), r)) for r in rows]

    @staticmethod
    def _row_to_blueprint(row: tuple[Any, ...]) -> Blueprint:
        (
            bid,
            ver,
            name,
            domain,
            caps_j,
            cc_j,
            tools_j,
            sk_j,
            wf_j,
            pr_j,
            pp_j,
            po,
            creator,
            status,
            approver,
            evidence,
            runtime_id,
            created_at,
            updated_at,
            role,
            owner_id,
            parent_id,
            identity_source,
            task_binding_json,
            skill_profile_json,
            capability_manifest_json,
        ) = row
        try:
            caps = tuple(json.loads(caps_j))
            ceilings_j = tuple(json.loads(cc_j))
            tools_j_list = json.loads(tools_j)
            skills = tuple(tuple(r) for r in json.loads(sk_j))
            wfs = tuple(tuple(r) for r in json.loads(wf_j))
            prompts = tuple(tuple(r) for r in json.loads(pr_j))
            params = dict(json.loads(pp_j))
            binding = (
                TaskBinding.model_validate(json.loads(task_binding_json))
                if task_binding_json
                else None
            )
        except (TypeError, ValueError) as exc:
            raise ValueError(f"corrupt blueprint record: {exc}") from None
        try:
            norm_caps = _normalize_caps(list(caps), None)
        except ValueError as exc:
            raise ValueError(f"corrupt blueprint capabilities: {exc}") from None
        try:
            ceilings = _normalize_ceilings(ceilings_j, norm_caps)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"corrupt blueprint ceilings: {exc}") from None
        try:
            tools = _normalize_tool_requirements(list(tools_j_list))
        except (TypeError, ValueError) as exc:
            raise ValueError(f"corrupt blueprint tool requirements: {exc}") from None
        return Blueprint(
            blueprint_id=bid,
            version=ver,
            name=name,
            domain=domain,
            capabilities=norm_caps,
            capability_ceilings=ceilings,
            tool_requirements=tools,
            skill_refs=skills,
            workflow_refs=wfs,
            prompt_refs=prompts,
            prompt_params=params,
            prompt_override=po,
            creator=creator,
            status=BlueprintStatus(status),
            approver=approver,
            evidence=evidence,
            runtime_agent_id=runtime_id,
            created_at=created_at,
            updated_at=updated_at,
            role=parse_role(role),
            owner_id=owner_id,
            parent_id=parent_id,
            identity_source=parse_identity_source(identity_source),
            task_binding=binding,
            skill_profile_json=skill_profile_json or "",
            capability_manifest_json=capability_manifest_json or "",
        )


__all__ = [
    "APPROVE_PERMISSION",
    "CLASSIFY_PERMISSION",
    "AgentFactory",
    "Blueprint",
    "BlueprintStatus",
]
