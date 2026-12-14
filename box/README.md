# Energiemanager-Box (Version 3, eigenständig)

Läuft ohne Home Assistant auf einem kleinen Rechner im Heimnetz und wird im Browser bedient: `http://energiemanager.local`. Gleiche Regellogik wie die Home-Assistant-Integration.

## Was sie kann

- **Ersteinrichtung mit Assistent:** Passwort festlegen, Heimnetz durchsuchen, Vorschläge prüfen, Fehlendes ergänzen, Probelauf. Geräte, die die Suche nicht findet, lassen sich per IP-Adresse hinzufügen.
- **Geräte direkt ansprechen, ohne Cloud:**
  - Wechselrichter, Zähler, Speicher über **SunSpec/Modbus TCP** (Fronius, SMA, Kostal, SolarEdge und viele weitere; im Wechselrichter „Modbus TCP“ einschalten)
  - Wärmepumpe (SG Ready) und weitere Geräte über **Shelly**-Relais und -Steckdosen (Gen1 und Gen2+)
  - Wallbox **go-e Charger** über die lokale HTTP-API v2: lädt das Auto mit Überschuss, Ladestrom passt sich an (in der go-e-App „lokale HTTP-API v2“ einschalten)
- **Börsenstrompreis** (aWATTar) und **PV-Prognose** (Forecast.Solar), beide kostenlos und freiwillig
- **Akku-Ladeleistung steuern** (SunSpec-Modell 124, z. B. Fronius): Reicht die Prognose, lädt der Akku vormittags nur, was sonst über dem Einspeiselimit abgeregelt würde – die Mittagsspitzen gehen in den Akku statt in die Abregelung. Die Begrenzung hat eine Rückfallzeit von 15 Minuten: Fällt die Box aus, lädt der Wechselrichter von selbst wieder normal.
- **Später ändern:** „Geräte“ → Komponente ändern → Speichern
- Web-App lässt sich auf dem Handy zum Home-Bildschirm hinzufügen

## Home Assistant (optional)

Die Box läuft weiter eigenständig; Home Assistant kann zusätzlich mitlesen und die Automatik schalten.

1. In Home Assistant das Add-on **Mosquitto** (MQTT-Broker) und die **MQTT-Integration** einrichten, im Add-on einen Benutzer anlegen.
2. In der Web-App „Geräte“ → „Home Assistant“ → „Ändern“: Broker-Adresse (meist die von Home Assistant), Port (1883), Benutzer, Passwort → „Speichern“. Empfohlen: „Verschlüsselt (TLS)“ (siehe unten).
3. Der **Energiemanager** erscheint per MQTT-Discovery automatisch als Gerät mit: Status, Überschuss (W), Preismodus, Hausverbrauch (W), Schalter Automatik, Probelauf. Ist die Box aus, zeigt Home Assistant sie als „nicht verfügbar“.

Topics: Discovery `homeassistant/device/<id>/config`, Zustand `energiemanager/<id>/zustand` (JSON), Verfügbarkeit `energiemanager/<id>/verfuegbar`, Automatik `energiemanager/<id>/automatik/setzen` (`ON`/`OFF`). Die `<id>` steht in `<daten>/mqtt_id.txt`. Ist der Broker nicht erreichbar, regelt die Box normal weiter und verbindet sich von selbst neu. Das Broker-Passwort liegt in `konfig.json` und wird der Web-App nie angezeigt.

