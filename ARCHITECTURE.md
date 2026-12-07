# Architecture — server-telemetry-analytics

Three independent modules share **one database** and talk to each other only through it.

```
 ┌───────────┐  INSERT   ┌──────────────────────────┐  SELECT   ┌───────────┐
 │ collector │ ────────▶ │ system_metrics           │ ────────▶ │ analytics │
 │           │           │ service_logs             │           │           │
 └───────────┘           │                          │ ◀──────── └───────────┘
                         │ anomalies                │  INSERT
                         └──────────────────────────┘
                                     │ SELECT (read-only)
                                     ▼
                               ┌───────────┐
                               │ dashboard │
                               └───────────┘
```

| Module | Writes | Reads |
|--------|--------|-------|
| `collector/` | `system_metrics`, `service_logs` | — |
| `analytics/` | `anomalies` | `system_metrics`, `service_logs` |
| `dashboard/` | — (read-only) | all three tables |

`schema.sql` is the executable copy of the DDL below (modules run it at start-up); a unit test keeps the two identical.

The connection string comes from `DATABASE_URL` (see `.env.example`): SQLite for local dev, PostgreSQL in production.

## Shared SQL schema

Written in the subset of SQL that SQLite and PostgreSQL both accept. The **only** dialect difference is the
auto-increment primary key:

| | SQLite | PostgreSQL |
|-|--------|------------|
| `id` column | `INTEGER PRIMARY KEY` | `BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY` |

```sql
CREATE TABLE IF NOT EXISTS system_metrics (
    id            INTEGER PRIMARY KEY,
    collected_at  TIMESTAMP        NOT NULL,          -- UTC
    host          VARCHAR(255)     NOT NULL,
    metric_name   VARCHAR(64)      NOT NULL,          -- e.g. cpu_percent, mem_percent, disk_percent, net_rx_bytes
    metric_value  DOUBLE PRECISION NOT NULL,
    unit          VARCHAR(16)      NOT NULL           -- percent, bytes, load, celsius, ms, count
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_metrics_host_name_time   -- one value per metric per instant: idempotent writes
    ON system_metrics (host, metric_name, collected_at);
CREATE INDEX IF NOT EXISTS idx_metrics_time          -- newest-first listing in the API, across all hosts
    ON system_metrics (collected_at);

CREATE TABLE IF NOT EXISTS service_logs (
    id            INTEGER PRIMARY KEY,
    logged_at     TIMESTAMP        NOT NULL,          -- UTC
    host          VARCHAR(255)     NOT NULL,
    service       VARCHAR(128)     NOT NULL,          -- e.g. nginx, sshd, postgresql
    level         VARCHAR(8)       NOT NULL
                  CHECK (level IN ('DEBUG','INFO','WARNING','ERROR','CRITICAL')),
    message       TEXT             NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_logs_host_service_time
    ON service_logs (host, service, logged_at);
CREATE INDEX IF NOT EXISTS idx_logs_level_time
    ON service_logs (level, logged_at);
CREATE INDEX IF NOT EXISTS idx_logs_time
    ON service_logs (logged_at);

CREATE TABLE IF NOT EXISTS anomalies (
    id              INTEGER PRIMARY KEY,
    detected_at     TIMESTAMP        NOT NULL,        -- UTC, when analytics flagged it
    window_start    TIMESTAMP        NOT NULL,        -- UTC, analysed interval
    window_end      TIMESTAMP        NOT NULL,
    host            VARCHAR(255)     NOT NULL,
    source          VARCHAR(16)      NOT NULL
                    CHECK (source IN ('metric','log')),
    subject         VARCHAR(128)     NOT NULL,        -- metric_name or service
    observed_value  DOUBLE PRECISION,                 -- NULL for pure log anomalies
    expected_value  DOUBLE PRECISION,
    score           DOUBLE PRECISION NOT NULL,        -- e.g. z-score
    severity        VARCHAR(8)       NOT NULL
                    CHECK (severity IN ('LOW','MEDIUM','HIGH','CRITICAL')),
    method          VARCHAR(32)      NOT NULL,        -- e.g. zscore, iqr, error_rate
    description     TEXT,
    CHECK (window_start <= window_end),
    UNIQUE (host, source, subject, window_start, method)   -- makes re-runs idempotent
);
CREATE INDEX IF NOT EXISTS idx_anomalies_host_time
    ON anomalies (host, detected_at);
```

