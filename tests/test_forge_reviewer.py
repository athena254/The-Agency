"""Tests for Forge Phase 5 AI reviewer loop."""

from __future__ import annotations

import asyncio
from pathlib import Path

from agency.forge import ReviewStore, run_review


def _write(root: Path, name: str, data: str) -> str:
    target = root / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(data, encoding="utf-8")
    return name


def test_review_pass_clean(tmp_path: Path):
    _write(tmp_path, "ok.py", "x = 1\n")
    report = run_review(tmp_path, ["ok.py"])
    assert report.gate == "PASS"
    assert report.score >= 4
    assert "not_a_human_review" in report.caveats
    assert report.rounds <= 5


def test_review_fail_on_eval(tmp_path: Path):
    _write(tmp_path, "bad.py", "result = eval(user_input)\n")
    report = run_review(tmp_path, ["bad.py"])
    assert report.gate == "FAIL"
    assert any(f.severity == "high" for f in report.findings) or report.score < 4


def test_review_with_tests(tmp_path: Path):
    _write(tmp_path, "ok.py", "x = 1\n")
    (tmp_path / "test_ok.py").write_text(
        "def test_one():\n    assert 1 + 1 == 2\n", encoding="utf-8"
    )
    report = run_review(tmp_path, ["ok.py"], test_paths=["test_ok.py"], run_tests_flag=True)
    assert report.gate == "PASS"
    assert "tests_not_run" not in report.caveats


def _review_pipeline_report(tmp_path: Path, review):
    from datetime import UTC, datetime

    from agency.forge.inspection import InspectionReport
    from agency.forge.pipeline import ForgePipelineReport
    from agency.forge.security_scan import SecurityReport

    now = datetime.now(UTC)
    return ForgePipelineReport(
        report_id="p",
        created_at=now,
        root=str(tmp_path),
        gate="FAIL" if review is None or review.gate != "PASS" else "PASS",
        inspection=InspectionReport(report_id="i", created_at=now, root=str(tmp_path), gate="PASS"),
        security=SecurityReport(
            report_id="s",
            created_at=now,
            root=str(tmp_path),
            gate="PASS",
            scanned_files=0,
            skipped_files=0,
        ),
        review=review,
    )


def test_calibration_corpus_classifies_each_case(tmp_path: Path):
    from agency.forge.reviewer import CalibrationCase, calibrate_reviews

    clean_root = tmp_path / "clean"
    clean_root.mkdir()
    _write(
        clean_root,
        "src/app.py",
        "def index(items, i):" + "\n"
        "    if i < 0 or i >= len(items):" + "\n"
        "        raise IndexError(i)" + "\n"
        "    return items[i]" + "\n",
    )
    clean = run_review(clean_root, ["src/app.py"])

    boundary_root = tmp_path / "boundary"
    boundary_root.mkdir()
    _write(
        boundary_root, "src/index.py", "def index(items, i):" + "\n" + "    return items[i]" + "\n"
    )
    boundary = run_review(boundary_root, ["src/index.py"])

    removed_root = tmp_path / "removed"
    removed_root.mkdir()
    _write(removed_root, "src/app.py", "x = 1\n")
    removed = run_review(removed_root, ["src/app.py", "tests/test_gone.py"])

    scope_root = tmp_path / "scope"
    scope_root.mkdir()
    _write(scope_root, "src/app.py", "x = 1\n")
    _write(scope_root, "src/unrelated.py", "y = 2\n")
    scope = run_review(scope_root, ["src/app.py", "src/unrelated.py"], allowed_paths=["src/app.py"])

    report = calibrate_reviews(
        [
            CalibrationCase("clean", "clean", clean),
            CalibrationCase("boundary-bug", "faulty", boundary),
            CalibrationCase("removed-test", "faulty", removed),
            CalibrationCase("unintended-file", "faulty", scope),
        ]
    )

    by_name = {outcome.name: outcome for outcome in report.outcomes}
    assert by_name["clean"].bucket == "correct"
    # The heuristic reviewer cannot honestly detect a missing bounds check:
    # the miss is recorded as a false accept, never faked as a catch.
    assert by_name["boundary-bug"].bucket == "false_accept"
    assert by_name["removed-test"].bucket == "correct"
    assert by_name["unintended-file"].bucket == "correct"
    assert report.false_accepts == ("boundary-bug",)
    assert report.false_rejects == ()
    assert report.unavailable == ()


