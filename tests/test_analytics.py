"""Analytics unit tests on synthetic data in an in-memory SQLite database.

Scenario (window 09:00–10:00 UTC, 24 h baseline before it), host "srv1":
- cpu_percent   noisy around 20 in the baseline, one spike to 95 in the window -> zscore + iqr anomalies
- mem_percent   noisy around 40, window exactly at the mean                    -> nothing
- disk_percent  constant 50 (std = IQR = 0)                                     -> skipped, no crash
- swap_percent  only 5 baseline samples                                         -> skipped
- nginx         1 ERROR per baseline hour, 12 ERROR + 3 CRITICAL in the window   -> error_rate anomaly
- ssh           2 ERROR in the window (below ANALYTICS_ERROR_MIN_COUNT)          -> nothing
"""
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

import numpy as np
import pandas as pd

from analytics import config, db, logs_analysis, main, metrics_analysis, pipeline

NOW = datetime(2026, 12, 7, 10, 15, tzinfo=timezone.utc)
WINDOW_START = datetime(2026, 12, 7, 9, 0)
CFG = config.Config("sqlite:///:memory:", zscore_threshold=3.0, window_minutes=60, baseline_hours=24,
                    iqr_k=1.5, error_min_count=5)


def ts(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def seed(database: db.Database) -> None:
    rng = np.random.default_rng(42)
    baseline_times = [WINDOW_START - timedelta(minutes=10 * i) for i in range(1, 145)]  # 24 h, every 10 min
    window_times = [WINDOW_START + timedelta(minutes=10 * i) for i in range(6)]
    metrics = []
    for t in baseline_times:
        metrics += [(ts(t), "srv1", "cpu_percent", 20 + rng.normal(0, 2), "percent"),
                    (ts(t), "srv1", "mem_percent", 40 + rng.normal(0, 1), "percent"),
                    (ts(t), "srv1", "disk_percent", 50.0, "percent")]
    for i, t in enumerate(window_times):
        metrics += [(ts(t), "srv1", "cpu_percent", 95.0 if i == 3 else 20.0, "percent"),
                    (ts(t), "srv1", "mem_percent", 40.0, "percent"),
                    (ts(t), "srv1", "disk_percent", 50.0, "percent"),
                    (ts(t), "srv1", "swap_percent", 99.0, "percent")]
    metrics += [(ts(t), "srv1", "swap_percent", 1.0, "percent") for t in baseline_times[:5]]

    logs = [(ts(WINDOW_START - timedelta(hours=h, minutes=-30)), "srv1", "nginx", "ERROR", "upstream timed out")
            for h in range(1, 25)]
    logs += [(ts(WINDOW_START + timedelta(minutes=i)), "srv1", "nginx", "ERROR" if i < 12 else "CRITICAL", "502")
             for i in range(15)]
    logs += [(ts(WINDOW_START + timedelta(minutes=5 + i)), "srv1", "ssh", "ERROR", "auth failure") for i in range(2)]
    logs += [(ts(WINDOW_START + timedelta(minutes=7)), "srv1", "cron", "INFO", "job ran"),
             (ts(WINDOW_START + timedelta(minutes=8)), "srv1", "cron", "WARNING", "job slow"),
             (ts(WINDOW_START + timedelta(hours=1, minutes=5)), "srv1", "nginx", "ERROR", "after window, ignored")]

    p = database.ph  # "?" on SQLite, "%s" on PostgreSQL: test_postgres.py reuses this scenario
    cur = database.conn.cursor()
    cur.executemany("INSERT INTO system_metrics (collected_at, host, metric_name, metric_value, unit) "
                    f"VALUES ({p}, {p}, {p}, {p}, {p})", metrics)
    cur.executemany("INSERT INTO service_logs (logged_at, host, service, level, message) "
                    f"VALUES ({p}, {p}, {p}, {p}, {p})", logs)
    database.conn.commit()


class DbTestCase(unittest.TestCase):
    def setUp(self):
        self.db = db.Database("sqlite:///:memory:")
        self.db.init_schema()
        self.addCleanup(self.db.close)

    def anomaly_count(self):
        return self.db.conn.execute("SELECT COUNT(*) FROM anomalies").fetchone()[0]


class HelperTests(unittest.TestCase):
    def test_align_window_uses_last_complete_window(self):
        self.assertEqual(pipeline.align_window(NOW, 60),
                         (pd.Timestamp("2026-12-07 09:00:00"), pd.Timestamp("2026-12-07 10:00:00")))
        self.assertEqual(pipeline.align_window(datetime(2026, 12, 7, 10, 15, tzinfo=timezone.utc), 15)[0],
                         pd.Timestamp("2026-12-07 10:00:00"))

    def test_severity_bands(self):
        self.assertEqual([pipeline.severity(r) for r in (1.0, 1.49, 1.5, 1.99, 2.0, 2.99, 3.0, 40)],
                         ["LOW", "LOW", "MEDIUM", "MEDIUM", "HIGH", "HIGH", "CRITICAL", "CRITICAL"])


class MetricsAnalysisTests(DbTestCase):
    def test_summarize_mean_min_max_p95(self):
        df = pd.DataFrame({"host": "h", "metric_name": "cpu_percent", "metric_value": np.arange(1.0, 21.0)})
        row = metrics_analysis.summarize(df).loc[("h", "cpu_percent")]
        self.assertEqual((row["mean"], row["min"], row["max"], row["count"]), (10.5, 1.0, 20.0, 20))
        self.assertAlmostEqual(row["p95"], 19.05)

    def test_detects_only_the_cpu_spike(self):
        seed(self.db)
        df = metrics_analysis.load_metrics(self.db, "2026-12-06 09:00:00", "2026-12-07 10:00:00")
        found = metrics_analysis.detect_anomalies(df, pd.Timestamp(WINDOW_START), 3.0, 1.5)
        self.assertEqual(sorted((a["subject"], a["method"]) for a in found),
                         [("cpu_percent", "iqr"), ("cpu_percent", "zscore")])
        for a in found:
            self.assertEqual(a["observed"], 95.0)
            self.assertAlmostEqual(a["expected"], 20, delta=1)
            self.assertGreater(a["score"], 10)


class LogsAnalysisTests(DbTestCase):
    def setUp(self):
        super().setUp()
        seed(self.db)
        self.df = logs_analysis.load_logs(self.db, "2026-12-06 09:00:00", "2026-12-07 10:00:00")

    def test_count_events_per_service_and_level(self):
        counts = logs_analysis.count_events(self.df[self.df["logged_at"] >= WINDOW_START])
        self.assertEqual(list(counts.columns), logs_analysis.LEVEL_ORDER)
        self.assertEqual(counts.loc[("srv1", "nginx")].tolist(), [0, 0, 0, 12, 3])
        self.assertEqual(counts.loc[("srv1", "cron")].tolist(), [0, 1, 1, 0, 0])

    def test_error_spike_only_for_nginx(self):
        found = logs_analysis.detect_error_spikes(self.df, pd.Timestamp(WINDOW_START), pd.Timedelta(hours=1),
                                                  baseline_windows=24, z_threshold=3.0, min_count=5)
        self.assertEqual([(a["subject"], a["observed"], a["expected"]) for a in found], [("nginx", 15, 1.0)])
        self.assertAlmostEqual(found[0]["score"], 14.0)  # (15 - 1) / max(std 0, 1)


class PipelineTests(DbTestCase):
    def test_end_to_end_writes_anomalies(self):
        seed(self.db)
        result = pipeline.run(self.db, CFG, now=NOW)
        self.assertEqual((result["window_start"], result["window_end"]), ("2026-12-07 09:00:00", "2026-12-07 10:00:00"))
        self.assertEqual(result["inserted"], 3)
        rows = self.db.conn.execute("SELECT source, subject, method, severity, window_start FROM anomalies "
                                    "ORDER BY source, method").fetchall()
        self.assertEqual(rows, [("log", "nginx", "error_rate", "CRITICAL", "2026-12-07 09:00:00"),
                                ("metric", "cpu_percent", "iqr", "CRITICAL", "2026-12-07 09:00:00"),
                                ("metric", "cpu_percent", "zscore", "CRITICAL", "2026-12-07 09:00:00")])
        self.assertEqual(result["metric_stats"].loc[("srv1", "cpu_percent"), "max"], 95.0)

    def test_rerunning_creates_no_duplicates(self):
        seed(self.db)
        first = pipeline.run(self.db, CFG, now=NOW)
        second = pipeline.run(self.db, CFG, now=NOW)
        later_same_hour = pipeline.run(self.db, CFG, now=NOW + timedelta(minutes=30))
        self.assertEqual((first["inserted"], second["inserted"], later_same_hour["inserted"]), (3, 0, 0))
        self.assertEqual(len(second["anomalies"]), 3)  # still detected, just not stored twice
        self.assertEqual(self.anomaly_count(), 3)

    def test_empty_database(self):
        result = pipeline.run(self.db, CFG, now=NOW)
        self.assertEqual((result["anomalies"], result["inserted"]), ([], 0))
        self.assertTrue(result["metric_stats"].empty and result["log_counts"].empty)


class ConfigAndCliTests(unittest.TestCase):
    def test_env_parsing_and_validation(self):
        env = {"ANALYTICS_ZSCORE_THRESHOLD": "2.5", "ANALYTICS_WINDOW_MINUTES": "15"}
        with mock.patch.dict("os.environ", env, clear=True), mock.patch.object(config, "load_dotenv"):
            cfg = config.load_config()
        self.assertEqual((cfg.zscore_threshold, cfg.window_minutes, cfg.baseline_hours, cfg.iqr_k), (2.5, 15, 24, 1.5))
        with mock.patch.dict("os.environ", {"ANALYTICS_ZSCORE_THRESHOLD": "0"}, clear=True), \
                mock.patch.object(config, "load_dotenv"), self.assertRaises(ValueError):
            config.load_config()

    def test_cli_once_with_window_hours(self):
        with mock.patch.dict("os.environ", {"DATABASE_URL": "sqlite:///:memory:"}, clear=True), \
                mock.patch.object(config, "load_dotenv"), \
                mock.patch.object(main.pipeline, "run", wraps=main.pipeline.run) as run, \
                mock.patch("builtins.print"):
            self.assertEqual(main.main(["--once", "--window-hours", "6"]), 0)
        self.assertEqual(run.call_args.args[1].window_minutes, 360)
        with mock.patch("sys.stderr"), self.assertRaises(SystemExit):
            main.main(["--once", "--window-hours", "0"])

    def test_rejects_unknown_url_without_echoing_it(self):
        with self.assertRaises(ValueError) as ctx:
            db.Database("mysql://user:s3cret@host/db")
        self.assertNotIn("s3cret", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