## Data contract

Rules every module must follow so the others can trust the data.

**Time**
- All timestamps are **UTC**, written as ISO-8601 `YYYY-MM-DD HH:MM:SS` (no offset). Convert to local time only in the dashboard.

**Identifiers**
- `host` is the machine's hostname, lower-case (or `COLLECTOR_HOST_ID` if set). Same value in every table.
- `metric_name`, `service` are `snake_case`, lower-case.

**collector → database**
- Append-only: never `UPDATE` or `DELETE` rows.
- One row per metric per sample (long/"tidy" format), so new metrics need no schema change.
- Core metrics, always present: `cpu_percent`, `mem_percent`, `disk_percent` (unit `percent`).
- Other metrics: `load_1m|5m|15m` (`load`), `mem_used_bytes`, `mem_available_bytes`, `disk_used_bytes`,
  `disk_free_bytes` (`bytes`), `cpu_temp_celsius` (`celsius`, only when a sensor exists).
- Disk metrics for `/` use the plain name; every other mount appends `@<mountpoint>`,
  e.g. `disk_percent@/mnt/usb` (whole name truncated to 64 chars).
- Metric inserts use `ON CONFLICT DO NOTHING`: re-sending the same sample is a no-op (unique index above).
- Journal events are read incrementally from the journald cursor (kept in `COLLECTOR_STATE_DIR`), so each event is stored once.
- `service` = systemd unit name, lower-case, without `.service`, `-` → `_` (e.g. `ssh`, `systemd_logind`).
- Level mapping: journald priority 0–2 → `CRITICAL`, 3 → `ERROR`, 4 → `WARNING`, 5–6 → `INFO`, 7 → `DEBUG`;
  text aliases such as `WARN`, `ERR`, `FATAL` map to the nearest allowed value.
- `level` is normalised to the five allowed values before insert.

**analytics → database**
- Windows are half-open `[window_start, window_end)` and aligned to multiples of `ANALYTICS_WINDOW_MINUTES`
  since the Unix epoch (UTC), so every re-run over the same period produces the same `window_start`.
- Reads the window plus a baseline of `ANALYTICS_BASELINE_HOURS` immediately before it; the baseline
  is only used to compute "normal" values and is never flagged itself.
- Methods (one anomaly row per host/subject/window/method, at the most extreme value in the window):
  - `zscore`: `score = (value − baseline mean) / baseline std`, flagged when `|score| ≥ ANALYTICS_ZSCORE_THRESHOLD`;
    `expected_value` = baseline mean.
  - `iqr`: Tukey fences `Q1 − k·IQR`, `Q3 + k·IQR` from the baseline (`k = ANALYTICS_IQR_K`);
    `score` = distance beyond the fence in IQRs; `expected_value` = baseline median.
  - `error_rate` (logs): `ERROR` + `CRITICAL` count per service in the window vs. the per-window counts of the
    baseline; flagged when count ≥ `ANALYTICS_ERROR_MIN_COUNT` and `(count − mean) / max(std, 1) ≥ ANALYTICS_ZSCORE_THRESHOLD`.
  - Metrics with fewer than 10 baseline samples, or no spread (std or IQR = 0), are skipped.
- Severity from `r = score / threshold` (for `iqr`: `r = 1 + score / k`):
  `r < 1.5` LOW, `< 2` MEDIUM, `< 3` HIGH, otherwise CRITICAL.
- Writes to `anomalies` only; never modifies collector tables.
- Must be idempotent: the `UNIQUE (host, source, subject, window_start, method)` constraint rejects duplicates;
  insert with `ON CONFLICT DO NOTHING` (supported by both SQLite ≥ 3.24 and PostgreSQL).
- `subject` holds the `metric_name` when `source = 'metric'` and the `service` when `source = 'log'`.

**dashboard**
- Read-only DB user/connection. No writes, no schema changes.
- HTML pages and the JSON API (`/api/`, Django REST Framework) are GET-only and share the same queries
  (`telemetry_ui/queries.py`). The API returns timestamps in UTC (`...Z`) and pages with a cursor (no `COUNT(*)`).

**Schema changes**
- Changes go through this file first; additive changes (new column with a default, new index) only, so older modules keep working.
