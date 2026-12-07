from django.urls import path

from . import views

urlpatterns = [
    path("", views.overview, name="overview"),
    path("anomalies/", views.anomalies, name="anomalies"),
    path("logs/", views.logs, name="logs"),
]
