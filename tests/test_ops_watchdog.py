"""Local watchdog contracts."""

import httpx

from agency.ops.watchdog import sample


def test_watchdog_detects_blocked_admission_without_disclosing_credentials(tmp_path):
    (tmp_path / "owner.token").write_text("synthetic")
    urls = {k: "http://127.0.0.1/" + k for k in ("api", "butler", "pilot", "admission")}

    def respond(request):
        if request.url.path == "/admission":
            assert request.headers["authorization"] == "Bearer synthetic"
            return httpx.Response(
                200,
                json={
                    "enabled": True,
                    "provider_ready": True,
                    "ready": True,
                    "uncertainty_blocked": True,
                },
            )
        assert "authorization" not in request.headers
        if request.url.path == "/api":
            raise httpx.ReadTimeout("synthetic")
        return httpx.Response(200, json={"ready": True, "status": "ok"})

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        result = sample(client, urls, tmp_path)
    assert result["admission"] == "blocked"
    assert result["api"] == "ReadTimeout"
    assert result["butler"] == result["pilot"] == "ok"
    assert "synthetic" not in str(result)


def test_unlimited_windows_stay_unlimited_in_operations(tmp_path, monkeypatch):
    from io import BytesIO

    from agency.ops import status

    monkeypatch.setattr(
        status.urllib.request,
        "urlopen",
        lambda *a, **kw: BytesIO(b'{"limits":{"requests_per_hour":0,"model_calls_per_day":0}}'),
    )
    limits = status.fetch_limits("http://127.0.0.1:47110", "test", timeout=2)
    assert limits == {"requests_per_hour": 0, "model_calls_per_day": 0}
