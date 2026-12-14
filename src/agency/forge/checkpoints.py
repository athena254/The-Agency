"""Forge continuation checkpoints: contract-bound completed substeps (FM-1).

A checkpoint stores one completed generation substep (a file path and its
full content) bound to ``(job_id, contract_sha256)`` plus the producing
attempt/lease for provenance. Persistence follows :mod:`agency.forge.evidence`
conventions (``open_store`` + schema + commit) but in a dedicated
``forge_checkpoints`` table inside the existing Forge jobs database file, so a
fresh :class:`~agency.forge.orchestration.BlacksmithOps` over the same ``db``
recovers them after a restart. A dedicated table (rather than extending
``EvidenceStore``) because evidence reports hold hashes only — checkpoints
must carry content keyed by job/contract/step with idempotent upserts.

``verified`` definition (precise, from the apprentice flow): a checkpoint is
``verified=True`` only when that substep's own immediate check passed in the
producing attempt — in the scaffold lane the per-file LLM reply parsed under
the binding per-file contract (non-empty content, size-capped); in the edit
lane a ``write_file`` op parsed under the bounded edit contract. ``verified``
does NOT mean the overall job gate passed. Replayed content is re-applied
through ``run_coding_agent`` in the new attempt, so protected-path,
inspection, security and test gates all re-run before any verdict; replay is
recover-only-after-digest-verification, never trust.
"""

from __future__ import annotations

import hashlib
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Self

import structlog
from pydantic import BaseModel, ConfigDict, Field

from agency.core.sqlite_store import open_store
from agency.forge.inspection import MAX_FILE_BYTES

logger = structlog.get_logger(__name__)

# Content cap mirrors the coding agent's per-file bound (1 MiB): a checkpoint
# that could never be applied is refused at record time.
MAX_CHECKPOINT_BYTES = MAX_FILE_BYTES
_CONTRACT_RE = re.compile(r"[0-9a-f]{64}")


def content_digest(content: str) -> str:
    """SHA-256 hex digest of a checkpoint's exact stored content."""
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def digest_matches(checkpoint: Checkpoint) -> bool:
    """True when stored content still hashes to the recorded digest."""
    return checkpoint.content_digest == content_digest(checkpoint.content)


