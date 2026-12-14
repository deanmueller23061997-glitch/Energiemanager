"""KEBA KeContact über UDP gegen den Simulator: Suche, Laden, Pause, Ruhezustand, Probelauf, Ausfall."""
import os

import pytest

from energiemanager_box import geraete, logik
from energiemanager_box.geraete import Keba, suche
from energiemanager_box.steuerung import Steuerung, pruefe_konfig
from tests.simulatoren import KebaSim, SunSpecSim

N = os.environ.get("EM_TEST_NETZ", "127.0.0")
BOX, K, S, X = f"{N}.50", f"{N}.51", f"{N}.52", f"{N}.59"
PORT = 17090  # statt 7090; Box und Simulator nutzen dieselbe Portnummer wie im echten Betrieb


@pytest.fixture
async def anlage(monkeypatch):
    monkeypatch.setattr(geraete, "KEBA_BIND", BOX)
    monkeypatch.setitem(logik.STANDARD, "ein_s", 0)
    monkeypatch.setitem(logik.STANDARD, "aus_s", 0)
    ss, kb = SunSpecSim(S, port=5050, netz_w=-6000), KebaSim(K, PORT)
    for g in (ss, kb):
        await g.start()
    yield ss, kb
    for g in (ss, kb):
        await g.stopp()


async def test_suche_und_zustand(anlage):
    ss, kb = anlage
    f = await suche([S, K, X], modbus_port=5050, http_port=8150, keba_port=PORT)
    assert [(x["art"], x["id"], x["name"]) for x in f][1] == ("keba", f"keba://{K}:{PORT}", "KC-P30-EC240422-E00"), f
    z = await Keba(f"{K}:{PORT}").zustand()
    assert z == {"verbunden": True, "laedt": True, "ampere": 32, "leistung_w": 22080.0, "freigabe": True}
    assert kb.befehle == []  # Suche und Lesen schreiben nichts


async def test_steuerung(anlage, tmp_path):
    ss, kb = anlage
    wb = {"id": f"keba://{K}:{PORT}", "phasen": 3, "min_a": 6, "max_a": 16, "netzladen_a": 0}
    konfig = {"probelauf": False, "netz": {"id": f"sunspec://{S}:5050/1", "wert": "netz_w"},
              "akku": {"id": f"sunspec://{S}:5050/1", "kwh": 10, "min_soc": 20, "leistung_wert": "akku_w"},
              "wallbox": wb}
    assert pruefe_konfig(konfig) is None and pruefe_konfig({**konfig, "wallbox": {**wb, "id": f"ftp://{K}"}})
    st = Steuerung(tmp_path / "k.json")
    st.speichere(konfig)
    # Wallbox gesperrt, Auto steckt; 6000 W Einspeisung + 500 W Akku = 6500 W -> 9 A, Strom vor Freigabe
    kb.w["Enable sys"] = 0
    s = await st.zyklus()
    assert kb.befehle == ["curr 9000", "ena 1"], kb.befehle
    assert s["geraete"][0]["text"] == "Lädt mit 9 A (6,2 kW)", s["geraete"]

    # Bezug -> Pause
    await ss.setze(netz_w=3000)
    s = await st.zyklus()
    assert kb.befehle[-1] == "ena 0" and s["geraete"][0]["etikett"] == "Pause"

    # Probelauf -> einmal Ruhezustand (freigeben mit Curr HW), danach keine Befehle
    await ss.setze(netz_w=-8000)
    st.k["probelauf"] = True
    n = len(kb.befehle)
    await st.zyklus()
    await st.zyklus()
    assert kb.befehle[n:] == ["curr 32000", "ena 1"], kb.befehle

    # Wallbox antwortet nicht -> Kachel, kein Absturz
    st.k["probelauf"] = False
    kb.stumm = True
    s = await st.zyklus()
    assert s["geraete"][0]["text"] == "Nicht erreichbar"
