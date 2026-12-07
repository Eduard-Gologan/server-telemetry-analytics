"""Analytics entry point.

    python -m analytics.main --once                   # analyse the last complete window, print stats, exit
    python -m analytics.main --window-hours 6 --once  # same, with a 6-hour window
    python -m analytics.main                          # loop: analyse each window right after it closes
"""
import argparse
import dataclasses
import logging
import time

from . import config, db, pipeline

log = logging.getLogger("analytics")
GRACE_SECONDS = 30  # let the collector write the window's last samples before analysing it


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Detect anomalies in the shared telemetry database.")
    parser.add_argument("--once", action="store_true", help="analyse one window, print statistics and exit")
    parser.add_argument("--window-hours", type=float, help="window size in hours (default: ANALYTICS_WINDOW_MINUTES)")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    cfg = config.load_config()
    if args.window_hours is not None:
        if args.window_hours * 60 < 1:
            parser.error("--window-hours must be at least 1 minute")
        cfg = dataclasses.replace(cfg, window_minutes=round(args.window_hours * 60))

    database = db.Database(cfg.database_url)
    try:
        database.init_schema()
        while True:
            try:
                result = pipeline.run(database, cfg)
                log.info("window %s - %s: %d anomalies found, %d new", result["window_start"],
                         result["window_end"], len(result["anomalies"]), result["inserted"])
                if args.once:
                    print("\nMetric statistics\n", result["metric_stats"].to_string(float_format="{:,.2f}".format), sep="")
                    print("\nLog events\n", result["log_counts"].to_string(), sep="")
                    return 0
            except Exception:
                if args.once:
                    raise
                log.exception("analysis failed; retrying at the next window")
            size = cfg.window_minutes * 60
            time.sleep(size - time.time() % size + GRACE_SECONDS)
    except KeyboardInterrupt:
        return 0
    finally:
        database.close()


if __name__ == "__main__":
    raise SystemExit(main())
