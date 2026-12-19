#!/bin/sh
# Waits for the database, then runs what it was given. Only the web container migrates
# (RUN_MIGRATIONS=1), so a worker starting at the same time never races it.
set -e
python - <<'PY'
import os, sys, time
import django
django.setup()
from django.db import connection
for attempt in range(60):
    try:
        connection.ensure_connection()
        break
    except Exception:
        time.sleep(1)
else:
    sys.exit("The database did not come up.")
PY
if [ "${RUN_MIGRATIONS:-0}" = "1" ]; then
    python manage.py migrate --noinput
    python manage.py seed_plans
fi
exec "$@"
