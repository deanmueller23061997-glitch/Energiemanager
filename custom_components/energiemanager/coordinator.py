"""Liest Messwerte, entscheidet mit der Regellogik und schaltet die Geräte."""
from __future__ import annotations

import logging
from datetime import timedelta

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util import dt as dt_util

from .const import DOMAIN, INTERVALL_S
from .logik import SPANNUNG, STANDARD, Hysterese, entscheide

_LOGGER = logging.getLogger(__name__)


def logik_konfig(k: dict) -> dict:
    """Assistenten-Daten -> Konfiguration der Regellogik."""
    cfg = {**STANDARD, "probelauf": k.get("probelauf", True),
           "akku_kwh": float(k.get("akku_kwh") or 0), "akku_min_soc": k.get("akku_min_soc", 20),
           "dynamischer_tarif": k.get("dynamischer_tarif", False),
           "einspeise_limit_w": k.get("einspeise_limit_w") or STANDARD["einspeise_limit_w"],
           # v2 kann die Ladeleistung des Akkus (noch) nicht begrenzen -> kein verzögertes Laden vortäuschen
           "akku_laden_ab_uhr": 0}
    v = []
    if k.get("wp_schalter"):
        v.append({"name": "waermepumpe", "titel": "Wärmepumpe", "schalter": k["wp_schalter"],
                  "leistung_w": k.get("wp_leistung_w", 1500), "leistungssensor": k.get("wp_leistungssensor"),
                  "min_lauf_s": 1800, "bei_guenstig": True})
    if k.get("geraet_schalter"):
        v.append({"name": "geraet", "titel": k.get("geraet_name") or "Gerät", "schalter": k["geraet_schalter"],
                  "leistung_w": k.get("geraet_leistung_w", 500), "leistungssensor": k.get("geraet_leistungssensor")})
    cfg["verbraucher"] = v
    if k.get("wb_schalter") and k.get("wb_strom"):
        cfg["wallbox"] = {"schalter": k["wb_schalter"], "strom": k["wb_strom"], "auto": k.get("wb_auto"),
                          "optionen": (k["wb_option_an"], k["wb_option_aus"]) if k.get("wb_option_an") else None,
                          "phasen": int(k.get("wb_phasen", 3)), "min_a": int(k.get("wb_min_a", 6)),
                          "max_a": int(k.get("wb_max_a", 16)), "netzladen_a": int(k.get("wb_netzladen_a", 0))}
    return cfg


def kw(w: float) -> str:
    return f"{abs(w) / 1000:.1f}".replace(".", ",") + " kW"


