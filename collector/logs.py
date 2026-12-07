"""Recent journald events and systemd unit states, normalised to the shared log levels.

Reading the full system journal needs the collector user in the `systemd-journal` (or `adm`) group.
"""
import json
import logging
import subprocess
from datetime import datetime, timezone

log = logging.getLogger(__name__)

LEVELS = {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}
# journald PRIORITY is the syslog severity: 0 emerg … 7 debug
PRIORITY_LEVELS = {0: "CRITICAL", 1: "CRITICAL", 2: "CRITICAL", 3: "ERROR", 4: "WARNING", 5: "INFO", 6: "INFO", 7: "DEBUG"}
LEVEL_ALIASES = {
    "WARN": "WARNING", "ERR": "ERROR", "CRIT": "CRITICAL", "FATAL": "CRITICAL",
    "EMERG": "CRITICAL", "ALERT": "CRITICAL", "NOTICE": "INFO", "INFORMATION": "INFO", "TRACE": "DEBUG",
}
# state reported by `systemctl is-active` for a unit we were told is important
UNIT_STATE_LEVELS = {"active": "INFO", "reloading": "INFO", "activating": "WARNING",
                     "deactivating": "WARNING", "inactive": "ERROR", "failed": "CRITICAL"}
TIME_FORMAT = "%Y-%m-%d %H:%M:%S"


def normalize_level(value) -> str:
    """Map a journald priority (int or digit string) or a level word to one of LEVELS; unknown -> INFO."""
    text = str(value).strip().upper()
    if text.isdigit():
        return PRIORITY_LEVELS.get(int(text), "INFO")
    return text if text in LEVELS else LEVEL_ALIASES.get(text, "INFO")


def service_name(unit: str) -> str:
    return unit.strip().lower().removesuffix(".service").replace("-", "_")[:128]


def _run(cmd: list[str]) -> subprocess.CompletedProcess | None:
    """Run a command without a shell; None when it is missing or hangs (test machines, containers)."""
    try:
        return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=30, check=False)
    except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
        log.warning("%s unavailable: %s", cmd[0], exc)
        return None


def read_journal(cursor: str | None, priority: str = "warning") -> tuple[list[tuple], str | None]:
    """Events after `cursor` (or from the last hour on first run) as (logged_at, service, level, message).

    Returns the cursor of the last event read; the caller saves it only after the rows are committed.
    """
    cmd = ["journalctl", "--output=json", "--no-pager", f"--priority={priority}"]
    cmd.append(f"--after-cursor={cursor}" if cursor else "--since=1 hour ago")
    result = _run(cmd)
    if result is None:
        return [], cursor
    if result.returncode != 0:
        log.warning("journalctl exited %d: %s", result.returncode, result.stderr.strip()[:200])
        return [], cursor

    rows = []
    for line in result.stdout.splitlines():
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        message = entry.get("MESSAGE", "")
        if isinstance(message, list):  # journald sends non-UTF-8 messages as a byte array
            message = bytes(message).decode("utf-8", "replace")
        logged_at = datetime.fromtimestamp(int(entry["__REALTIME_TIMESTAMP"]) / 1_000_000, timezone.utc)
        unit = entry.get("_SYSTEMD_UNIT") or entry.get("SYSLOG_IDENTIFIER") or "unknown"
        rows.append((logged_at.strftime(TIME_FORMAT), service_name(unit),
                     normalize_level(entry.get("PRIORITY", 6)), str(message)))
        cursor = entry.get("__CURSOR", cursor)
    return rows, cursor


def service_states(services: tuple[str, ...], now: str) -> list[tuple]:
    """One row per configured unit with its current systemd state."""
    rows = []
    for unit in services:
        result = _run(["systemctl", "is-active", "--", unit])  # `--`: a unit name can't be read as an option
        if result is None:
            break  # no systemctl here: the other units would fail the same way
        state = result.stdout.strip() or "unknown"
        rows.append((now, service_name(unit), UNIT_STATE_LEVELS.get(state, "WARNING"), f"systemd unit {unit} is {state}"))
    return rows