def test_unavailable_reviewer_is_its_own_bucket():
    from agency.forge.reviewer import CalibrationCase, calibrate_reviews

    report = calibrate_reviews([CalibrationCase("provider-down", "faulty", None)])

    assert report.outcomes[0].bucket == "unavailable"
    assert report.unavailable == ("provider-down",)
    assert report.false_accepts == ()
    assert report.false_rejects == ()


def test_shadow_disagreement_recorded_not_resolved(tmp_path: Path):
    from agency.forge.reviewer import CalibrationCase, calibrate_reviews

    _write(tmp_path, "ok.py", "x = 1\n")
    review = run_review(tmp_path, ["ok.py"]).model_copy(update={"shadow_gate": "FAIL"})

    report = calibrate_reviews([CalibrationCase("split", "clean", review)])

    outcome = report.outcomes[0]
    assert outcome.disagreement is True
    assert report.disagreements == ("split",)
    # The disagreement is recorded, not re-labeled by either judge.
    assert outcome.bucket == "correct"


def test_ai_agreement_alone_is_not_correctness(tmp_path: Path):
    from agency.forge.reviewer import CalibrationCase, calibrate_reviews

    _write(tmp_path, "ok.py", "x = 1\n")
    both_judges_pass = run_review(tmp_path, ["ok.py"]).model_copy(
        update={"gate": "PASS", "shadow_gate": "PASS"}
    )

    report = calibrate_reviews([CalibrationCase("agreed-but-faulty", "faulty", both_judges_pass)])

    outcome = report.outcomes[0]
    assert outcome.judges_agree is True
    assert outcome.bucket == "false_accept"  # never "correct"
    assert report.agreed_but_label_disagrees == ("agreed-but-faulty",)


class _CriticalLLM:
    async def generate(self, prompt, context=None):
        return (
            '{"score": 1, "findings": [{"path": "ok.py", "line": 1, '
            '"rule_id": "CRIT", "severity": "critical", "message": "critical issue", '
            '"resolved": false}], "summary": "bad"}'
        )


def test_critical_finding_blocks_promotion(tmp_path: Path):
    from agency.forge.pipeline import qualify_pipeline

    _write(tmp_path, "ok.py", "x = 1\n")
    review = run_review(tmp_path, ["ok.py"], use_llm=True, llm=_CriticalLLM())

    assert review.gate == "FAIL"
    assert review.unresolved_high >= 1
    qualified = qualify_pipeline(
        _review_pipeline_report(tmp_path, review), required_checks=("review",)
    )
    assert qualified.gate == "FAIL"


def test_missing_mandatory_review_blocks_at_qualification(tmp_path: Path):
    from agency.forge.pipeline import qualify_pipeline

    qualified = qualify_pipeline(
        _review_pipeline_report(tmp_path, None), required_checks=("review",)
    )

    assert qualified.gate == "FAIL"
    assert "review: not_run" in qualified.blockers


def test_review_persistence(tmp_path: Path):
    _write(tmp_path, "ok.py", "x = 1\n")
    report = run_review(tmp_path, ["ok.py"])
    db = tmp_path / "r.db"
    store = ReviewStore(db)
    store.save(report)
    store.close()
    reopened = ReviewStore(db)
    try:
        loaded = reopened.load(report.report_id)
    finally:
        reopened.close()
    assert loaded is not None
    assert loaded.gate == report.gate


def test_review_fails_closed_on_baseline_invalid(tmp_path: Path, monkeypatch):
    from agency.forge.security_scan import SECURITY_BASELINE_ENV

    _write(tmp_path, "ok.py", "x = 1\n")
    baseline = tmp_path / "baseline.json"
    baseline.write_text("not json", encoding="utf-8")
    monkeypatch.setenv(SECURITY_BASELINE_ENV, str(baseline))
    report = run_review(tmp_path, ["ok.py"])
    assert report.gate == "FAIL"
    assert report.unresolved_high >= 1
    assert any(f.rule_id == "SEC900" for f in report.findings)


