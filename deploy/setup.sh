#!/bin/sh
# Debian/Ubuntu, as root. One checkout per bot, so updating one never restarts another.
#   sh setup.sh <name> [git ref]
# <name> = the bot instance: code in /opt/pwb-<name>, config in /etc/stand-bot/<name>.env,
# service stand-bot@<name>. Default ref: tag "prod" for the instance named prod, origin/main for any other.
# Safe to run again: it updates the code and restarts only this instance.
# First time for an instance: create /etc/stand-bot/<name>.env (+ the service account key), then
#   systemctl enable --now stand-bot@<name>
set -e
NAME=${1:?usage: setup.sh <name> [git ref]}
REF=${2:-}
[ -n "$REF" ] || { [ "$NAME" = prod ] && REF=prod || REF=origin/main; }
APP=/opt/pwb-$NAME
REPO=https://github.com/RemGrace/public-witnessing-bot

# 1 GB of memory is tight for pip: add swap once
if ! swapon --show | grep -q .; then
  fallocate -l 1G /swapfile && chmod 600 /swapfile && mkswap /swapfile && swapon /swapfile
  echo '/swapfile none swap sw 0 0' >> /etc/fstab
fi

if ! command -v git >/dev/null || ! python3 -c 'import venv, ensurepip' 2>/dev/null; then
  apt-get update -q && apt-get install -y -q git python3-venv fonts-dejavu-core
fi
id standbot >/dev/null 2>&1 || useradd --system --home /var/lib/stand-bot --shell /usr/sbin/nologin standbot

[ -d "$APP/.git" ] || git clone -q "$REPO" "$APP"
git -C "$APP" fetch -q --tags --force origin
git -C "$APP" checkout -q --detach "$REF"
[ -d "$APP/.venv" ] || python3 -m venv "$APP/.venv"
"$APP/.venv/bin/pip" install -q -r "$APP/requirements.txt"

install -m 644 "$APP/deploy/stand-bot@.service" /etc/systemd/system/
install -d -m 750 -g standbot /etc/stand-bot
systemctl daemon-reload
# keep the previous state file: a bad release can be rolled back together with it
[ -f "/var/lib/stand-bot/$NAME.pickle" ] && cp -p "/var/lib/stand-bot/$NAME.pickle" "/var/lib/stand-bot/$NAME.pickle.bak"
if systemctl is-enabled -q "stand-bot@$NAME" 2>/dev/null; then systemctl restart "stand-bot@$NAME"; fi
echo "ok $NAME $(git -C "$APP" log --oneline -1)"
