#!/usr/bin/env python
"""Operator-only CLI for offline channel profile and route configuration.

Dry run by default: ``apply`` only writes with ``--apply``. Never starts a
bot, sends a message or contacts a provider.

Examples::

    python scripts/configure_channel_profiles.py validate --config channels.json --db gateway.db
    python scripts/configure_channel_profiles.py apply --config channels.json --db gateway.db --apply
    python scripts/configure_channel_profiles.py list --db gateway.db --org o1
    python scripts/configure_channel_profiles.py revoke --db gateway.db --route ch.<key>
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC = REPO_ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from pydantic import ValidationError

from agency.gateway.contract import GatewayStore
from agency.gateway.profiles import (
    ChannelConfigError,
    ChannelConfigSpec,
    apply_channel_config,
    list_redacted,
    revoke_route,
)


def _config(path: str) -> ChannelConfigSpec:
    return ChannelConfigSpec.model_validate_json(Path(path).read_text(encoding="utf-8"))


def _secret(value: str | None) -> bytes:
    secret = value or os.environ.get("AGENCY_CHANNEL_SECRET", "")
    if not secret:
        raise SystemExit("a channel secret is required (--secret or AGENCY_CHANNEL_SECRET)")
    return secret.encode("utf-8")


def _import_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--config", required=True, help="operator JSON import")
    parser.add_argument("--db", required=True, help="gateway SQLite database")
    parser.add_argument("--secret", help="channel key secret (default: AGENCY_CHANNEL_SECRET)")


def _print(payload: object) -> None:
    print(json.dumps(payload, indent=2, sort_keys=True))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    _import_arguments(commands.add_parser("validate", help="check every row, write nothing"))
    apply_parser = commands.add_parser("apply", help="dry run unless --apply")
    _import_arguments(apply_parser)
    apply_parser.add_argument("--apply", action="store_true", help="write inside one transaction")
    listing = commands.add_parser("list", help="redacted operator view")
    listing.add_argument("--db", required=True)
    listing.add_argument("--org", required=True)
    revoke = commands.add_parser("revoke", help="deactivate one route")
    revoke.add_argument("--db", required=True)
    revoke.add_argument("--route", required=True)
    args = parser.parse_args(argv)

    store = GatewayStore(args.db)
    try:
        if args.command == "list":
            _print(list_redacted(store, org=args.org))
            return 0
        if args.command == "revoke":
            revoked = revoke_route(store, args.route)
            _print({"revoked": revoked})
            return 0 if revoked else 2
        result = apply_channel_config(
            store,
            _config(args.config),
            secret=_secret(args.secret),
            apply=bool(getattr(args, "apply", False)),
        )
    except ChannelConfigError as error:
        _print({"valid": False, "errors": list(error.errors)})
        return 2
    except ValidationError as error:
        # Field locations and messages only: never echo input values.
        problems = [
            ".".join(str(part) for part in item["loc"]) + ": " + item["msg"]
            for item in error.errors()
        ]
        _print({"valid": False, "errors": problems})
        return 2
    finally:
        store.close()
    _print({"valid": True, "dry_run": result.dry_run, "routes": list(result.route_keys)})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
