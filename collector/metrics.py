"""System metrics via psutil, with a /sys/class/thermal fallback for CPU temperature."""
import logging
from pathlib import Path

import psutil

log = logging.getLogger(__name__)

SKIP_FSTYPES = {"squashfs", "tmpfs", "devtmpfs", "overlay", "iso9660"}  # snap loops, RAM disks, containers, CDs
TEMP_SENSORS = ("coretemp", "k10temp", "zenpower", "cpu_thermal", "acpitz")  # Intel, AMD, AMD, ARM, generic ACPI
THERMAL_DIR = Path("/sys/class/thermal")
MAX_NAME = 64  # system_metrics.metric_name is VARCHAR(64)


def _disk_name(base: str, mountpoint: str) -> str:
    # shortcut: very long mount paths are truncated and could collide; use short mount points (/mnt/usb)
    return base if mountpoint == "/" else f"{base}@{mountpoint}"[:MAX_NAME]


def cpu_temperature() -> float | None:
    """Hottest CPU sensor in °C, or None when the machine exposes none (VMs, Windows, CI)."""
    read_sensors = getattr(psutil, "sensors_temperatures", None)  # only exists on Linux/FreeBSD
    if read_sensors:
        try:
            sensors = read_sensors()
        except OSError:
            sensors = {}
        for key in TEMP_SENSORS:
            if sensors.get(key):
                return max(s.current for s in sensors[key])
    temps = []
    for zone in THERMAL_DIR.glob("thermal_zone*/temp"):
        try:
            value = int(zone.read_text().strip()) / 1000  # millidegrees
        except (OSError, ValueError):
            continue
        if value > 0:  # some zones report 0 or negative placeholders
            temps.append(value)
    return max(temps) if temps else None


def collect_metrics() -> list[tuple[str, float, str]]:
    """One sample as (metric_name, value, unit) tuples, names as defined in ARCHITECTURE.md."""
    sample = [("cpu_percent", psutil.cpu_percent(interval=1), "percent")]
    sample += [(name, value, "load") for name, value in zip(("load_1m", "load_5m", "load_15m"), psutil.getloadavg())]

    mem = psutil.virtual_memory()
    sample += [
        ("mem_percent", mem.percent, "percent"),
        ("mem_used_bytes", mem.used, "bytes"),
        ("mem_available_bytes", mem.available, "bytes"),
    ]

    for part in psutil.disk_partitions(all=False):  # physical devices only, so USB disks are included
        if part.fstype in SKIP_FSTYPES:
            continue
        try:
            usage = psutil.disk_usage(part.mountpoint)
        except OSError as exc:  # e.g. USB disk unplugged between listing and reading
            log.warning("skipping %s: %s", part.mountpoint, exc)
            continue
        sample += [
            (_disk_name("disk_percent", part.mountpoint), usage.percent, "percent"),
            (_disk_name("disk_used_bytes", part.mountpoint), usage.used, "bytes"),
            (_disk_name("disk_free_bytes", part.mountpoint), usage.free, "bytes"),
        ]

    temp = cpu_temperature()
    if temp is not None:
        sample.append(("cpu_temp_celsius", temp, "celsius"))
    return sample
