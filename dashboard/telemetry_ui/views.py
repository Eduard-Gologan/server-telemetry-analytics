"""Read-only pages: every view is GET-only and only runs SELECTs."""
from datetime import timedelta

from django.conf import settings
from django.core.paginator import Paginator
from django.db.models import Case, IntegerField, Max, OuterRef, Subquery, Value, When
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.http import require_GET

from .models import LEVELS, METHODS, SEVERITIES, Anomaly, ServiceLog, SystemMetric

CHART_W, CHART_H, PAD_L, PAD_R, PAD_T, PAD_B = 720, 240, 56, 16, 16, 28
MAX_POINTS = 400  # keeps the SVG light; longer ranges are thinned evenly


def _filters(request, *names):
    return {n: request.GET.get(n, "").strip() for n in names}


def _querystring(request):
    """Current filters without `page`, for pagination links."""
    q = request.GET.copy()
    q.pop("page", None)
    return q.urlencode()


def _distinct(model, field):
    return list(model.objects.order_by(field).values_list(field, flat=True).distinct())


def _latest_per(model, keys, time_field, qs):
    """Newest row per group of `keys` (e.g. per host+metric), via a correlated subquery."""
    newest = (model.objects.filter(**{k: OuterRef(k) for k in keys})
              .order_by(f"-{time_field}", "-id").values("id")[:1])
    return qs.filter(id=Subquery(newest)).order_by(*keys)


def build_chart(rows, unit):
    """rows: [(datetime, value)] ascending -> SVG geometry for one line series, or None."""
    if len(rows) < 2:
        return None
    if len(rows) > MAX_POINTS:
        step = len(rows) / MAX_POINTS
        rows = [rows[int(i * step)] for i in range(MAX_POINTS)] + [rows[-1]]
    t0, t1 = rows[0][0], rows[-1][0]
    values = [v for _, v in rows]
    lo, hi = (0.0, 100.0) if unit == "percent" else (min(values), max(values))
    if hi == lo:
        lo, hi = lo - 1, hi + 1
    span_t = (t1 - t0).total_seconds() or 1
    plot_w, plot_h = CHART_W - PAD_L - PAD_R, CHART_H - PAD_T - PAD_B

    def x(t):
        return PAD_L + (t - t0).total_seconds() / span_t * plot_w

    def y(v):
        return PAD_T + (hi - v) / (hi - lo) * plot_h

    points = [{"x": round(x(t), 1), "y": round(y(v), 1), "t": t, "v": v} for t, v in rows]
    ticks = [{"y": round(y(lo + (hi - lo) * f), 1), "label": f"{lo + (hi - lo) * f:.4g}"} for f in (0, 0.5, 1)]
    return {
        "w": CHART_W, "h": CHART_H, "left": PAD_L, "right": CHART_W - PAD_R, "bottom": CHART_H - PAD_B,
        "polyline": " ".join(f"{p['x']},{p['y']}" for p in points),
        "points": points, "ticks": ticks, "start": t0, "end": t1,
    }


@require_GET
def overview(request):
    f = _filters(request, "host", "metric", "hours")
    hosts = list(SystemMetric.objects.values("host").annotate(last_seen=Max("collected_at")).order_by("host"))
    stale_after = timedelta(seconds=3 * settings.COLLECTOR_INTERVAL_SECONDS)
    now = timezone.now()
    for h in hosts:
        h["online"] = now - h["last_seen"] <= stale_after

    metrics = SystemMetric.objects.all()
    services = ServiceLog.objects.all()
    if f["host"]:
        metrics, services = metrics.filter(host=f["host"]), services.filter(host=f["host"])
    if f["metric"]:
        metrics = metrics.filter(metric_name=f["metric"])

    try:
        hours = min(max(int(f["hours"] or 24), 1), 24 * 30)
    except ValueError:
        hours = 24
    chart_host = f["host"] or (hosts[0]["host"] if hosts else "")
    chart_metric = f["metric"] or "cpu_percent"
    series = SystemMetric.objects.filter(host=chart_host, metric_name=chart_metric)
    last = series.aggregate(m=Max("collected_at"))["m"]
    chart, unit = None, ""
    if last:  # window ends at the newest sample, so old data still plots
        unit = series.values_list("unit", flat=True).first()
        rows = list(series.filter(collected_at__gte=last - timedelta(hours=hours))
                    .order_by("collected_at").values_list("collected_at", "metric_value"))
        chart = build_chart(rows, unit)

    return render(request, "telemetry_ui/overview.html", {
        "filters": f, "hours": hours, "hosts": hosts,
        "host_choices": [h["host"] for h in hosts], "metric_choices": _distinct(SystemMetric, "metric_name"),
        "latest": _latest_per(SystemMetric, ("host", "metric_name"), "collected_at", metrics),
        "services": _latest_per(ServiceLog, ("host", "service"), "logged_at", services),
        "chart": chart, "chart_host": chart_host, "chart_metric": chart_metric, "unit": unit,
    })


@require_GET
def anomalies(request):
    f = _filters(request, "host", "method", "severity")
    qs = Anomaly.objects.all()
    for field in ("host", "method", "severity"):
        if f[field]:
            qs = qs.filter(**{field: f[field]})
    rank = Case(*(When(severity=s, then=Value(i)) for i, s in enumerate(reversed(SEVERITIES))),
                default=Value(len(SEVERITIES)), output_field=IntegerField())
    qs = qs.annotate(rank=rank).order_by("rank", "-window_start", "host", "subject")
    return render(request, "telemetry_ui/anomalies.html", {
        "filters": f, "page": Paginator(qs, 50).get_page(request.GET.get("page")), "qs": _querystring(request),
        "host_choices": _distinct(Anomaly, "host"),
        "method_choices": sorted(set(METHODS) | set(_distinct(Anomaly, "method"))),
        "severity_choices": list(reversed(SEVERITIES)),
    })


@require_GET
def logs(request):
    f = _filters(request, "host", "service", "level")
    qs = ServiceLog.objects.all()
    for field in ("host", "service", "level"):
        if f[field]:
            qs = qs.filter(**{field: f[field]})
    return render(request, "telemetry_ui/logs.html", {
        "filters": f, "page": Paginator(qs.order_by("-logged_at", "-id"), 100).get_page(request.GET.get("page")),
        "qs": _querystring(request), "host_choices": _distinct(ServiceLog, "host"),
        "service_choices": _distinct(ServiceLog, "service"), "level_choices": list(reversed(LEVELS)),
    })
