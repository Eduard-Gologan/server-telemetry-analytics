"""Fill a SQLite database with 26 h of synthetic telemetry for host `demo-srv`, for trying the pipeline locally.

    python scripts/seed_demo_data.py                 # writes data/telemetry.db (repo root)
    python scripts/seed_demo_data.py path/to/file.db

The last complete 60-minute window gets a CPU spike (95 %) and an nginx error burst, so
`python -m analytics.main --once` (default settings) flags zscore, iqr and error_rate anomalies.
Rows are timestamped relative to now: run analytics within the same hour.
"""
import random
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HOST = "demo-srv"


def main() -> None:
    db_file = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "data" / "telemetry.db"
    db_file.parent.mkdir(parents=True, exist_ok=True)
    now = datetime.now(timezone.utc).replace(tzinfo=None, second=0, microsecond=0)
    window_start = now.replace(minute=0) - timedelta(hours=1)  # the window analytics will analyse
    fmt = lambda t: t.strftime("%Y-%m-%d %H:%M:%S")
    rng = random.Random(42)

    metrics, logs = [], []
    for m in range(26 * 60):  # one sample per minute: 24 h baseline + the window + the current hour
        t = now - timedelta(minutes=m)
        cpu = 95.0 if t == window_start + timedelta(minutes=30) else rng.gauss(20, 3)
        metrics += [(fmt(t), HOST, "cpu_percent", cpu, "percent"),
                    (fmt(t), HOST, "mem_percent", rng.gauss(40, 2), "percent")]
    for h in range(1, 25):  # baseline: one nginx error per hour
        logs.append((fmt(window_start - timedelta(hours=h) + timedelta(minutes=5)), HOST, "nginx", "ERROR",
                     "upstream timed out"))
    for i in range(15):  # burst inside the window: 12 ERROR + 3 CRITICAL
        logs.append((fmt(window_start + timedelta(minutes=2 * i)), HOST, "nginx",
                     "CRITICAL" if i % 5 == 0 else "ERROR", "upstream timed out"))

    conn = sqlite3.connect(db_file)
    try:
        conn.executescript((ROOT / "schema.sql").read_text(encoding="utf-8"))
        conn.executemany("INSERT OR IGNORE INTO system_metrics (collected_at, host, metric_name, metric_value, unit) "
                         "VALUES (?, ?, ?, ?, ?)", metrics)
        conn.executemany("INSERT INTO service_logs (logged_at, host, service, level, message) "
                         "VALUES (?, ?, ?, ?, ?)", logs)
        conn.commit()
    finally:
        conn.close()
    print(f"{db_file}: {len(metrics)} metric rows, {len(logs)} log rows for {HOST}; "
          f"anomalies planted in window {fmt(window_start)} UTC")


if __name__ == "__main__":
    main()
