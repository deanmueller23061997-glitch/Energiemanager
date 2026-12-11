#!/bin/sh
# Installation auf Raspberry Pi OS / Debian / Ubuntu. Aufruf: sudo sh installieren.sh
set -eu
[ "$(id -u)" -eq 0 ] || { echo "Bitte mit sudo ausführen."; exit 1; }
ZIEL=/opt/energiemanager
apt-get update -qq && apt-get install -y -qq python3-venv avahi-daemon >/dev/null
id energie >/dev/null 2>&1 || useradd --system --home /var/lib/energiemanager --create-home energie
V=$(sed -n 's/^__version__ = "\(.*\)"/\1/p' energiemanager_box/__init__.py)
# Jede Version in eigenem Ordner; "aktuell" zeigt auf die laufende (Updates schalten nur den Symlink um).
mkdir -p "$ZIEL/versionen"
rm -rf "$ZIEL/versionen/$V"   # nie in einen vom Dienst vorbereiteten Pfad (z. B. Symlink) kopieren
mkdir "$ZIEL/versionen/$V" && cp -r energiemanager_box requirements.txt "$ZIEL/versionen/$V"/
ln -sfn "versionen/$V" "$ZIEL/aktuell"
# Der Dienst darf neue Versionen ablegen und umschalten. Die venv liegt außerhalb und gehört root;
# installiert wird nur aus diesem Installationsordner, nie aus Dateien, die der Dienst ändern kann.
chown energie "$ZIEL" "$ZIEL/versionen"
VENV=/opt/energiemanager-venv
python3 -m venv --clear "$VENV" && "$VENV/bin/pip" install -q -r requirements.txt
cat > /etc/systemd/system/energiemanager.service <<UNIT
[Unit]
Description=Energiemanager
After=network-online.target
Wants=network-online.target

[Service]
User=energie
WorkingDirectory=$ZIEL/aktuell
ExecStart=/opt/energiemanager-venv/bin/python -m energiemanager_box --port 80 --daten /var/lib/energiemanager
Environment=EM_INSTALLATION=$ZIEL
# Update-Quelle (signierte update.json); leer = keine Updates:
Environment=EM_UPDATE_URL=
AmbientCapabilities=CAP_NET_BIND_SERVICE
NoNewPrivileges=true
ProtectSystem=strict
ProtectHome=true
ReadWritePaths=/var/lib/energiemanager $ZIEL
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
UNIT
hostnamectl set-hostname energiemanager   # erreichbar als http://energiemanager.local
systemctl daemon-reload && systemctl enable --now energiemanager avahi-daemon
echo "Fertig. Im Browser öffnen: http://energiemanager.local"
sleep 3   # der Dienst legt den Code beim ersten Start an
if [ -f /var/lib/energiemanager/einrichtungscode.txt ]; then
  echo "Einrichtungscode für das erste Passwort: $(cat /var/lib/energiemanager/einrichtungscode.txt)"
fi
