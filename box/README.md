# Energiemanager-Box (Version 3, eigenständig)

Läuft ohne Home Assistant auf einem kleinen Rechner im Heimnetz und wird im Browser bedient: `http://energiemanager.local`. Gleiche Regellogik wie die Home-Assistant-Integration.

## Was sie kann

- **Ersteinrichtung mit Assistent:** Passwort festlegen, Heimnetz durchsuchen, Vorschläge prüfen, Fehlendes ergänzen, Probelauf. Geräte, die die Suche nicht findet, lassen sich per IP-Adresse hinzufügen.
- **Geräte direkt ansprechen, ohne Cloud:**
  - Wechselrichter, Zähler, Speicher über **SunSpec/Modbus TCP** (Fronius, SMA, Kostal, SolarEdge und viele weitere; im Wechselrichter „Modbus TCP“ einschalten)
  - Wärmepumpe (SG Ready) und weitere Geräte über **Shelly**-Relais und -Steckdosen (Gen1 und Gen2+)
  - Wallbox **go-e Charger** über die lokale HTTP-API v2: lädt das Auto mit Überschuss, Ladestrom passt sich an (in der go-e-App „lokale HTTP-API v2“ einschalten)
  - Wallboxen mit **OCPP 1.6J** (Easee, Wallbox, Alfen, ABL, Compleo, Zaptec Go, Heidelberg mit Modul …): die Box ist selbst der OCPP-Server, siehe unten
- **Börsenstrompreis** (aWATTar) und **PV-Prognose** (Forecast.Solar), beide kostenlos und freiwillig
- **Akku-Ladeleistung steuern** (SunSpec-Modell 124, z. B. Fronius): Reicht die Prognose, lädt der Akku vormittags nur, was sonst über dem Einspeiselimit abgeregelt würde – die Mittagsspitzen gehen in den Akku statt in die Abregelung. Die Begrenzung hat eine Rückfallzeit von 15 Minuten: Fällt die Box aus, lädt der Wechselrichter von selbst wieder normal.
- **Später ändern:** „Geräte“ → Komponente ändern → Speichern
- Web-App lässt sich auf dem Handy zum Home-Bildschirm hinzufügen

## Wallbox über OCPP 1.6J

Die Box nimmt OCPP-Verbindungen im Heimnetz an Port **8887** an (ändern mit `--ocpp-port`, `0` schaltet aus).

1. In der Wallbox bzw. im Hersteller-Portal als OCPP-Server (Central System, CSMS) `ws://<IP-der-Box>:8887/` eintragen. Die genaue Adresse zeigt der Assistent im Schritt „Wallbox“. Die meisten Wallboxen hängen ihre Kennung (ChargePointId, oft die Seriennummer) selbst an, sonst `ws://<IP-der-Box>:8887/<Kennung>` eintragen. Kennung nur aus Buchstaben, Ziffern, `.`, `_`, `-`.
2. Im Assistenten „OCPP-Wallboxen neu suchen“ → Wallbox auswählen → Speichern. Erst dann nimmt die Box die Wallbox an; nicht eingetragene Kennungen werden abgewiesen (die Wallbox meldet sich alle 30 s erneut und wird nach dem Speichern angenommen).

**Easee:** OCPP wird über das Easee-Konto eingeschaltet (Easee-Portal bzw. Easee-API „local-ocpp“: `connectivityMode` `DualProtocol`, URL `ws://<IP-der-Box>:8887/`, Firmware ab 344). Die Seriennummer wird als Kennung angehängt. Easee lädt erst nach Freigabe (RFID/App) – die Box startet den Ladevorgang dann selbst (RemoteStartTransaction).

Gesteuert wird über ein Ladeprofil in Ampere (`TxDefaultProfile`, Grenze 0 = Pause), das nach 15 Minuten abläuft und alle 7,5 Minuten erneuert wird: Fällt die Box aus, lädt die Wallbox danach wieder nach ihren eigenen Einstellungen. Im Ruhezustand löscht die Box ihr Profil (`ClearChargingProfile`). Leistung und Strom liest sie aus den MeterValues (`Power.Active.Import`, `Current.Import`) und stellt das bei der Anmeldung der Wallbox ein. Ohne TLS und Passwort (OCPP-Sicherheitsprofil 0) – nur im Heimnetz betreiben, Port 8887 nicht ins Internet freigeben.

## Home Assistant (optional)

Die Box läuft weiter eigenständig; Home Assistant kann zusätzlich mitlesen und die Automatik schalten.

