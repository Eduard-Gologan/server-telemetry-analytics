"""Read-only JSON API (Django REST Framework) over the same unmanaged models as the HTML pages.

Every endpoint is GET-only: ReadOnlyModelViewSet / ViewSet expose no create, update or delete actions.
Timestamps are returned in UTC (ISO-8601, `Z` suffix) whatever DASHBOARD_TIME_ZONE says, so clients
(pandas, Grafana, scripts) never have to guess the offset. Query filters accept the same UTC format.
"""
from datetime import timedelta, timezone

from django.utils.dateparse import parse_datetime
from rest_framework import serializers, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.pagination import CursorPagination
from rest_framework.response import Response

from .models import LEVELS, SEVERITIES, Anomaly, ServiceLog, SystemMetric
from .queries import host_status, latest_per, thin

MAX_SERIES_POINTS = 2000


class UTCDateTimeField(serializers.DateTimeField):
    def __init__(self, **kwargs):
        super().__init__(default_timezone=timezone.utc, **kwargs)


class UTCModelSerializer(serializers.ModelSerializer):
    def build_standard_field(self, field_name, model_field):
        cls, kwargs = super().build_standard_field(field_name, model_field)
        if issubclass(cls, serializers.DateTimeField):
            cls = UTCDateTimeField
        return cls, kwargs


class SystemMetricSerializer(UTCModelSerializer):
    class Meta:
        model = SystemMetric
        fields = ("id", "collected_at", "host", "metric_name", "metric_value", "unit")


class ServiceLogSerializer(UTCModelSerializer):
    class Meta:
        model = ServiceLog
        fields = ("id", "logged_at", "host", "service", "level", "message")


class AnomalySerializer(UTCModelSerializer):
    class Meta:
        model = Anomaly
        fields = ("id", "detected_at", "window_start", "window_end", "host", "source", "subject", "observed_value",
                  "expected_value", "score", "severity", "method", "description")


class HostSerializer(serializers.Serializer):
    host = serializers.CharField()
    last_seen = UTCDateTimeField()
    online = serializers.BooleanField()


class NewestFirst(CursorPagination):
    """Cursor pagination: no COUNT(*) on tables with millions of rows, and pages stay stable while the
    collector keeps inserting. `?limit=` sets the page size (max 1000)."""

    page_size = 100
    page_size_query_param = "limit"
    max_page_size = 1000


def newest_first(time_field: str) -> type[NewestFirst]:
    return type(f"NewestFirst_{time_field}", (NewestFirst,), {"ordering": (f"-{time_field}", "-id")})


def _utc_param(request, name):
    raw = request.query_params.get(name, "").strip()
    if not raw:
        return None
    value = parse_datetime(raw.replace("Z", "+00:00"))
    if value is None:
        raise ValidationError({name: "use ISO-8601, e.g. 2026-12-07T10:00:00Z"})
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)  # naive filters are UTC, like the stored data
    return value


def _choice_param(request, name, choices):
    value = request.query_params.get(name, "").strip()
    if value and value not in choices:
        raise ValidationError({name: f"must be one of {', '.join(choices)}"})
    return value


def _filter(request, qs, time_field, exact):
    """Exact-match filters (query param -> model field) plus a since/until time range on `time_field`."""
    for param, field in exact.items():
        value = request.query_params.get(param, "").strip()
        if value:
            qs = qs.filter(**{field: value})
    since, until = _utc_param(request, "since"), _utc_param(request, "until")
    if since:
        qs = qs.filter(**{f"{time_field}__gte": since})
    if until:
        qs = qs.filter(**{f"{time_field}__lt": until})
    return qs


class HostViewSet(viewsets.ViewSet):
    """Hosts seen by the collector, with the time of their last sample and online status."""

    def list(self, request):
        return Response(HostSerializer(host_status(), many=True).data)


class SystemMetricViewSet(viewsets.ReadOnlyModelViewSet):
    """Raw samples, newest first. Filters: `host`, `metric`, `since`, `until` (UTC)."""

    serializer_class = SystemMetricSerializer
    pagination_class = newest_first("collected_at")

    def get_queryset(self):
        return _filter(self.request, SystemMetric.objects.all(), "collected_at",
                       {"host": "host", "metric": "metric_name"})

    @action(detail=False)
    def latest(self, request):
        """Newest value of every metric, per host. Filters: `host`, `metric`."""
        qs = _filter(request, SystemMetric.objects.all(), "collected_at", {"host": "host", "metric": "metric_name"})
        rows = latest_per(SystemMetric, ("host", "metric_name"), "collected_at", qs)
        return Response(SystemMetricSerializer(rows, many=True).data)

    @action(detail=False)
    def series(self, request):
        """One metric of one host as [timestamp, value] pairs, oldest first, for charts.

        Required: `host`, `metric`. Optional: `hours` (1-720, default 24), counted back from the newest sample.
        Long ranges are thinned evenly to at most 2000 points.
        """
        host, metric = request.query_params.get("host", "").strip(), request.query_params.get("metric", "").strip()
        if not host or not metric:
            raise ValidationError({"detail": "host and metric are required"})
        try:
            hours = min(max(int(request.query_params.get("hours") or 24), 1), 24 * 30)
        except ValueError:
            raise ValidationError({"hours": "must be an integer"})
        series = SystemMetric.objects.filter(host=host, metric_name=metric)
        newest = series.order_by("-collected_at").values_list("collected_at", "unit").first()
        if newest is None:
            return Response({"host": host, "metric": metric, "unit": None, "hours": hours, "points": []})
        rows = list(series.filter(collected_at__gte=newest[0] - timedelta(hours=hours))
                    .order_by("collected_at").values_list("collected_at", "metric_value"))
        to_utc = UTCDateTimeField().to_representation
        return Response({"host": host, "metric": metric, "unit": newest[1], "hours": hours,
                         "points": [[to_utc(t), v] for t, v in thin(rows, MAX_SERIES_POINTS)]})


class ServiceLogViewSet(viewsets.ReadOnlyModelViewSet):
    """Service events, newest first. Filters: `host`, `service`, `level`, `since`, `until` (UTC)."""

    serializer_class = ServiceLogSerializer
    pagination_class = newest_first("logged_at")

    def get_queryset(self):
        _choice_param(self.request, "level", LEVELS)
        return _filter(self.request, ServiceLog.objects.all(), "logged_at",
                       {"host": "host", "service": "service", "level": "level"})


class AnomalyViewSet(viewsets.ReadOnlyModelViewSet):
    """Anomalies flagged by analytics, newest window first.
    Filters: `host`, `source`, `subject`, `method`, `severity`, `since`, `until` (on window_start, UTC)."""

    serializer_class = AnomalySerializer
    pagination_class = newest_first("window_start")

    def get_queryset(self):
        _choice_param(self.request, "severity", SEVERITIES)
        _choice_param(self.request, "source", ("metric", "log"))
        return _filter(self.request, Anomaly.objects.all(), "window_start",
                       {"host": "host", "source": "source", "subject": "subject", "method": "method",
                        "severity": "severity"})
