#!/bin/bash
# server/install-server.sh must keep hand-made settings when it runs again. Needs no
# root: runs that part of the installer on files in a temporary folder.
set -eu
cd "$(dirname "$0")/../server"
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
U=$T/lorachatd.service; D=$U.d/local.conf
part=$(sed -n '/^# --- keep settings/,/^# --- end keep settings/p' install-server.sh | sed "s#^UNIT=.*#UNIT=$U#")
[ -n "$part" ]
run() { bash -euc "$part" >/dev/null; cmp -s lorachatd.service "$U" || { echo "FAIL: unit not installed"; exit 1; }; }
run; [ ! -e "$D" ]                                       # first install: nothing to keep
run; [ ! -e "$D" ]                                       # again, unit untouched
sed -i 's#^ExecStart#Environment=LORACHAT_PORT=/dev/ttyACM0\n&#' "$U"
run; [ "$(cat "$D")" = "[Service]
Environment=LORACHAT_PORT=/dev/ttyACM0" ] || { echo "FAIL: setting not moved"; exit 1; }
sed -i 's#^ExecStart#Environment=LORACHAT_PORT=/dev/other\n&#' "$U"
run; grep -q ttyACM0 "$D" || { echo "FAIL: own file changed"; exit 1; }
echo "install settings tests passed"
