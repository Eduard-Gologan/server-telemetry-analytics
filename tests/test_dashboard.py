"""Dashboard tests on a temporary SQLite file built from schema.sql.

Checks the three pages and their filters, and that nothing the dashboard does can change the telemetry tables.
"""
import hashlib
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "dashboard"))  # the Django project lives in dashboard/

TMP = tempfile.TemporaryDirectory()
DB_FILE = Path(TMP.name) / "telemetry.db"

METRICS = [(f"2020-01-01 09:{m:02d}:00", "srv1", "cpu_percent", 10.0 + m, "percent") for m in range(10)] + [
    ("2020-01-01 09:09:00", "srv1", "mem_percent", 41.5, "percent"),
    ("2020-01-01 09:05:00", "srv2", "cpu_percent", 77.0, "percent"),
]
LOGS = [
    ("2020-01-01 09:00:00", "srv1", "nginx", "INFO", "nginx: active"),
    ("2020-01-01 09:08:00", "srv1", "nginx", "ERROR", "upstream timed out"),
    ("2020-01-01 09:03:00", "srv1", "ssh", "WARNING", "failed password for invalid user"),
    ("2020-01-01 09:04:00", "srv2", "cron", "CRITICAL", "cron: failed"),
]
ANOMALIES = [  # detected_at, window_start, window_end, host, source, subject, observed, expected, score, severity, method
    ("2020-01-01 10:01:00", "2020-01-01 09:00:00", "2020-01-01 10:00:00", "srv1", "metric", "cpu_percent",
     19.0, 10.0, 3.2, "LOW", "zscore"),
    ("2020-01-01 10:01:00", "2020-01-01 08:00:00", "2020-01-01 09:00:00", "srv1", "log", "nginx",
     15.0, 1.0, 14.0, "CRITICAL", "error_rate"),
    ("2020-01-01 10:01:00", "2020-01-01 09:00:00", "2020-01-01 10:00:00", "srv1", "metric", "mem_percent",
     41.5, 40.0, 2.0, "HIGH", "iqr"),
]


def setUpModule():
    with sqlite3.connect(DB_FILE) as conn:
        conn.executescript((ROOT / "schema.sql").read_text(encoding="utf-8"))
        conn.executemany("INSERT INTO system_metrics (collected_at, host, metric_name, metric_value, unit) "
                         "VALUES (?, ?, ?, ?, ?)", METRICS)
        conn.executemany("INSERT INTO service_logs (logged_at, host, service, level, message) "
                         "VALUES (?, ?, ?, ?, ?)", LOGS)
        conn.executemany("INSERT INTO anomalies (detected_at, window_start, window_end, host, source, subject, "
                         "observed_value, expected_value, score, severity, method) "
                         "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", ANOMALIES)
    conn.close()
    os.environ["DATABASE_URL"] = f"sqlite:///{DB_FILE.as_posix()}"
    os.environ["DJANGO_SETTINGS_MODULE"] = "dashboard.settings"
    import django
    from django.test.utils import setup_test_environment

    django.setup()
    setup_test_environment()


def tearDownModule():
    from django.db import connections

    connections.close_all()  # Windows cannot delete an open file
    TMP.cleanup()


def file_digest() -> str:
    return hashlib.sha256(DB_FILE.read_bytes()).hexdigest()