def test_llm_review_fails_closed_on_baseline_invalid(tmp_path: Path, monkeypatch):
    from agency.forge.security_scan import SECURITY_BASELINE_ENV

    _write(tmp_path, "ok.py", "x = 1\n")
    baseline = tmp_path / "baseline.json"
    baseline.write_text("not json", encoding="utf-8")
    monkeypatch.setenv(SECURITY_BASELINE_ENV, str(baseline))
    report = run_review(tmp_path, ["ok.py"], use_llm=True, llm=_FakeLLM())
    assert report.gate == "FAIL"
    assert report.unresolved_high >= 1
    assert any(f.rule_id == "SEC900" for f in report.findings)


def test_max_rounds_bound(tmp_path: Path):
    _write(tmp_path, "ok.py", "x = 1\n")
    report = run_review(tmp_path, ["ok.py"], max_rounds=2)
    assert report.max_rounds == 2
    assert report.rounds <= 2


class _FakeLLM:
    async def generate(self, prompt, context=None):
        return '{"score": 5, "findings": [], "summary": "clean"}'


def test_llm_review_path(tmp_path):
    (tmp_path / "ok.py").write_text("x = 1\n", encoding="utf-8")
    from agency.forge.reviewer import run_review

    report = run_review(tmp_path, ["ok.py"], use_llm=True, llm=_FakeLLM())
    assert report.gate == "PASS"
    assert report.score == 5
    assert "heuristic_review" not in report.caveats


def _fake_config(provider, model, *, api_key=None):
    from pydantic import SecretStr

    from agency.llm.config import LLMConfig

    return LLMConfig(
        provider=provider,
        model=model,
        api_key=SecretStr(api_key) if api_key else None,
    )


def test_build_review_llm_prefers_google_serious_model(monkeypatch):
    """Google credentials drive the gate's serious model even when the task LLM
    uses a different backend; the echo fallback beneath must not be consulted."""
    import agency.llm.config as llm_config
    from agency.forge.reviewer import build_review_llm

    monkeypatch.setenv("AGENCY_FORGE_REVIEW_PROVIDER", "auto")
    monkeypatch.setattr(
        llm_config,
        "load_named_provider",
        lambda name, **kw: _fake_config("google", "gemini-3.5-flash-lite", api_key="k"),
    )

    def _unexpected(*a, **kw):  # pragma: no cover - must not be reached
        raise AssertionError("load_config consulted despite Google credentials")

    monkeypatch.setattr(llm_config, "load_config", _unexpected)

    adapter = build_review_llm()
    assert adapter is not None
    assert adapter.model == "gemini-4-hydrogen"
    assert adapter.provider == "google"


def test_build_review_llm_falls_back_to_agency_llm(monkeypatch):
    """Without Google credentials the gate uses the configured Agency LLM
    unchanged (no Gemini override on a non-Google backend)."""
    import agency.llm.config as llm_config
    from agency.forge.reviewer import build_review_llm

    monkeypatch.setattr(
        llm_config,
        "load_named_provider",
        lambda name, **kw: _fake_config("google", "gemini-3.5-flash-lite"),
    )
    monkeypatch.setattr(
        llm_config,
        "load_config",
        lambda **kw: _fake_config("openai", "hy4-flash:free", api_key="k"),
    )

    adapter = build_review_llm()
    assert adapter is not None
    assert adapter.model == "hy4-flash:free"
    assert adapter.provider == "openai"


def test_build_review_llm_none_when_no_provider(monkeypatch):
    """No Google credentials and an echo task LLM mean no review LLM."""
    import agency.llm.config as llm_config
    from agency.forge.reviewer import build_review_llm

    monkeypatch.setattr(
        llm_config,
        "load_named_provider",
        lambda name, **kw: _fake_config("google", "gemini-3.5-flash-lite"),
    )
    monkeypatch.setattr(
        llm_config,
        "load_config",
        lambda **kw: _fake_config("echo", "echo"),
    )

    assert build_review_llm() is None


