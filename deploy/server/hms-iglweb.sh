#!/usr/bin/env bash
# hms.iglweb.com: install.sh with this server's settings, which it shares with three other sites.
#
#   bash hms-iglweb.sh you@example.com
set -euo pipefail
script=$(mktemp)
curl -fsSL "https://raw.githubusercontent.com/Rabbi-2529/hospital-managment-software/${BRANCH:-main}/deploy/server/install.sh" -o "$script"
SITE=hms-iglweb PORT=8031 REDIS_DB=5 bash "$script" hms.iglweb.com "${1:-}"
rm -f "$script"
