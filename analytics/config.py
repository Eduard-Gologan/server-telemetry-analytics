"""Analytics settings from environment variables and an optional `.env` at the repo root."""
import os
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def load_dotenv(path: Path = ROOT / ".env") -> None:
    """Minimal KEY=VALUE loader; variables already in the environment win."""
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
    zscore_threshold: float
    window_minutes: int
    baseline_hours: float
    iqr_k: float
    error_min_count: int


def load_config() -> Config:
    load_dotenv()
    env = os.environ.get
    cfg = Config(
        database_url=env("DATABASE_URL") or "sqlite:///data/telemetry.db",
        zscore_threshold=float(env("ANALYTICS_ZSCORE_THRESHOLD") or 3.0),
        window_minutes=int(env("ANALYTICS_WINDOW_MINUTES") or 60),
        baseline_hours=float(env("ANALYTICS_BASELINE_HOURS") or 24),
        iqr_k=float(env("ANALYTICS_IQR_K") or 1.5),
        error_min_count=int(env("ANALYTICS_ERROR_MIN_COUNT") or 5),
    )
    for name in ("zscore_threshold", "window_minutes", "baseline_hours", "iqr_k", "error_min_count"):
        if getattr(cfg, name) <= 0:
            raise ValueError(f"ANALYTICS_{name.upper()} must be > 0")
    return cfg
