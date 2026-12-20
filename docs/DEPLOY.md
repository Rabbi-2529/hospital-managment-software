# Deploying

Two supported ways to run this in production. Both put a proxy in front (Caddy or nginx),
run Django under gunicorn, Celery for background jobs, PostgreSQL and Redis.

| | Docker Compose | systemd on a VM |
|---|---|---|
| Files | `Dockerfile`, `docker-compose.yml`, `deploy/caddy/Caddyfile` | `deploy/systemd/*`, `deploy/nginx/hms.conf`, `deploy/deploy.sh` |
| Certificates | Caddy, by itself | certbot (wildcard via DNS) |
| Custom domains | on demand, automatic | one certificate per domain, by hand |

## 1. DNS

Hospitals live at `<slug>.example.com`. Point both the bare domain and a wildcard at the server:

```
example.com.      A     203.0.113.10
*.example.com.    A     203.0.113.10
```

A hospital that wants its own name (`care.lakeview.com.bd`) adds a CNAME to `example.com`; see
[TENANT_ONBOARDING.md](TENANT_ONBOARDING.md).

## 2. Settings

Copy `.env.production.example` to `.env.production` on the server, fill it in and `chmod 600` it.
At least: `SECRET_KEY` (64 random characters), `BASE_DOMAIN`, `ALLOWED_HOSTS`, the database
password, `TRUSTED_PROXIES=1`, the mail server. `manage.py check --deploy` must report no issues.

What production turns on (`config/settings/prod.py`): HTTPS redirect, HSTS for a year with
subdomains and preload, secure and HTTP-only cookies, `X-Frame-Options: DENY`, the
content-security policy (`apps/core/security.py`), Redis cache, logs to stdout, uploads handed to
the proxy through `X-Accel-Redirect` once Django has checked who is asking.

## 3a. Docker Compose

```bash
git clone <repo> /srv/hms && cd /srv/hms
cp .env.production.example .env.production   # then edit it
docker compose build
docker compose up -d
docker compose exec web python manage.py createsuperuser   # the platform owner
docker compose exec web python manage.py install_licence <key>   # or LICENCE_KEY in .env.production
```

**A licence key.** A copy records nothing until a key is in force: every page opens, nothing new
is saved, and no hospital can be created. Put the key you were given in `LICENCE_KEY`, run
`install_licence`, or paste it in the console under **Operations → Licence**.

Services: `db` (PostgreSQL 16), `redis`, `web` (gunicorn; migrates on start), `worker`, `beat`,
`backup` (nightly `backup_db --media`), `caddy` (ports 80 and 443). `docker compose --profile scan
up -d` adds ClamAV; then set `UPLOAD_SCANNER=apps.core.uploads.clamd` and `CLAMD_HOST=clamav`.

**Wildcard certificate.** Caddy needs the DNS challenge for `*.example.com`, which means a Caddy
build with your DNS provider's module (the Caddyfile uses Cloudflare: set `CLOUDFLARE_API_TOKEN`).
Without one, remove the `*.{$BASE_DOMAIN}` name from the first site block: on-demand TLS then
issues each hospital subdomain its own certificate on first visit, which works too.

**Updating:** `git pull && docker compose build && docker compose up -d`. Compose replaces one
container at a time; the web container migrates before it starts answering.

## 3b. systemd on a VM (Ubuntu 24.04)

**Shortcut:** `deploy/server/install.sh` does everything below for one domain, on a new server
or one shared with other sites. It fetches the code from GitHub, with the licence key in
`deploy/server/licences/<domain>.licence`; run `bash install.sh <domain> you@example.com`, and
again to update. `PORT`, `REDIS_DB`, `DB` and `SITE` can be set for a run when the defaults
(8031, 5, `hms_app`, `hms`) are taken. `hms-iglweb.sh` is the same with hms.iglweb.com's settings.

Set `MEDIA_ROOT=/srv/hms/media` and `STATIC_ROOT=/srv/hms/staticfiles` in `.env.production`: the
nginx site serves them from there, and they then survive a new release.

```bash
sudo apt install python3.12-venv postgresql redis-server nginx certbot python3-certbot-dns-cloudflare
sudo useradd --system --home /srv/hms --shell /bin/bash hms
sudo -u hms git clone <repo> /srv/hms/app
sudo -u hms python3.12 -m venv /srv/hms/venv
sudo -u hms /srv/hms/venv/bin/pip install -r /srv/hms/app/requirements/prod.txt
sudo -u postgres createuser hms --pwprompt && sudo -u postgres createdb -O hms hms
sudo mkdir -p /srv/hms/media /var/backups/hms && sudo chown hms: /srv/hms/media /var/backups/hms
# /srv/hms/.env.production from .env.production.example, with DATABASE_URL=postgres://hms:...@localhost/hms
```

First start:

```bash
cd /srv/hms/app && set -a && . /srv/hms/.env.production && set +a
sudo -u hms -E /srv/hms/venv/bin/python manage.py migrate
sudo -u hms -E /srv/hms/venv/bin/python manage.py seed_plans
sudo -u hms -E /srv/hms/venv/bin/python manage.py collectstatic --noinput
sudo -u hms -E /srv/hms/venv/bin/python manage.py translations compile
sudo -u hms -E /srv/hms/venv/bin/python manage.py createsuperuser
sudo -u hms -E /srv/hms/venv/bin/python manage.py install_licence <key>
sudo cp deploy/systemd/hms-* /etc/systemd/system/ && sudo systemctl daemon-reload
sudo systemctl enable --now hms-web hms-worker hms-beat hms-backup.timer
```

