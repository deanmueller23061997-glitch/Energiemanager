"""Steuerschleife der Box: Messwerte lesen, mit der Regellogik entscheiden, Geräte schalten."""
from __future__ import annotations

import asyncio
import json
import logging
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

from . import ocpp_zentrale
from .dienste import Dienste
from .akkus import Huawei, Kostal
from .geraete import GoE, Keba, Shelly, SunSpec
from .logik import SPANNUNG, STANDARD, Hysterese, entscheide

_LOG = logging.getLogger(__name__)
LEER = {"eingerichtet": False, "probelauf": True, "netz": None, "pv": None, "akku": None, "preis": False,
        "dynamisch": False, "prognose": None, "einspeise_limit_w": None, "wp": None, "geraet": None,
        "wallbox": None}


def kw(w):
    return f"{abs(w) / 1000:.1f}".replace(".", ",") + " kW"


WALLBOXEN = {"goe": GoE, "keba": Keba}  # ID-Schema -> Treiber, alle mit zustand(), setze(), freigeben()
SCHEMA = {"netz": "sunspec", "pv": "sunspec", "akku": ("sunspec", "huawei"), "wp": "shelly", "geraet": "shelly",
          "wallbox": (*WALLBOXEN, "ocpp")}


def _zahl(x) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool)


def _id_ok(gid, schema: str | tuple) -> bool:
    try:
        u = urlparse(gid)
        u.port  # wirft bei ungültigem Port
        int(u.path.strip("/") or 0)
        return u.scheme in ((schema,) if isinstance(schema, str) else schema) and bool(u.hostname)
    except (TypeError, ValueError, AttributeError):
        return False


def _steuerart(akku: dict) -> str:
    """Weg der Ladebegrenzung: sunspec124 (Standard), huawei (folgt aus der Geräte-ID) oder kostal."""
    return "huawei" if str(akku.get("id", "")).startswith("huawei:") else akku.get("steuerung") or "sunspec124"


def pruefe_konfig(k) -> str | None:
    """Fehlertext oder None. Prüft auch Typen, weil eine gespeicherte kaputte Konfiguration jeden Zyklus träfe."""
    if not isinstance(k, dict):
        return "Ungültige Einrichtung."
    for teil, schema in SCHEMA.items():
        t = k.get(teil)
        if t is not None and (not isinstance(t, dict) or not _id_ok(t.get("id"), schema)):
            return f"Ungültige Geräteangabe bei „{teil}“."
    for teil, feld in (("akku", "kwh"), ("akku", "min_soc"), ("wp", "leistung_w"), ("geraet", "leistung_w"),
                       ("wallbox", "min_a"), ("wallbox", "max_a"), ("wallbox", "netzladen_a"), ("wallbox", "phasen")):
        if k.get(teil) and feld in k[teil] and not _zahl(k[teil][feld]):
            return f"Bitte bei „{teil}“ eine Zahl für {feld} eintragen."
    if k.get("einspeise_limit_w") is not None and not _zahl(k["einspeise_limit_w"]):
        return "Die Einspeisegrenze muss eine Zahl sein."
    if k.get("akku") and k["akku"].get("steuerung") not in (None, "", "sunspec124", "huawei", "kostal"):
        return "Unbekannte Art der Akku-Ladesteuerung."
    if k.get("akku") and not 0 <= k["akku"].get("min_soc", 20) <= 100:
        return "Die Notstromreserve muss zwischen 0 und 100 % liegen."
    if not (k.get("netz") or {}).get("id"):
        return "Ohne Netzmessung kann die Automatik nicht sicher arbeiten. Bitte einen Zähler auswählen."
    if k.get("akku") and not (k["akku"].get("kwh") or 0) > 0:
        return "Bitte die nutzbare Größe des Akkus eintragen."
    for teil in ("wp", "geraet"):
        if k.get(teil) and not (k[teil].get("leistung_w") or 0) > 0:
            return "Bitte die Leistung des Geräts eintragen."
    if wb := k.get("wallbox"):
        if wb.get("phasen") not in (1, 3) or not 6 <= (wb.get("min_a") or 0) <= (wb.get("max_a") or 0) <= 32 \
                or not 0 <= (wb.get("netzladen_a") or 0) <= wb["max_a"]:
            return "Bitte bei der Wallbox 1 oder 3 Phasen und einen Ladestrom zwischen 6 und 32 A eintragen."
    if k.get("geraet") and not k["geraet"].get("name"):
        return "Bitte einen Namen für das Gerät eintragen."
    if k.get("prognose") and not (isinstance(k["prognose"], dict)
                                  and all(_zahl(k["prognose"].get(x)) for x in ("lat", "lon", "kwp"))):
        return "Für die Prognose bitte Standort und Anlagenleistung eintragen."
    return None


