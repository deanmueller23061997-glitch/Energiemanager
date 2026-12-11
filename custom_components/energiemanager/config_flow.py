"""Einrichtungsassistent (Ersteinrichtung) und Änderungsdialog (Konfigurieren)."""
from __future__ import annotations

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import selector as sel

from .const import DOMAIN, NAME, SCHALT_DOMAINS, WALLBOX_DOMAINS
from .hersteller import Eintrag, erkenne

SCHRITTE = ["netz", "akku", "sonne", "waermepumpe", "wallbox", "geraet", "abschluss"]

GRUNDWERTE = {"akku_min_soc": 20, "wp_leistung_w": 1500, "wb_phasen": 3, "wb_min_a": 6, "wb_max_a": 16,
              "wb_netzladen_a": 0, "geraet_leistung_w": 500, "probelauf": True, "dynamischer_tarif": False,
              "preis_in_euro": True, "netz_umkehren": False, "akku_umkehren": False}


def _ent(domain, device_class=None):
    return sel.EntitySelector(sel.EntitySelectorConfig(domain=domain, device_class=device_class))


def _zahl(mini, maxi, schritt, einheit):
    return sel.NumberSelector(sel.NumberSelectorConfig(min=mini, max=maxi, step=schritt,
                                                       unit_of_measurement=einheit, mode="box"))


BOOL, TEXT = sel.BooleanSelector(), sel.TextSelector()

# Felder je Schritt: (Schlüssel, Selektor, Pflicht)
FELDER = {
    "netz": [("sensor_netz", _ent("sensor", "power"), False), ("netz_umkehren", BOOL, False),
             ("sensor_netz_bezug", _ent("sensor", "power"), False),
             ("sensor_netz_einspeisung", _ent("sensor", "power"), False),
             ("sensor_pv", _ent("sensor", "power"), False)],
    "akku": [("sensor_soc", _ent("sensor", "battery"), False), ("akku_kwh", _zahl(0, 200, 0.1, "kWh"), False),
             ("akku_min_soc", _zahl(0, 90, 1, "%"), True),
             ("sensor_akku_leistung", _ent("sensor", "power"), False), ("akku_umkehren", BOOL, False),
             ("sensor_akku_laden", _ent("sensor", "power"), False),
             ("sensor_akku_entladen", _ent("sensor", "power"), False)],
    "sonne": [("sensor_prognose_rest", _ent("sensor"), False), ("sensor_preis", _ent("sensor"), False),
              ("preis_in_euro", BOOL, False), ("dynamischer_tarif", BOOL, False),
              ("einspeise_limit_w", _zahl(0, 100000, 100, "W"), False)],
    "waermepumpe": [("wp_schalter", _ent(list(SCHALT_DOMAINS)), False),
                    ("wp_leistung_w", _zahl(100, 20000, 100, "W"), True),
                    ("wp_leistungssensor", _ent("sensor", "power"), False)],
    "wallbox": [("wb_schalter", _ent(list(WALLBOX_DOMAINS)), False), ("wb_strom", _ent("number"), False),
                ("wb_auto", _ent("binary_sensor"), False),
                ("wb_option_an", TEXT, False), ("wb_option_aus", TEXT, False),
                ("wb_phasen", sel.SelectSelector(sel.SelectSelectorConfig(options=["1", "3"])), True),
                ("wb_min_a", _zahl(6, 32, 1, "A"), True), ("wb_max_a", _zahl(6, 32, 1, "A"), True),
                ("wb_netzladen_a", _zahl(0, 32, 1, "A"), True)],
    "geraet": [("geraet_schalter", _ent(list(SCHALT_DOMAINS)), False), ("geraet_name", TEXT, False),
               ("geraet_leistung_w", _zahl(50, 20000, 50, "W"), True),
               ("geraet_leistungssensor", _ent("sensor", "power"), False)],
    "abschluss": [("probelauf", BOOL, False)],
}


def schema(schritt: str, d: dict) -> vol.Schema:
    f = {}
    for key, s, pflicht in FELDER[schritt]:
        wert = d.get(key)
        if key == "wb_phasen" and wert is not None:
            wert = str(wert)
        art = vol.Required if pflicht or isinstance(s, sel.BooleanSelector) else vol.Optional
        f[art(key, description={"suggested_value": wert} if wert is not None else None)] = s
    return vol.Schema(f)


def uebernehme(schritt: str, d: dict, eingabe: dict) -> dict:
    """Werte eines Schritts übernehmen; geleerte Felder werden entfernt."""
    d = dict(d)
    for key, _, _ in FELDER[schritt]:
        if eingabe.get(key) not in (None, ""):
            d[key] = int(eingabe[key]) if key == "wb_phasen" else eingabe[key]
        else:
            d.pop(key, None)
    return d


def pruefe(schritt: str, d: dict) -> dict:
    if schritt == "netz" and not (d.get("sensor_netz") or (d.get("sensor_netz_bezug") and d.get("sensor_netz_einspeisung"))):
        return {"base": "netz_fehlt"}
    if schritt == "akku" and d.get("sensor_soc") and not d.get("akku_kwh"):
        return {"base": "akku_kwh_fehlt"}
    if schritt == "wallbox" and d.get("wb_schalter"):
        if not d.get("wb_strom"):
            return {"base": "wb_strom_fehlt"}
        if d["wb_schalter"].startswith("select.") and not (d.get("wb_option_an") and d.get("wb_option_aus")):
            return {"base": "wb_optionen_fehlt"}
    return {}


def suche(hass) -> tuple[dict, list[str], list[str]]:
    reg = er.async_get(hass)
    eintraege = [Eintrag(e.entity_id, e.platform, e.unique_id, e.translation_key, e.unit_of_measurement,
                         e.disabled_by is None) for e in reg.entities.values()]
    return erkenne(eintraege)


