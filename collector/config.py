"""Collector settings, read from environment variables and an optional `.env` at the repo root."""
import os
import socket
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
JOURNAL_PRIORITIES = {"emerg", "alert", "crit", "err", "warning", "notice", "info", "debug", *map(str, range(8))}


def load_dotenv(path: Path = ROOT / ".env") -> None:
    """Minimal KEY=VALUE loader; variables already in the environment win (systemd EnvironmentFile, shell)."""
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip("'\""))


@dataclass(frozen=True)
class Config:
    database_url: str
    interval_seconds: int
    host: str
    services: tuple[str, ...]
    journal_priority: str
    state_dir: Path


def load_config() -> Config:
    load_dotenv()
    env = os.environ.get
    priority = (env("COLLECTOR_JOURNAL_PRIORITY") or "warning").strip().lower()
    if priority not in JOURNAL_PRIORITIES:
        raise ValueError(f"COLLECTOR_JOURNAL_PRIORITY must be one of {sorted(JOURNAL_PRIORITIES)}")
    return Config(
        database_url=env("DATABASE_URL") or "sqlite:///data/telemetry.db",
        interval_seconds=int(env("COLLECTOR_INTERVAL_SECONDS") or 60),
        host=(env("COLLECTOR_HOST_ID") or socket.gethostname()).strip().lower(),
        services=tuple(s.strip() for s in (env("COLLECTOR_SERVICES") or "").split(",") if s.strip()),
        journal_priority=priority,
        state_dir=ROOT / (env("COLLECTOR_STATE_DIR") or "data"),  # an absolute path replaces ROOT
    )
