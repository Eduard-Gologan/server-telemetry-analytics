"""Fill the shared database with 26 h of synthetic telemetry for host `demo-srv`, for trying the pipeline.

    python scripts/seed_demo_data.py                 # writes to DATABASE_URL (environment or .env), as the modules do
    python scripts/seed_demo_data.py path/to/file.db # a specific SQLite file instead

The last complete 60-minute window gets a CPU spike (95 %) and an nginx error burst, so
`python -m analytics.main --once` (default settings) flags zscore, iqr and error_rate anomalies.
Rows are timestamped relative to now: run analytics within the same hour.
"""
import os
import random
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from collector.config import load_dotenv  # noqa: E402
from collector.db import Database  # noqa: E402

HOST = "demo-srv"


def main() -> None:
    if len(sys.argv) > 1:
        url = f"sqlite:///{Path(sys.argv[1]).resolve().as_posix()}"
    else:
        load_dotenv()
        url = os.environ.get("DATABASE_URL") or "sqlite:///data/telemetry.db"
    now = datetime.now(timezone.utc).replace(tzinfo=None, second=0, microsecond=0)
    window_start = now.replace(minute=0) - timedelta(hours=1)  # the window analytics will analyse
    fmt = lambda t: t.strftime("%Y-%m-%d %H:%M:%S")
    rng = random.Random(42)

    metrics, logs = [], []
    for m in range(26 * 60):  # one sample per minute: 24 h baseline + the window + the current hour
        t = now - timedelta(minutes=m)
        in_window = window_start <= t < window_start + timedelta(hours=1)
        cpu = 95.0 if t == window_start + timedelta(minutes=30) else rng.gauss(20, 3)
        mem = rng.gauss(40, 0.5) if in_window else rng.gauss(40, 2)  # calm in the window: only the CPU spike stands out
        metrics += [(fmt(t), HOST, "cpu_percent", cpu, "percent"),
                    (fmt(t), HOST, "mem_percent", mem, "percent")]
    for h in range(1, 25):  # baseline: one nginx error per hour
        logs.append((fmt(window_start - timedelta(hours=h) + timedelta(minutes=5)), HOST, "nginx", "ERROR",
                     "upstream timed out"))
    for i in range(15):  # burst inside the window: 12 ERROR + 3 CRITICAL
        logs.append((fmt(window_start + timedelta(minutes=2 * i)), HOST, "nginx",
                     "CRITICAL" if i % 5 == 0 else "ERROR", "upstream timed out"))

    database = Database(url)
    try:
        database.init_schema()
        p = database.ph
        cur = database.conn.cursor()
        cur.executemany("INSERT INTO system_metrics (collected_at, host, metric_name, metric_value, unit) "
                        f"VALUES ({p}, {p}, {p}, {p}, {p}) ON CONFLICT DO NOTHING", metrics)
        cur.executemany("INSERT INTO service_logs (logged_at, host, service, level, message) "
                        f"VALUES ({p}, {p}, {p}, {p}, {p})", logs)
        database.conn.commit()
    finally:
        database.close()
    target = "PostgreSQL" if database.is_pg else url.removeprefix("sqlite:///")  # never print a URL: may hold a password
    print(f"{target}: {len(metrics)} metric rows, {len(logs)} log rows for {HOST}; "
          f"anomalies planted in window {fmt(window_start)} UTC")


if __name__ == "__main__":
    main()