def erkannt_text(schritt: str, d: dict, quelle: dict) -> str:
    keys = [k for k, _, _ in FELDER[schritt] if k in quelle and d.get(k) == quelle[k]]
    return ("✓ Automatisch erkannt und vorausgefüllt – bitte kurz prüfen." if keys
            else "Nicht automatisch erkannt – bitte selbst auswählen oder leer lassen.") if schritt != "abschluss" else ""


class EnergieConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1

    def __init__(self) -> None:
        self.d: dict = {}
        self.quelle: dict = {}

    async def async_step_user(self, user_input=None):
        if self._async_current_entries():
            return self.async_abort(reason="nur_einmal")
        vorschlag, gefunden, hinweise = suche(self.hass)
        if user_input is not None:
            self.quelle = vorschlag if user_input["vorschlaege"] else {}
            self.d = {**GRUNDWERTE, **self.quelle}
            return await self.async_step_netz()
        return self.async_show_form(
            step_id="user", data_schema=vol.Schema({vol.Required("vorschlaege", default=bool(gefunden)): BOOL}),
            description_placeholders={
                "gefunden": "\n".join(f"- ✓ {g}" for g in gefunden) or "- Nichts eindeutig erkannt",
                "hinweise": "\n".join(f"- {h}" for h in hinweise) or "- keine"})

    async def _schritt(self, schritt, user_input):
        fehler = {}
        if user_input is not None:
            self.d = uebernehme(schritt, self.d, user_input)
            fehler = pruefe(schritt, self.d)
            if not fehler:
                nxt = SCHRITTE.index(schritt) + 1
                if nxt == len(SCHRITTE):
                    return self.async_create_entry(title=NAME, data=self.d)
                return await getattr(self, f"async_step_{SCHRITTE[nxt]}")()
        return self.async_show_form(step_id=schritt, data_schema=schema(schritt, self.d), errors=fehler,
                                    description_placeholders={"erkannt": erkannt_text(schritt, self.d, self.quelle),
                                                              "schritt": str(SCHRITTE.index(schritt) + 1),
                                                              "von": str(len(SCHRITTE))})

    async def async_step_netz(self, user_input=None):
        return await self._schritt("netz", user_input)

    async def async_step_akku(self, user_input=None):
        return await self._schritt("akku", user_input)

    async def async_step_sonne(self, user_input=None):
        return await self._schritt("sonne", user_input)

    async def async_step_waermepumpe(self, user_input=None):
        return await self._schritt("waermepumpe", user_input)

    async def async_step_wallbox(self, user_input=None):
        return await self._schritt("wallbox", user_input)

    async def async_step_geraet(self, user_input=None):
        return await self._schritt("geraet", user_input)

    async def async_step_abschluss(self, user_input=None):
        return await self._schritt("abschluss", user_input)

    @staticmethod
    @callback
    def async_get_options_flow(entry):
        return EnergieOptionsFlow()


class EnergieOptionsFlow(config_entries.OptionsFlow):
    """Später ändern: Menü mit jeder Komponente, danach „Speichern“."""

    def __init__(self) -> None:
        self.d: dict | None = None
        self.quelle: dict = {}

    def _daten(self):
        if self.d is None:
            self.d = dict(self.config_entry.options or self.config_entry.data)
        return self.d

    async def async_step_init(self, user_input=None):
        self._daten()
        return self.async_show_menu(step_id="init", menu_options=[*SCHRITTE, "neu_suchen", "speichern"])

    async def async_step_speichern(self, user_input=None):
        return self.async_create_entry(data=self._daten())

    async def async_step_neu_suchen(self, user_input=None):
        vorschlag, gefunden, hinweise = suche(self.hass)
        neu = {k: v for k, v in vorschlag.items() if k not in self._daten()}
        if user_input is not None:
            if user_input["uebernehmen"]:
                self.d.update(neu)
                self.quelle.update(neu)
            return await self.async_step_init()
        return self.async_show_form(
            step_id="neu_suchen", data_schema=vol.Schema({vol.Required("uebernehmen", default=bool(neu)): BOOL}),
            description_placeholders={
                "gefunden": "\n".join(f"- ✓ {g}" for g in gefunden) or "- Nichts eindeutig erkannt",
                "neu": "\n".join(f"- {k}: {v}" for k, v in neu.items()) or "- nichts Neues",
                "hinweise": "\n".join(f"- {h}" for h in hinweise) or "- keine"})

    async def _schritt(self, schritt, user_input):
        fehler = {}
        if user_input is not None:
            neu = uebernehme(schritt, self._daten(), user_input)
            fehler = pruefe(schritt, neu)
            if not fehler:
                self.d = neu
                return await self.async_step_init()
        return self.async_show_form(step_id=schritt, data_schema=schema(schritt, self._daten()), errors=fehler,
                                    description_placeholders={"erkannt": erkannt_text(schritt, self.d, self.quelle),
                                                              "schritt": "", "von": ""})

    async def async_step_netz(self, user_input=None):
        return await self._schritt("netz", user_input)

    async def async_step_akku(self, user_input=None):
        return await self._schritt("akku", user_input)

    async def async_step_sonne(self, user_input=None):
        return await self._schritt("sonne", user_input)

    async def async_step_waermepumpe(self, user_input=None):
        return await self._schritt("waermepumpe", user_input)

    async def async_step_wallbox(self, user_input=None):
        return await self._schritt("wallbox", user_input)

    async def async_step_geraet(self, user_input=None):
        return await self._schritt("geraet", user_input)

    async def async_step_abschluss(self, user_input=None):
        return await self._schritt("abschluss", user_input)
