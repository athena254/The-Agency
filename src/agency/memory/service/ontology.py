"""AMS vocabulary v1. A verified checkpoint is itself the evidence for its link."""

from __future__ import annotations

import re

from agency.memory.service.models import MemoryScope

RELATION_QUERY = re.compile(r"(implements|implemented_by) (mem_[A-Za-z0-9_-]{1,120})")

SCHEMA = """
CREATE TABLE IF NOT EXISTS memory_verified_checkpoint (
    record_id TEXT PRIMARY KEY, revision INTEGER NOT NULL, evidence_id TEXT NOT NULL,
    FOREIGN KEY(record_id,revision) REFERENCES memory_revision(record_id,revision)
);
CREATE TABLE IF NOT EXISTS memory_relation (
    workspace_id TEXT NOT NULL, subject TEXT NOT NULL, subject_revision INTEGER NOT NULL,
    predicate TEXT NOT NULL CHECK(predicate='implements'),
    object_id TEXT NOT NULL, object_revision INTEGER NOT NULL,
    actor TEXT NOT NULL, asserted_at TEXT NOT NULL, vocabulary INTEGER NOT NULL DEFAULT 1,
    PRIMARY KEY(workspace_id,subject,predicate,object_id),
    FOREIGN KEY(subject,subject_revision) REFERENCES memory_revision(record_id,revision),
    FOREIGN KEY(object_id,object_revision) REFERENCES memory_revision(record_id,revision)
);
CREATE INDEX IF NOT EXISTS memory_relation_inverse ON memory_relation(workspace_id,object_id);
CREATE TRIGGER IF NOT EXISTS expire_memory_links AFTER UPDATE OF current_revision,lifecycle
ON memory_record WHEN NEW.current_revision != OLD.current_revision OR NEW.lifecycle != 'active'
BEGIN
    DELETE FROM memory_relation WHERE subject=NEW.id OR object_id=NEW.id;
    DELETE FROM memory_verified_checkpoint WHERE record_id=NEW.id;
END;
"""


def eligible(scope: MemoryScope, *, linked: bool = False) -> tuple[str, list[object]]:
    """Apply the same visibility rules to both endpoints before ranking or linking."""
    left, lp = scope.sql("c")
    right, rp = scope.sql("d")
    relation = (
        (
            "JOIN memory_relation e ON e.workspace_id=c.workspace_id "
            "AND e.subject=c.id AND e.subject_revision=c.current_revision AND e.object_id=d.id "
            "AND e.object_revision=d.current_revision AND e.predicate='implements' AND e.vocabulary=1 "
        )
        if linked
        else ""
    )
    return (
        " FROM memory_record c JOIN memory_verified_checkpoint v "
        "ON v.record_id=c.id AND v.revision=c.current_revision "
        "JOIN memory_record d ON d.workspace_id=c.workspace_id "
        + relation
        + "WHERE c.kind='checkpoint' AND d.kind='decision' "
        "AND c.lifecycle='active' AND d.lifecycle='active' "
        f"AND {left} AND {right} ",
        [*lp, *rp],
    )
