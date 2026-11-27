"""Create an owner-signed finality attestation for gated agent intake.

Reads a JSON map of pinned validator fingerprints to private-key PEM paths.
Private keys are never printed or copied into the proof; only signatures are.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from cryptography.hazmat.primitives.serialization import load_pem_private_key

from agency.consensus.finality_proof import FinalityAttestation, sign_attestation
from agency.peers.genesis import load_pinned_genesis


def build_proof(
    *, genesis_path: Path, keys_json: Path, height: int, app_hash: str
) -> FinalityAttestation:
    genesis = load_pinned_genesis(genesis_path)
    mapping = json.loads(keys_json.read_text(encoding="utf-8"))
    if not isinstance(mapping, dict) or not mapping:
        raise ValueError("keys JSON must be a non-empty object")
    signers: dict[str, object] = {}
    for fingerprint, key_path in mapping.items():
        if not isinstance(fingerprint, str) or not isinstance(key_path, str):
            raise ValueError("invalid key mapping")  # noqa: TRY004
        key = load_pem_private_key(Path(key_path).read_bytes(), password=None)
        signers[fingerprint] = key
    return sign_attestation(
        genesis=genesis,
        height=height,
        app_hash=app_hash,
        signers=signers,  # type: ignore[arg-type]
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--genesis", required=True, help="pinned agency genesis JSON")
    parser.add_argument(
        "--keys-json", required=True, help="fingerprint to private-key PEM path map"
    )
    parser.add_argument("--height", type=int, required=True)
    parser.add_argument("--app-hash", required=True, help="SHA-256 committed ABCI app hash")
    parser.add_argument("--out", required=True, help="new output proof JSON path")
    args = parser.parse_args()

    output = Path(args.out)
    if output.exists():
        raise SystemExit("output already exists; refusing to overwrite")
    proof = build_proof(
        genesis_path=Path(args.genesis),
        keys_json=Path(args.keys_json),
        height=args.height,
        app_hash=args.app_hash,
    )
    output.write_text(proof.to_json(), encoding="utf-8")
    print(f"finality attestation written to {output}")
    print("WARNING: single-host staging attestation; not host-independent finality")


if __name__ == "__main__":
    main()
