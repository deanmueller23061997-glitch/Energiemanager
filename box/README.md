# Energiemanager-Box (Version 3, eigenständig)

Läuft ohne Home Assistant auf einem kleinen Rechner im Heimnetz und wird im Browser bedient: `http://energiemanager.local`. Gleiche Regellogik wie die Home-Assistant-Integration.

## Was sie kann

- **Ersteinrichtung mit Assistent:** Passwort festlegen, Heimnetz durchsuchen, Vorschläge prüfen, Fehlendes ergänzen, Probelauf. Geräte, die die Suche nicht findet, lassen sich per IP-Adresse hinzufügen.
- **Geräte direkt ansprechen, ohne Cloud:**
  - Wechselrichter, Zähler, Speicher über **SunSpec/Modbus TCP** (Fronius, SMA, Kostal, SolarEdge und viele weitere; im Wechselrichter „Modbus TCP“ einschalten)
  - Wärmepumpe (SG Ready) und weitere Geräte über **Shelly**-Relais und -Steckdosen (Gen1 und Gen2+)
- **Börsenstrompreis** (aWATTar) und **PV-Prognose** (Forecast.Solar), beide kostenlos und freiwillig
- **Akku-Ladeleistung steuern** (SunSpec-Modell 124, z. B. Fronius): Reicht die Prognose, lädt der Akku vormittags nur, was sonst über dem Einspeiselimit abgeregelt würde – die Mittagsspitzen gehen in den Akku statt in die Abregelung. Die Begrenzung hat eine Rückfallzeit von 15 Minuten: Fällt die Box aus, lädt der Wechselrichter von selbst wieder normal.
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

Getestet gegen simulierte Geräte (SunSpec-Wechselrichter mit Zähler, Batterie und Speichersteuerung, Shelly Gen2): `pytest tests`. Noch nicht an echter Hardware erprobt.

Geplant: Wallbox (go-e, OCPP), Anbindung an Home Assistant per MQTT, Akku-Ladebegrenzung über SunSpec-Modell 802/Herstellerregister, sichere Updates.
