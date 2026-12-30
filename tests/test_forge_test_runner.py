"""Tests for Forge's isolated test runner size accounting."""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

import pytest

from agency.forge import test_runner


def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "pyproject.toml").write_text("[project]\nname = 'probe'\n", encoding="utf-8")
    (repo / "test_probe.py").write_text("def test_ok():\n    assert True\n", encoding="utf-8")
    return repo


def test_virtualenv_excluded_from_size_cap(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _repo(tmp_path)
    venv = repo / ".venv"
    venv.mkdir()
    (venv / "blob.bin").write_bytes(b"x" * 2000)
    monkeypatch.setattr(test_runner, "MAX_REPO_BYTES", 500)

    report = test_runner.run_tests(repo, ["test_probe.py"])

    assert report.gate == "PASS", report.note
    assert "size cap" not in report.note


def test_oversized_source_still_rejected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _repo(tmp_path)
    (repo / "large.bin").write_bytes(b"x" * 2000)
    monkeypatch.setattr(test_runner, "MAX_REPO_BYTES", 500)

    report = test_runner.run_tests(repo, ["test_probe.py"])

    assert report.gate == "ERROR"
    assert "size cap" in report.note


def test_git_source_copy_skips_ignored_directories(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import subprocess

    repo = _repo(tmp_path)
    subprocess.run(["git", "init", "-q", str(repo)], check=True, capture_output=True)
    (repo / ".gitignore").write_text(".venv/\n", encoding="utf-8")
    venv = repo / ".venv"
    venv.mkdir()
    (venv / "blob.bin").write_bytes(b"x" * 2000)
    monkeypatch.setattr(test_runner, "MAX_REPO_BYTES", 500)

    report = test_runner.run_tests(repo, ["test_probe.py"])

    assert report.gate == "PASS", report.note
    assert "size cap" not in report.note


def test_git_source_cap_applies_to_source_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import subprocess

    repo = _repo(tmp_path)
    subprocess.run(["git", "init", "-q", str(repo)], check=True, capture_output=True)
    (repo / "large.bin").write_bytes(b"x" * 2000)
    monkeypatch.setattr(test_runner, "MAX_REPO_BYTES", 500)

    report = test_runner.run_tests(repo, ["test_probe.py"])

    assert report.gate == "ERROR"
    assert "size cap" in report.note


def _go_component_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    component = repo / "components" / "x"
    component.mkdir(parents=True)
    (repo / "pyproject.toml").write_text("[project]\nname = 'probe'\n", encoding="utf-8")
    (component / "go.mod").write_text("module example.com/x\n\ngo 1.21\n", encoding="utf-8")
    (component / "main_test.go").write_text(
        'package x\n\nimport "testing"\n\nfunc TestX(t *testing.T) {}\n',
        encoding="utf-8",
    )
    return repo


def test_detect_go_in_component_when_root_is_python(tmp_path: Path) -> None:
    repo = _go_component_repo(tmp_path)

    report = test_runner.run_tests(repo, ["components/x/main_test.go"])

    assert report.language == "go"
    if shutil.which("go") is None:
        assert report.gate == "SKIP"
    else:
        assert report.gate == "PASS", (report.stdout, report.stderr, report.note)


def test_language_override_wins(tmp_path: Path) -> None:
    repo = _go_component_repo(tmp_path)

    report = test_runner.run_tests(repo, ["components/x/main_test.go"], language="go")

    assert report.language == "go"
    if shutil.which("go") is None:
        assert report.gate == "SKIP"
    else:
        assert report.gate == "PASS", (report.stdout, report.stderr, report.note)


def test_detect_php_in_component_when_root_is_python(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text("[project]\nname='x'\n", encoding="utf-8")
    comp = tmp_path / "components" / "php-users"
    (comp / "tests").mkdir(parents=True)
    (comp / "composer.json").write_text('{"name":"x/y"}', encoding="utf-8")
    (comp / "tests" / "store_test.php").write_text('<?php echo "PASS";\n', encoding="utf-8")

    report = test_runner.run_tests(
        repo_root(tmp_path), ["components/php-users/tests/store_test.php"]
    )

    assert report.language == "php"
    if shutil.which("php"):
        assert report.gate == "PASS", (report.stdout, report.stderr, report.note)
    else:
        assert report.gate == "SKIP"


def repo_root(p: Path) -> Path:
    return p


def test_detect_cpp_in_component_when_root_is_python(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text("[project]\nname='x'\n", encoding="utf-8")
    comp = tmp_path / "components" / "cpp-logparser"
    (comp / "tests").mkdir(parents=True)
    (comp / "CMakeLists.txt").write_text(
        "cmake_minimum_required(VERSION 3.16)\nproject(x)\n"
        "add_executable(parser_test tests/parser_test.cpp)\n"
        "enable_testing()\nadd_test(NAME parser_test COMMAND parser_test)\n",
        encoding="utf-8",
    )
    (comp / "tests" / "parser_test.cpp").write_text("int main(){return 0;}\n", encoding="utf-8")

    report = test_runner.run_tests(
        repo_root(tmp_path), ["components/cpp-logparser/tests/parser_test.cpp"]
    )

    assert report.language == "cpp"
    if shutil.which("cmake") is None or shutil.which("g++") is None:
        assert report.gate == "SKIP"
    else:
        assert report.gate == "PASS", (report.stdout, report.stderr, report.note)


def test_cpp_steps_name_the_build_configuration() -> None:
    # A multi-configuration generator (any host with Visual Studio) leaves
    # every test "Not Run" unless build and ctest name the same configuration.
    steps = test_runner._cpp_test_steps("cmake", "ctest", "cwd")

    assert steps == [
        (["cmake", "-S", ".", "-B", "build", "-DCMAKE_BUILD_TYPE=Release"], "cwd"),
        (["cmake", "--build", "build", "--config", "Release"], "cwd"),
        (["ctest", "--test-dir", "build", "-C", "Release", "--output-on-failure"], "cwd"),
    ]


def test_root_python_unchanged(tmp_path: Path) -> None:
    repo = _repo(tmp_path)

    report = test_runner.run_tests(repo, ["test_probe.py"])

    assert report.language == "python"
    assert report.gate == "PASS", (report.stdout, report.stderr, report.note)


def test_missing_target_dependency_is_skip_with_provenance(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    (repo / "test_probe.py").write_text(
        "import missing_target_dependency\n\ndef test_ok():\n    assert True\n",
        encoding="utf-8",
    )

    report = test_runner.run_tests(repo, ["test_probe.py"])

    assert report.gate == "SKIP"
    assert report.returncode not in (0, None)
    assert "target_deps_not_installed" in report.note
    assert "missing_target_dependency" in report.note
    assert report.caveats == ("target_deps_not_installed",)
    assert report.interpreter == sys.executable
    assert report.environment == "agency-python"


def test_target_virtualenv_is_selected_when_present(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    interpreter = repo / ".venv" / "Scripts" / "python.exe"
    interpreter.parent.mkdir(parents=True)
    interpreter.touch()

    selected, environment = test_runner._python_executable(repo)

    assert selected == str(interpreter)
    assert environment == "target-venv"


# --------------------------------------------------------------------------- #
# C02: adapter selection and distinct failure states
# --------------------------------------------------------------------------- #
def test_python_fixture_selects_pytest_and_reports_pass_and_fail(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    (repo / "test_probe.py").write_text(
        "def test_ok():\n    assert True\n\ndef test_bad():\n    assert False\n",
        encoding="utf-8",
    )

    failed = test_runner.run_tests(repo, ["test_probe.py"])
    assert failed.language == "python"
    assert failed.command[:3] == (sys.executable, "-m", "pytest")
    assert failed.gate == "FAIL"
    assert failed.returncode == 1

    (repo / "test_probe.py").write_text("def test_ok():\n    assert True\n", encoding="utf-8")
    passed = test_runner.run_tests(repo, ["test_probe.py"])
    assert passed.language == "python"
    assert passed.gate == "PASS"
    assert passed.returncode == 0


def test_javascript_package_script_selects_npm(tmp_path: Path) -> None:
    if shutil.which("npm") is None or shutil.which("node") is None:
        pytest.skip("npm/node unavailable")
    repo = tmp_path / "js-repo"
    repo.mkdir()
    (repo / "package.json").write_text(
        '{"name": "probe", "scripts": {"test": "node test.js"}}', encoding="utf-8"
    )
    (repo / "test.js").write_text("process.exit(0)\n", encoding="utf-8")

    passed = test_runner.run_tests(repo, [])
    assert passed.language == "node"
    assert Path(passed.command[0]).name.lower().startswith("npm")
    assert passed.command[1] == "test"
    assert passed.gate == "PASS", (passed.stdout, passed.stderr, passed.note)

    (repo / "test.js").write_text("process.exit(1)\n", encoding="utf-8")
    failed = test_runner.run_tests(repo, [])
    assert failed.language == "node"
    assert failed.gate == "FAIL"


def test_empty_python_suite_is_distinct_from_assertion_failure(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    (repo / "test_probe.py").write_text("# no tests here\n", encoding="utf-8")

    empty = test_runner.run_tests(repo, ["test_probe.py"])
    assert empty.gate == "FAIL"
    assert empty.returncode == 5
    assert "no tests collected" in empty.note

    (repo / "test_probe.py").write_text("def test_bad():\n    assert False\n", encoding="utf-8")
    failed = test_runner.run_tests(repo, ["test_probe.py"])
    assert failed.gate == "FAIL"
    assert failed.returncode == 1
    assert "no tests collected" not in failed.note


def test_discovery_error_is_not_an_assertion_failure(tmp_path: Path) -> None:
    repo = _repo(tmp_path)

    report = test_runner.run_tests(repo, ["does_not_exist.py"])

    assert report.gate == "ERROR"
    assert report.returncode == 4
    assert "discovery" in report.note


def test_missing_tool_is_skip_never_pass(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    real_which = shutil.which
    monkeypatch.setattr(
        test_runner.shutil,
        "which",
        lambda name: None if name == "php" else real_which(name),
    )
    (tmp_path / "pyproject.toml").write_text("[project]\nname = 'x'\n", encoding="utf-8")
    comp = tmp_path / "components" / "php-users"
    (comp / "tests").mkdir(parents=True)
    (comp / "composer.json").write_text('{"name": "x/y"}', encoding="utf-8")
    (comp / "tests" / "store_test.php").write_text('<?php echo "PASS";', encoding="utf-8")

    report = test_runner.run_tests(tmp_path, ["components/php-users/tests/store_test.php"])

    assert report.language == "php"
    assert report.gate == "SKIP"
    assert "not available" in report.note


def test_cpp_requires_a_configured_build_and_collected_ctest_tests(tmp_path: Path) -> None:
    if not all(shutil.which(tool) for tool in ("cmake", "ctest", "g++")):
        pytest.skip("cmake/ctest/g++ unavailable")
    (tmp_path / "pyproject.toml").write_text("[project]\nname = 'x'\n", encoding="utf-8")
    comp = tmp_path / "cpp"
    comp.mkdir()
    (comp / "t.cpp").write_text("int main(){return 0;}\n", encoding="utf-8")
    (comp / "CMakeLists.txt").write_text(
        "cmake_minimum_required(VERSION 3.16)\nproject(x)\n"
        "add_executable(t t.cpp)\nenable_testing()\nadd_test(NAME t COMMAND t)\n",
        encoding="utf-8",
    )

    passing = test_runner.run_tests(tmp_path, ["cpp/t.cpp"])
    assert passing.language == "cpp"
    assert passing.gate == "PASS", (passing.stdout, passing.stderr, passing.note)

    # A configured build with zero collected tests exits 0 but must not be PASS.
    (comp / "CMakeLists.txt").write_text(
        "cmake_minimum_required(VERSION 3.16)\nproject(x)\nenable_testing()\n",
        encoding="utf-8",
    )
    empty = test_runner.run_tests(tmp_path, ["cpp/t.cpp"])
    assert empty.language == "cpp"
    assert empty.gate == "FAIL"
    assert "no tests" in empty.note


def test_unavailable_compiler_platform_is_unqualified(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With no C++ compiler (g++, c++ and MSVC cl all absent) cpp is SKIP, never PASS."""
    real_which = shutil.which
    monkeypatch.setattr(
        test_runner.shutil,
        "which",
        lambda name: None if name in {"g++", "c++", "cl"} else real_which(name),
    )
    (tmp_path / "pyproject.toml").write_text("[project]\nname = 'x'\n", encoding="utf-8")
    comp = tmp_path / "cpp"
    comp.mkdir()
    (comp / "t.cpp").write_text("int main(){return 0;}\n", encoding="utf-8")
    (comp / "CMakeLists.txt").write_text(
        "cmake_minimum_required(VERSION 3.16)\nproject(x)\n", encoding="utf-8"
    )

    report = test_runner.run_tests(tmp_path, ["cpp/t.cpp"])

    assert report.language == "cpp"
    assert report.gate == "SKIP"
