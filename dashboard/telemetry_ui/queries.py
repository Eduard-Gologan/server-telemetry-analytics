"""Queries shared by the HTML pages and the JSON API, so both always show the same numbers."""
from datetime import timedelta

from django.conf import settings
from django.db.models import Max, OuterRef, Subquery
from django.utils import timezone

from .models import SystemMetric


def host_status() -> list[dict]:
    """One row per host: last sample time and whether it is "online" (seen in the last 3 collector intervals)."""
    hosts = list(SystemMetric.objects.values("host").annotate(last_seen=Max("collected_at")).order_by("host"))
    stale_after = timedelta(seconds=3 * settings.COLLECTOR_INTERVAL_SECONDS)
    now = timezone.now()
    for h in hosts:
        h["online"] = now - h["last_seen"] <= stale_after
    return hosts


def latest_per(model, keys, time_field, qs):
    """Newest row per group of `keys` (e.g. per host+metric), via a correlated subquery."""
    newest = (model.objects.filter(**{k: OuterRef(k) for k in keys})
              .order_by(f"-{time_field}", "-id").values("id")[:1])
    return qs.filter(id=Subquery(newest)).order_by(*keys)


def thin(rows: list, max_points: int) -> list:
    """Keep at most max_points rows, evenly spaced, always including the last one."""
    if len(rows) <= max_points:
        return rows
    step = len(rows) / max_points
    return [rows[int(i * step)] for i in range(max_points)] + [rows[-1]]
