class ReadOnlyRouter:
    """The telemetry tables belong to collector/analytics: never migrate anything into the shared DB."""

    def allow_migrate(self, db, app_label, **hints):
        return False
