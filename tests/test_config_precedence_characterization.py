"""Characterization: ``AgencySettings`` configuration precedence.

Phase 1 safety net (see ``docs/refactor/CHARACTERIZATION_MAP.md``). Pins the
documented order - real environment variables beat ``.env``, ``.env`` beats
field defaults, empty values count as unset - and the ``.env`` file resolution
order (explicit argument, ``AGENCY_ENV_FILE``, nearest ``.env`` walking up,
then ``./.env``).
"""

from pathlib import Path

from agency.config.settings import AgencySettings, resolve_env_file


def test_real_environment_wins_over_env_file_and_empty_means_unset(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.chdir(tmp_path)  # pydantic-settings also reads ./.env
    env_file = tmp_path / ".env"
    env_file.write_text(
        "AGENCY_LLM_PROVIDER=from-file\nAGENCY_LLM_MODEL=from-file\nAGENCY_LOG_LEVEL=\n",
        encoding="utf-8",
    )
    monkeypatch.delenv("AGENCY_LLM_MODEL", raising=False)
    monkeypatch.delenv("AGENCY_LOG_LEVEL", raising=False)
    monkeypatch.setenv("AGENCY_LLM_PROVIDER", "from-env")

    settings = AgencySettings.load(env_file=env_file)

    assert settings.llm_provider == "from-env"  # real environment beats .env
    assert settings.llm_model == "from-file"  # .env fills what the environment leaves unset
    assert settings.log_level == "INFO"  # KEY= is unset, not an empty override


def test_env_file_resolution_order(tmp_path: Path, monkeypatch) -> None:
    explicit = tmp_path / "explicit.env"
    override = tmp_path / "override.env"
    monkeypatch.setenv("AGENCY_ENV_FILE", str(override))
    assert resolve_env_file(explicit) == explicit
    assert resolve_env_file() == override

    monkeypatch.delenv("AGENCY_ENV_FILE")
    (tmp_path / ".env").write_text("", encoding="utf-8")
    nested = tmp_path / "sub" / "deeper"
    nested.mkdir(parents=True)
    monkeypatch.chdir(nested)
    assert resolve_env_file() == tmp_path / ".env"  # nearest .env walking up

    (tmp_path / ".env").unlink()
    assert resolve_env_file() == nested / ".env"  # fallback: ./.env
