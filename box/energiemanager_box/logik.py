"""Regellogik des Energiemanagers (ohne Home Assistant, direkt testbar).

Priorität: Speicher-Reserve > Wärmepumpe (SG Ready) > Wallbox > weitere Geräte.
Reagiert auf den Börsenstrompreis: negative Preise (keine Einspeisevergütung, § 51 EEG),
bei dynamischem Tarif zusätzlich günstige und teure Zeiten.
"""
from __future__ import annotations

SPANNUNG = 230

STANDARD = {
    "probelauf": True,            # nur loggen, nichts schalten – erst nach Prüfung auf False
    "intervall_s": 60,
    "ein_s": 300,                 # Überschuss muss so lange anstehen, bevor eingeschaltet wird
    "aus_s": 300,                 # Defizit muss so lange anstehen, bevor ausgeschaltet wird
    "bezug_toleranz_w": 200,      # so viel Netzbezug wird kurz toleriert, bevor abgeschaltet wird
    "akku_kwh": 10.0,
    "akku_min_soc": 20,           # darunter: Akku hat Vorrang (Ersatzstromreserve)
    "akku_soc_freigabe": 80,      # darüber: Akku-Ladeleistung darf an Verbraucher gehen
    "akku_laden_ab_uhr": 11,      # vorher: Laden verzögern, wenn Prognose reicht
    "prognose_faktor": 1.5,       # Prognose muss das 1,5-fache der Akkulücke decken
    "einspeise_limit_w": 99999,   # z. B. 60 % der kWp bei Einspeisebegrenzung
    "akku_max_ladeleistung_w": 5000,
    # Strompreis (Börse, netto, ct/kWh)
    "dynamischer_tarif": False,   # False: nur negative Preise nutzen (Einspeisung unvergütet)
    "anteil_negativ": 0.5,        # bei negativem Preis einschalten ab 50 % Deckung durch PV
    "preis_guenstig_ct": 3.0,
    "preis_teuer_ct": 15.0,
    "preis_spreizung_ct": 5.0,    # günstig/teuer auch relativ zum Tagesmittel
    "akku_netzladen_bis_soc": 80,
}


class Hysterese:
    """True erst, wenn eine Bedingung `dauer` Sekunden ununterbrochen gilt."""

    def __init__(self):
        self.seit = {}

    def stabil(self, key, bedingung, dauer, jetzt):
        if not bedingung:
            self.seit.pop(key, None)
            return False
        self.seit.setdefault(key, jetzt)
        return jetzt - self.seit[key] >= dauer

    def reset(self, *keys):
        for k in keys:
            self.seit.pop(k, None)


def preismodus(m, cfg):
    """negativ | guenstig | teuer | normal"""
    p = m.get("preis_ct")
    if p is None:
        return "normal"
    if p < 0:
        return "negativ"
    if not cfg["dynamischer_tarif"]:
        return "normal"
    mittel, d = m.get("preis_mittel_ct"), cfg["preis_spreizung_ct"]
    if p <= cfg["preis_guenstig_ct"] or (mittel is not None and p <= mittel - d):
        return "guenstig"
    if p >= cfg["preis_teuer_ct"] or (mittel is not None and p >= mittel + d):
        return "teuer"
    return "normal"


def schalte(key, leistung_w, an, an_seit, rest_w, cfg, h, jetzt, min_lauf_s=0, zwang=False):
    """Ein/Aus-Entscheidung für einen Verbraucher (mit Hysterese). zwang: sofort/dauerhaft an."""
    if zwang:
        h.reset(key + "_ein", key + "_aus")
        return True
    if an:
        h.reset(key + "_ein")
        defizit = rest_w - leistung_w < -cfg["bezug_toleranz_w"]
        if h.stabil(key + "_aus", defizit, cfg["aus_s"], jetzt) and jetzt - an_seit >= min_lauf_s:
            h.reset(key + "_aus")
            return False
        return True
    h.reset(key + "_aus")
    if h.stabil(key + "_ein", rest_w >= leistung_w, cfg["ein_s"], jetzt):
        h.reset(key + "_ein")
        return True
    return False


