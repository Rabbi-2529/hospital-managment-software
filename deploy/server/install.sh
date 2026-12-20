#!/usr/bin/env bash
# Puts the hospital system on this server at https://<domain>, or updates it to the newest code
# on GitHub.
#
#   bash install.sh hospital.example.com you@example.com
#
# Run it as root or as a login with sudo. Run it again to update. The licence key comes with the
# code (deploy/server/licences/<domain>.licence); to renew, put the new key there, push, and run
# this again. A hms-licence.txt beside this script, if there is one, is used instead.
#
# It can share the server with other sites, so it adds and never changes theirs: its own nginx
# site file, its own system user (hms), database (hms_app), Redis database (5) and port (8031).
# It stops with a message, changing nothing, if any of those is taken by something else. Any of
# them can be changed for one run: PORT=8040 bash install.sh ...
set -euo pipefail

DOMAIN=${1:-}
EMAIL=${2:-}
[ -n "$DOMAIN" ] || { echo "Usage: bash install.sh <domain> <email for the HTTPS certificate>" >&2; exit 1; }
SITE=${SITE:-hms}
PORT=${PORT:-8031}
REDIS_DB=${REDIS_DB:-5}
DB=${DB:-hms_app}
ROOT=${ROOT:-/srv/hms}
REPO=${REPO:-https://github.com/Rabbi-2529/hospital-managment-software.git}
BRANCH=${BRANCH:-main}
LICENCE_FILE=${LICENCE_FILE:-$PWD/hms-licence.txt}
LICENCE_KEY=""

say()  { printf '\n\033[1;32m== %s\033[0m\n' "$*"; }
stop() { printf '\n\033[1;31m!! %s\033[0m\n' "$*" >&2; exit 1; }
as_hms() { sudo -u hms bash -c "set -a; . $ROOT/.env.production; set +a; cd $ROOT/app && $*"; }

sudo -v || stop "This needs sudo."

say "Checking the server"
. /etc/os-release
[ "${VERSION_ID:-}" = "24.04" ] || echo "   Note: written for Ubuntu 24.04, this is ${PRETTY_NAME:-unknown}."
on80=$(sudo ss -Htlnp 'sport = :80' | grep -o 'users:(("[^"]*' | head -1 | cut -d'"' -f2 || true)
if [ -n "$on80" ] && [ "$on80" != "nginx" ]; then
    stop "Port 80 belongs to '$on80', not nginx. Tell whoever set this up; the script only knows nginx."
fi
if sudo ss -Htln "sport = :$PORT" | grep -q . && ! systemctl is-active --quiet hms-web; then
    stop "Port $PORT is used by another program. Change PORT at the top of this script and run it again."
fi
if [ -e /etc/nginx/sites-enabled ] && grep -rlsw "server_name.*$DOMAIN" /etc/nginx/sites-enabled | grep -vx "/etc/nginx/sites-enabled/$SITE" | grep -q .; then
    stop "Another nginx site already answers to $DOMAIN: $(grep -rlsw "server_name.*$DOMAIN" /etc/nginx/sites-enabled | grep -vx "/etc/nginx/sites-enabled/$SITE")"
fi
free -m | awk '/^Mem:/ { if ($7 < 700) print "   Note: only " $7 " MB of memory free; the system wants about 700 MB." }'
df -BM --output=avail / | tail -1 | awk '{ if ($1+0 < 3000) print "   Note: only " $1 " free on the disk; keep 3 GB free." }'

say "Installing what is missing (anything already installed is left as it is)"
need=()
for pkg in git python3-venv python3-dev postgresql redis-server nginx certbot python3-certbot-nginx; do
    dpkg -s "$pkg" >/dev/null 2>&1 || need+=("$pkg")
done
if [ ${#need[@]} -gt 0 ]; then
    echo "   Installing: ${need[*]}"
    sudo apt-get update -qq
    sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq "${need[@]}"
fi
sudo systemctl enable --now postgresql redis-server nginx >/dev/null 2>&1 || true
if command -v ufw >/dev/null && sudo ufw status | grep -q "Status: active"; then
    sudo ufw allow 'Nginx Full' >/dev/null  # the firewall is on: let the web in, and nothing else
fi

say "System user and folders"
id hms >/dev/null 2>&1 || sudo useradd --system --home-dir "$ROOT" --shell /usr/sbin/nologin hms
sudo mkdir -p "$ROOT/releases" "$ROOT/media" "$ROOT/staticfiles" /var/backups/hms /var/lib/hms
sudo chown hms:hms "$ROOT" "$ROOT/releases" "$ROOT/media" "$ROOT/staticfiles" /var/backups/hms /var/lib/hms
sudo chmod 755 "$ROOT"

say "Getting the newest code from GitHub ($BRANCH)"
stamp=$(date +%Y%m%d-%H%M%S)
sudo -u hms git clone -q --depth 1 --branch "$BRANCH" "$REPO" "$ROOT/releases/$stamp"
echo "   $(sudo -u hms git -C "$ROOT/releases/$stamp" log -1 --format='%h %s')"
[ -f "$LICENCE_FILE" ] || LICENCE_FILE="$ROOT/releases/$stamp/deploy/server/licences/$DOMAIN.licence"
[ -f "$LICENCE_FILE" ] && LICENCE_KEY=$(tr -d ' \r\n' < "$LICENCE_FILE")
if ! sudo test -f "$ROOT/.env.production" && [ -z "$LICENCE_KEY" ]; then
    stop "No licence key: deploy/server/licences/$DOMAIN.licence is missing from the code."
fi
[ -d "$ROOT/venv" ] || sudo -u hms python3 -m venv "$ROOT/venv"
sudo -u hms "$ROOT/venv/bin/pip" install -q --upgrade pip
sudo -u hms "$ROOT/venv/bin/pip" install -q -r "$ROOT/releases/$stamp/requirements/prod.txt"

first_time=no
if ! sudo test -f "$ROOT/.env.production"; then
    first_time=yes
    say "Database and settings (first time)"
    if sudo -u postgres psql -tAc "select 1 from pg_database where datname='$DB'" | grep -q 1; then
        stop "A database called $DB already exists but this script has no settings for it. Ask before going on."
    fi
    dbpass=$(openssl rand -hex 24)
    if sudo -u postgres psql -tAc "select 1 from pg_roles where rolname='$DB'" | grep -q 1; then
        sudo -u postgres psql -qc "alter role $DB with login password '$dbpass'"
    else
        sudo -u postgres psql -qc "create role $DB with login password '$dbpass'"
    fi
    sudo -u postgres createdb -O "$DB" "$DB"
    py="$ROOT/venv/bin/python"
    secret=$($py -c 'import secrets; print(secrets.token_urlsafe(64))')
    fernet=$($py -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())')
    digest=$($py -c 'import secrets; print(secrets.token_urlsafe(48))')
    sudo -u hms tee "$ROOT/.env.production" >/dev/null <<ENV
# Written by install.sh on $(date -I). Keep a copy of the three keys somewhere safe, away from
# the backups: without FIELD_ENCRYPTION_KEYS a backup's national IDs and bank details are unreadable.
DJANGO_SETTINGS_MODULE=config.settings.prod
DEBUG=False
SECRET_KEY=$secret
FIELD_ENCRYPTION_KEYS=$fernet
FIELD_DIGEST_KEY=$digest
BASE_DOMAIN=$DOMAIN
ALLOWED_HOSTS=$DOMAIN,127.0.0.1,localhost
TENANT_SUBDOMAINS_ENABLED=False
CUSTOM_DOMAINS_ENABLED=False
DATABASE_URL=postgres://$DB:$dbpass@127.0.0.1:5432/$DB
REDIS_URL=redis://127.0.0.1:6379/$REDIS_DB
CELERY_TASK_ALWAYS_EAGER=False
TRUSTED_PROXIES=1
FORWARDED_ALLOW_IPS=127.0.0.1
MEDIA_ROOT=$ROOT/media
STATIC_ROOT=$ROOT/staticfiles
MEDIA_ACCEL_REDIRECT=/protected-media/
UPLOAD_MAX_MB=25
SESSION_IDLE_MINUTES=30
BACKUP_DIR=/var/backups/hms
TIME_ZONE=Asia/Dhaka
LOG_LEVEL=INFO
GUNICORN_WORKERS=3
LICENCE_KEY=$LICENCE_KEY
# Outgoing email (password resets, reports): fill in and run the script again.
EMAIL_HOST=localhost
EMAIL_PORT=587
EMAIL_HOST_USER=
EMAIL_HOST_PASSWORD=
EMAIL_USE_TLS=True
DEFAULT_FROM_EMAIL=no-reply@$DOMAIN
ENV
    sudo chmod 600 "$ROOT/.env.production"
elif [ -n "$LICENCE_KEY" ] && ! sudo grep -qF "LICENCE_KEY=$LICENCE_KEY" "$ROOT/.env.production"; then
    say "New licence key"
    sudo sed -i "s|^LICENCE_KEY=.*|LICENCE_KEY=$LICENCE_KEY|" "$ROOT/.env.production"
fi

say "Database changes, static files, translations"
sudo ln -sfn "$ROOT/releases/$stamp" "$ROOT/app"
as_hms "$ROOT/venv/bin/python manage.py migrate --noinput"
[ "$first_time" = yes ] && as_hms "$ROOT/venv/bin/python manage.py seed_plans"
as_hms "$ROOT/venv/bin/python manage.py collectstatic --noinput -v 0"
as_hms "$ROOT/venv/bin/python manage.py translations compile" >/dev/null
as_hms "$ROOT/venv/bin/python manage.py check --deploy --fail-level ERROR" | tail -3

say "Services"
for unit in hms-web.service hms-worker.service hms-beat.service hms-backup.service hms-backup.timer; do
    sed "s/127\.0\.0\.1:8000/127.0.0.1:$PORT/" "$ROOT/app/deploy/systemd/$unit" | sudo tee "/etc/systemd/system/$unit" >/dev/null
done
sudo systemctl daemon-reload
if systemctl is-active --quiet hms-web; then
    # A restart, not a reload: gunicorn keeps the folder it started in, so a
    # reload would go on serving the previous release.
    sudo systemctl restart hms-web hms-worker hms-beat
else
    sudo systemctl enable --now hms-web hms-worker hms-beat hms-backup.timer
fi

say "nginx site for $DOMAIN"
site=/etc/nginx/sites-available/$SITE
if ! sudo test -f "$site"; then
    sudo tee "$site" >/dev/null <<NGINX
# $DOMAIN -- the hospital system (written by install.sh; certbot adds HTTPS below).
upstream hms_app { server 127.0.0.1:$PORT fail_timeout=0; keepalive 16; }

server {
    listen 80;
    listen [::]:80;
    server_name $DOMAIN;

    client_max_body_size 30m;
    access_log /var/log/nginx/hms.access.log;
    error_log  /var/log/nginx/hms.error.log warn;
    gzip on;
    gzip_types text/css application/javascript application/json image/svg+xml;

    location /static/ {
        alias $ROOT/staticfiles/;
        expires 30d;
        access_log off;
    }
    # Uploads go out only after Django has checked who is asking.
    location /protected-media/ {
        internal;
        alias $ROOT/media/;
        add_header X-Content-Type-Options nosniff;
    }
    location / {
        proxy_pass http://hms_app;
        proxy_http_version 1.1;
        proxy_set_header Connection "";
        proxy_set_header Host \$host;
        proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto \$scheme;
        proxy_read_timeout 120s;
        proxy_redirect off;
    }
}
NGINX
    sudo ln -sfn "$site" /etc/nginx/sites-enabled/$SITE
fi
# Sites written before app builds could be uploaded in the console take 30 MB at most, too
# little for a desktop installer. Give them the bigger limit for that one page, once.
if ! sudo grep -q "location /platform/apps/" "$site"; then
    echo "   Letting the console take app builds up to 400 MB"
    block=$(mktemp)
    cat > "$block" <<'BLOCK'
    # App builds put up in the console (Settings -> Apps to download) are far bigger than any
    # other upload: a desktop installer is 80 to 120 MB. Only this page takes them.
    location /platform/apps/ {
        client_max_body_size 400m;
        proxy_pass http://hms_app;
        proxy_http_version 1.1;
        proxy_set_header Connection "";
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_read_timeout 300s;
        proxy_redirect off;
    }

BLOCK
    sudo cp "$site" "/var/backups/hms/nginx-$SITE-$(date +%Y%m%d-%H%M%S)"
    sudo awk -v f="$block" 'BEGIN { while ((getline l < f) > 0) b = b l "\n" }
        /^    location \/ \{/ && !done { printf "%s", b; done = 1 } { print }' "$site" > "$block.site"
    if grep -q "location /platform/apps/" "$block.site" && sudo cp "$block.site" "$site" && sudo nginx -t -q 2>/dev/null; then
        :
    else
        sudo cp "$(ls -1t /var/backups/hms/nginx-$SITE-* | head -1)" "$site"
        echo "   Could not add it; the site is as it was. Uploads over 30 MB still need a link."
    fi
    rm -f "$block" "$block.site"
fi
sudo cp "$ROOT/app/deploy/logrotate/hms" /etc/logrotate.d/hms
sudo nginx -t -q || stop "nginx does not accept the new site; nothing was reloaded. Send the message above."
sudo systemctl reload nginx

say "HTTPS certificate"
if ! sudo test -d "/etc/letsencrypt/live/$DOMAIN"; then
    if [ -n "$EMAIL" ]; then account=(-m "$EMAIL"); else account=(--register-unsafely-without-email); fi
    sudo certbot --nginx -d "$DOMAIN" --redirect --agree-tos --non-interactive "${account[@]}" \
        || echo "   No certificate yet: is $DOMAIN pointing at this server? Run the script again later."
fi

say "Checking it answers"
sleep 3
if curl -fsS -o /dev/null -H "Host: $DOMAIN" -H "X-Forwarded-Proto: https" "http://127.0.0.1:$PORT/healthz"; then
    if sudo test -d "/etc/letsencrypt/live/$DOMAIN"; then
        echo "   The system is up at https://$DOMAIN"
    else
        echo "   The system is up at http://$DOMAIN, but has no HTTPS certificate yet (see above)."
        echo "   Until it has one, https://$DOMAIN may show another site on this server."
    fi
else
    echo "   It did not answer yet. Look at: sudo journalctl -u hms-web -n 50"
fi

# Keep the three newest releases.
ls -1dt "$ROOT"/releases/* | tail -n +4 | xargs -r sudo rm -rf

if [ "$first_time" = yes ]; then
    cat <<DONE

Next, once only: make the platform owner's account (you choose the password):

  cd $ROOT/app && sudo -u hms bash -c 'set -a; . $ROOT/.env.production; set +a; $ROOT/venv/bin/python manage.py createsuperuser'

Then sign in at https://$DOMAIN/accounts/login/ and add the first hospital under Hospitals.
Save a copy of $ROOT/.env.production somewhere safe (it holds the encryption keys).
DONE
fi
