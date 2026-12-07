"""Unmanaged, read-only views of the shared tables in schema.sql (owned by collector/ and analytics/)."""
from datetime import timezone

from django.db import models

LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")
SEVERITIES = ("LOW", "MEDIUM", "HIGH", "CRITICAL")
METHODS = ("zscore", "iqr", "error_rate")


class UTCDateTimeField(models.DateTimeField):
    """`TIMESTAMP` column holding naive UTC (ARCHITECTURE.md), always returned as an aware UTC datetime.

    With USE_TZ the SQLite backend already does this, but PostgreSQL returns a `TIMESTAMP WITHOUT TIME ZONE`
    as a naive datetime, which then breaks arithmetic with `timezone.now()` and local-time display.
    """

    def from_db_value(self, value, expression, connection):
        if value is not None and value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value


class ReadOnlyModel(models.Model):
    """Second guard after the read-only connection: the ORM refuses to save or delete."""

    class Meta:
        abstract = True
        managed = False

    def save(self, *args, **kwargs):
        raise PermissionError("the dashboard is read-only")

    def delete(self, *args, **kwargs):
        raise PermissionError("the dashboard is read-only")


class SystemMetric(ReadOnlyModel):
    collected_at = UTCDateTimeField()
    host = models.CharField(max_length=255)
    metric_name = models.CharField(max_length=64)
    metric_value = models.FloatField()
    unit = models.CharField(max_length=16)

    class Meta(ReadOnlyModel.Meta):
        db_table = "system_metrics"


class ServiceLog(ReadOnlyModel):
    logged_at = UTCDateTimeField()
    host = models.CharField(max_length=255)
    service = models.CharField(max_length=128)
    level = models.CharField(max_length=8)
    message = models.TextField()

    class Meta(ReadOnlyModel.Meta):
        db_table = "service_logs"


class Anomaly(ReadOnlyModel):
    detected_at = UTCDateTimeField()
    window_start = UTCDateTimeField()
    window_end = UTCDateTimeField()
    host = models.CharField(max_length=255)
    source = models.CharField(max_length=16)
    subject = models.CharField(max_length=128)
    observed_value = models.FloatField(null=True)
    expected_value = models.FloatField(null=True)
    score = models.FloatField()
    severity = models.CharField(max_length=8)
    method = models.CharField(max_length=32)
    description = models.TextField(null=True)

    class Meta(ReadOnlyModel.Meta):
        db_table = "anomalies"
