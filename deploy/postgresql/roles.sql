-- Run once as the postgres superuser, after `createdb -O telemetry telemetry`:
--   sudo -u postgres psql -d telemetry -v ON_ERROR_STOP=1 -f deploy/postgresql/roles.sql
-- Roles (created with createuser, see docs/deploy.md):
--   telemetry      owns the tables; collector + analytics write with it
--   telemetry_web  dashboard; SELECT only (the dashboard connection is also read-only by itself)
-- Both log in through the local socket with peer auth (Ubuntu default "local all all peer"): no passwords.

REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO telemetry_web;

-- tables the collector creates later (schema.sql runs at start-up) are readable by the dashboard
ALTER DEFAULT PRIVILEGES FOR ROLE telemetry IN SCHEMA public GRANT SELECT ON TABLES TO telemetry_web;
-- tables that already exist
GRANT SELECT ON ALL TABLES IN SCHEMA public TO telemetry_web;