**Verschlüsselt (TLS):** Ohne TLS gehen Benutzer, Passwort und Befehle im Klartext durchs Heimnetz. Mit „Verschlüsselt (TLS)“ verbindet sich die Box auf Port 8883 und prüft immer das Zertifikat des Brokers – Kette **und** Hostname. Die Broker-Adresse muss daher genau so eingetragen werden, wie sie im Zertifikat steht (Name oder IP-Adresse). Einen Schalter „Zertifikat nicht prüfen“ gibt es bewusst nicht: Dann könnte sich jedes Gerät im Netz als Broker ausgeben und das Passwort abgreifen.
- **Mosquitto-Add-on in Home Assistant:** In der Konfiguration des Add-ons Zertifikat und Schlüssel aus dem Ordner `/ssl` eintragen (`certfile`, `keyfile`) und das Add-on neu starten; der TLS-Port ist 8883. Ein Zertifikat einer öffentlichen Stelle (z. B. Let's Encrypt über das gleichnamige Add-on) wird ohne weiteres Zutun akzeptiert – dann als Broker-Adresse den Namen aus dem Zertifikat eintragen.
- **Selbst erstelltes Zertifikat:** Den Inhalt des eigenen CA-Zertifikats (`ca.crt`, Text ab `-----BEGIN CERTIFICATE-----`) in „Eigenes CA-Zertifikat“ einfügen. Dann gilt **nur** diese CA. Das Broker-Zertifikat muss die Broker-Adresse als „Subject Alternative Name“ enthalten (z. B. `DNS:homeassistant.local` oder `IP:192.168.178.20`).
- Schlägt die Prüfung fehl, regelt die Box normal weiter, verbindet sich nicht und schreibt den Grund ins Log (`journalctl -u energiemanager`), z. B. „certificate verify failed: IP address mismatch“.

## Installation

**Raspberry Pi / Mini-PC mit Raspberry Pi OS, Debian oder Ubuntu:** Ordner `box` auf das Gerät kopieren, dann `sudo sh installieren.sh`. Danach `http://energiemanager.local` öffnen. Das Skript zeigt am Ende den **Einrichtungscode** an.

**Docker (NAS, Heimserver):**
```
docker build -t energiemanager box
docker run -d --network host -v energiemanager:/daten --restart unless-stopped energiemanager
```
Dann `http://<IP-des-Servers>:8080`. Den Einrichtungscode zeigt `docker logs <container>`.

## Ruhezustand

Bei Ausfall der Netzmessung, bei „Automatik aus“, im Probelauf, bei einem Fehler und beim Beenden stellt die Box einmal den Ruhezustand her: Akku ohne Ladegrenze, SG-Ready-Relais und Steckdose aus (Wärmepumpe im Normalbetrieb), Wallbox neutral (lädt nach ihren eigenen Einstellungen). Abgewählte Geräte werden ebenso zurückgesetzt. Das ist der einzige Schreibzugriff im Probelauf. Fällt die Box selbst schlagartig aus (z. B. Stromausfall), hebt der Wechselrichter die Ladegrenze nach spätestens 15 Minuten selbst auf; eine gerade pausierte go-e-Wallbox bleibt bis zum Neustart der Box pausiert.

## Sicherheit

- **Einrichtungscode:** Das erste Passwort lässt sich nur mit dem Einrichtungscode setzen (12 Zeichen, z. B. `K7QF-M2XA-9TRD`), sonst könnte jeder im Heimnetz die Box übernehmen. Die Box erzeugt ihn beim ersten Start, schreibt ihn ins Log und nach `<daten>/einrichtungscode.txt` (nur für den Dienst lesbar) und löscht die Datei, sobald das Passwort gesetzt ist.
  **Seriengeräte:** Code vorab festlegen und auf den Aufkleber drucken – entweder Datei `einrichtungscode.txt` vor dem ersten Start in den Datenordner legen (`/var/lib/energiemanager`, Besitzer `energie`) oder Umgebungsvariable `EM_EINRICHTUNGSCODE` setzen (systemd: `Environment=`, Docker: `-e`). Groß-/Kleinschreibung und Bindestriche spielen bei der Eingabe keine Rolle.
- **Passwort** als scrypt-Hash, Sitzungs-Cookie nur für die Box (`HttpOnly`, `SameSite=Strict`).
- **Anmeldesperre:** nach 10 Fehlversuchen (Passwort oder Einrichtungscode) ist die IP 15 Minuten gesperrt.
- Dienst läuft als eigener Benutzer ohne Root-Rechte. Nur fürs Heimnetz gedacht – nicht ins Internet freigeben.
- Startet im Probelauf. Fällt die Netzmessung aus, wird nichts geschaltet. Wärmepumpe mit 30 Minuten Mindestlaufzeit.
- Schwachstellen melden, Reaktionszeiten, Update-Zusage: [SECURITY.md](SECURITY.md) (Entwurf). Software-Stückliste: `sbom.cdx.json` (neu erzeugen mit `python werkzeuge/sbom.py > sbom.cdx.json`, sobald sich `requirements.txt` ändert).

## Updates

Updates sind signiert (Ed25519) und werden vor der Installation geprüft: Signatur der Beschreibung, SHA-256 des Pakets, keine älteren Versionen, Archiv ohne `..`, absolute Pfade oder Links. Jede Version liegt in `/opt/energiemanager/versionen/<version>`, der Symlink `/opt/energiemanager/aktuell` zeigt auf die laufende.

- **Einschalten:** in `/etc/systemd/system/energiemanager.service` `Environment=EM_UPDATE_URL=https://…/update.json` eintragen, dann `sudo systemctl daemon-reload && sudo systemctl restart energiemanager`.
- **In der Web-App:** „Geräte“ zeigt unten die laufende Version und, falls vorhanden, „Update auf a.b.c verfügbar“ mit „Jetzt aktualisieren“ (mit Bestätigung). Die Box installiert, startet neu und die Seite lädt sich danach selbst neu; anschließend neu anmelden (Sitzungen gelten nur bis zum Neustart). Sind Updates nicht eingeschaltet (kein Release-Schlüssel oder keine `EM_UPDATE_URL`), steht dort nur die Version; unter Docker ein Hinweis auf das neue Image.
- **Schnittstelle** (angemeldet): `GET /api/update` liefert `version`, `neu` (neuere, gültig signierte Version oder `null`), `installierbar`, `hinweis`, bei gestörter Quelle `fehler` (Status 502). `POST /api/update` installiert; danach beendet sich der Dienst und systemd startet die neue Version.
- **Zurück auf die alte Version:** `sudo ln -sfn versionen/3.0.0 /opt/energiemanager/aktuell && sudo systemctl restart energiemanager`.
- Braucht ein Update neue Python-Pakete, lehnt die Box es ab – dann neu mit `installieren.sh` installieren. Docker: neues Image bauen.

**Release erstellen (Hersteller, auf dem eigenen Rechner):**
```
python werkzeuge/release_signieren.py schluessel ~/geheim/release.pem   # einmalig; öffentlichen Schlüssel in update.py eintragen
python werkzeuge/release_signieren.py paket ~/geheim/release.pem --ziel dist   # Version aus energiemanager_box/__init__.py
```
`dist/update.json` und `dist/energiemanager-<version>.tar.gz` auf den Update-Server legen. Der private Schlüssel gehört nie ins Repository (`*.pem` ist in `.gitignore`) – offline sichern; geht er verloren, können ausgelieferte Boxen keine Updates mehr annehmen.

## Stand und nächste Schritte

Getestet gegen simulierte Geräte (SunSpec-Wechselrichter mit Zähler, Batterie und Speichersteuerung, Shelly Gen2, go-e Charger) sowie Einrichtungscode, Sperre, Updates mit manipulierten Paketen und Home Assistant gegen einen echten MQTT-Broker (mosquitto, auch mit TLS und per openssl erzeugter Test-CA; ohne mosquitto übersprungen): `pytest tests`. Noch nicht an echter Hardware erprobt.

Geplant: weitere Wallboxen (OCPP), Phasenumschaltung, Akku-Ladebegrenzung über SunSpec-Modell 802/Herstellerregister, MQTT-Anmeldung per Client-Zertifikat.
