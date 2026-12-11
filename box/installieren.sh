#!/bin/sh
# Installation auf Raspberry Pi OS / Debian / Ubuntu. Aufruf: sudo sh installieren.sh
set -eu
[ "$(id -u)" -eq 0 ] || { echo "Bitte mit sudo ausführen."; exit 1; }
ZIEL=/opt/energiemanager
apt-get update -qq && apt-get install -y -qq python3-venv avahi-daemon >/dev/null
id energie >/dev/null 2>&1 || useradd --system --home /var/lib/energiemanager --create-home energie
mkdir -p "$ZIEL" && cp -r energiemanager_box requirements.txt "$ZIEL"/
python3 -m venv "$ZIEL/venv" && "$ZIEL/venv/bin/pip" install -q -r "$ZIEL/requirements.txt"
cat > /etc/systemd/system/energiemanager.service <<UNIT
[Unit]
Description=Energiemanager
After=network-online.target
Wants=network-online.target

[Service]
User=energie
WorkingDirectory=$ZIEL
ExecStart=$ZIEL/venv/bin/python -m energiemanager_box --port 80 --daten /var/lib/energiemanager
AmbientCapabilities=CAP_NET_BIND_SERVICE
NoNewPrivileges=true
ProtectSystem=strict
ProtectHome=true
ReadWritePaths=/var/lib/energiemanager
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
UNIT
hostnamectl set-hostname energiemanager   # erreichbar als http://energiemanager.local
systemctl daemon-reload && systemctl enable --now energiemanager avahi-daemon
echo "Fertig. Im Browser öffnen: http://energiemanager.local"
