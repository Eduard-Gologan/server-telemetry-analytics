"""Collector entry point.

    python -m collector.main --once          # one cycle, then exit (cron, testing)
    python -m collector.main --interval 30   # loop forever (systemd service)
"""
import argparse
import logging
import time
from datetime import datetime, timezone

from . import config, db, logs, metrics

log = logging.getLogger("collector")


def run_cycle(cfg: config.Config, database: db.Database) -> None:
    now = datetime.now(timezone.utc).strftime(logs.TIME_FORMAT)
    sample = metrics.collect_metrics()

    cursor_file = cfg.state_dir / "journal.cursor"
    cursor = cursor_file.read_text(encoding="utf-8").strip() if cursor_file.is_file() else None
    entries, new_cursor = logs.read_journal(cursor, cfg.journal_priority)
    entries += logs.service_states(cfg.services, now)

    metric_rows, log_rows = database.write(cfg.host, now, sample, entries)
    if new_cursor and new_cursor != cursor:
        # shortcut: saved after the commit, so a crash in between re-inserts that one batch; fine for a home server
        cfg.state_dir.mkdir(parents=True, exist_ok=True)
        cursor_file.write_text(new_cursor, encoding="utf-8")
    log.info("cycle %s: %d metric rows, %d log rows", now, metric_rows, log_rows)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Collect server telemetry into the shared database.")
    parser.add_argument("--once", action="store_true", help="run a single cycle and exit")
    parser.add_argument("--interval", type=int, help="seconds between cycles (default: COLLECTOR_INTERVAL_SECONDS)")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    cfg = config.load_config()
    interval = args.interval or cfg.interval_seconds
    if interval < 5:
        parser.error("interval must be at least 5 seconds")

    database = db.Database(cfg.database_url)
    try:
        database.init_schema()
        if args.once:
            run_cycle(cfg, database)
            return 0
        while True:
            started = time.monotonic()
            try:
                run_cycle(cfg, database)
            except Exception:  # keep the service alive; the next cycle retries
                log.exception("cycle failed")
            time.sleep(max(0.0, interval - (time.monotonic() - started)))
    except KeyboardInterrupt:
        return 0
    finally:
        database.close()


if __name__ == "__main__":
    raise SystemExit(main())
