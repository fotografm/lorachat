#!/bin/bash
# install-server.sh - install the always-on lorachat service (lorachatd) on a
# Debian 13 machine or container with the Heltec V3 on /dev/ttyUSB0.
# Web pages: :80 landing, :8081 map, :8082 chat, :8083 signal log. Data: /var/lib/lorachat.
# Run as root from the repository:  server/install-server.sh
set -eu
cd "$(dirname "$0")"
if [ "$(id -u)" != 0 ]; then echo "Run as root"; exit 1; fi
apt-get update -q
apt-get install -y -q python3-serial python3-aiohttp picocom
mkdir -p /opt/lorachat/web
install -m 755 lorachatd.py /opt/lorachat/lorachatd.py
install -m 644 web/*.html web/*.js /opt/lorachat/web/
install -m 755 ../lorachat /usr/local/bin/lorachat
# --- keep settings (tests/test_install_conf.sh runs this part)
UNIT=/etc/systemd/system/lorachatd.service
# This installer replaces the unit. Settings written into it by hand (LORACHAT_PORT...)
# move to a drop-in file, which is never touched again.
own=$(grep -s '^Environment=.*LORACHAT_' $UNIT || true)
if [ -n "$own" ] && [ ! -e $UNIT.d/local.conf ]; then
    mkdir -p $UNIT.d
    printf '[Service]\n%s\n' "$own" > $UNIT.d/local.conf
    echo "Moved your settings to $UNIT.d/local.conf"
fi
install -m 644 lorachatd.service $UNIT
# --- end keep settings
systemctl daemon-reload
systemctl enable lorachatd
systemctl restart lorachatd
sleep 2
systemctl --no-pager --lines=5 status lorachatd || true
echo "Pages: http://<this host>/ (landing), :8081 (map), :8082 (chat), :8083 (signal log). Terminal: lorachat"
