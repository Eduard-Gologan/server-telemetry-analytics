"""Collector unit tests: psutil, journalctl and systemctl are mocked, so they run on any OS.

    python -m unittest            (or: pytest)
"""
import json
import re
import sqlite3
import subprocess
import tempfile
import unittest
from collections import namedtuple
from pathlib import Path
from unittest import mock

from collector import config, db, logs, main, metrics

Part = namedtuple("Part", "device mountpoint fstype opts")
Usage = namedtuple("Usage", "total used free percent")
Mem = namedtuple("Mem", "total available percent used free")
Temp = namedtuple("Temp", "label current high critical")


def completed(stdout="", returncode=0, stderr=""):
    return subprocess.CompletedProcess([], returncode, stdout=stdout, stderr=stderr)


def journal_line(cursor, priority, unit, message, usec=1_765_100_000_000_000):
    return json.dumps({"__CURSOR": cursor, "__REALTIME_TIMESTAMP": str(usec), "PRIORITY": priority,
                       "_SYSTEMD_UNIT": unit, "MESSAGE": message})


class LevelTests(unittest.TestCase):
    def test_normalize_level(self):
        cases = {0: "CRITICAL", "2": "CRITICAL", "3": "ERROR", 4: "WARNING", "5": "INFO", 7: "DEBUG",
                 "warn": "WARNING", "ERR": "ERROR", "fatal": "CRITICAL", "Error": "ERROR", "???": "INFO", 42: "INFO"}
        for raw, expected in cases.items():
            self.assertEqual(logs.normalize_level(raw), expected, raw)

    def test_service_name(self):
        self.assertEqual(logs.service_name("Systemd-Logind.service"), "systemd_logind")


class JournalTests(unittest.TestCase):
    def test_parses_events_and_returns_last_cursor(self):
        out = "\n".join([
            journal_line("c1", "3", "ssh.service", "Connection reset"),
            "not json",
            journal_line("c2", "4", "smartd.service", list(b"disk \xff hot")),  # binary message
        ])
        with mock.patch("subprocess.run", return_value=completed(out)) as run:
            rows, cursor = logs.read_journal(None, "warning")
        self.assertIn("--since=1 hour ago", run.call_args.args[0])
        self.assertEqual(cursor, "c2")
        self.assertEqual(rows[0], ("2025-12-07 09:33:20", "ssh", "ERROR", "Connection reset"))
        self.assertEqual(rows[1][1:3], ("smartd", "WARNING"))
        self.assertIn("disk", rows[1][3])

    def test_resumes_after_cursor(self):
        with mock.patch("subprocess.run", return_value=completed("")) as run:
            rows, cursor = logs.read_journal("c9")
        self.assertIn("--after-cursor=c9", run.call_args.args[0])
        self.assertEqual((rows, cursor), ([], "c9"))

    def test_missing_or_failing_journalctl_keeps_cursor(self):
        with mock.patch("subprocess.run", side_effect=FileNotFoundError("journalctl")):
            self.assertEqual(logs.read_journal("c1"), ([], "c1"))
        with mock.patch("subprocess.run", return_value=completed(returncode=1, stderr="bad cursor")):
            self.assertEqual(logs.read_journal("c1"), ([], "c1"))


class ServiceStateTests(unittest.TestCase):
    def test_states_map_to_levels(self):
        outputs = [completed("active\n"), completed("failed\n", 3), completed("inactive\n", 3)]
        with mock.patch("subprocess.run", side_effect=outputs) as run:
            rows = logs.service_states(("ssh", "docker", "cron"), "2026-12-07 10:00:00")
        self.assertEqual([r[2] for r in rows], ["INFO", "CRITICAL", "ERROR"])
        self.assertEqual(run.call_args_list[0].args[0], ["systemctl", "is-active", "--", "ssh"])

    def test_no_systemctl(self):
        with mock.patch("subprocess.run", side_effect=FileNotFoundError("systemctl")):
            self.assertEqual(logs.service_states(("ssh", "cron"), "t"), [])


