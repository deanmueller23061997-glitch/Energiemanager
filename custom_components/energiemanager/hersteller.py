"""Herstellertabelle und automatische Erkennung über die Entitäts-Registry.

Zuordnung über Plattform + translation_key bzw. das Ende der unique_id. Beides ist
sprachunabhängig, anders als Entitäts-IDs und Anzeigenamen.
Stand der Kennungen: Quellcode der Integrationen, Dezember 2026.
Vorzeichen intern: Netz + = Bezug, Akku + = Laden.
"""
from __future__ import annotations

from dataclasses import dataclass

# Wechselrichter / Speicher. "netz"/"akku": entweder ein Wert mit Vorzeichen ("wert", "vz")
# oder zwei positive Werte ("plus", "minus"). vz None = Richtung nicht gesichert, Nutzer prüft.
WECHSELRICHTER = [
    {"name": "Fronius", "plattform": "fronius", "pv": "power_photovoltaics",
     "netz": {"plus": "power_grid_import", "minus": "power_grid_export"},
     "akku": {"soc": "state_of_charge", "plus": "power_battery_charge", "minus": "power_battery_discharge"}},
    {"name": "SMA", "plattform": "sma", "pv": "pv_power",
     "netz": {"plus": "metering_power_absorbed", "minus": "metering_power_supplied"},
     "akku": {"soc": "battery_soc_total", "plus": "battery_power_charge_total", "minus": "battery_power_discharge_total"}},
    {"name": "Huawei SUN2000 / LUNA2000", "plattform": "huawei_solar", "pv": "input_power",
     "netz": {"wert": "power_meter_active_power", "vz": -1},
     "akku": {"soc": "storage_state_of_capacity", "wert": "storage_charge_discharge_power", "vz": 1}},
    {"name": "Sungrow SH (Modbus-Paket)", "plattform": "modbus", "pv": "sg_total_dc_power",
     "netz": {"wert": "sg_meter_active_power", "vz": 1},
     "akku": {"soc": "sg_battery_level", "wert": "sg_battery_power", "vz": -1}},
    {"name": "Kostal Plenticore", "plattform": "kostal_plenticore", "pv": "devices:local_Dc_P",
     "netz": {"wert": "devices:local_Grid_P", "vz": 1},
     "akku": {"soc": "devices:local:battery_SoC", "wert": "devices:local:battery_P", "vz": None}},
    {"name": "E3/DC", "plattform": "e3dc", "pv": "pv_power",
     "netz": {"wert": "grid_power", "vz": 1},
     "akku": {"soc": "battery_soc", "wert": "battery_power", "vz": -1}},
    {"name": "Enphase Envoy", "plattform": "enphase_envoy", "pv": "production",
     "netz": {"wert": "balanced_net_consumption", "vz": 1},
     "akku": {"soc": "battery_level"}},
    {"name": "SolarEdge (Cloud)", "plattform": "solaredge",
     "hinweis": "Die Cloud liefert nur alle 15 Minuten neue Werte. Für die Live-Steuerung eine lokale "
                "Modbus-Integration nutzen und die Sensoren selbst auswählen."},
]

# Wallboxen. "schalter": Schalter oder Auswahlfeld (mit Optionen an/aus).
WALLBOXEN = [
    {"name": "go-e Charger", "plattform": "goecharger_api2",
     "schalter": {"key": "frc", "an": "2", "aus": "1"}, "strom": "amp", "auto": "car"},
    {"name": "Wallbox Pulsar / Commander", "plattform": "wallbox",
     "schalter": {"key": "pause_resume"}, "strom": "maximum_charging_current"},
    {"name": "Zaptec", "plattform": "zaptec",
     "schalter": {"key": "charger_operation_mode"}, "strom": "available_current"},
    {"name": "Easee", "plattform": "easee",
     "hinweis": "Der Ladestrom lässt sich bei Easee nur über einen Dienst einstellen. Das unterstützt "
                "der Energiemanager noch nicht."},
    {"name": "KEBA KeContact", "plattform": "keba",
     "hinweis": "KEBA wird nur über Dienste gesteuert. Das unterstützt der Energiemanager noch nicht."},
    {"name": "Tesla Wall Connector", "plattform": "tesla_wall_connector",
     "hinweis": "Die Integration zeigt nur Werte an und kann das Laden nicht steuern."},
]

PROGNOSE = [("forecast_solar", "energy_production_today_remaining")]
PREIS = [("nordpool", "current_price"), ("epex_spot", None)]


@dataclass
class Eintrag:
    """Das Nötige aus einem Registry-Eintrag."""
    entity_id: str
    plattform: str
    unique_id: str
    translation_key: str | None = None
    einheit: str | None = None
    aktiv: bool = True


