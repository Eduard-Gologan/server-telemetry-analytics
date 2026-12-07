from rest_framework.routers import DefaultRouter

from . import api

router = DefaultRouter()
router.register("hosts", api.HostViewSet, basename="host")
router.register("metrics", api.SystemMetricViewSet, basename="metric")
router.register("logs", api.ServiceLogViewSet, basename="log")
router.register("anomalies", api.AnomalyViewSet, basename="anomaly")

urlpatterns = router.urls
