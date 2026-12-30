"""Disposable peer directory rebuilt from a verified mission snapshot.

The caller verifies the registration and decision before projecting. Neither the
directory nor historical IDs supply voting rights or validator membership.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable, Mapping
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from agency.peers.authority import PeerRegistry
from agency.peers.canonical import validate_proposal_id_format, validate_string
from agency.peers.identities import PeerPublicKey


def rebuild_registry(
    root: Path,
    decision_id: str,
    keys: Mapping[str, PeerPublicKey],
    affected: Mapping[str, str],
    *,
    historical_ids: Iterable[str] | None = None,
) -> None:
    """Publish one complete projection. Retain unapproved historical IDs only for audit."""
    validate_proposal_id_format(decision_id)
    if not keys or keys.keys() != affected.keys():
        raise ValueError("registry differs from the approved roster")

    if historical_ids is None:
        source = root / "mission-history.json"
        history = json.loads(source.read_text(encoding="utf-8")) if source.exists() else []
        if not isinstance(history, list):
            raise ValueError("expected an array of historical identities")
        historical_ids = history
    if isinstance(historical_ids, str):
        raise TypeError("expected a collection of historical identities")
    historical = {validate_string(item, "historical identity") for item in historical_ids}

    # Never import a previous cache. Publish only after every key and audit row succeeds.
    with TemporaryDirectory(dir=root) as staging:
        path = Path(staging) / "mission-registry.db"
        # Initialize the schema, then validate in memory to avoid a commit per peer.
        PeerRegistry(path).close()
        registry = PeerRegistry()
        with closing(sqlite3.connect(path)) as db, db:
            db.executemany(
                "INSERT INTO peer_registry (peer_id, fingerprint) VALUES (?, ?)",
                (
                    (peer_id, registry.register_public_key(peer_id, key.fingerprint).fingerprint)
                    for peer_id, key in keys.items()
                ),
            )
            db.execute(
                "CREATE TABLE reconciliation (identity TEXT PRIMARY KEY, "
                "decision_id TEXT NOT NULL, historical INTEGER NOT NULL, status TEXT NOT NULL)"
            )
            db.executemany(
                "INSERT INTO reconciliation VALUES (?, ?, ?, ?)",
                (
                    (
                        identity,
                        decision_id,
                        identity in historical,
                        "approved" if identity in keys else "historical_only",
                    )
                    for identity in sorted(historical.union(keys))
                ),
            )
        path.replace(root / path.name)
