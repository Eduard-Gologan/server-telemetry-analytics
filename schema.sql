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