1. In Home Assistant das Add-on **Mosquitto** (MQTT-Broker) und die **MQTT-Integration** einrichten, im Add-on einen Benutzer anlegen.
2. In der Web-App „Geräte“ → „Home Assistant“ → „Ändern“: Broker-Adresse (meist die von Home Assistant), Port (1883), Benutzer, Passwort → „Speichern“.
3. Der **Energiemanager** erscheint per MQTT-Discovery automatisch als Gerät mit: Status, Überschuss (W), Preismodus, Hausverbrauch (W), Schalter Automatik, Probelauf. Ist die Box aus, zeigt Home Assistant sie als „nicht verfügbar“.

Topics: Discovery `homeassistant/device/<id>/config`, Zustand `energiemanager/<id>/zustand` (JSON), Verfügbarkeit `energiemanager/<id>/verfuegbar`, Automatik `energiemanager/<id>/automatik/setzen` (`ON`/`OFF`). Die `<id>` steht in `<daten>/mqtt_id.txt`. Ist der Broker nicht erreichbar, regelt die Box normal weiter und verbindet sich von selbst neu. Das Broker-Passwort liegt in `konfig.json` und wird der Web-App nie angezeigt.

## Installation

**Raspberry Pi / Mini-PC mit Raspberry Pi OS, Debian oder Ubuntu:** Ordner `box` auf das Gerät kopieren, dann `sudo sh installieren.sh`. Danach `http://energiemanager.local` öffnen. Das Skript zeigt am Ende den **Einrichtungscode** an.

**Docker (NAS, Heimserver):**
```
docker build -t energiemanager box
docker run -d --network host -v energiemanager:/daten --restart unless-stopped energiemanager
```
Dann `http://<IP-des-Servers>:8080`. Den Einrichtungscode zeigt `docker logs <container>`.

## Ruhezustand

Bei Ausfall der Netzmessung, bei „Automatik aus“, im Probelauf, bei einem Fehler und beim Beenden stellt die Box einmal den Ruhezustand her: Akku ohne Ladegrenze, SG-Ready-Relais und Steckdose aus (Wärmepumpe im Normalbetrieb), Wallbox neutral (lädt nach ihren eigenen Einstellungen; OCPP: Ladeprofil gelöscht). Abgewählte Geräte werden ebenso zurückgesetzt. Das ist der einzige Schreibzugriff im Probelauf. Fällt die Box selbst schlagartig aus (z. B. Stromausfall), hebt der Wechselrichter die Ladegrenze nach spätestens 15 Minuten selbst auf; eine gerade pausierte go-e-Wallbox bleibt bis zum Neustart der Box pausiert, eine OCPP-Wallbox lädt nach spätestens 15 Minuten wieder normal.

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
- **Prüfen / installieren** (angemeldet): `GET /api/update` zeigt eine neuere Version, `POST /api/update` installiert sie; danach beendet sich der Dienst und systemd startet die neue Version. Eine Anzeige in der Web-App gibt es noch nicht.
- **Zurück auf die alte Version:** `sudo ln -sfn versionen/3.0.0 /opt/energiemanager/aktuell && sudo systemctl restart energiemanager`.
- Braucht ein Update neue Python-Pakete, lehnt die Box es ab – dann neu mit `installieren.sh` installieren. Docker: neues Image bauen.

**Release erstellen (Hersteller, auf dem eigenen Rechner):**
```
python werkzeuge/release_signieren.py schluessel ~/geheim/release.pem   # einmalig; öffentlichen Schlüssel in update.py eintragen
python werkzeuge/release_signieren.py paket ~/geheim/release.pem --ziel dist   # Version aus energiemanager_box/__init__.py
```
`dist/update.json` und `dist/energiemanager-<version>.tar.gz` auf den Update-Server legen. Der private Schlüssel gehört nie ins Repository (`*.pem` ist in `.gitignore`) – offline sichern; geht er verloren, können ausgelieferte Boxen keine Updates mehr annehmen.

## Stand und nächste Schritte

Getestet gegen simulierte Geräte (SunSpec-Wechselrichter mit Zähler, Batterie und Speichersteuerung, Shelly Gen2, go-e Charger, OCPP-1.6J-Wallbox) sowie Einrichtungscode, Sperre, Updates mit manipulierten Paketen und Home Assistant gegen einen echten MQTT-Broker (mosquitto, sonst übersprungen): `pytest tests`. Noch nicht an echter Hardware erprobt.

Geplant: OCPP mit Passwort (Sicherheitsprofil 1) und TLS, Phasenumschaltung, MQTT verschlüsselt (TLS), Akku-Ladebegrenzung über SunSpec-Modell 802/Herstellerregister, Update-Anzeige in der Web-App.