class MetricsTests(unittest.TestCase):
    def patch_psutil(self, **extra):
        parts = [Part("/dev/sda2", "/", "ext4", ""), Part("/dev/loop3", "/snap/core/1", "squashfs", ""),
                 Part("/dev/sdb1", "/mnt/usb", "ext4", ""), Part("/dev/sdc1", "/mnt/gone", "ext4", "")]

        def usage(mount):
            if mount == "/mnt/gone":
                raise OSError("device unplugged")
            return Usage(100, 40, 60, 40.0)

        attrs = dict(cpu_percent=mock.Mock(return_value=12.5), getloadavg=mock.Mock(return_value=(0.5, 0.4, 0.3)),
                     virtual_memory=mock.Mock(return_value=Mem(1000, 600, 40.0, 400, 100)),
                     disk_partitions=mock.Mock(return_value=parts), disk_usage=usage, **extra)
        return mock.patch.multiple(metrics.psutil, create=True, **attrs)

    def test_collects_core_usb_and_temperature(self):
        sensors = mock.Mock(return_value={"coretemp": [Temp("Package", 51.0, 90, 100), Temp("Core 0", 55.0, 90, 100)]})
        with self.patch_psutil(sensors_temperatures=sensors):
            sample = {name: (value, unit) for name, value, unit in metrics.collect_metrics()}
        for core in ("cpu_percent", "mem_percent", "disk_percent"):
            self.assertEqual(sample[core][1], "percent")
        self.assertEqual(sample["disk_percent@/mnt/usb"], (40.0, "percent"))
        self.assertEqual(sample["mem_available_bytes"], (600, "bytes"))
        self.assertEqual(sample["cpu_temp_celsius"], (55.0, "celsius"))
        self.assertFalse(any("snap" in n or "gone" in n for n in sample))

    def test_temperature_falls_back_to_sysfs_then_none(self):
        with tempfile.TemporaryDirectory() as tmp:
            for zone, value in (("thermal_zone0", "47000"), ("thermal_zone1", "0"), ("thermal_zone2", "junk")):
                (Path(tmp) / zone).mkdir()
                (Path(tmp) / zone / "temp").write_text(value)
            with mock.patch.object(metrics, "THERMAL_DIR", Path(tmp)), \
                    mock.patch.object(metrics.psutil, "sensors_temperatures", mock.Mock(return_value={}), create=True):
                self.assertEqual(metrics.cpu_temperature(), 47.0)
            with mock.patch.object(metrics, "THERMAL_DIR", Path(tmp) / "missing"), \
                    mock.patch.object(metrics.psutil, "sensors_temperatures", None, create=True):
                self.assertIsNone(metrics.cpu_temperature())

    def test_long_mount_names_fit_column(self):
        self.assertLessEqual(len(metrics._disk_name("disk_used_bytes", "/media/" + "x" * 100)), 64)


class DatabaseTests(unittest.TestCase):
    def setUp(self):
        self.db = db.Database("sqlite:///:memory:")
        self.db.init_schema()
        self.addCleanup(self.db.close)

    def count(self, table):
        return self.db.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]

    def test_metric_writes_are_idempotent(self):
        sample = [("cpu_percent", 10, "percent"), ("mem_percent", 20.5, "percent")]
        entry = [("2026-12-07 10:00:00", "ssh", "INFO", "systemd unit ssh is active")]
        self.assertEqual(self.db.write("h", "2026-12-07 10:00:00", sample, entry), (2, 1))
        self.assertEqual(self.db.write("h", "2026-12-07 10:00:00", sample, []), (0, 0))
        self.assertEqual(self.count("system_metrics"), 2)

    def test_bad_level_rolls_back_whole_cycle(self):
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.write("h", "t", [("cpu_percent", 1, "percent")], [("t", "ssh", "WARN", "x")])
        self.assertEqual(self.count("system_metrics"), 0)

    def test_rejects_unknown_url_without_echoing_it(self):
        with self.assertRaises(ValueError) as ctx:
            db.Database("mysql://user:s3cret@host/db")
        self.assertNotIn("s3cret", str(ctx.exception))

    def test_schema_sql_matches_architecture_doc(self):
        doc = (config.ROOT / "ARCHITECTURE.md").read_text(encoding="utf-8")
        block = re.search(r"```sql\n(.*?)```", doc, re.S).group(1)
        self.assertEqual(block, db.SCHEMA.read_text(encoding="utf-8"))


class ConfigTests(unittest.TestCase):
    def test_env_parsing(self):
        env = {"DATABASE_URL": "sqlite:///:memory:", "COLLECTOR_HOST_ID": " HomeSrv ",
               "COLLECTOR_SERVICES": "ssh, docker,,", "COLLECTOR_JOURNAL_PRIORITY": "ERR"}
        with mock.patch.dict("os.environ", env, clear=True), mock.patch.object(config, "load_dotenv"):
            cfg = config.load_config()
        self.assertEqual((cfg.host, cfg.services, cfg.journal_priority, cfg.interval_seconds),
                         ("homesrv", ("ssh", "docker"), "err", 60))

    def test_rejects_bad_priority(self):
        with mock.patch.dict("os.environ", {"COLLECTOR_JOURNAL_PRIORITY": "--all"}, clear=True), \
                mock.patch.object(config, "load_dotenv"), self.assertRaises(ValueError):
            config.load_config()


class CycleTests(unittest.TestCase):
    def test_cycle_writes_rows_then_saves_cursor(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = config.Config("sqlite:///:memory:", 60, "h", ("ssh",), "warning", Path(tmp) / "state")
            database = db.Database(cfg.database_url)
            database.init_schema()
            with mock.patch.object(main.metrics, "collect_metrics", return_value=[("cpu_percent", 1.0, "percent")]), \
                    mock.patch.object(main.logs, "read_journal", return_value=([("t", "ssh", "ERROR", "x")], "c7")), \
                    mock.patch.object(main.logs, "service_states", return_value=[]):
                main.run_cycle(cfg, database)
            self.assertEqual((cfg.state_dir / "journal.cursor").read_text(), "c7")
            self.assertEqual(database.conn.execute("SELECT COUNT(*) FROM service_logs").fetchone()[0], 1)
            database.close()


if __name__ == "__main__":
    unittest.main()
