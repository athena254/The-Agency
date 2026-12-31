from pathlib import Path
from types import SimpleNamespace

import pytest

from agency.forge.product_check import ProductCheck, check_product
from agency.tui.forge_app import build_from_spec


def test_no_application_is_not_a_runtime_pass(tmp_path):
    assert check_product(tmp_path, ("notes.md",)).gate == "SKIP"


@pytest.mark.parametrize("broken", [True, False])
def test_fastapi_probe_in_copy(tmp_path, monkeypatch, broken):
    monkeypatch.setenv("FORGE_PROBE_PRIVATE", "sensitive")
    (tmp_path / "app.py").write_text(
        "import os\nfrom pathlib import Path\nfrom fastapi import FastAPI\n"
        "assert 'FORGE_PROBE_PRIVATE' not in os.environ\n"
        "Path('started.txt').touch()\n" + ("app = None\n" if broken else "app = FastAPI()\n")
    )
    result = check_product(tmp_path, ("app.py",))
    assert result.kind == "fastapi"
    assert result.gate == ("FAIL" if broken else "PASS")
    assert bool(result.feedback) is broken
    assert not (tmp_path / "started.txt").exists()


@pytest.mark.parametrize("broken", [True, False])
def test_browser_checks_scripts_and_publishes_preview(tmp_path, broken):
    pytest.importorskip("playwright")
    web = tmp_path / "web"
    web.mkdir()
    (web / "index.html").write_text('<h1>Shop</h1><script src="shop.js"></script>')
    (web / "shop.js").write_text("throw Error('bad')" if broken else "document.title='Shop'")
    result = check_product(tmp_path, ("web/index.html", "web/shop.js"))
    assert result.gate == ("FAIL" if broken else "PASS"), result.issue
    destination = result.preview(str(tmp_path / "verified.patch"))
    if broken:
        assert result.feedback and not destination
    else:
        assert Path(destination).read_bytes().startswith(b"\x89PNG")


@pytest.mark.parametrize("home_changed", [True, False])
def test_secondary_page_error_blocks_preview(tmp_path, home_changed):
    pytest.importorskip("playwright")
    (tmp_path / "index.html").write_text("<h1>Home</h1>")
    (tmp_path / "about us.html").write_text("<h1>About</h1><script>throw Error()</script>")
    changed = ("about us.html", "index.html") if home_changed else ("about us.html",)
    result = check_product(tmp_path, changed)
    assert result.gate == "FAIL" and "about us.html" in result.feedback
    assert not result.png


@pytest.mark.parametrize("failure", ["runtime", "test", "security", "persistent"])
def test_direct_build_repairs_then_exports_once(tmp_path, monkeypatch, failure):
    tasks, removed, exports = [], [], []
    ok = SimpleNamespace(gate="PASS")

    def agent(repo, command, task, **kwargs):
        tasks.append(task)
        return SimpleNamespace(
            gate="PASS",
            worktree_path=str(tmp_path / str(len(tasks))),
            changed_paths=("index.html",),
            isolation_violations=(),
            main_repo_changes=(),
        )

    def pipeline(*args, **kwargs):
        assert kwargs["task"] == "build page"
        failed = len(tasks) == 1 and failure in ("security", "test")
        return SimpleNamespace(
            gate="FAIL" if failed else "PASS",
            inspection=ok,
            review=ok,
            security=SimpleNamespace(gate="FAIL") if failure == "security" else ok,
            tests=SimpleNamespace(gate="FAIL", returncode=1, stdout="FAILED test_ui.py::test_title")
            if failed
            else ok,
        )

    def runtime(*args):
        if failure == "persistent" or (failure == "runtime" and len(tasks) == 1):
            return ProductCheck("FAIL", "static", "Script failed", repairable=True)
        return ProductCheck("PASS", "static", png=b"preview")

    def export(root, output):
        exports.append(root)
        return SimpleNamespace(
            artifact_id="id", base_commit="base", sha256="digest", payload_path=str(output)
        )

    monkeypatch.setattr("agency.tui.forge_app.check_product", runtime)
    result = build_from_spec(
        tmp_path,
        "build page",
        staged=False,
        agent_runner=agent,
        pipeline_runner=pipeline,
        worktree_remover=lambda repo, wt: removed.append(wt),
        candidate_exporter=export,
        candidate_dir=tmp_path,
    )
    assert result.attempts == len(removed) == len(tasks)
    if failure in ("security", "persistent"):
        assert len(tasks) == (1 if failure == "security" else 3)
        assert result.gate == "FAIL" and not exports and not result.preview_path
    else:
        assert len(tasks) == 2 and result.gate == "PASS"
        assert ("Script failed" if failure == "runtime" else "test_title") in tasks[1]
        assert exports == removed[-1:]
        assert Path(result.preview_path).read_bytes() == b"preview"
