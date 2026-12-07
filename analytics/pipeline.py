"""End-to-end analysis of one window: load, summarise, detect, write anomalies idempotently."""
from datetime import datetime, timezone

import pandas as pd

from . import logs_analysis, metrics_analysis
from .config import Config

TIME_FORMAT = "%Y-%m-%d %H:%M:%S"


def align_window(now: datetime, minutes: int) -> tuple[pd.Timestamp, pd.Timestamp]:
    """Last complete window, aligned to the epoch, so re-runs in the same period get the same window_start."""
    size = minutes * 60
    end = int(now.timestamp()) // size * size
    to_ts = lambda epoch: pd.Timestamp(datetime.fromtimestamp(epoch, timezone.utc).replace(tzinfo=None))
    return to_ts(end - size), to_ts(end)


def severity(ratio: float) -> str:
    """ratio = how far past the detection threshold (1.0 = exactly at it)."""
    return "LOW" if ratio < 1.5 else "MEDIUM" if ratio < 2 else "HIGH" if ratio < 3 else "CRITICAL"


def run(db, cfg: Config, now: datetime | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    window_start, window_end = align_window(now, cfg.window_minutes)
    window = pd.Timedelta(minutes=cfg.window_minutes)
    baseline_windows = max(1, int(cfg.baseline_hours * 60 // cfg.window_minutes))
    load_from = (window_start - baseline_windows * window).strftime(TIME_FORMAT)
    start, end = window_start.strftime(TIME_FORMAT), window_end.strftime(TIME_FORMAT)

    metrics = metrics_analysis.load_metrics(db, load_from, end)
    logs = logs_analysis.load_logs(db, load_from, end)
    found = [("metric", a) for a in metrics_analysis.detect_anomalies(
        metrics, window_start, cfg.zscore_threshold, cfg.iqr_k)]
    found += [("log", a) for a in logs_analysis.detect_error_spikes(
        logs, window_start, window, baseline_windows, cfg.zscore_threshold, cfg.error_min_count)]

    detected_at = now.strftime(TIME_FORMAT)
    rows = [dict(detected_at=detected_at, window_start=start, window_end=end, host=a["host"], source=source,
                 subject=a["subject"], observed_value=float(a["observed"]), expected_value=float(a["expected"]),
                 score=float(a["score"]), severity=severity(a["ratio"]), method=a["method"],
                 description=a["description"])
            for source, a in found]
    return {
        "window_start": start,
        "window_end": end,
        "metric_stats": metrics_analysis.summarize(metrics[metrics["collected_at"] >= window_start]),
        "log_counts": logs_analysis.count_events(logs[logs["logged_at"] >= window_start]),
        "anomalies": rows,
        "inserted": db.insert_anomalies(rows),
    }
