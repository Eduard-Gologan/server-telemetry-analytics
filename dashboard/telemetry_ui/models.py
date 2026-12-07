"""Unmanaged, read-only views of the shared tables in schema.sql (owned by collector/ and analytics/)."""
from django.db import models

LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")
SEVERITIES = ("LOW", "MEDIUM", "HIGH", "CRITICAL")
METHODS = ("zscore", "iqr", "error_rate")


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
    collected_at = models.DateTimeField()
    host = models.CharField(max_length=255)
    metric_name = models.CharField(max_length=64)
    metric_value = models.FloatField()
    unit = models.CharField(max_length=16)

    class Meta(ReadOnlyModel.Meta):
        db_table = "system_metrics"


class ServiceLog(ReadOnlyModel):
    logged_at = models.DateTimeField()
    host = models.CharField(max_length=255)
    service = models.CharField(max_length=128)
    level = models.CharField(max_length=8)
    message = models.TextField()

    class Meta(ReadOnlyModel.Meta):
        db_table = "service_logs"


class Anomaly(ReadOnlyModel):
    detected_at = models.DateTimeField()
    window_start = models.DateTimeField()
    window_end = models.DateTimeField()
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
