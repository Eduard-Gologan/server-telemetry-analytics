"""Dashboard settings from environment variables and an optional `.env` at the repo root.

The dashboard is read-only (ARCHITECTURE.md): the database connection itself refuses writes.
"""
import os
import secrets
from pathlib import Path
from urllib.parse import unquote, urlsplit

BASE_DIR = Path(__file__).resolve().parent.parent
ROOT = BASE_DIR.parent


def load_dotenv(path: Path = ROOT / ".env") -> None:
    """Minimal KEY=VALUE loader; variables already in the environment win."""
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip("'\""))


def database_settings(url: str) -> dict:
    """DATABASE_URL -> Django DATABASES entry, opened read-only."""
    if url.startswith("sqlite:///"):
        path = Path(url.removeprefix("sqlite:///"))
        path = path if path.is_absolute() else ROOT / path
        # mode=ro: SQLite rejects every write; the file must already exist (the collector creates it)
        return {"ENGINE": "django.db.backends.sqlite3", "NAME": f"{path.resolve().as_uri()}?mode=ro"}
    if url.startswith(("postgresql://", "postgres://")):
        u = urlsplit(url)
        return {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": u.path.lstrip("/"),
            "USER": unquote(u.username or ""),
            "PASSWORD": unquote(u.password or ""),
            "HOST": u.hostname or "",
            "PORT": u.port or "",
            # every transaction is read-only; use a read-only DB role as well in production
            "OPTIONS": {"options": "-c default_transaction_read_only=on"},
        }
    raise ValueError("DATABASE_URL must start with sqlite:/// or postgresql://")  # never echo it: may hold a password


load_dotenv()
env = os.environ.get

DASHBOARD_HOST = env("DASHBOARD_HOST") or "127.0.0.1"
DASHBOARD_PORT = int(env("DASHBOARD_PORT") or 8050)
COLLECTOR_INTERVAL_SECONDS = int(env("COLLECTOR_INTERVAL_SECONDS") or 60)

# No sessions, logins or forms that need signing: a random per-process key is enough unless one is provided.
SECRET_KEY = env("DJANGO_SECRET_KEY") or secrets.token_urlsafe(50)
DEBUG = (env("DASHBOARD_DEBUG") or "false").lower() in ("1", "true", "yes")
# Behind a reverse proxy add its host name, e.g. DASHBOARD_ALLOWED_HOSTS=telemetry.home.arpa
EXTRA_HOSTS = {h.strip() for h in (env("DASHBOARD_ALLOWED_HOSTS") or "").split(",") if h.strip()}
ALLOWED_HOSTS = sorted({DASHBOARD_HOST, "127.0.0.1", "localhost"} | EXTRA_HOSTS)

INSTALLED_APPS = ["rest_framework", "telemetry_ui"]
MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]
ROOT_URLCONF = "dashboard.urls"
WSGI_APPLICATION = "dashboard.wsgi.application"
TEMPLATES = [{
    "BACKEND": "django.template.backends.django.DjangoTemplates",
    "APP_DIRS": True,
    "OPTIONS": {"context_processors": ["django.template.context_processors.request"]},
}]

DATABASES = {"default": database_settings(env("DATABASE_URL") or "sqlite:///data/telemetry.db")}
DATABASE_ROUTERS = ["telemetry_ui.routers.ReadOnlyRouter"]
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# Stored timestamps are naive UTC; shown in DASHBOARD_TIME_ZONE.
USE_TZ = True
TIME_ZONE = env("DASHBOARD_TIME_ZONE") or "UTC"
USE_I18N = False

# JSON API (telemetry_ui/api.py): read-only, JSON only (no browsable API, so no static files to serve),
# no authentication like the HTML pages: keep it on the LAN / behind the reverse proxy.
# Without django.contrib.auth installed, DRF must not try to build an AnonymousUser.
REST_FRAMEWORK = {
    "DEFAULT_RENDERER_CLASSES": ["rest_framework.renderers.JSONRenderer"],
    "DEFAULT_PARSER_CLASSES": [],
    "DEFAULT_AUTHENTICATION_CLASSES": [],
    "DEFAULT_PERMISSION_CLASSES": ["rest_framework.permissions.AllowAny"],
    "UNAUTHENTICATED_USER": None,
    "UNAUTHENTICATED_TOKEN": None,
}