class PageTests(unittest.TestCase):
    def setUp(self):
        from django.test import Client

        self.client = Client()

    def get(self, url, **params):
        response = self.client.get(url, params)
        self.assertEqual(response.status_code, 200)
        return response.content.decode()

    def test_overview_shows_hosts_latest_metrics_services_and_chart(self):
        html = self.get("/")
        self.assertIn("nessun dato recente", html)          # data from 2020: host is stale
        self.assertIn("19.00", html)                        # latest srv1 cpu_percent
        self.assertNotIn("<td class=\"num\">10.00</td>", html)  # older samples are not "latest"
        self.assertIn("upstream timed out", html)           # newest nginx event wins over the INFO one
        self.assertNotIn("nginx: active", html)
        self.assertIn("<polyline", html)                    # srv1 cpu_percent has 10 points
        self.assertEqual(html.count('class="hit"'), 10)

    def test_overview_filters_by_host_and_metric(self):
        html = self.get("/", host="srv2", metric="cpu_percent")
        self.assertIn("77.00", html)
        self.assertNotIn("41.50", html)
        self.assertNotIn("upstream timed out", html)        # services filtered by host too
        self.assertIn("Dati insufficienti", html)           # srv2 has a single sample
        self.assertEqual(self.get("/", hours="nonsense").count('class="hit"'), 10)

    def test_anomalies_sorted_by_severity_then_window(self):
        html = self.get("/anomalies/")
        self.assertLess(html.index(">CRITICAL</span>"), html.index(">HIGH</span>"))
        self.assertLess(html.index(">HIGH</span>"), html.index(">LOW</span>"))

    def test_anomalies_filters(self):
        html = self.get("/anomalies/", method="iqr")
        self.assertIn("mem_percent", html)
        self.assertNotIn("error_rate</td>", html)
        html = self.get("/anomalies/", severity="CRITICAL")
        self.assertIn("nginx", html)
        self.assertNotIn(">LOW</span>", html)

    def test_logs_filters_by_service_and_level(self):
        html = self.get("/logs/", level="ERROR")
        self.assertIn("upstream timed out", html)
        self.assertNotIn("cron: failed", html)
        html = self.get("/logs/", service="ssh")
        self.assertIn("failed password", html)
        self.assertNotIn("upstream timed out", html)


class ReadOnlyTests(unittest.TestCase):
    def test_browsing_never_changes_the_database(self):
        from django.test import Client

        before, client = file_digest(), Client()
        for url in ("/", "/?host=srv1&metric=cpu_percent", "/anomalies/?severity=HIGH", "/logs/?level=ERROR"):
            self.assertEqual(client.get(url).status_code, 200)
        for url in ("/", "/anomalies/", "/logs/"):
            self.assertEqual(client.post(url).status_code, 405)
        self.assertEqual(file_digest(), before)

    def test_orm_writes_are_refused(self):
        from django.db import OperationalError
        from telemetry_ui.models import Anomaly, ServiceLog, SystemMetric

        before = file_digest()
        with self.assertRaises(PermissionError):
            SystemMetric.objects.first().save()
        with self.assertRaises(PermissionError):
            Anomaly.objects.first().delete()
        # bulk paths skip save(): the read-only connection stops them
        with self.assertRaises(OperationalError):
            ServiceLog.objects.update(level="DEBUG")
        with self.assertRaises(OperationalError):
            Anomaly.objects.all().delete()
        self.assertEqual(file_digest(), before)
        self.assertEqual(ServiceLog.objects.filter(level="DEBUG").count(), 0)

    def test_models_unmanaged_and_migrations_blocked(self):
        from django.apps import apps
        from telemetry_ui.routers import ReadOnlyRouter

        for model in apps.get_app_config("telemetry_ui").get_models():
            self.assertFalse(model._meta.managed)
        self.assertFalse(ReadOnlyRouter().allow_migrate("default", "telemetry_ui"))


