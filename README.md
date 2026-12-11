# Energiemanager

Zwei Varianten mit derselben Regellogik:

- **Home-Assistant-Integration** (dieser Ordner `custom_components`, Installation über HACS) – siehe unten
- **Eigenständige Box ohne Home Assistant** – siehe [`box/README.md`](box/README.md)

## Home-Assistant-Integration (Version 2)

Regelbasierter Energiemanager: nutzt PV-Überschuss für Wärmepumpe (SG Ready), Wallbox und weitere Geräte, lädt den Akku vorausschauend und reagiert auf den Börsenstrompreis. Herstellerneutral, alles lokal.

## Installation

**Über HACS (empfohlen):** In HACS unter ⋮ → Benutzerdefinierte Repositories die Adresse `https://github.com/deanmueller23061997-glitch/Energiemanager` als „Integration“ hinzufügen, „Energiemanager“ installieren und Home Assistant neu starten.

**Von Hand:** Den Ordner `custom_components/energiemanager` nach `/config/custom_components/` kopieren (z. B. mit dem Add-on „Samba share“: Mac im Finder mit ⌘K → `smb://homeassistant.local`, Windows im Explorer `\\homeassistant.local`) und Home Assistant neu starten.

## Einrichten

Einstellungen → Geräte & Dienste → Integration hinzufügen → **Energiemanager**. Der Assistent sucht die Geräte, füllt Erkanntes vor und führt in sieben Schritten durch: Stromzähler, Akku, Sonne und Preis, Wärmepumpe, Wallbox, weiteres Gerät, Probelauf.

**Später ändern:** Einstellungen → Geräte & Dienste → Energiemanager → **Konfigurieren**. Dort jede Komponente einzeln ändern, „Neu suchen“, dann „Speichern“.

## Dashboard-Karte

Die Karte wird automatisch geladen. Dashboard bearbeiten → Karte hinzufügen → „Energiemanager“, oder im YAML:

```yaml
type: custom:energiemanager-card
```

## Automatisch erkannt

| Art | Hersteller / Integration |
|---|---|
| Wechselrichter, Speicher | Fronius, SMA, Huawei SUN2000/LUNA2000 (HACS), Sungrow SH (Modbus-Paket), Kostal Plenticore, E3/DC, Enphase Envoy |
| Wallbox | go-e (API v2, HACS), Wallbox Pulsar/Commander, Zaptec (HACS) |
| Prognose, Preis | Forecast.Solar, Nord Pool, EPEX Spot (HACS) |

Mit Hinweis statt Steuerung: SolarEdge-Cloud (zu langsam für Live-Steuerung), Easee und KEBA (nur über Dienste steuerbar, noch nicht unterstützt), Tesla Wall Connector (nur Anzeige). Alles andere wählt man im Assistenten selbst aus, z. B. einen Stromleser am Zähler.

Die Wärmepumpe wird nie automatisch erkannt: SG Ready läuft über ein Relais, dessen Zweck Home Assistant nicht kennt.

## Entitäten

- `sensor.energiemanager_status` – Klartext-Status, Attribute für die Karte
- `sensor.energiemanager_uberschuss` – verfügbarer Überschuss in W
- `sensor.energiemanager_preismodus` – negativ / günstig / normal / teuer
- `switch.energiemanager_automatik` – aus = nur beobachten

## Sicherheit

Startet im Probelauf (schaltet nichts, schreibt nur ins Protokoll). Fällt die Netzmessung aus, wird nichts geschaltet. Wärmepumpe mit 30 Minuten Mindestlaufzeit, Ein- und Ausschalten erst nach 5 Minuten stabiler Lage.

## Test

`pytest tests` (mit `pytest-homeassistant-custom-component`) prüft Erkennung, Assistent, Steuerung und Änderungsdialog in einem echten Home Assistant.
