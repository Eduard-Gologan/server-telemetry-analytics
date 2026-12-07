"""Shared-database access: SQLite (stdlib) or PostgreSQL (psycopg), picked from DATABASE_URL."""
import sqlite3
from pathlib import Path

from .config import ROOT

SCHEMA = ROOT / "schema.sql"
PG_ID = "BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY"  # the one dialect difference, see ARCHITECTURE.md


class Database:
    def __init__(self, url: str):
        if url.startswith("sqlite:///"):
            path = url.removeprefix("sqlite:///")
            if path != ":memory:":
                file = Path(path) if Path(path).is_absolute() else ROOT / path
                file.parent.mkdir(parents=True, exist_ok=True)
                path = str(file)
            self.conn, self.is_pg, self.ph = sqlite3.connect(path), False, "?"
        elif url.startswith(("postgresql://", "postgres://")):
            import psycopg  # only needed for PostgreSQL

            self.conn, self.is_pg, self.ph = psycopg.connect(url), True, "%s"
        else:  # never echo the URL: it may hold a password
            raise ValueError("DATABASE_URL must start with sqlite:/// or postgresql://")

    def init_schema(self) -> None:
        sql = SCHEMA.read_text(encoding="utf-8")
        if self.is_pg:
            self.conn.execute(sql.replace("INTEGER PRIMARY KEY", PG_ID))
        else:
            self.conn.executescript(sql)
        self.conn.commit()

    def write(self, host: str, collected_at: str, metrics: list[tuple], logs: list[tuple]) -> tuple[int, int]:
        """Insert one cycle in a single transaction; returns (metric rows, log rows) actually inserted."""
        p = self.ph
        metric_sql = (f"INSERT INTO system_metrics (collected_at, host, metric_name, metric_value, unit) "
                      f"VALUES ({p}, {p}, {p}, {p}, {p}) ON CONFLICT DO NOTHING")
        log_sql = f"INSERT INTO service_logs (logged_at, host, service, level, message) VALUES ({p}, {p}, {p}, {p}, {p})"
        cur = self.conn.cursor()
        try:
            cur.executemany(metric_sql, [(collected_at, host, name, float(value), unit) for name, value, unit in metrics])
            metric_rows = cur.rowcount if metrics else 0
            cur.executemany(log_sql, [(ts, host, service, level, msg) for ts, service, level, msg in logs])
            log_rows = cur.rowcount if logs else 0
            self.conn.commit()
        except Exception:
            self.conn.rollback()
            raise
        return metric_rows, log_rows

    def close(self) -> None:
        self.conn.close()