class Steuerung:
    def __init__(self, datei: Path) -> None:
        self.datei = datei
        try:
            gelesen = json.loads(datei.read_text()) if datei.exists() else {}
            if pruefe_konfig(gelesen) and gelesen.get("eingerichtet"):
                raise ValueError(pruefe_konfig(gelesen))
        except (ValueError, OSError) as ex:  # kaputte Datei: neu einrichten statt Neustartschleife
            _LOG.error("Einrichtung %s unlesbar (%s) – Box startet uneingerichtet", datei, ex)
            gelesen = {}
        self.k = {**LEER, **gelesen}
        self.h = Hysterese()
        self.seit: dict[str, float] = {}
        self.automatik = self.k.get("automatik", True)
        self.dienste = Dienste()
        self.status: dict = {"status": "Noch nicht eingerichtet", "status_text": "Bitte die Einrichtung starten.",
                             "ton": "neutral", "geraete": []}
        self._sunspec: dict[str, SunSpec] = {}
        self._ruhig = False        # Ruhezustand (Geräte wie ohne Energiemanager) schon hergestellt?
        self._zuruecksetzen: dict = {}  # aus der Einrichtung entfernte Geräte, einmal in Ruhe versetzen
        self.nach_zyklus: list = []  # Rückrufe mit dem neuen Status, z. B. MQTT

    # --- Konfiguration ---
    def speichere(self, neu: dict) -> None:
        # war die Ladebegrenzung aktiv und fällt jetzt weg: im nächsten Zyklus beim alten Gerät aufheben
        try:
            self._alte_grenze = self._ladegrenze() if self.k.get("eingerichtet") else None
        except Exception:
            self._alte_grenze = None
        for teil in ("wp", "geraet", "wallbox"):  # abgewählte oder ersetzte Geräte nicht im gesteuerten Zustand lassen
            alt = self.k.get(teil)
            if alt and (neu.get(teil) or {}).get("id") != alt.get("id"):
                self._zuruecksetzen[teil] = alt
        self.k = {**LEER, **neu, "eingerichtet": True, "automatik": self.automatik}
        self._schreibe()
        self._sunspec.clear()
        self._ruhig = False
        self.h = Hysterese()

    def setze_automatik(self, an: bool) -> None:
        self.automatik = an
        self.k["automatik"] = an
        if self.datei.exists():
            self._schreibe()

    def _schreibe(self) -> None:
        self.datei.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.datei.with_suffix(".tmp")
        tmp.touch(mode=0o600)  # enthält ggf. das MQTT-Passwort
        tmp.chmod(0o600)
        tmp.write_text(json.dumps(self.k, ensure_ascii=False, indent=2))
        tmp.replace(self.datei)  # atomar, keine halbe Datei bei Stromausfall

    def logik_cfg(self) -> dict:
        k = self.k
        cfg = {**STANDARD, "probelauf": k.get("probelauf", True), "dynamischer_tarif": bool(k.get("dynamisch")),
               "akku_kwh": float((k.get("akku") or {}).get("kwh") or 0),
               "akku_min_soc": (k.get("akku") or {}).get("min_soc", 20),
               "einspeise_limit_w": k.get("einspeise_limit_w") or STANDARD["einspeise_limit_w"],
               "akku_laden_ab_uhr": 0}  # ohne Ladebegrenzung kann das Laden nicht verzögert werden
        if g := self._ladegrenze():
            cfg["akku_laden_ab_uhr"], cfg["akku_max_ladeleistung_w"] = STANDARD["akku_laden_ab_uhr"], g.lade_max_w
        v = []
        if k.get("wp"):
            v.append({"name": "waermepumpe", "titel": "Wärmepumpe", **k["wp"], "min_lauf_s": 1800, "bei_guenstig": True})
        if k.get("geraet"):
            v.append({"name": "geraet", "titel": k["geraet"]["name"], **k["geraet"]})
        cfg["verbraucher"] = v
        return cfg

    # --- Geräte ---
    def _ss(self, gid: str) -> SunSpec:
        if gid not in self._sunspec:
            u, a = urlparse(gid), self.k.get("akku") or {}
            art = _steuerart(a) if gid == a.get("id") else "sunspec124"
            self._sunspec[gid] = {"huawei": Huawei, "kostal": Kostal}.get(art, SunSpec)(
                u.hostname, u.port or 502, int(u.path.strip("/") or 1))
        return self._sunspec[gid]

    def _ladegrenze(self) -> SunSpec | None:
        """Akku, dessen Ladeleistung gesteuert werden soll und kann."""
        a = self.k.get("akku") or {}
        try:
            if a.get("laden_begrenzen") and a.get("id"):
                g = self._ss(a["id"])
                return g if g.art == _steuerart(a) and g.kann_laden_begrenzen() else None
        except Exception as ex:
            _LOG.warning("Ladebegrenzung nicht nutzbar: %s", ex)
        return None

    async def _begrenze_laden(self, e=None, probelauf=False) -> None:
        """Ladeleistung nach Entscheidung e setzen; ohne e (Ausfall, Automatik aus, Ende) aufheben."""
        g = self._ladegrenze()
        if not g:
            return
        ziel = e["akku_ladeleistung_w"] if e and self.automatik else None
        if ziel is not None and ziel >= g.lade_max_w:
            ziel = None
        if probelauf and ziel is not None:
            _LOG.info("Probelauf: Akku-Ladeleistung würde auf %d W begrenzt", ziel)
            ziel = None  # aufheben schadet nie
        try:
            await g.begrenze_laden(ziel)
        except Exception as ex:
            _LOG.warning("Akku-Ladebegrenzung an %s fehlgeschlagen: %s", self.k["akku"]["id"], ex)

    async def _ruhe(self, teile: dict | None = None) -> None:
        """Sicherer Grundzustand: Geräte verhalten sich wie ohne Energiemanager.
        Akku ohne Ladegrenze, SG-Ready-Relais und Steckdose aus (Normalbetrieb), Wallbox freigegeben."""
        teile = self.k if teile is None else teile
        if teile is self.k:
            await self._begrenze_laden()
        for teil in ("wp", "geraet"):
            if v := teile.get(teil):
                try:
                    await self._shelly(v).schalte(False)
                except Exception as ex:
                    _LOG.warning("%s nicht in Ruhe versetzt: %s", v.get("id"), ex)
        if wb := teile.get("wallbox"):
            try:
                await self._wallbox(wb).freigeben()
            except Exception as ex:
                _LOG.warning("Wallbox %s nicht freigegeben: %s", wb.get("id"), ex)

    @staticmethod
    def _wallbox(wb: dict):
        """go-e, KEBA (Treiber je Schema) oder OCPP-Ladepunkt (ocpp://ChargePointId), alle mit zustand/setze/freigeben."""
        u = urlparse(wb["id"])
        return ocpp_zentrale.ladepunkt(u.netloc) if u.scheme == "ocpp" else WALLBOXEN[u.scheme](u.netloc)

    @staticmethod
    def _shelly(teil: dict) -> Shelly:
        u = urlparse(teil["id"])
        return Shelly(u.netloc, int(u.path.strip("/") or 0), teil.get("gen", 2))

    async def _wert(self, teil, cache):
        if not teil:
            return None
        gid = teil["id"]
        if gid not in cache:
            try:
                cache[gid] = await self._ss(gid).werte()
            except Exception as e:
                _LOG.warning("Lesen von %s fehlgeschlagen: %s", gid, e)
                cache[gid] = {}
        return cache[gid]

    # --- Zyklus ---
    async def zyklus(self) -> dict:
        s = await self._zyklus()
        for f in self.nach_zyklus:
            try:
                f(s)
            except Exception:  # Zusatzfunktionen dürfen die Steuerung nie stören
                _LOG.exception("Fehler nach dem Zyklus")
        return s

    async def _zyklus(self) -> dict:
        k, c = self.k, self.logik_cfg()
        if not k.get("eingerichtet"):
            return self.status
        alt_id = lambda g: f"{g.schema}://{g.host}:{g.port}/{g.unit}"  # noqa: E731
        if alt := getattr(self, "_alte_grenze", None):
            self._alte_grenze = None
            neu = self.k.get("akku") or {}
            if not (neu.get("laden_begrenzen") and neu.get("id") == alt_id(alt) and _steuerart(neu) == alt.art):
                try:
                    await alt.begrenze_laden(None)
                except Exception as ex:
                    _LOG.warning("Aufheben der alten Ladebegrenzung fehlgeschlagen: %s", ex)
        if self._zuruecksetzen:
            weg, self._zuruecksetzen = self._zuruecksetzen, {}
            await self._ruhe(weg)
        cache: dict = {}
        nw = await self._wert(k["netz"], cache)
        netz = nw.get(k["netz"].get("wert", "netz_w")) if nw else None
        if netz is not None and k["netz"].get("umkehren"):
            netz = -netz
        pw = await self._wert(k.get("pv"), cache)
        pv = pw.get(k["pv"].get("wert", "dc_w")) if pw else None
        akku_w, soc = 0.0, None
        if k.get("akku"):
            aw = await self._wert(k["akku"], cache) or {}
            soc = aw.get("soc")
            if k["akku"].get("leistung_wert") and aw.get(k["akku"]["leistung_wert"]) is not None:
                akku_w = aw[k["akku"]["leistung_wert"]] * (-1 if k["akku"].get("umkehren") else 1)
        preis = await self.dienste.preis() if k.get("preis") else None
        prog = await self.dienste.prognose(k["prognose"]) if k.get("prognose") else 0.0

        zust = {}
        if wb := k.get("wallbox"):
            try:
                zust["wallbox"] = await self._wallbox(wb).zustand()
            except Exception as e:
                _LOG.warning("Wallbox %s nicht erreichbar: %s", wb["id"], e)
                zust["wallbox"] = None
        for v in c["verbraucher"]:
            try:
                zust[v["name"]] = await self._shelly(v).zustand()
            except Exception as e:
                _LOG.warning("Shelly %s nicht erreichbar: %s", v["id"], e)
                zust[v["name"]] = None

        basis = {"pv_w": pv, "netz_w": netz, "akku_w": akku_w if k.get("akku") else None, "soc": soc,
                 "preis_ct": preis, "automatik": self.automatik, "probelauf": c["probelauf"],
                 "hat_akku": bool(k.get("akku")), "hat_preis": bool(k.get("preis")), "zeit": time.time(),
                 "haus_w": None if pv is None or netz is None else max(0.0, pv + netz - akku_w)}
        if netz is None:
            if not self._ruhig:  # ohne Messung nichts weiterlaufen lassen, was Netzbezug verursachen kann
                await self._ruhe()
                self._ruhig = True
            self.status = {**basis, **self._text("ausfall"), "geraete": self._kacheln(None, c, zust, soc, akku_w)}
            return self.status

        m = {"netz_w": netz, "akku_w": akku_w, "soc": soc if soc is not None else 100.0, "prognose_rest_kwh": prog,
             "preis_ct": preis, "preis_mittel_ct": None}
        zw = zust.get("wallbox")
        if zw:  # nur ein tatsächlich ladendes Auto zählt als Verbrauch; ein volles Auto blockiert sonst andere Geräte
            zw["an"] = zw["freigabe"] is True and zw["laedt"]
            if zw["an"] and zw.get("leistung_w") and zw["ampere"]:  # einphasig ladendes Auto an 3-phasiger Box
                zw["phasen"] = max(1, min(3, round(zw["leistung_w"] / (zw["ampere"] * SPANNUNG))))
        z = {"verbraucher": {}, "wallbox": {**wb, **zw, "ampere": zw["ampere"] or 0, "seit": self.seit.get(wb["id"], 0),
                                            "phasen": zw.get("phasen", wb["phasen"])}
             if zw else None}
        for v in c["verbraucher"]:
            an, ist = zust[v["name"]] or (False, None)
            z["verbraucher"][v["name"]] = {"an": an, "seit": self.seit.get(v["id"], 0), "leistung_w": v["leistung_w"],
                                           # SG-Ready-Relais misst die WP nicht; 0 W ist bei Steckdosen kein Messwert
                                           "ist_w": (v["leistung_w"] if v["name"] == "waermepumpe" or not ist
                                                     else ist) if an else 0.0,
                                           "min_lauf_s": v.get("min_lauf_s", 0),
                                           "bei_guenstig": v.get("bei_guenstig", False)}
        jetzt = datetime.now()
        c = self.logik_cfg()  # erst nach dem Lesen ist bekannt, ob der Akku die Ladeleistung begrenzen kann
        e = entscheide(m, z, c, self.h, time.time(), jetzt.hour + jetzt.minute / 60)
        await self._begrenze_laden(e if soc is not None or not k.get("akku") else None, c["probelauf"])

        if self.automatik and not c["probelauf"]:
            self._ruhig = False
        elif not self._ruhig:  # Automatik aus oder Probelauf: einmal Ruhezustand herstellen
            await self._ruhe()
            self._ruhig = True
        if self.automatik:
            for v in c["verbraucher"]:
                soll = e["verbraucher"][v["name"]]
                if zust[v["name"]] is None or zust[v["name"]][0] == soll:
                    continue
                self.seit[v["id"]] = time.time()
                if c["probelauf"]:
                    _LOG.info("Probelauf: %s würde %s", v["titel"], "einschalten" if soll else "ausschalten")
                    continue
                try:
                    await self._shelly(v).schalte(soll)
                except Exception as ex:
                    _LOG.warning("Schalten von %s fehlgeschlagen: %s", v["id"], ex)
            a = e["wallbox_a"]
            if zw and (zw["freigabe"] != bool(a) or (a and abs((zw["ampere"] or 0) - a) >= 2)):  # Totzone schont die Wallbox
                if bool(a) != zw["an"]:
                    self.seit[wb["id"]] = time.time()
                if c["probelauf"]:
                    _LOG.info("Probelauf: Wallbox würde %s", f"mit {a} A laden" if a else "pausieren")
                else:
                    try:
                        await self._wallbox(wb).setze(bool(a), a)
                    except Exception as ex:
                        _LOG.warning("Schalten der Wallbox %s fehlgeschlagen: %s", wb["id"], ex)

        self.status = {**basis, **self._text(e, m), "preismodus": e["preismodus"], "ueberschuss_w": e["verfuegbar_w"],
                       "geraete": self._kacheln(e, c, zust, soc, akku_w)}
        return self.status

    async def lauf(self, intervall: int = 60) -> None:
        try:
            while True:
                try:
                    await self.zyklus()
                except Exception:
                    _LOG.exception("Fehler im Zyklus")
                    try:
                        await self._ruhe()
                    except Exception:
                        _LOG.exception("Ruhezustand nicht hergestellt")
                    self._ruhig = True
                await asyncio.sleep(intervall)
        finally:
            await self._ruhe()  # beim Beenden alles wie ohne Energiemanager

    # --- Texte ---
    def _text(self, e, m=None) -> dict:
        def s(t, x, ton):
            return {"status": t, "status_text": x, "ton": ton}
        if e == "ausfall":
            return s("Messung fehlt – Automatik pausiert",
                     "Zur Sicherheit wird nichts geschaltet, bis der Zähler wieder Werte liefert.", "warnung")
        if not self.automatik:
            return s("Automatik ist aus", "Alle Geräte laufen wie gewohnt, ohne Steuerung.", "neutral")
        mo, netz, akku = e["preismodus"], m["netz_w"], m["akku_w"]
        lauf = any(e["verbraucher"].values())
        if mo == "negativ":
            return s("Strom ist gerade nichts wert – jetzt selbst verbrauchen",
                     "Für eingespeisten Strom gibt es bei negativem Börsenpreis keine Vergütung.", "sonne")
        if mo == "guenstig":
            return s("Netzstrom ist günstig – jetzt wird getankt", "Geräte laufen, solange der Preis niedrig ist.", "netz")
        if mo == "teuer" and akku < 0:
            return s("Strom ist teuer – der Akku übernimmt", "Das Haus läuft aus dem Akku.", "akku")
        if self.k.get("akku") and m["soc"] < self.logik_cfg()["akku_min_soc"] and akku > 0:
            return s("Akku lädt zuerst seine Reserve auf", "Die Notstromreserve hat Vorrang.", "akku")
        if netz <= 50 and e["verfuegbar_w"] > 0:
            return s("Das Haus läuft mit Sonnenstrom", "Der Überschuss geht in deine Geräte statt ins Netz." if lauf
                     else "Der Rest lädt den Akku oder geht ins Netz.", "sonne")
        if akku < -20 and netz <= 50:
            return s("Der Akku versorgt das Haus", "Gespeicherter Sonnenstrom wird jetzt genutzt.", "akku")
        return s("Strom kommt gerade aus dem Netz", "Sonne und Akku reichen im Moment nicht aus.", "neutral")

    def _kacheln(self, e, c, zust, soc, akku_w) -> list[dict]:
        L, aktiv = [], e is not None and self.automatik
        fa = 0.5 if e and e["preismodus"] == "negativ" else 1.0
        for v in c["verbraucher"]:
            z = zust.get(v["name"])
            if z is None:
                L.append({"art": v["name"], "name": v["titel"], "an": False, "text": "Nicht erreichbar",
                          "zustand": "fehler", "etikett": "Offline"})
                continue
            an = z[0] if (not e or c["probelauf"]) else e["verbraucher"][v["name"]]
            netz = an and e and v.get("bei_guenstig") and e["preismodus"] == "guenstig"
            text = ("Läuft mit günstigem Netzstrom" if netz else "Heizt mit Sonnenstrom vor"
                    if v["name"] == "waermepumpe" else "Läuft mit Sonnenstrom") if an else \
                (f"Wartet auf {kw(v['leistung_w'] * fa)} Überschuss" if aktiv else "Normalbetrieb")
            L.append({"art": v["name"], "name": v["titel"], "an": bool(an), "text": text,
                      "zustand": "netz" if netz else "an" if an else "aus",
                      "etikett": ("Extra an" if v["name"] == "waermepumpe" else "An") if an
                      else ("Normal" if v["name"] == "waermepumpe" else "Aus")})
        if wb := self.k.get("wallbox"):
            L.append(self._wallbox_kachel(e, c, zust.get("wallbox"), wb, aktiv, fa))
        if self.k.get("akku") and soc is not None:
            text = (f"Lädt mit {kw(akku_w)}" if akku_w > 20 else f"Versorgt das Haus mit {kw(akku_w)}" if akku_w < -20
                    else "Hält die Notstromreserve" if soc <= c["akku_min_soc"] else "Voll" if soc >= 99 else "Bereit")
            L.append({"art": "akku", "name": f"Akku {soc:.0f} %", "an": abs(akku_w) > 20, "text": text,
                      "zustand": "an" if akku_w > 20 else "aus",
                      "etikett": "Lädt" if akku_w > 20 else "Entlädt" if akku_w < -20 else "Bereit"})
        return L

    @staticmethod
    def _wallbox_kachel(e, c, zw, wb, aktiv, fa) -> dict:
        def k(text, zustand, etikett):
            return {"art": "wallbox", "name": "Auto", "an": zustand in ("an", "netz"), "text": text,
                    "zustand": zustand, "etikett": etikett}
        if zw is None:
            return k("Nicht erreichbar", "fehler", "Offline")
        if not zw["verbunden"]:
            return k("Kein Auto angesteckt", "aus", "Kein Auto")
        a = e["wallbox_a"] if aktiv and not c["probelauf"] else (zw["ampere"] or 0) if zw["laedt"] else 0
        if a:
            netz = e and wb.get("netzladen_a") and e["preismodus"] == "guenstig"
            return k(f"Lädt mit {a} A ({kw(a * SPANNUNG * wb['phasen'])})", "netz" if netz else "an", "Lädt")
        if aktiv:
            return k(f"Wartet auf mindestens {kw(wb['min_a'] * SPANNUNG * wb['phasen'] * fa)} Überschuss", "aus", "Pause")
        return k("Auto angesteckt", "aus", "Bereit")