class EnergieCoordinator(DataUpdateCoordinator):
    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        super().__init__(hass, _LOGGER, name=DOMAIN, update_interval=timedelta(seconds=INTERVALL_S))
        self.entry = entry
        self.k = dict(entry.options or entry.data)  # Optionen enthalten nach einer Änderung alles
        self.cfg = logik_konfig(self.k)
        self.h = Hysterese()
        self.seit: dict[str, float] = {}
        self.automatik = True

    # --- Lesen ---
    def zahl(self, entity_id, standard=None):
        if not entity_id:
            return standard
        s = self.hass.states.get(entity_id)
        try:
            return float(s.state)
        except (AttributeError, TypeError, ValueError):
            return standard

    def leistung(self, einzel, umkehren, plus, minus):
        if einzel:
            w = self.zahl(einzel)
            return None if w is None else (-w if umkehren else w)
        a, b = self.zahl(plus), self.zahl(minus)
        return None if a is None or b is None else a - b

    def ist_an(self, entity_id, optionen=None) -> bool:
        s = self.hass.states.get(entity_id)
        return s is not None and s.state == (optionen[0] if optionen else "on")

    # --- Zyklus ---
    async def _async_update_data(self) -> dict:
        k, c = self.k, self.cfg
        netz = self.leistung(k.get("sensor_netz"), k.get("netz_umkehren"),
                             k.get("sensor_netz_bezug"), k.get("sensor_netz_einspeisung"))
        akku = self.leistung(k.get("sensor_akku_leistung"), k.get("akku_umkehren"),
                             k.get("sensor_akku_laden"), k.get("sensor_akku_entladen")) or 0.0
        pv = self._pv = self.zahl(k.get("sensor_pv"))
        soc = self.zahl(k.get("sensor_soc"))
        preis = self.zahl(k.get("sensor_preis"))
        if preis is not None and k.get("preis_in_euro", True):
            preis = round(preis * 100, 3)
        basis = {"pv_w": pv, "netz_w": netz, "akku_w": akku if k.get("sensor_soc") else None, "soc": soc,
                 "preis_ct": preis, "automatik": self.automatik, "probelauf": c["probelauf"],
                 "hat_akku": bool(k.get("sensor_soc")), "hat_preis": bool(k.get("sensor_preis"))}
        basis["haus_w"] = None if pv is None or netz is None else max(0.0, pv + netz - akku)

        if netz is None:
            return {**basis, **self._status("ausfall"), "geraete": self._kacheln(None)}
        m = {"netz_w": netz, "akku_w": akku, "soc": soc if soc is not None else 100.0,
             "prognose_rest_kwh": self.zahl(k.get("sensor_prognose_rest"), 0.0),
             "preis_ct": preis, "preis_mittel_ct": None}
        jetzt = dt_util.utcnow().timestamp()
        z = {"verbraucher": {}, "wallbox": None}
        for v in c["verbraucher"]:
            an = self.ist_an(v["schalter"])
            z["verbraucher"][v["name"]] = {
                "an": an, "seit": self.seit.get(v["schalter"], 0), "leistung_w": v["leistung_w"],
                "ist_w": self.zahl(v.get("leistungssensor"), v["leistung_w"]) if an else 0.0,
                "min_lauf_s": v.get("min_lauf_s", 0), "bei_guenstig": v.get("bei_guenstig", False)}
        if w := c.get("wallbox"):
            z["wallbox"] = {"an": self.ist_an(w["schalter"], w["optionen"]), "seit": self.seit.get(w["schalter"], 0),
                            "ampere": int(self.zahl(w["strom"], 0)), "phasen": w["phasen"], "min_a": w["min_a"],
                            "max_a": w["max_a"], "netzladen_a": w["netzladen_a"],
                            "verbunden": self.ist_an(w["auto"]) if w.get("auto") else True}
        lokal = dt_util.now()
        e = entscheide(m, z, c, self.h, jetzt, lokal.hour + lokal.minute / 60)

        if self.automatik:
            for v in c["verbraucher"]:
                await self._schalte(v["schalter"], e["verbraucher"][v["name"]])
            if w:
                await self._schalte(w["schalter"], e["wallbox_a"] > 0, w["optionen"])
                if e["wallbox_a"] and e["wallbox_a"] != z["wallbox"]["ampere"]:
                    await self._dienst("number", "set_value", w["strom"], value=e["wallbox_a"])

        return {**basis, **self._status(e, m, z), "preismodus": e["preismodus"],
                "ueberschuss_w": e["verfuegbar_w"], "wallbox_a": e["wallbox_a"],
                "geraete": self._kacheln(e, z, m)}

    # --- Schalten ---
    async def _schalte(self, entity_id, soll, optionen=None):
        if self.ist_an(entity_id, optionen) == soll:
            return
        self.seit[entity_id] = dt_util.utcnow().timestamp()
        if optionen:
            await self._dienst("select", "select_option", entity_id, option=optionen[0] if soll else optionen[1])
        else:
            await self._dienst("homeassistant", "turn_on" if soll else "turn_off", entity_id)

    async def _dienst(self, domain, dienst, entity_id, **daten):
        if self.cfg["probelauf"]:
            _LOGGER.info("Probelauf: %s.%s %s %s", domain, dienst, entity_id, daten or "")
            return
        await self.hass.services.async_call(domain, dienst, {"entity_id": entity_id, **daten}, blocking=False)

    # --- Texte für Karte und Sensoren ---
    def _status(self, e, m=None, z=None) -> dict:
        def s(titel, text, ton):
            return {"status": titel, "status_text": text, "ton": ton}
        if e == "ausfall":
            return s("Messung fehlt – Automatik pausiert",
                     "Zur Sicherheit wird nichts geschaltet, bis der Zähler wieder Werte liefert.", "warnung")
        if not self.automatik:
            return s("Automatik ist aus", "Alle Geräte laufen wie gewohnt, ohne Steuerung.", "neutral")
        mo, netz, akku = e["preismodus"], m["netz_w"], m["akku_w"]
        lauf = e["wallbox_a"] > 0 or any(e["verbraucher"].values())
        if mo == "negativ":
            return s("Strom ist gerade nichts wert – jetzt selbst verbrauchen",
                     "Für eingespeisten Strom gibt es bei negativem Börsenpreis keine Vergütung.", "sonne")
        if mo == "guenstig":
            return s("Netzstrom ist günstig – jetzt wird getankt",
                     "Geräte und Akku laden, solange der Preis niedrig ist.", "netz")
        if mo == "teuer" and akku < 0:
            return s("Strom ist teuer – der Akku übernimmt", "Das Haus läuft aus dem Akku.", "akku")
        if self.k.get("sensor_soc") and m["soc"] < self.cfg["akku_min_soc"] and akku > 0:
            return s("Akku lädt zuerst seine Reserve auf",
                     f"Unter {self.cfg['akku_min_soc']} % hat die Notstromreserve Vorrang.", "akku")
        sonne = self._pv is None or self._pv > 50
        if sonne and netz <= 50 and (akku >= 0 or e["verfuegbar_w"] > 0):
            return s("Das Haus läuft mit Sonnenstrom",
                     "Der Überschuss geht in deine Geräte statt ins Netz." if lauf
                     else "Der Rest lädt den Akku oder geht ins Netz.", "sonne")
        if akku < -20 and netz <= 50:
            return s("Der Akku versorgt das Haus", "Gespeicherter Sonnenstrom wird jetzt genutzt.", "akku")
        return s("Strom kommt gerade aus dem Netz", "Sonne und Akku reichen im Moment nicht aus.", "neutral")

    def _kacheln(self, e, z=None, m=None) -> list[dict]:
        c, L = self.cfg, []
        aktiv = e is not None and self.automatik
        fa = 0.5 if e and e["preismodus"] == "negativ" else 1.0
        for v in c["verbraucher"]:
            an = self.ist_an(v["schalter"]) if not e or self.cfg["probelauf"] else e["verbraucher"][v["name"]]
            netz = an and e and v.get("bei_guenstig") and e["preismodus"] in ("guenstig",)
            text = ("Läuft mit günstigem Netzstrom" if netz else
                    ("Heizt mit Sonnenstrom vor" if v["name"] == "waermepumpe" else "Läuft mit Sonnenstrom")) if an \
                else (f"Wartet auf {kw(v['leistung_w'] * fa)} Überschuss" if aktiv else "Normalbetrieb")
            L.append({"art": v["name"], "name": v["titel"], "an": bool(an), "text": text,
                      "zustand": "netz" if netz else "an" if an else "aus",
                      "etikett": ("Extra an" if v["name"] == "waermepumpe" else "An") if an
                      else ("Normal" if v["name"] == "waermepumpe" else "Aus")})
        if w := c.get("wallbox"):
            a = e["wallbox_a"] if e else 0
            verb = z["wallbox"]["verbunden"] if z else True
            text = ("Kein Auto angesteckt" if not verb else
                    f"Lädt mit {a} A ({kw(a * SPANNUNG * w['phasen'])})" if a else
                    f"Wartet auf {kw(w['min_a'] * SPANNUNG * w['phasen'] * fa)} Überschuss" if aktiv else "Lädt nicht")
            L.append({"art": "wallbox", "name": "Auto", "an": a > 0, "text": text,
                      "zustand": "an" if a else "aus", "etikett": "Lädt" if a else "Pause"})
        if self.k.get("sensor_soc") and m:
            ak, soc = m["akku_w"], m["soc"]
            text = (f"Lädt mit {kw(ak)}" if ak > 20 else f"Versorgt das Haus mit {kw(ak)}" if ak < -20 else
                    "Hält die Notstromreserve" if soc <= c["akku_min_soc"] else "Voll" if soc >= 99 else "Bereit")
            L.append({"art": "akku", "name": f"Akku {soc:.0f} %", "an": abs(ak) > 20, "text": text,
                      "zustand": "an" if ak > 20 else "aus", "etikett": "Lädt" if ak > 20 else "Entlädt" if ak < -20
                      else "Bereit", "soc": soc})
        return L
