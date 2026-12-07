"""Integration tests on a real PostgreSQL server: the same scenarios as the SQLite tests, plus the dashboard.

Skipped unless TEST_POSTGRES_URL points to a database whose name ends in `_test`, because the three telemetry
tables are dropped and recreated there:

    createdb -O "$USER" telemetry_test
    TEST_POSTGRES_URL=postgresql:///telemetry_test python -m unittest tests.test_postgres -v

The GitHub Actions workflow (.github/workflows/tests.yml) runs them against a PostgreSQL service container.
"""
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent.parent
PG_URL = os.environ.get("TEST_POSTGRES_URL", "")
SAFE = PG_URL.startswith(("postgresql://", "postgres://")) and urlsplit(PG_URL).path.rstrip("/").endswith("_test")


def reset(database) -> None:
    database.conn.execute("DROP TABLE IF EXISTS system_metrics, service_logs, anomalies")
    database.conn.commit()
    database.init_schema()


@unittest.skipUnless(SAFE, "set TEST_POSTGRES_URL to a PostgreSQL database named *_test")
class CollectorOnPostgres(unittest.TestCase):
    def setUp(self):
        from collector import db

        self.db = db.Database(PG_URL)
        reset(self.db)
        self.addCleanup(self.db.close)

    def count(self, table):
        return self.db.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]

    def test_schema_is_idempotent_and_ids_are_generated(self):
        self.db.init_schema()  # second run: CREATE ... IF NOT EXISTS
        self.db.write("h", "2026-12-07 10:00:00", [("cpu_percent", 1, "percent")], [])
        self.db.write("h", "2026-12-07 10:01:00", [("cpu_percent", 2, "percent")], [])
        ids = [r[0] for r in self.db.conn.execute("SELECT id FROM system_metrics ORDER BY id").fetchall()]
        self.assertEqual(len(set(ids)), 2)

    def test_metric_writes_are_idempotent(self):
        sample = [("cpu_percent", 10, "percent"), ("mem_percent", 20.5, "percent")]
        entry = [("2026-12-07 10:00:00", "ssh", "INFO", "systemd unit ssh is active")]
        self.assertEqual(self.db.write("h", "2026-12-07 10:00:00", sample, entry), (2, 1))
        self.assertEqual(self.db.write("h", "2026-12-07 10:00:00", sample, []), (0, 0))
        self.assertEqual(self.count("system_metrics"), 2)

    def test_bad_level_rolls_back_whole_cycle(self):
        import psycopg

        with self.assertRaises(psycopg.errors.CheckViolation):
            self.db.write("h", "2026-12-07 10:00:00", [("cpu_percent", 1, "percent")],
                          [("2026-12-07 10:00:00", "ssh", "WARN", "x")])
        self.assertEqual(self.count("system_metrics"), 0)


@unittest.skipUnless(SAFE, "set TEST_POSTGRES_URL to a PostgreSQL database named *_test")
class AnalyticsOnPostgres(unittest.TestCase):
    def test_end_to_end_then_rerun_without_duplicates(self):
        from analytics import db, pipeline
        from tests.test_analytics import CFG, NOW, seed

        database = db.Database(PG_URL)
        self.addCleanup(database.close)
        reset(database)
        seed(database)
        first = pipeline.run(database, CFG, now=NOW)
        second = pipeline.run(database, CFG, now=NOW)
        self.assertEqual((first["inserted"], second["inserted"]), (3, 0))
        rows = database.conn.execute("SELECT source, subject, method, severity FROM anomalies "
                                     "ORDER BY source, method").fetchall()
        self.assertEqual(rows, [("log", "nginx", "error_rate", "CRITICAL"),
                                ("metric", "cpu_percent", "iqr", "CRITICAL"),
                                ("metric", "cpu_percent", "zscore", "CRITICAL")])