Certificates and nginx:

```bash
sudo certbot certonly --dns-cloudflare --dns-cloudflare-credentials /root/cloudflare.ini \
     -d example.com -d '*.example.com'
sudo cp deploy/nginx/hms.conf /etc/nginx/sites-available/hms   # replace example.com
sudo ln -s /etc/nginx/sites-available/hms /etc/nginx/sites-enabled/ && sudo nginx -t && sudo systemctl reload nginx
sudo cp deploy/logrotate/hms /etc/logrotate.d/hms
```

nginx serves `/static/` from `staticfiles/` (WhiteNoise serves them too, if nginx is left out)
and `/protected-media/` only internally. Gunicorn and Celery log to the journal:
`journalctl -u hms-web -f`.

**Updating, with no dropped requests:** `sudo -u hms /srv/hms/app/deploy/deploy.sh [tag]`. It backs
up, checks out the ref, installs, migrates, collects static files, then `systemctl reload hms-web`
(gunicorn HUP: new workers on the new code before the old ones finish) and restarts the workers.
Migrations must work while the old code is still running: add columns nullable first, remove them
a release later. To roll back, run it again with the previous tag.

## 4. Backups

`manage.py backup_db [--media]` writes to `BACKUP_DIR` (pg_dump custom format, or a gzipped
SQLite copy) and keeps a rota: the newest copy of each of the last 7 days, 4 weeks and 6 months
(`--daily/--weekly/--monthly`). `hms-backup.timer` runs it at 02:30 and then `restore_drill`.

Copy `BACKUP_DIR` off the machine (rclone, restic, an object store): a backup on the same disk
is not a backup.

**Restore drill.** `manage.py restore_drill` proves the newest copy can be read. For a full
drill on PostgreSQL, keep an empty database for it and run
`manage.py restore_drill --into hms_drill`. Do it once a month and write down how long it took.

**Restoring for real:**

```bash
sudo systemctl stop hms-web hms-worker hms-beat
sudo -u postgres dropdb hms && sudo -u postgres createdb -O hms hms
sudo -u hms pg_restore --no-owner -d hms /var/backups/hms/db-YYYYMMDD-HHMMSS.pgdump
sudo -u hms tar -xzf /var/backups/hms/media-YYYYMMDD-HHMMSS.tar.gz -C /srv/hms --strip-components=0
sudo systemctl start hms-web hms-worker hms-beat
```

## 5. Encryption keys

National IDs, passport and bank account numbers and gateway passwords are stored encrypted. Make
two keys once, put them in `.env.production`, and **keep a copy somewhere other than the backups**
(a password manager, a sealed envelope): a backup without its keys is unreadable, and a backup
with its keys beside it is the data in the clear.

```bash
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"   # FIELD_ENCRYPTION_KEYS
python -c "import secrets; print(secrets.token_urlsafe(48))"                                # FIELD_DIGEST_KEY
```

Without them the app derives keys from `SECRET_KEY` and `check --deploy` warns (`hms.W001`): then
changing `SECRET_KEY` would make every encrypted value unreadable. Set the keys before the first
hospital goes live. An installation that already ran without them prints its derived key with

```bash
python manage.py shell -c "from apps.core.crypto import _derived; print(_derived(b'hms-field-encryption').decode())"
```

then sets `FIELD_ENCRYPTION_KEYS=<new>,<that derived key>` and a new `FIELD_DIGEST_KEY`, restarts,
and runs `rotate_field_keys` (steps 2 and 3 below).

**Rotating a key:**

1. Make a new key and put it **in front**: `FIELD_ENCRYPTION_KEYS=<new>,<old>`. Restart. Everything
   still reads (every key decrypts), new values use the new key.
2. `python manage.py rotate_field_keys` writes every value again with the new key and works out the
   national-ID fingerprints again (also the step after changing `FIELD_DIGEST_KEY`).
3. Take a backup, then remove the old key: `FIELD_ENCRYPTION_KEYS=<new>`. Keep the old key with the
   backups taken before step 2, which still need it.

## 6. One hospital's data

- `manage.py tenant_export --tenant <slug> [--output file.zip]`: every row the hospital owns as
  JSON, its uploaded files, and a manifest. Passwords and key digests are left out.
- `manage.py tenant_purge --tenant <slug>` lists what would go; add `--confirm <slug>` to delete it
  for good (`--export-to file.zip` exports first). It stops, deleting nothing, if any other
  hospital's row points at the one being removed.

## 7. Security checklist

- [ ] `check --deploy` clean; `DEBUG=False`; a fresh `SECRET_KEY`.
- [ ] `FIELD_ENCRYPTION_KEYS` and `FIELD_DIGEST_KEY` set, and a copy kept apart from the backups.
- [ ] `TRUSTED_PROXIES` matches the number of proxies (sign-in limits count by address).
- [ ] `CSP_REPORT_ONLY=True` for the first week if you add scripts from other hosts, then off.
- [ ] `SESSION_IDLE_MINUTES` suits the wards (30 by default).
- [ ] ClamAV running and `UPLOAD_SCANNER` set, if hospitals upload files from outside.
- [ ] Backups copied off the machine, and a restore drill done.
- [ ] The audit trail (Administration → Audit trail) is reviewed by each hospital's admin.

## 8. CI

`.github/workflows/ci.yml` runs black and ruff, then on PostgreSQL: missing migrations,
`check --deploy`, translations, and the test suite with coverage (it fails under 70%).
