#!/bin/sh
# lorachat GPS installer - run on the CardputerZero from the unpacked repo (cardputer/ folder).
#   ./install.sh            install / update
#   ./install.sh --remove   remove the app (logs in ~/lorachat and settings are kept)
#   ./install.sh --remove-batteryguard / --remove-poweroff   remove those extras
set -e
cd "$(dirname "$0")"
H="$HOME"
APP="$H/lorachat-gps"
D=/usr/share/APPLaunch/applications/cz-lorachat-gps.desktop
I=/usr/share/APPLaunch/share/images/cz-lorachat-gps.png
PD=/usr/share/APPLaunch/applications/cz-poweroff.desktop
PI=/usr/share/APPLaunch/share/images/cz-poweroff.png

if [ "$1" = "--remove" ]; then
    sudo rm -f /usr/local/bin/cz-lorachat-gps "$D" "$I"
    echo "(the battery guard and the Power off app stay: ./install.sh --remove-batteryguard / --remove-poweroff)"
    rm -rf "$APP"
    systemctl --user restart APPLaunch 2>/dev/null || true
    echo "Removed. Logs kept in $H/lorachat, settings in $H/.config/lorachat-gps"
    exit 0
fi

if [ "$1" = "--remove-poweroff" ]; then
    sudo rm -f /usr/local/bin/cz-poweroff "$PD" "$PI"
    systemctl --user restart APPLaunch 2>/dev/null || true
    echo "Power off app removed."
    exit 0
fi

if [ "$1" = "--remove-batteryguard" ]; then
    sudo systemctl disable --now cz-batteryguard 2>/dev/null || true
    sudo rm -f /usr/local/bin/cz-batteryguard /etc/systemd/system/cz-batteryguard.service
    sudo systemctl daemon-reload
    echo "Battery guard removed."
    exit 0
fi

# needs: python3 spidev, gpiod 2.x, smbus, serial, PIL, numpy, evdev (all on the stock image)
python3 -c "import spidev, gpiod, smbus, serial, PIL, numpy, evdev" || {
    echo "Missing Python modules (python3-spidev python3-libgpiod python3-smbus python3-serial python3-pil python3-numpy python3-evdev)"; exit 1; }
for g in spi gpio i2c input video dialout; do
    id -nG | grep -qw "$g" || echo "WARNING: $(id -un) is not in group '$g'"
done

mkdir -p "$APP"
install -m 644 lorachat_gps.py "$APP/lorachat_gps.py"
sed "s|@HOME@|$H|g" launcher/cz-lorachat-gps > /tmp/cz-lorachat-gps.$$
sudo install -m 755 /tmp/cz-lorachat-gps.$$ /usr/local/bin/cz-lorachat-gps
rm -f /tmp/cz-lorachat-gps.$$
# Power off app: confirmation screen, then a clean systemctl poweroff
sudo install -m 755 poweroff/cz-poweroff /usr/local/bin/cz-poweroff
# Restart the launcher only when an entry is new or changed: a restart closes
# whatever app is open.
if cmp -s launcher/cz-lorachat-gps.desktop "$D" && cmp -s launcher/cz-lorachat-gps.png "$I" &&
   cmp -s poweroff/cz-poweroff.desktop "$PD" && cmp -s poweroff/cz-poweroff.png "$PI"; then
    echo "Launcher entries unchanged (no launcher restart). Quit and reopen 'lorachat GPS' to use the new version."
else
    sudo install -m 644 launcher/cz-lorachat-gps.desktop "$D"
    sudo install -m 644 launcher/cz-lorachat-gps.png "$I"
    sudo install -m 644 poweroff/cz-poweroff.desktop "$PD"
    sudo install -m 644 poweroff/cz-poweroff.png "$PI"
    echo "Restarting the M5 launcher (closes any open app)..."
    systemctl --user restart APPLaunch 2>/dev/null || true
fi
# Battery guard: clean shutdown at 5 % (warning from 8 %), for the whole device
sudo install -m 755 batteryguard/cz-batteryguard /usr/local/bin/cz-batteryguard
sudo install -m 644 batteryguard/cz-batteryguard.service /etc/systemd/system/cz-batteryguard.service
sudo systemctl daemon-reload
sudo systemctl enable cz-batteryguard >/dev/null 2>&1
sudo systemctl restart cz-batteryguard
echo "Battery guard running (journalctl -u cz-batteryguard, /var/log/cz-batteryguard.csv)."
echo "Installed. Open 'lorachat GPS' from the launcher. Logs: $H/lorachat/"
echo "'Power off' in the launcher: clean shutdown, then slide the switch off."
