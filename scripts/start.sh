#!/usr/bin/env bash
set -euo pipefail
python manage.py migrate --noinput
if [[ -n "${INITIAL_ADMIN_PASSWORD:-}" ]]; then
    python manage.py bootstrap_demo_admin
fi
unset INITIAL_ADMIN_PASSWORD
if [[ -n "${DEMO_ADMIN_RESET_PASSWORD:-}" ]]; then
    python manage.py recover_demo_admin
fi
unset DEMO_ADMIN_RESET_PASSWORD
exec gunicorn bloodnet.wsgi:application --bind "0.0.0.0:${PORT:-8000}" --workers 1 --threads 4 --timeout 90
