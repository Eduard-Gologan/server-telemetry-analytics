"""system_metrics: aggregate statistics and anomaly detection (z-score, IQR) against a baseline period."""
import pandas as pd

KEYS = ["host", "metric_name"]
MIN_BASELINE_SAMPLES = 10  # fewer points give a meaningless mean/std


def load_metrics(db, start: str, end: str) -> pd.DataFrame:
    df = db.query_df("SELECT collected_at, host, metric_name, metric_value FROM system_metrics "
                     "WHERE collected_at >= ? AND collected_at < ?", (start, end))
    df["collected_at"] = pd.to_datetime(df["collected_at"])
    df["metric_value"] = df["metric_value"].astype(float)
    return df


def summarize(df: pd.DataFrame) -> pd.DataFrame:
    """mean / min / max / p95 / count per host and metric."""
    g = df.groupby(KEYS)["metric_value"]
    return pd.DataFrame({"mean": g.mean(), "min": g.min(), "max": g.max(), "p95": g.quantile(0.95), "count": g.size()})


def _baseline_stats(baseline: pd.DataFrame) -> pd.DataFrame:
    g = baseline.groupby(KEYS)["metric_value"]
    stats = pd.DataFrame({"mean": g.mean(), "std": g.std(), "median": g.median(),
                          "q1": g.quantile(0.25), "q3": g.quantile(0.75), "n": g.size()})
    return stats[stats["n"] >= MIN_BASELINE_SAMPLES]


def _most_extreme(df: pd.DataFrame, column: str) -> pd.DataFrame:
    """The single row per host/metric with the largest |column| (one anomaly per window and method)."""
    return df.loc[df[column].abs().groupby([df["host"], df["metric_name"]]).idxmax()]


def detect_anomalies(df: pd.DataFrame, window_start: pd.Timestamp, z_threshold: float, iqr_k: float) -> list[dict]:
    """Compare window rows (>= window_start) with baseline rows (< window_start), per host and metric."""
    baseline, window = df[df["collected_at"] < window_start], df[df["collected_at"] >= window_start]
    merged = window.join(_baseline_stats(baseline), on=KEYS, how="inner")
    found = []

    z = merged[merged["std"] > 0].assign(score=lambda d: (d["metric_value"] - d["mean"]) / d["std"])
    for row in _most_extreme(z, "score").itertuples():
        if abs(row.score) >= z_threshold:
            found.append(dict(host=row.host, subject=row.metric_name, method="zscore", observed=row.metric_value,
                              expected=row.mean, score=row.score, ratio=abs(row.score) / z_threshold,
                              description=f"{row.metric_name}={row.metric_value:.2f}, baseline mean "
                                          f"{row.mean:.2f} ± {row.std:.2f} (z={row.score:.2f})"))

    iqr = merged.assign(iqr=merged["q3"] - merged["q1"])
    iqr = iqr[iqr["iqr"] > 0]
    low, high = iqr["q1"] - iqr_k * iqr["iqr"], iqr["q3"] + iqr_k * iqr["iqr"]
    beyond = (low - iqr["metric_value"]).clip(lower=0) + (iqr["metric_value"] - high).clip(lower=0)  # one is 0
    iqr = iqr.assign(score=beyond / iqr["iqr"])
    for row in _most_extreme(iqr, "score").itertuples():
        if row.score > 0:
            found.append(dict(host=row.host, subject=row.metric_name, method="iqr", observed=row.metric_value,
                              expected=row.median, score=row.score, ratio=1 + row.score / iqr_k,
                              description=f"{row.metric_name}={row.metric_value:.2f} outside "
                                          f"[{row.q1 - iqr_k * row.iqr:.2f}, {row.q3 + iqr_k * row.iqr:.2f}] "
                                          f"({row.score:.2f} IQR beyond the fence)"))
    return found
