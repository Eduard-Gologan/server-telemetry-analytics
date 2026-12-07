from django.urls import include, path

urlpatterns = [path("", include("telemetry_ui.urls"))]
