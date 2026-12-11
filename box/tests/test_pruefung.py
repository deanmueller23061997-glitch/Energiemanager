"""Tests zu den Befunden der unabhängigen Prüfung: Ruhezustand, Konfigurationsprüfung, Robustheit."""
import json
import os

import pytest

from energiemanager_box import logik
from energiemanager_box.steuerung import Steuerung, pruefe_konfig
from tests.simulatoren import GoESim, ShellySim, SunSpecSim

N = os.environ.get("EM_TEST_NETZ", "127.0.0")
S, W, G = f"{N}.30", f"{N}.31", f"{N}.32"


def test_kaputte_konfiguration_abgewiesen():
    gut = {"netz": {"id": f"sunspec://{S}:5030/1", "wert": "netz_w"}}
    assert pruefe_konfig(gut) is None
    for falsch in ({**gut, "akku": {"id": "sunspec://h:50x/1", "kwh": 10, "laden_begrenzen": True}},
                   {**gut, "wp": {"leistung_w": 1500}},
                   {**gut, "wp": {"id": "goe://h", "leistung_w": 1500}},
                   {**gut, "akku": {"id": f"sunspec://{S}:5030/1", "kwh": "10"}},
                   {**gut, "akku": {"id": f"sunspec://{S}:5030/1", "kwh": 10, "min_soc": 150}},
                   {**gut, "prognose": {"lat": "x", "lon": 13, "kwp": 10}},
                   [], "text"):
        assert pruefe_konfig(falsch), falsch


def test_unlesbare_datei_startet_uneingerichtet(tmp_path):
    d = tmp_path / "konfig.json"
    d.write_text('{"eingerichtet": true, "netz": {')  # abgebrochen beim Schreiben
    assert Steuerung(d).k["eingerichtet"] is False
    d.write_text(json.dumps({"eingerichtet": True, "netz": {"id": "sunspec://h:50x/1"}}))
    assert Steuerung(d).k["eingerichtet"] is False


@pytest.fixture
async def anlage():
    ss, wp, goe = SunSpecSim(S, port=5030, netz_w=-3000), ShellySim(W, port=8130), GoESim(G, port=8131)
    for g in (ss, wp, goe):
        await g.start()
    yield ss, wp, goe
    for g in (ss, wp, goe):
        await g.stopp()


def _steuerung(tmp_path, **mehr):
    st = Steuerung(tmp_path / "k.json")
    st.speichere({"probelauf": False, "netz": {"id": f"sunspec://{S}:5030/1", "wert": "netz_w"},
                  "wp": {"id": f"shelly://{W}:8130/0", "gen": 2, "leistung_w": 1500},
                  "wallbox": {"id": f"goe://{G}:8131", "phasen": 3, "min_a": 6, "max_a": 16, "netzladen_a": 0}, **mehr})
    return st


async def test_ausfall_setzt_alles_in_ruhe(anlage, tmp_path, monkeypatch):
    ss, wp, goe = anlage
    monkeypatch.setitem(logik.STANDARD, "ein_s", 0)
    await ss.setze(netz_w=-9000)
    st = _steuerung(tmp_path)
    await st.zyklus()
    assert wp.an and goe.w["frc"] == 2
    await ss.stopp()  # Zähler fällt aus
    s = await st.zyklus()
    assert s["status"].startswith("Messung fehlt") and not wp.an and goe.w["frc"] == 0
    n = len(wp.befehle) + len(goe.befehle)
    await st.zyklus()  # Ruhezustand nur einmal herstellen
    assert len(wp.befehle) + len(goe.befehle) == n
    await ss.start()


async def test_automatik_aus_und_entfernen(anlage, tmp_path, monkeypatch):
    ss, wp, goe = anlage
    monkeypatch.setitem(logik.STANDARD, "ein_s", 0)
    await ss.setze(netz_w=-9000)
    st = _steuerung(tmp_path)
    await st.zyklus()
    assert wp.an
    st.setze_automatik(False)
    await st.zyklus()
    assert not wp.an and goe.w["frc"] == 0  # „Alle Geräte laufen wie gewohnt“
    st.setze_automatik(True)
    await st.zyklus()
    assert wp.an and goe.w["frc"] == 2
    k = dict(st.k)
    k.pop("wallbox")
    st.speichere(k)  # Wallbox abgewählt -> einmal freigeben
    await st.zyklus()
    assert goe.w["frc"] == 0


async def test_wp_messung_null_zaehlt_nicht(anlage, tmp_path, monkeypatch):
    ss, wp, goe = anlage
    monkeypatch.setitem(logik.STANDARD, "ein_s", 0)
    monkeypatch.setitem(logik.STANDARD, "aus_s", 0)
    st = _steuerung(tmp_path)
    st.k["wallbox"] = None
    wp.an, wp.apower = True, 0.0  # Relais misst die Wärmepumpe nicht
    st.seit[f"shelly://{W}:8130/0"] = 0
    await ss.setze(netz_w=-500)  # 2000 W PV, WP zieht 1500 W -> 500 W Einspeisung: WP muss anbleiben
    await st.zyklus()
    assert wp.an


async def test_einphasiges_auto(anlage, tmp_path, monkeypatch):
    ss, wp, goe = anlage
    monkeypatch.setitem(logik.STANDARD, "ein_s", 0)
    st = _steuerung(tmp_path)
    st.k["wp"] = None
    goe.w.update(frc=2, car=2, amp=10, nrg=[0] * 11 + [2300])  # 10 A einphasig = 2,3 kW
    await ss.setze(netz_w=-1000)  # 1 kW Einspeisung + 2,3 kW Wallbox = 3,3 kW -> 14 A einphasig
    await st.zyklus()
    assert goe.befehle[-1] == {"frc": 2, "amp": 14}, goe.befehle