def entscheide(m, z, cfg, h, jetzt, stunde):
    """Kernlogik ohne Home Assistant.

    m: Messwerte  netz_w (+Bezug/-Einspeisung), akku_w (+Laden), soc, prognose_rest_kwh,
                  preis_ct, preis_mittel_ct (beide optional)
    z: Zustand    verbraucher: {name: {an, seit, ist_w, leistung_w, min_lauf_s, bei_guenstig}},
                  wallbox: {an, seit, ampere, phasen, min_a, max_a, verbunden, netzladen_a} oder None
    """
    modus = preismodus(m, cfg)
    netz_guenstig = modus == "guenstig" or (modus == "negativ" and cfg["dynamischer_tarif"])
    # bei negativem Preis ist Einspeisung wertlos: Verbraucher schon bei Teildeckung zuschalten
    anteil = cfg["anteil_negativ"] if modus == "negativ" else 1.0

    # 1. Speicher: Reserve und prognosebasiertes Laden (Einspeisespitzen in die Mittagszeit legen)
    luecke_kwh = (100 - m["soc"]) / 100 * cfg["akku_kwh"]
    reserve = m["soc"] < cfg["akku_min_soc"]
    verzoegern = (not reserve and modus != "negativ" and stunde < cfg["akku_laden_ab_uhr"]
                  and m["prognose_rest_kwh"] >= cfg["prognose_faktor"] * luecke_kwh)
    export_w = max(0.0, -m["netz_w"])
    if verzoegern:  # nur laden, was sonst über dem Einspeiselimit abgeregelt würde
        akku_ziel = max(0.0, export_w + max(0.0, m["akku_w"]) - cfg["einspeise_limit_w"])
    else:
        akku_ziel = cfg["akku_max_ladeleistung_w"]

    # 2. Verfügbare Leistung = Einspeisung + umleitbare Akkuladung + was eigene Verbraucher gerade ziehen
    akku_frei = max(0.0, m["akku_w"]) if not reserve and modus != "teuer" and (verzoegern or m["soc"] >= cfg["akku_soc_freigabe"]) else 0.0
    wb = z.get("wallbox")
    eigen = sum(v["ist_w"] for v in z["verbraucher"].values() if v["an"])
    if wb and wb["an"]:
        eigen += wb["ampere"] * SPANNUNG * wb["phasen"]
    rest = verfuegbar = -m["netz_w"] + akku_frei + eigen  # bei Netzbezug negativ

    ergebnis = {"verbraucher": {}, "wallbox_a": 0, "akku_ladeleistung_w": int(akku_ziel),
                "verfuegbar_w": int(verfuegbar), "preismodus": modus,
                "akku_netzladen": netz_guenstig and m["soc"] < cfg["akku_netzladen_bis_soc"]}

    def verbraucher(name):
        nonlocal rest
        v = z["verbraucher"][name]
        an = schalte(name, v["leistung_w"] * anteil, v["an"], v["seit"], rest, cfg, h, jetzt,
                     v.get("min_lauf_s", 0), zwang=netz_guenstig and v.get("bei_guenstig", False))
        ergebnis["verbraucher"][name] = an
        if an:
            rest -= v["leistung_w"]

    # 3. Priorität: Wärmepumpe, Wallbox, übrige Lasten in Listenreihenfolge
    namen = list(z["verbraucher"])
    if "waermepumpe" in namen:
        verbraucher("waermepumpe")
        namen.remove("waermepumpe")

    if wb:
        p_je_a = SPANNUNG * wb["phasen"]
        netzladen_a = wb.get("netzladen_a", 0) if netz_guenstig else 0
        if wb["verbunden"]:
            laden = schalte("wallbox", wb["min_a"] * p_je_a * anteil, wb["an"], wb["seit"], rest, cfg, h, jetzt,
                            zwang=netzladen_a > 0)
        else:
            laden = False
            h.reset("wallbox_ein", "wallbox_aus")
        if laden:
            ampere = max(wb["min_a"], netzladen_a, min(wb["max_a"], int(rest // p_je_a)))
            ergebnis["wallbox_a"] = ampere
            rest -= ampere * p_je_a

    for name in namen:
        verbraucher(name)
    return ergebnis
