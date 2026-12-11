# Energiemanager-Box (Version 3, eigenständig)

Läuft ohne Home Assistant auf einem kleinen Rechner im Heimnetz und wird im Browser bedient: `http://energiemanager.local`. Gleiche Regellogik wie die Home-Assistant-Integration.

## Was sie kann

- **Ersteinrichtung mit Assistent:** Passwort festlegen, Heimnetz durchsuchen, Vorschläge prüfen, Fehlendes ergänzen, Probelauf. Geräte, die die Suche nicht findet, lassen sich per IP-Adresse hinzufügen.
- **Geräte direkt ansprechen, ohne Cloud:**
  - Wechselrichter, Zähler, Speicher über **SunSpec/Modbus TCP** (Fronius, SMA, Kostal, SolarEdge und viele weitere; im Wechselrichter „Modbus TCP“ einschalten)
  - Wärmepumpe (SG Ready) und weitere Geräte über **Shelly**-Relais und -Steckdosen (Gen1 und Gen2+)
  - Wallbox **go-e Charger** über die lokale HTTP-API v2: lädt das Auto mit Überschuss, Ladestrom passt sich an (in der go-e-App „lokale HTTP-API v2“ einschalten)
- **Börsenstrompreis** (aWATTar) und **PV-Prognose** (Forecast.Solar), beide kostenlos und freiwillig
- **Später ändern:** „Geräte“ → Komponente ändern → Speichern
- Web-App lässt sich auf dem Handy zum Home-Bildschirm hinzufügen

## Installation

**Raspberry Pi / Mini-PC mit Raspberry Pi OS, Debian oder Ubuntu:** Ordner `box` auf das Gerät kopieren, dann `sudo sh installieren.sh`. Danach `http://energiemanager.local` öffnen.

**Docker (NAS, Heimserver):**
```
docker build -t energiemanager box
docker run -d --network host -v energiemanager:/daten --restart unless-stopped energiemanager
```
Dann `http://<IP-des-Servers>:8080`.

## Sicherheit

Zugang nur mit Passwort (scrypt-Hash), Sitzungs-Cookie nur für die Box, Dienst läuft als eigener Benutzer ohne Root-Rechte. Startet im Probelauf. Fällt die Netzmessung aus, wird nichts geschaltet. Wärmepumpe mit 30 Minuten Mindestlaufzeit.

## Stand und nächste Schritte

Getestet gegen simulierte Geräte (SunSpec-Wechselrichter mit Zähler und Batterie, Shelly Gen2, go-e Charger): `pytest tests`. Noch nicht an echter Hardware erprobt.

Geplant: weitere Wallboxen (OCPP), Phasenumschaltung, Anbindung an Home Assistant per MQTT, Begrenzung der Akku-Ladeleistung, sichere Updates.
