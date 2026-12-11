"""Local configuration for the UAM importer."""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path

APP_ROOT = Path(__file__).resolve().parents[2]


class ConfigError(RuntimeError):
    pass


@dataclass(frozen=True)
class DatabaseSettings:
    host: str = "127.0.0.1"
    port: int = 5434
    dbname: str = "uam"
    user: str = "uam"
    password: str = field(default="", repr=False)
    dsn: str | None = field(default=None, repr=False)


def load_project_env(path: Path | None = None) -> bool:
    env_path = path or APP_ROOT / ".env"
    try:
        raw = env_path.read_text(encoding="utf-8")
    except OSError:
        return False
    for source_line in raw.splitlines():
        line = source_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        key, separator, value = line.partition("=")
        key = key.strip()
        if not separator or not key:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        os.environ.setdefault(key, value)
    return True


def _expand_path(value: str) -> Path:
    return Path(os.path.expandvars(os.path.expanduser(value)))


def _dedupe_paths(paths: list[Path]) -> list[Path]:
    seen: set[str] = set()
    unique: list[Path] = []
    for path in paths:
        key = os.path.normcase(os.path.abspath(str(path)))
        if key in seen:
            continue
        seen.add(key)
        unique.append(path)
    return unique


def split_roots(value: str) -> list[Path]:
    separator = r"[;\n]" if os.name == "nt" else r"[:\n]"
    return _dedupe_paths(
        [_expand_path(part.strip()) for part in re.split(separator, value) if part.strip()]
    )


def default_roots() -> list[Path]:
    roots = [Path.home() / ".claude" / "projects"]
    if os.name == "nt":
        users = {
            name
            for name in (os.environ.get("USERNAME"), Path.home().name)
            if name
        }
        distros = [
            name.strip()
            for name in os.environ.get("UAM_WSL_DISTRO", "Ubuntu-22.04").split(",")
            if name.strip()
        ]
        for distro in distros:
            for host in ("wsl.localhost", "wsl$"):
                for user in sorted(users):
                    # Build the UNC share in one string: Path("//host") / share
                    # drops a slash and yields a drive-relative \host path.
                    roots.append(
                        Path(f"//{host}/{distro}/home/{user}/.claude/projects")
                    )
    else:
        windows_user = (
            os.environ.get("UAM_WINDOWS_USER")
            or os.environ.get("USERNAME")
            or os.environ.get("USER")
        )
        if windows_user:
            roots.append(
                Path("/mnt/c/Users") / windows_user / ".claude" / "projects"
            )
    return _dedupe_paths(roots)


def resolve_roots(cli_roots: list[str] | None = None) -> list[Path]:
    if cli_roots:
        return _dedupe_paths([_expand_path(value) for value in cli_roots])
    configured = os.environ.get("UAM_PROJECT_ROOTS", "").strip()
    if configured:
        return split_roots(configured)
    return default_roots()


def load_database_settings() -> DatabaseSettings:
    dsn = os.environ.get("UAM_DATABASE_URL", "").strip()
    if dsn:
        return DatabaseSettings(dsn=dsn)

    password = os.environ.get("POSTGRES_PASSWORD")
    if not password:
        raise ConfigError(
            "POSTGRES_PASSWORD is not set; copy .env.example to .env"
        )
    raw_port = os.environ.get("UAM_DB_PORT", "5434")
    try:
        port = int(raw_port)
    except ValueError as exc:
        raise ConfigError(f"UAM_DB_PORT must be an integer, got {raw_port!r}") from exc
    if not 1 <= port <= 65535:
        raise ConfigError(f"UAM_DB_PORT out of range: {port}")
    return DatabaseSettings(
        host=os.environ.get("UAM_DB_HOST", "127.0.0.1"),
        port=port,
        dbname=os.environ.get("POSTGRES_DB", "uam"),
        user=os.environ.get("POSTGRES_USER", "uam"),
        password=password,
    )