# Django is already configured for SQLite by test_dashboard.py in this process, so the dashboard checks run in a
# child interpreter with DATABASE_URL pointing at PostgreSQL. It prints one JSON object with the results.
DASHBOARD_PROBE = r"""
import json, sys
import django
from django.db import connection
from django.test import Client
from django.test.utils import setup_test_environment

django.setup()
setup_test_environment()
from telemetry_ui.models import SystemMetric

client, out = Client(), {}
for url in ("/", "/?host=srv1&metric=cpu_percent&hours=48", "/anomalies/?severity=CRITICAL", "/logs/?level=ERROR"):
    out[url] = client.get(url).status_code
out["home_html"] = client.get("/").content.decode()
for url in ("/api/hosts/", "/api/metrics/?limit=5", "/api/metrics/latest/", "/api/logs/?level=ERROR",
            "/api/anomalies/?severity=CRITICAL", "/api/metrics/series/?host=srv1&metric=cpu_percent&hours=48"):
    response = client.get(url)
    out[url] = response.status_code
    out["json " + url] = response.json()
out["tz_aware"] = SystemMetric.objects.first().collected_at.tzinfo is not None
try:
    with connection.cursor() as cur:
        cur.execute("DELETE FROM anomalies")
    out["write"] = "allowed"
except Exception as exc:
    out["write"] = type(exc).__name__
print(json.dumps(out))
"""


@unittest.skipUnless(SAFE, "set TEST_POSTGRES_URL to a PostgreSQL database named *_test")
class DashboardOnPostgres(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from datetime import datetime, timedelta, timezone

        from analytics import db, pipeline
        from tests.test_analytics import CFG, NOW, seed

        database = db.Database(PG_URL)
        try:
            reset(database)
            seed(database)
            pipeline.run(database, CFG, now=NOW)
            recent = (datetime.now(timezone.utc) - timedelta(seconds=30)).strftime("%Y-%m-%d %H:%M:%S")
            database.conn.execute("INSERT INTO system_metrics (collected_at, host, metric_name, metric_value, unit) "
                                  "VALUES (%s, 'live-srv', 'cpu_percent', 5, 'percent')", (recent,))
            database.conn.commit()
        finally:
            database.close()
        env = {**os.environ, "DATABASE_URL": PG_URL, "DJANGO_SETTINGS_MODULE": "dashboard.settings",
               "DASHBOARD_TIME_ZONE": "Europe/Rome"}
        proc = subprocess.run([sys.executable, "-c", DASHBOARD_PROBE], cwd=ROOT / "dashboard", env=env,
                              capture_output=True, text=True, timeout=120)
        if proc.returncode:
            raise AssertionError(proc.stderr)
        cls.result = json.loads(proc.stdout.strip().splitlines()[-1])

    def test_pages_render(self):
        """Regression: `/` returned 500 on PostgreSQL (naive TIMESTAMP minus aware now())."""
        for url in ("/", "/?host=srv1&metric=cpu_percent&hours=48", "/anomalies/?severity=CRITICAL",
                    "/logs/?level=ERROR"):
            self.assertEqual(self.result[url], 200, url)

    def test_api_on_postgres(self):
        for url in ("/api/hosts/", "/api/metrics/?limit=5", "/api/metrics/latest/", "/api/logs/?level=ERROR",
                    "/api/anomalies/?severity=CRITICAL", "/api/metrics/series/?host=srv1&metric=cpu_percent&hours=48"):
            self.assertEqual(self.result[url], 200, url)
        hosts = {h["host"]: h for h in self.result["json /api/hosts/"]}
        self.assertTrue(hosts["live-srv"]["online"])
        self.assertTrue(hosts["srv1"]["last_seen"].endswith("Z"))  # UTC even with DASHBOARD_TIME_ZONE=Europe/Rome
        self.assertEqual(len(self.result["json /api/metrics/?limit=5"]["results"]), 5)
        anomalies = self.result["json /api/anomalies/?severity=CRITICAL"]["results"]
        self.assertEqual(sorted(a["method"] for a in anomalies), ["error_rate", "iqr", "zscore"])
        points = self.result["json /api/metrics/series/?host=srv1&metric=cpu_percent&hours=48"]["points"]
        self.assertEqual(points[-1][0][-1], "Z")
        self.assertEqual(max(v for _, v in points), 95.0)

    def test_timestamps_are_aware_and_host_status_works(self):
        self.assertTrue(self.result["tz_aware"])
        html = self.result["home_html"]
        self.assertIn("live-srv", html)
        self.assertIn('s-good">online', html)        # live-srv sampled 30 s ago
        self.assertIn("nessun dato recente", html)  # srv1 data is from the test scenario: stale

    def test_connection_is_read_only(self):
        self.assertEqual(self.result["write"], "InternalError")  # ReadOnlySqlTransaction, wrapped by Django
