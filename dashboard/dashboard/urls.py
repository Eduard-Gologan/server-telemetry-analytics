from django.urls import include, path

urlpatterns = [
    path("api/", include("telemetry_ui.api_urls")),
    path("", include("telemetry_ui.urls")),
]