def test_agency_mode_skips_google_and_uses_the_configured_llm(monkeypatch):
    """AGENCY_FORGE_REVIEW_PROVIDER=agency judges with the configured Agency LLM.

    The escape hatch for a rate-limited Google key: without it the gate keeps
    calling the failing provider and fails every review closed.
    """
    import agency.llm.config as llm_config
    from agency.forge.reviewer import REVIEW_PROVIDER_ENV, build_review_llm

    monkeypatch.setenv(REVIEW_PROVIDER_ENV, "agency")
    monkeypatch.setattr(
        llm_config,
        "load_named_provider",
        lambda name, **kw: _fake_config("google", "gemini-3.5-flash-lite", api_key="k"),
    )
    monkeypatch.setattr(
        llm_config,
        "load_config",
        lambda **kw: _fake_config("openai", "hy4-flash:free", api_key="k"),
    )

    adapter = build_review_llm()
    assert adapter is not None
    assert adapter.provider == "openai"
    assert adapter.model == "hy4-flash:free"


def test_unknown_review_provider_mode_warns_and_falls_back_to_auto(monkeypatch):
    import agency.llm.config as llm_config
    from agency.forge import reviewer as reviewer_mod

    monkeypatch.setenv(reviewer_mod.REVIEW_PROVIDER_ENV, "bogus")
    assert reviewer_mod.review_provider_mode() == "auto"

    # auto still prefers Google when credentials exist
    monkeypatch.setattr(
        llm_config,
        "load_named_provider",
        lambda name, **kw: _fake_config("google", "gemini-3.5-flash-lite", api_key="k"),
    )
    monkeypatch.setattr(llm_config, "load_config", lambda **kw: _fake_config("echo", "echo"))
    adapter = reviewer_mod.build_review_llm()
    assert adapter is not None
    assert adapter.provider == "google"


def test_review_key_ring_rotates_across_keys(monkeypatch):
    """``AGENCY_FORGE_REVIEW_API_KEYS`` fans judge calls over every listed key.

    Free tiers meter per key, so a ring of two keys doubles the review gate's
    per-minute ceiling and moves a retry onto the other key.
    """
    import agency.llm.adapter as llm_adapter
    import agency.llm.config as llm_config
    from agency.forge import reviewer as reviewer_mod

    seen: list[str] = []

    class _FakeAdapter:
        def __init__(self, config):
            self._key = config.api_key.get_secret_value() if config.api_key else ""
            self.model = config.model
            self.provider = getattr(config.provider, "value", str(config.provider))

        async def generate(self, prompt, context=None):
            seen.append(self._key)
            return "ok"

    monkeypatch.setenv(reviewer_mod.REVIEW_KEYS_ENV, "k-one,k-two")
    monkeypatch.setattr(llm_adapter, "LLMAdapter", _FakeAdapter)
    monkeypatch.setattr(
        llm_config,
        "load_named_provider",
        lambda name, **kw: _fake_config("google", "gemini-3.5-flash-lite"),
    )
    monkeypatch.setattr(
        llm_config,
        "load_config",
        lambda **kw: _fake_config("openai", "hy4-flash:free", api_key="k-zero"),
    )

    adapter = reviewer_mod.build_review_llm()
    assert adapter is not None
    assert adapter.provider == "openai"
    assert adapter.model == "hy4-flash:free"
    asyncio.run(adapter.generate("a"))
    asyncio.run(adapter.generate("b"))
    assert seen == ["k-one", "k-two"]


def test_no_key_ring_uses_the_configured_key(monkeypatch):
    """Without the env var the configured Agency LLM adapter is used alone."""

    import agency.llm.adapter as llm_adapter
    import agency.llm.config as llm_config
    from agency.forge import reviewer as reviewer_mod

    monkeypatch.delenv(reviewer_mod.REVIEW_KEYS_ENV, raising=False)
    monkeypatch.setattr(
        llm_config,
        "load_named_provider",
        lambda name, **kw: _fake_config("google", "gemini-3.5-flash-lite"),
    )
    monkeypatch.setattr(
        llm_config,
        "load_config",
        lambda **kw: _fake_config("openai", "hy4-flash:free", api_key="k-zero"),
    )

    adapter = reviewer_mod.build_review_llm()
    assert adapter is not None
    assert isinstance(adapter, llm_adapter.LLMAdapter)
