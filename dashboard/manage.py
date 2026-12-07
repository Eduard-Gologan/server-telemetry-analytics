#!/usr/bin/env python
"""Django entry point. `python manage.py runserver` binds to DASHBOARD_HOST:DASHBOARD_PORT."""
import os
import sys


def main():
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "dashboard.settings")
    from django.core.management import execute_from_command_line

    if sys.argv[1:] == ["runserver"]:
        from django.conf import settings

        sys.argv.append(f"{settings.DASHBOARD_HOST}:{settings.DASHBOARD_PORT}")
    execute_from_command_line(sys.argv)


if __name__ == "__main__":
    main()