def passt(e: Eintrag, key: str) -> bool:
    uid = e.unique_id or ""
    return e.translation_key == key or uid == key or uid.endswith(("_" + key, "-" + key)) \
        or uid.startswith(key + "-")


def finde(eintraege: list[Eintrag], plattform: str, key: str | None, domain: str = "sensor"):
    for e in eintraege:
        if e.plattform == plattform and e.entity_id.startswith(domain + ".") and (key is None or passt(e, key)):
            return e
    return None


def erkenne(eintraege: list[Eintrag]) -> tuple[dict, list[str], list[str]]:
    """Liefert (Vorschläge für die Konfiguration, gefundene Hersteller, Hinweise)."""
    v: dict = {}
    gefunden, hinweise = [], []

    for h in WECHSELRICHTER:
        if not any(e.plattform == h["plattform"] for e in eintraege):
            continue
        if "hinweis" in h:
            hinweise.append(f"{h['name']}: {h['hinweis']}")
            continue
        treffer = False
        n = h["netz"]
        if "wert" in n and (e := finde(eintraege, h["plattform"], n["wert"])):
            v.setdefault("sensor_netz", e.entity_id)
            v.setdefault("netz_umkehren", n["vz"] == -1)
            treffer = True
        elif "plus" in n:
            a, b = finde(eintraege, h["plattform"], n["plus"]), finde(eintraege, h["plattform"], n["minus"])
            if a and b:
                v.setdefault("sensor_netz_bezug", a.entity_id)
                v.setdefault("sensor_netz_einspeisung", b.entity_id)
                treffer = True
        if h.get("pv") and (e := finde(eintraege, h["plattform"], h["pv"])):
            v.setdefault("sensor_pv", e.entity_id)
        a = h["akku"]
        if e := finde(eintraege, h["plattform"], a["soc"]):
            v.setdefault("sensor_soc", e.entity_id)
            if "wert" in a and (w := finde(eintraege, h["plattform"], a["wert"])):
                v.setdefault("sensor_akku_leistung", w.entity_id)
                v.setdefault("akku_umkehren", a["vz"] == -1)
                if a["vz"] is None:
                    hinweise.append(f"{h['name']}: Richtung der Akkuleistung bitte prüfen. "
                                    "Beim Laden muss der Wert positiv sein, sonst „Vorzeichen umkehren“ wählen.")
            elif "plus" in a:
                p, m = finde(eintraege, h["plattform"], a["plus"]), finde(eintraege, h["plattform"], a["minus"])
                if p and m:
                    v.setdefault("sensor_akku_laden", p.entity_id)
                    v.setdefault("sensor_akku_entladen", m.entity_id)
        if treffer:
            gefunden.append(h["name"])
        inaktiv = [e.entity_id for e in eintraege if e.plattform == h["plattform"] and not e.aktiv
                   and e.entity_id in v.values()]
        if inaktiv:
            hinweise.append(f"{h['name']}: {', '.join(inaktiv)} ist in Home Assistant deaktiviert und muss "
                            "dort aktiviert werden.")

    for h in WALLBOXEN:
        if not any(e.plattform == h["plattform"] for e in eintraege):
            continue
        if "hinweis" in h:
            hinweise.append(f"{h['name']}: {h['hinweis']}")
            continue
        s = h["schalter"]
        sw = finde(eintraege, h["plattform"], s["key"], "select" if "an" in s else "switch")
        st = finde(eintraege, h["plattform"], h["strom"], "number")
        if sw and st:
            v.setdefault("wb_schalter", sw.entity_id)
            v.setdefault("wb_strom", st.entity_id)
            if "an" in s:
                v.setdefault("wb_option_an", s["an"])
                v.setdefault("wb_option_aus", s["aus"])
            if h.get("auto") and (au := finde(eintraege, h["plattform"], h["auto"], "binary_sensor")):
                v.setdefault("wb_auto", au.entity_id)
            gefunden.append(h["name"])

    for plattform, key in PROGNOSE:
        if e := finde(eintraege, plattform, key):
            v.setdefault("sensor_prognose_rest", e.entity_id)
            gefunden.append("Forecast.Solar")
    for plattform, key in PREIS:
        e = finde(eintraege, plattform, key)
        if e and (e.einheit or "").endswith("/kWh"):
            v.setdefault("sensor_preis", e.entity_id)
            v.setdefault("preis_in_euro", not e.einheit.lower().startswith("ct"))
            gefunden.append({"nordpool": "Nord Pool", "epex_spot": "EPEX Spot"}[plattform])
    return v, gefunden, hinweise
