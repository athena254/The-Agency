"""The isolated factory effect stops at one independently verifiable draft."""

import sqlite3
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock

import pytest

from agency.lab.mission_factory import create_draft, draft_digest, draft_payload, verify_draft
from agency.lattice.resource_guard import resource_digest


def test_guard_binds_exact_draft_and_duplicate_cannot_reissue(tmp_path: Path) -> None:
    guard = Mock()
    create_draft(tmp_path, guard)
    guard.assert_called_once_with("factory.create", draft_payload())
    assert draft_digest() == resource_digest(*guard.call_args.args)
    assert draft_digest() != resource_digest("factory.activate", draft_payload())
    assert verify_draft(tmp_path) == 1
    with pytest.raises(FileExistsError):
        create_draft(tmp_path, guard)
    guard.assert_called_once()
    assert verify_draft(tmp_path) == 1


def test_creation_refuses_missing_or_denied_guard(tmp_path: Path) -> None:
    with pytest.raises(PermissionError):
        create_draft(tmp_path, None)  # type: ignore[arg-type]
    with pytest.raises(RuntimeError, match="missing"):
        verify_draft(tmp_path)
    path = tmp_path / "factory.db"
    assert not path.exists()
    with pytest.raises(PermissionError):
        create_draft(tmp_path, Mock(side_effect=PermissionError))
    with closing(sqlite3.connect(path)) as db:
        assert not db.execute("SELECT * FROM blueprints").fetchall()
        assert not db.execute("SELECT * FROM factory_events").fetchall()
    with pytest.raises(ValueError, match="exactly one"):
        verify_draft(tmp_path)


@pytest.mark.parametrize(
    "mutation",
    [
        "UPDATE blueprints SET owner_id='other'",
        "UPDATE blueprints SET runtime_agent_id='active-agent'",
        "UPDATE blueprints SET status='APPROVED'",
        "UPDATE blueprints SET updated_at='later'",
        "UPDATE factory_events SET actor='other'",
        "UPDATE factory_events SET to_status='ACTIVE'",
        "DELETE FROM factory_events",
        "DELETE FROM blueprints",
        "INSERT INTO factory_events SELECT 2, 'other', version, from_status, to_status, actor, evidence, at FROM factory_events",
    ],
)
def test_draft_or_history_tampering_blocks_recovery(tmp_path: Path, mutation: str) -> None:
    create_draft(tmp_path, Mock())
    with closing(sqlite3.connect(tmp_path / "factory.db")) as db, db:
        db.execute(mutation)
    with pytest.raises(ValueError):
        verify_draft(tmp_path)
