from __future__ import annotations

import os
from pathlib import Path

import pytest

from uam.config import (
    ConfigError,
    DatabaseSettings,
    default_roots,
    load_database_settings,
    load_project_env,
    resolve_roots,
    split_roots,
)


def test_load_project_env_reads_values_without_overriding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        'export POSTGRES_PASSWORD="from-file"\n'
        "UAM_PROJECT_ROOTS=/one\n",
        encoding="utf-8",
    )
    monkeypatch.delenv("POSTGRES_PASSWORD", raising=False)
    monkeypatch.delenv("UAM_PROJECT_ROOTS", raising=False)

    assert load_project_env(env_file)
    assert os.environ["POSTGRES_PASSWORD"] == "from-file"
    assert os.environ["UAM_PROJECT_ROOTS"] == "/one"

    monkeypatch.setenv("POSTGRES_PASSWORD", "from-shell")
    assert load_project_env(env_file)
    assert os.environ["POSTGRES_PASSWORD"] == "from-shell"


def test_missing_env_file_is_not_fatal(tmp_path: Path) -> None:
    assert not load_project_env(tmp_path / "missing.env")


def test_database_settings_from_dsn_hide_secret() -> None:
    settings = DatabaseSettings(
        dsn="postgresql://uam:supersecret@127.0.0.1:5434/uam",
        password="other",
    )

    assert settings.dsn is not None
    assert "supersecret" not in repr(settings)
    assert "other" not in repr(settings)


def test_database_settings_from_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("UAM_DATABASE_URL", raising=False)
    monkeypatch.setenv("POSTGRES_PASSWORD", "local-pass")
    monkeypatch.setenv("POSTGRES_DB", "uam_test")
    monkeypatch.setenv("POSTGRES_USER", "tester")
    monkeypatch.setenv("UAM_DB_HOST", "localhost")
    monkeypatch.setenv("UAM_DB_PORT", "6543")

    settings = load_database_settings()

    assert settings.host == "localhost"
    assert settings.port == 6543
    assert settings.dbname == "uam_test"
    assert settings.user == "tester"
    assert settings.password == "local-pass"
    assert settings.dsn is None


def test_database_url_takes_precedence(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(
        "UAM_DATABASE_URL", "postgresql://uam:secret@127.0.0.1:5434/uam"
    )
    monkeypatch.delenv("POSTGRES_PASSWORD", raising=False)

    settings = load_database_settings()

    assert settings.dsn == "postgresql://uam:secret@127.0.0.1:5434/uam"


def test_database_settings_require_password(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("UAM_DATABASE_URL", raising=False)
    monkeypatch.delenv("POSTGRES_PASSWORD", raising=False)

    with pytest.raises(ConfigError, match="POSTGRES_PASSWORD"):
        load_database_settings()


@pytest.mark.parametrize("port", ["abc", "0", "65536"])
def test_database_port_validation(
    monkeypatch: pytest.MonkeyPatch, port: str
) -> None:
    monkeypatch.delenv("UAM_DATABASE_URL", raising=False)
    monkeypatch.setenv("POSTGRES_PASSWORD", "local-pass")
    monkeypatch.setenv("UAM_DB_PORT", port)

    with pytest.raises(ConfigError, match="UAM_DB_PORT"):
        load_database_settings()


def test_resolve_roots_prefers_cli(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = tmp_path / "first"
    second = tmp_path / "second"
    monkeypatch.setenv("UAM_PROJECT_ROOTS", str(tmp_path / "from-env"))

    roots = resolve_roots([str(first), str(second)])

    assert roots == [first, second]


def test_resolve_roots_uses_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = tmp_path / "first"
    second = tmp_path / "second"
    monkeypatch.setenv(
        "UAM_PROJECT_ROOTS", f"{first}{os.pathsep}{second}\n{first}"
    )

    roots = resolve_roots()

    assert roots == [first, second]


def test_split_roots_deduplicates(tmp_path: Path) -> None:
    value = f"{tmp_path}{os.pathsep}{tmp_path}\n{tmp_path / 'other'}"

    assert split_roots(value) == [tmp_path, tmp_path / "other"]


def test_default_roots_include_claude_projects() -> None:
    roots = default_roots()

    assert Path.home() / ".claude" / "projects" in roots


@pytest.mark.skipif(os.name != "nt", reason="Windows and WSL2 roots")
def test_default_roots_include_wsl2_candidates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("USERNAME", "alice")
    monkeypatch.setenv("UAM_WSL_DISTRO", "Ubuntu-Test")

    roots = default_roots()

    expected = {
        r"\\wsl.localhost\Ubuntu-Test\home\alice\.claude\projects",
        r"\\wsl$\Ubuntu-Test\home\alice\.claude\projects",
    }
    assert expected <= {str(path) for path in roots}
    for path in roots[1:]:
        # A real UNC share, not a path relative to the current drive.
        assert path.drive.startswith(r"\\wsl")
        assert path.is_absolute()


@pytest.mark.skipif(os.name != "nt", reason="Windows UNC roots")
def test_split_roots_keeps_unc_shares() -> None:
    roots = split_roots(
        r"\\wsl.localhost\Ubuntu-22.04\home\bob\.claude\projects;C:\tmp"
    )

    assert roots[0].drive == r"\\wsl.localhost\Ubuntu-22.04"
    assert roots[0].is_absolute()
