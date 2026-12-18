"""Exercise the live roster checks without using a real server or database."""

from argparse import Namespace
from unittest.mock import Mock

import pytest

from agency.lattice.config import get_config
from scripts.live_feature_tests import Ctx, Result, make_tests


@pytest.mark.parametrize("iteration", [1, 2])
def test_lattice_config_is_private_to_each_test(tmp_path, iteration):
    assert get_config().sqlite_path == str(tmp_path / "lattice.db")


def _run(tid, rows, *, count=1, status=200, lattice=1, pilot=1):
    runner = Mock()
    runner.ctx = Ctx(
        args=Namespace(butler_base="http://fixture"),
        api_token="dummy",
        butler_health={"agents": count, "lattice": {"agent_count": lattice}},
        pilot_agents_total=pilot,
    )
    runner.req.return_value = status, 1, rows, "private response"
    *fields, check = next(case for case in make_tests() if case[0] == tid)
    result = Result(*fields)
    check(runner, result)
    return result


ROW = {"id": "123", "name": "worker", "domain": "research"}


def test_butler_bearer_roster_matches_health_and_is_redacted():
    assert _run("LT-13", [ROW]).status == "PASS"
    assert _run("LT-13", [ROW], status=503).status == "FAIL"
    assert _run("LT-13", [ROW], count=2).status == "FAIL"
    assert _run("LT-13", [ROW, ROW], count=2).status == "FAIL"
    assert _run("LT-13", []).status == "FAIL"
    leaked = _run("LT-13", [{**ROW, "capabilities": ["internal"]}])
    assert leaked.status == "FAIL"
    assert "private response" not in leaked.actual


def test_population_check_detects_inflated_and_missing_lattice(tmp_path, monkeypatch):
    monkeypatch.setattr("scripts.live_feature_tests.REPO_ROOT", tmp_path)
    (tmp_path / "agents.toml").write_text("[agents.one]\n", encoding="utf8")
    assert _run("LT-48", []).status == "PASS"
    assert _run("LT-48", [], lattice=100).status == "FAIL"
    assert _run("LT-48", [], lattice=-1).status == "FAIL"
