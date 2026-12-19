#!/usr/bin/env bash
# Zero-downtime deploy of a new version on a systemd install (see docs/DEPLOY.md).
#
#   sudo -u hms deploy/deploy.sh            # deploy what is on origin/main
#   sudo -u hms deploy/deploy.sh v1.4.0     # or a tag
#
# Order matters: back up, install, migrate (migrations must work with the old code still
# running), collect static files, then HUP gunicorn so new workers start on the new code
# before the old ones finish their requests. Workers restart after their current job.
set -euo pipefail

APP=/srv/hms/app
VENV=/srv/hms/venv
REF="${1:-origin/main}"
export DJANGO_SETTINGS_MODULE=config.settings.prod
set -a; . /srv/hms/.env.production; set +a

cd "$APP"
echo "==> Backing up before anything changes"
"$VENV/bin/python" manage.py backup_db --no-rotate

echo "==> Fetching $REF"
git fetch --tags --quiet origin
git checkout --quiet --detach "$REF"

echo "==> Installing requirements"
"$VENV/bin/pip" install --quiet -r requirements/prod.txt

echo "==> Checking"
"$VENV/bin/python" manage.py check --deploy --fail-level ERROR

echo "==> Migrating"
"$VENV/bin/python" manage.py migrate --noinput
"$VENV/bin/python" manage.py seed_plans
"$VENV/bin/python" manage.py sync_roles

echo "==> Static files and translations"
"$VENV/bin/python" manage.py collectstatic --noinput --verbosity 0
"$VENV/bin/python" manage.py translations compile

echo "==> Reloading without dropping requests"
sudo systemctl reload hms-web
sudo systemctl restart hms-worker hms-beat

echo "==> Waiting for the site to answer"
for i in $(seq 1 30); do
    if curl -fsS http://127.0.0.1:8000/healthz >/dev/null; then
        echo "Deployed $(git rev-parse --short HEAD)."
        exit 0
    fi
    sleep 2
done
echo "The site did not come back. Roll back with: deploy/deploy.sh <previous tag>" >&2
exit 1
