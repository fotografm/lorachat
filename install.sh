#!/bin/bash
# install.sh - install the lorachat terminal launcher on a Debian/Ubuntu machine
# that has the Heltec V3 (LoRa simple chat firmware) on a USB serial port.
# Run as root:  ./install.sh
set -eu
cd "$(dirname "$0")"
if [ "$(id -u)" != 0 ]; then echo "Run as root (sudo ./install.sh)"; exit 1; fi
command -v python3 >/dev/null || { apt-get update -q; apt-get install -y -q python3; }
install -m 755 lorachat /usr/local/bin/lorachat
echo "Installed /usr/local/bin/lorachat. Run: lorachat [port]   (default /dev/ttyUSB0)"
echo "Non-root users need to be in group dialout: usermod -aG dialout USER"