class ApiTests(unittest.TestCase):
    """JSON API (telemetry_ui/api.py): same fixture as the pages, timestamps always in UTC."""

    def setUp(self):
        from django.test import Client

        self.client = Client()

    def json(self, url, status=200, **params):
        response = self.client.get(url, params)
        self.assertEqual(response.status_code, status, response.content)
        self.assertEqual(response["Content-Type"], "application/json")
        return response.json()

    def test_root_lists_the_endpoints(self):
        self.assertEqual(sorted(self.json("/api/")), ["anomalies", "hosts", "logs", "metrics"])

    def test_hosts_with_last_seen_in_utc(self):
        hosts = self.json("/api/hosts/")
        self.assertEqual([(h["host"], h["last_seen"], h["online"]) for h in hosts],
                         [("srv1", "2020-01-01T09:09:00Z", False), ("srv2", "2020-01-01T09:05:00Z", False)])

    def test_metrics_cursor_pagination_walks_every_row_once(self):
        seen, url, params = [], "/api/metrics/", {"limit": 5}
        while url:
            page = self.json(url, **params)
            self.assertLessEqual(len(page["results"]), 5)
            seen += [r["id"] for r in page["results"]]
            url, params = page["next"], {}
        self.assertEqual(len(seen), len(METRICS))
        self.assertEqual(len(set(seen)), len(METRICS))

    def test_metrics_filters_newest_first(self):
        rows = self.json("/api/metrics/", host="srv1", metric="cpu_percent",
                         since="2020-01-01T09:05:00Z", until="2020-01-01 09:08:00")["results"]
        self.assertEqual([r["collected_at"] for r in rows],
                         ["2020-01-01T09:07:00Z", "2020-01-01T09:06:00Z", "2020-01-01T09:05:00Z"])

    def test_latest_per_host_and_metric(self):
        rows = self.json("/api/metrics/latest/", host="srv1")
        self.assertEqual([(r["metric_name"], r["metric_value"]) for r in rows],
                         [("cpu_percent", 19.0), ("mem_percent", 41.5)])

    def test_series_for_charts(self):
        data = self.json("/api/metrics/series/", host="srv1", metric="cpu_percent", hours=48)
        self.assertEqual((data["unit"], len(data["points"])), ("percent", 10))
        self.assertEqual(data["points"][0], ["2020-01-01T09:00:00Z", 10.0])
        self.assertEqual(self.json("/api/metrics/series/", host="nope", metric="cpu_percent")["points"], [])
        self.json("/api/metrics/series/", 400, host="srv1")

    def test_logs_and_anomalies_filters(self):
        logs = self.json("/api/logs/", level="ERROR")["results"]
        self.assertEqual([(r["service"], r["message"]) for r in logs], [("nginx", "upstream timed out")])
        anomalies = self.json("/api/anomalies/", severity="CRITICAL")["results"]
        self.assertEqual([(a["subject"], a["method"]) for a in anomalies], [("nginx", "error_rate")])
        newest_window_first = [a["window_start"] for a in self.json("/api/anomalies/")["results"]]
        self.assertEqual(newest_window_first, sorted(newest_window_first, reverse=True))

    def test_bad_parameters_are_400_not_500(self):
        self.json("/api/logs/", 400, level="LOUD")
        self.json("/api/anomalies/", 400, severity="HUGE")
        self.json("/api/metrics/", 400, since="yesterday")
        self.json("/api/metrics/series/", 400, host="srv1", metric="cpu_percent", hours="many")

    def test_api_is_read_only(self):
        before = file_digest()
        for url in ("/api/metrics/", "/api/logs/", "/api/anomalies/", "/api/hosts/"):
            self.assertEqual(self.client.post(url, {"host": "x"}).status_code, 405)
        first_id = self.json("/api/metrics/")["results"][0]["id"]
        self.assertEqual(self.client.put(f"/api/metrics/{first_id}/", {}).status_code, 405)
        self.assertEqual(self.client.delete(f"/api/metrics/{first_id}/").status_code, 405)
        self.assertEqual(file_digest(), before)


class SettingsTests(unittest.TestCase):
    def test_database_urls(self):
        from dashboard.settings import database_settings

        self.assertTrue(database_settings("sqlite:///data/t.db")["NAME"].endswith("/data/t.db?mode=ro"))
        pg = database_settings("postgresql://reader:p%40ss@db.local:5433/telemetry")
        self.assertEqual((pg["USER"], pg["PASSWORD"], pg["HOST"], pg["PORT"], pg["NAME"]),
                         ("reader", "p@ss", "db.local", 5433, "telemetry"))
        self.assertIn("default_transaction_read_only=on", pg["OPTIONS"]["options"])
        with self.assertRaises(ValueError) as ctx:
            database_settings("mysql://user:s3cret@host/db")
        self.assertNotIn("s3cret", str(ctx.exception))

    def test_chart_needs_two_points_and_thins_long_series(self):
        from datetime import datetime, timedelta

        from telemetry_ui.views import MAX_POINTS, build_chart

        t = datetime(2020, 1, 1)
        self.assertIsNone(build_chart([(t, 1.0)], "percent"))
        chart = build_chart([(t + timedelta(minutes=i), float(i)) for i in range(5000)], "count")
        self.assertLessEqual(len(chart["points"]), MAX_POINTS + 1)
        self.assertEqual(chart["points"][-1]["v"], 4999.0)  # the newest sample is always kept


if __name__ == "__main__":
    unittest.main()
