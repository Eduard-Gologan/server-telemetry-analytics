"""Shared-database access for analytics: SQLite (stdlib) or PostgreSQL (psycopg), picked from DATABASE_URL."""
import sqlite3
from pathlib import Path

import pandas as pd

from .config import ROOT

SCHEMA = ROOT / "schema.sql"
PG_ID = "BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY"  # the one dialect difference, see ARCHITECTURE.md
ANOMALY_COLUMNS = ("detected_at", "window_start", "window_end", "host", "source", "subject", "observed_value",
                   "expected_value", "score", "severity", "method", "description")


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
        """CREATE ... IF NOT EXISTS, so analytics also works before the collector has run."""
        sql = SCHEMA.read_text(encoding="utf-8")
        if self.is_pg:
            self.conn.execute(sql.replace("INTEGER PRIMARY KEY", PG_ID))
        else:
            self.conn.executescript(sql)
        self.conn.commit()

    def query_df(self, sql: str, params: tuple) -> pd.DataFrame:
        """Run a SELECT written with `?` placeholders; plain cursor, so no SQLAlchemy is needed."""
        cur = self.conn.cursor()
        cur.execute(sql.replace("?", self.ph), params)
        df = pd.DataFrame(cur.fetchall(), columns=[d[0] for d in cur.description])
        self.conn.commit()  # end the read transaction (PostgreSQL would otherwise keep it open)
        return df

    def insert_anomalies(self, rows: list[dict]) -> int:
        """Idempotent insert: the UNIQUE key (host, source, subject, window_start, method) drops repeats."""
        if not rows:
            return 0
        sql = (f"INSERT INTO anomalies ({', '.join(ANOMALY_COLUMNS)}) "
               f"VALUES ({', '.join([self.ph] * len(ANOMALY_COLUMNS))}) ON CONFLICT DO NOTHING")
        cur = self.conn.cursor()
        try:
            cur.executemany(sql, [tuple(row[c] for c in ANOMALY_COLUMNS) for row in rows])
            inserted = cur.rowcount
            self.conn.commit()
        except Exception:
            self.conn.rollback()
            raise
        return inserted

    def close(self) -> None:
        self.conn.close()
