"""service_logs: event counts per service/level and ERROR/CRITICAL spike detection."""
import pandas as pd

ERROR_LEVELS = ["ERROR", "CRITICAL"]
LEVEL_ORDER = ["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]


def load_logs(db, start: str, end: str) -> pd.DataFrame:
    df = db.query_df("SELECT logged_at, host, service, level FROM service_logs "
                     "WHERE logged_at >= ? AND logged_at < ?", (start, end))
    df["logged_at"] = pd.to_datetime(df["logged_at"])
    return df


def count_events(df: pd.DataFrame) -> pd.DataFrame:
    """One row per host/service, one column per level (all five, zero-filled)."""
    counts = df.groupby(["host", "service", "level"]).size().unstack(fill_value=0)
    return counts.reindex(columns=LEVEL_ORDER, fill_value=0)


def detect_error_spikes(df: pd.DataFrame, window_start: pd.Timestamp, window: pd.Timedelta,
                        baseline_windows: int, z_threshold: float, min_count: int) -> list[dict]:
    """Errors in the window vs. the per-window error counts of the `baseline_windows` windows before it."""
    errors = df[df["level"].isin(ERROR_LEVELS)]
    if errors.empty:
        return []
    bucket = ((errors["logged_at"] - window_start) // window).astype(int).rename("bucket")  # 0 = window, <0 = baseline
    counts = (errors.groupby([errors["host"], errors["service"], bucket]).size()
              .unstack(fill_value=0).reindex(columns=range(-baseline_windows, 1), fill_value=0))
    observed, baseline = counts[0], counts.drop(columns=0)
    mean = baseline.mean(axis=1)
    std = baseline.std(axis=1).fillna(0).clip(lower=1)  # floor 1: a quiet service has std 0, counts are integers
    score = (observed - mean) / std

    found = []
    for (host, service), count in observed[(observed >= min_count) & (score >= z_threshold)].items():
        s = score[(host, service)]
        found.append(dict(host=host, subject=service, method="error_rate", observed=count,
                          expected=mean[(host, service)], score=s, ratio=s / z_threshold,
                          description=f"{count} ERROR/CRITICAL events in window, baseline "
                                      f"{mean[(host, service)]:.2f} per window (score={s:.2f})"))
    return found
