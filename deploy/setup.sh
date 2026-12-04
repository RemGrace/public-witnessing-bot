#!/bin/sh
# Debian/Ubuntu, as root. Safe to run again: it also updates the code.
#   sh setup.sh
# Then for each group: /etc/stand-bot/<name>.env (+ the service account key), and
#   systemctl enable --now stand-bot@<name>
set -e
APP=/opt/public-witnessing-bot

# 1 GB of memory is tight for pip: add swap once
if ! swapon --show | grep -q .; then
  fallocate -l 1G /swapfile && chmod 600 /swapfile && mkswap /swapfile && swapon /swapfile
  echo '/swapfile none swap sw 0 0' >> /etc/fstab
fi

apt-get update -q
apt-get install -y -q git python3-venv fonts-dejavu-core
id standbot >/dev/null 2>&1 || useradd --system --home "$APP" --shell /usr/sbin/nologin standbot

if [ -d "$APP/.git" ]; then git -C "$APP" pull -q; else git clone -q https://github.com/RemGrace/public-witnessing-bot "$APP"; fi
[ -d "$APP/.venv" ] || python3 -m venv "$APP/.venv"
"$APP/.venv/bin/pip" install -q -r "$APP/requirements.txt"

install -m 644 "$APP/deploy/stand-bot@.service" /etc/systemd/system/
install -d -m 750 -g standbot /etc/stand-bot
systemctl daemon-reload
# running bots pick up the new code
systemctl list-units --plain --no-legend 'stand-bot@*' | awk '{print $1}' | xargs -r systemctl restart
echo ok