class Checkpoint(BaseModel):
    """Immutable bounded record of one completed substep (immutable: upsert
    replaces the whole row, instances are never mutated)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    job_id: str = Field(min_length=1, max_length=128)
    # Producing attempt/lease: provenance and fencing context. Replay matches
    # on (job_id, contract_sha256) only — a successor attempt necessarily
    # carries a newer attempt/lease, so requiring equality would forbid the
    # very recovery this store exists for.
    attempt_no: int = Field(default=0, ge=0)
    lease_gen: int = Field(default=0, ge=0)
    contract_sha256: str = Field(min_length=1, max_length=128)
    step_key: str = Field(min_length=1, max_length=512)
    content_digest: str = Field(min_length=1, max_length=128)
    content: str = Field(default="", max_length=MAX_CHECKPOINT_BYTES)
    verified: bool = False
    created_at: datetime


_SCHEMA = """
CREATE TABLE IF NOT EXISTS forge_checkpoints (
    job_id          TEXT NOT NULL,
    contract_sha256 TEXT NOT NULL,
    step_key        TEXT NOT NULL,
    attempt_no      INTEGER NOT NULL DEFAULT 0,
    lease_gen       INTEGER NOT NULL DEFAULT 0,
    document        TEXT NOT NULL,
    PRIMARY KEY (job_id, contract_sha256, step_key)
);
"""


def _normalize_step_key(step_key: str) -> str:
    if not isinstance(step_key, str) or not step_key.strip():
        raise ValueError("step_key must be a nonblank string.")
    parts = [p for p in step_key.strip().replace("\\", "/").split("/") if p not in ("", ".")]
    if not parts or any(p == ".." for p in parts):
        raise ValueError(f"invalid checkpoint step_key: {step_key!r}")
    return "/".join(parts)


class CheckpointStore:
    """Synchronous SQLite checkpoint store over the Forge jobs database."""

    def __init__(self, db_path: str | Path = "forge_jobs.db") -> None:
        self._db_path = Path(db_path)
        self._conn = open_store(self._db_path, _SCHEMA)
        # Independent controllers share the file (orchestration + this store).
        self._conn.execute("PRAGMA busy_timeout=5000")

    def record(
        self,
        *,
        job_id: str,
        contract_sha256: str,
        step_key: str,
        content: str,
        attempt_no: int = 0,
        lease_gen: int = 0,
        verified: bool = True,
    ) -> Checkpoint:
        """Upsert one substep checkpoint (idempotent per binding+step)."""
        if not isinstance(job_id, str) or not job_id.strip():
            raise ValueError("job_id must be a nonblank string.")
        contract = str(contract_sha256 or "").strip()
        if _CONTRACT_RE.fullmatch(contract) is None:
            raise ValueError("contract_sha256 must be a 64-character lowercase hex digest.")
        if not isinstance(content, str):
            raise TypeError("checkpoint content must be a string.")
        size = len(content.encode("utf-8"))
        if size > MAX_CHECKPOINT_BYTES:
            raise ValueError(f"checkpoint content exceeds size cap {MAX_CHECKPOINT_BYTES}: {size}")
        checkpoint = Checkpoint(
            job_id=job_id.strip(),
            contract_sha256=contract,
            step_key=_normalize_step_key(step_key),
            attempt_no=max(0, int(attempt_no)),
            lease_gen=max(0, int(lease_gen)),
            content_digest=content_digest(content),
            content=content,
            verified=bool(verified),
            created_at=datetime.now(UTC),
        )
        self._conn.execute(
            "INSERT OR REPLACE INTO forge_checkpoints"
            " (job_id, contract_sha256, step_key, attempt_no, lease_gen, document)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (
                checkpoint.job_id,
                checkpoint.contract_sha256,
                checkpoint.step_key,
                checkpoint.attempt_no,
                checkpoint.lease_gen,
                checkpoint.model_dump_json(),
            ),
        )
        self._conn.commit()
        logger.info(
            "forge.checkpoint_recorded",
            job_id=checkpoint.job_id,
            step_key=checkpoint.step_key,
            attempt_no=checkpoint.attempt_no,
            verified=checkpoint.verified,
        )
        return checkpoint

    def load(self, job_id: str, contract_sha256: str, step_key: str) -> Checkpoint | None:
        """Raw lookup (no trust implied): the caller must check ``verified``
        and the digest before replaying."""
        try:
            normalized = _normalize_step_key(step_key)
        except ValueError:
            return None
        cursor = self._conn.execute(
            "SELECT document FROM forge_checkpoints"
            " WHERE job_id = ? AND contract_sha256 = ? AND step_key = ?",
            (str(job_id), str(contract_sha256), normalized),
        )
        row = cursor.fetchone()
        if row is None:
            return None
        return Checkpoint.model_validate_json(row[0])

    def load_verified(self, job_id: str, contract_sha256: str) -> dict[str, Checkpoint]:
        """Digest-valid verified checkpoints for one (job, contract) pair.

        Corrupt, oversized or unverified rows are excluded (never silently
        replayed); the apprentice regenerates those steps.
        """
        rows = self._conn.execute(
            "SELECT document FROM forge_checkpoints WHERE job_id = ? AND contract_sha256 = ?",
            (str(job_id), str(contract_sha256)),
        ).fetchall()
        result: dict[str, Checkpoint] = {}
        for (document,) in rows:
            checkpoint = Checkpoint.model_validate_json(document)
            if not checkpoint.verified:
                continue
            if len(checkpoint.content.encode("utf-8")) > MAX_CHECKPOINT_BYTES:
                logger.warning(
                    "forge.checkpoint_oversized_refused",
                    job_id=checkpoint.job_id,
                    step_key=checkpoint.step_key,
                )
                continue
            if not digest_matches(checkpoint):
                logger.warning(
                    "forge.checkpoint_digest_mismatch_refused",
                    job_id=checkpoint.job_id,
                    step_key=checkpoint.step_key,
                )
                continue
            result[checkpoint.step_key] = checkpoint
        return result

    def close(self) -> None:
        self._conn.commit()
        self._conn.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()


__all__ = [
    "MAX_CHECKPOINT_BYTES",
    "Checkpoint",
    "CheckpointStore",
    "content_digest",
    "digest_matches",
]
