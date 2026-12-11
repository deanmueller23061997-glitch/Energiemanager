"""Ende-zu-Ende gegen simulierte Geräte: Suche, Anmeldung, Einrichtung, Steuerung, Ausfall, Ändern."""
import asyncio
import os

import pytest
from aiohttp.test_utils import TestClient, TestServer

from energiemanager_box import logik
from energiemanager_box.dienste import preis_jetzt, prognose_rest
from energiemanager_box.geraete import SunSpec, suche
from energiemanager_box.web import baue_app
from tests.simulatoren import GoESim, ShellySim, SunSpecSim

N = os.environ.get("EM_TEST_NETZ", "127.0.0")  # eigener Adressbereich je Testlauf, damit parallele Läufe sich nicht stören
A, B, C, D, X = f"{N}.3", f"{N}.4", f"{N}.5", f"{N}.6", f"{N}.9"


@pytest.fixture
async def geraete():
    ss = SunSpecSim(A)
    wp, klima = ShellySim(B, apower=1450.0), ShellySim(C, name="Steckdose Klima", apower=780.0)
    for g in (ss, wp, klima):
        await g.start()
    yield ss, wp, klima
    for g in (ss, wp, klima):
        await g.stopp()


async def test_sunspec_lesen(geraete):
    g = SunSpec(A, 5020, 1)
    assert await g.erkunde()
    assert g.hersteller == "Fronius" and set(g.angebot()) == {"ac_w", "dc_w", "netz_w", "soc", "akku_w"}
    w = await g.werte()
    assert w["netz_w"] == -3000 and w["dc_w"] == 8000 and w["soc"] == 85 and w["akku_w"] == 500
    assert g.lade_max_w == 5000 and "laden_begrenzen" in g.angebot()  # Modell 124 erst nach werte() bekannt


async def test_suche_findet_alles(geraete):
    f = await suche([A, B, C, X], modbus_port=5020, http_port=8081)
    arten = [(x["art"], x["name"]) for x in f]
    assert arten == [("sunspec", "Fronius"), ("shelly", "Shelly Plus 1"), ("shelly", "Steckdose Klima")], arten
    assert f[0]["werte"]["netz_w"] == -3000


def test_dienste_auswertung():
    d = {"data": [{"start_timestamp": 0, "end_timestamp": 3600000, "marketprice": -12.5, "unit": "Eur/MWh"}]}
    assert preis_jetzt(d, 1000) == -1.25 and preis_jetzt(d, 4000000) is None
    from datetime import datetime
    p = {"result": {"watt_hours_period": {"2026-06-01 10:00:00": 1000, "2026-06-01 14:00:00": 2500,
                                          "2026-06-02 10:00:00": 9999}}}
    assert prognose_rest(p, datetime(2026, 6, 1, 12, 0)) == 2.5


async def test_ablauf_web(geraete, tmp_path, monkeypatch):
    ss, wp, klima = geraete
    monkeypatch.setitem(logik.STANDARD, "ein_s", 0)
    monkeypatch.setitem(logik.STANDARD, "aus_s", 0)
    app = baue_app(tmp_path, intervall=3600, scan_hosts=[A, B, C])
    async with TestClient(TestServer(app)) as c:
        # ohne Anmeldung kein Zugriff
        assert (await c.get("/api/status")).status == 401
        assert (await (await c.get("/api/sitzung")).json())["passwort_gesetzt"] is False
        code = (tmp_path / "einrichtungscode.txt").read_text().strip()
        assert (await c.post("/api/passwort", json={"passwort": "kurz", "einrichtungscode": code})).status == 400
        assert (await c.post("/api/passwort", json={"passwort": "sonnenschein", "einrichtungscode": code})).status == 200
        # zweites Setzen ohne Sitzung verweigert
        c.session.cookie_jar.clear()
        assert (await c.post("/api/passwort", json={"passwort": "angreifer123"})).status == 401
        assert (await c.post("/api/anmelden", json={"passwort": "falsch!!"})).status == 401
        assert (await c.post("/api/anmelden", json={"passwort": "sonnenschein"})).status == 200

        f = await (await c.post("/api/suche", json={"modbus_port": 5020, "http_port": 8081})).json()
        ss_id, wp_id, kl_id = (x["id"] for x in f)
        # Fehler: kein Netz
        r = await c.put("/api/konfig", json={"netz": None})
        assert r.status == 400 and "Netzmessung" in (await r.json())["fehler"]
        konfig = {"probelauf": False, "netz": {"id": ss_id, "wert": "netz_w"}, "pv": {"id": ss_id, "wert": "dc_w"},
                  "akku": {"id": ss_id, "kwh": 10, "min_soc": 20, "leistung_wert": "akku_w"},
                  "wp": {"id": wp_id, "gen": 2, "leistung_w": 1500},
                  "geraet": {"id": kl_id, "gen": 2, "name": "Klimagerät", "leistung_w": 800}}
        r = await c.put("/api/konfig", json=konfig)
        assert r.status == 200, await r.text()
        s = (await r.json())["status"]
        # 3000 W Einspeisung + 500 W Akkuladung (SOC 85 ≥ 80) = 3500 W -> WP (1500) und Klima (800)
        assert wp.an and klima.an, s
        assert s["status"] == "Das Haus läuft mit Sonnenstrom" and s["haus_w"] == 4500
        assert [g["name"] for g in s["geraete"]] == ["Wärmepumpe", "Klimagerät", "Akku 85 %"]

        # Netzmessung fällt aus -> nichts schalten, Status pausiert
        await ss.stopp()
        s = await app["steuerung"].zyklus()
        assert s["status"].startswith("Messung fehlt") and wp.befehle == [True, False] and klima.befehle == [True, False]  # Ruhezustand
        await ss.start()

        # Netzbezug -> nach Wartezeit (0 s) aus; WP erst nach Mindestlaufzeit
        await ss.setze(netz_w=2500, akku_w=0, soc=50)
        app["steuerung"].k["probelauf"] = False
        s = await app["steuerung"].zyklus()
        s = await app["steuerung"].zyklus()
        assert klima.an is False and wp.an is False, s  # nach dem Ausfall im Normalbetrieb, Bezug schaltet nichts ein

        # Automatik aus -> keine Befehle
        await c.post("/api/automatik", json={"an": False})
        n = len(wp.befehle) + len(klima.befehle)
        await ss.setze(netz_w=-6000)
        await app["steuerung"].zyklus()
        assert len(wp.befehle) + len(klima.befehle) == n
        assert app["steuerung"].status["status"] == "Automatik ist aus"

        # später ändern: Klimagerät entfernen, bleibt gespeichert
        konfig.pop("geraet")
        assert (await c.put("/api/konfig", json=konfig)).status == 200
        k = await (await c.get("/api/konfig")).json()
        assert k["geraet"] is None and k["eingerichtet"] is True
    # Neustart liest gespeicherte Einrichtung
    app2 = baue_app(tmp_path, intervall=3600)
    assert app2["steuerung"].k["wp"]["id"] == wp_id and app2["steuerung"].automatik is False


async def _speicher(g):
    """StorCtl_Mod, InWRte, InOutWRte_RvrtTms direkt aus Modell 124 lesen."""
    from pymodbus.client import AsyncModbusTcpClient
    c = AsyncModbusTcpClient(A, port=5020)
    await c.connect()
    r = (await c.read_holding_registers(g.modelle[124], count=26, device_id=1)).registers
    c.close()
    return r[5], r[13], r[15]


async def test_akku_ladebegrenzung(geraete, tmp_path, monkeypatch):
    from energiemanager_box import steuerung as st_mod
    from energiemanager_box.steuerung import Steuerung
    uhr = {"h": 9}

    class Zeit(st_mod.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 6, 1, uhr["h"], 0)
    monkeypatch.setattr(st_mod, "datetime", Zeit)
    st = Steuerung(tmp_path / "k.json")
    prog = {"kwh": 20.0}

    async def prognose(_):
        return prog["kwh"]
    monkeypatch.setattr(st.dienste, "prognose", prognose)
    ss_id = f"sunspec://{A}:5020/1"
    konfig = {"probelauf": True, "netz": {"id": ss_id, "wert": "netz_w"}, "einspeise_limit_w": 2000,
              "prognose": {"lat": 51, "lon": 13, "kwp": 10},
              "akku": {"id": ss_id, "kwh": 10, "min_soc": 20, "leistung_wert": "akku_w", "laden_begrenzen": True}}
    st.speichere(konfig)
    g = st._ss(ss_id)

    # Probelauf: nur loggen, nichts schreiben
    await st.zyklus()
    assert await _speicher(g) == (0, 10000, 0)

    # morgens, Prognose reicht (20 kWh ≥ 1,5 × 1,5 kWh Lücke): nur 3000 + 500 - 2000 = 1500 W laden = 30 %
    st.k["probelauf"] = False
    await st.zyklus()
    assert await _speicher(g) == (1, 3000, 900)

    # mittags: frei laden
    uhr["h"] = 12
    await st.zyklus()
    assert (await _speicher(g))[0] == 0

    # morgens ohne Prognose: frei laden
    uhr["h"], prog["kwh"] = 9, 0.0
    await st.zyklus()
    assert (await _speicher(g))[0] == 0

    # wieder begrenzt, dann Automatik aus -> aufheben
    prog["kwh"] = 20.0
    await st.zyklus()
    assert (await _speicher(g))[0] == 1
    st.setze_automatik(False)
    await st.zyklus()
    assert (await _speicher(g))[0] == 0

    # Ende der Steuerschleife hebt auf
    st.setze_automatik(True)
    await st.zyklus()
    assert (await _speicher(g))[0] == 1
    t = asyncio.create_task(st.lauf(3600))
    await asyncio.sleep(0.2)
    t.cancel()
    await asyncio.wait([t])
    assert (await _speicher(g))[0] == 0


async def test_wallbox(tmp_path, monkeypatch):
    monkeypatch.setitem(logik.STANDARD, "ein_s", 0)
    monkeypatch.setitem(logik.STANDARD, "aus_s", 0)
    ss, goe = SunSpecSim(D, port=5021, netz_w=-6000), GoESim(D, port=8181)
    for g in (ss, goe):
        await g.start()
    try:
        f = await suche([D, X], modbus_port=5021, http_port=8181)
        assert [(x["art"], x["name"], x["id"]) for x in f][1] == ("goe", "go-e Garage", f"goe://{D}:8181"), f
        app = baue_app(tmp_path, intervall=3600)
        st = app["steuerung"]
        ss_id = f[0]["id"]
        wb = {"id": f[1]["id"], "phasen": 3, "min_a": 6, "max_a": 16, "netzladen_a": 0}
        konfig = {"probelauf": False, "netz": {"id": ss_id, "wert": "netz_w"},
                  "akku": {"id": ss_id, "kwh": 10, "min_soc": 20, "leistung_wert": "akku_w"}, "wallbox": wb}
        from energiemanager_box.steuerung import pruefe_konfig
        assert pruefe_konfig({**konfig, "wallbox": {**wb, "min_a": 20}}) and pruefe_konfig({**konfig, "wallbox": {**wb, "phasen": 2}})
        assert pruefe_konfig(konfig) is None
        st.speichere(konfig)

        # 6000 W Einspeisung + 500 W Akku = 6500 W -> 9 A dreiphasig
        s = await st.zyklus()
        assert goe.befehle == [{"frc": 2, "amp": 9}] and goe.w["car"] == 2, s
        assert s["geraete"][0] == {"art": "wallbox", "name": "Auto", "an": True, "text": "Lädt mit 9 A (6,2 kW)",
                                   "zustand": "an", "etikett": "Lädt"}
        # gleiche Lage: Wallbox zählt als Verbrauch, kein neuer Befehl
        await ss.setze(netz_w=0)
        await st.zyklus()
        assert goe.befehle == [{"frc": 2, "amp": 9}]

        # Bezug -> Pause
        await ss.setze(netz_w=3000)
        s = await st.zyklus()
        assert goe.befehle[-1] == {"frc": 1} and goe.w["car"] == 3
        assert s["geraete"][0]["text"] == "Wartet auf mindestens 4,1 kW Überschuss" and s["geraete"][0]["etikett"] == "Pause"

        # kein Auto -> kein Laden
        goe.w["car"] = 1
        await ss.setze(netz_w=-8000)
        s = await st.zyklus()
        assert len(goe.befehle) == 2 and s["geraete"][0]["text"] == "Kein Auto angesteckt", (goe.befehle, s["status"], s["netz_w"])

        # Probelauf -> einmal Ruhezustand (Wallbox neutral), danach keine Befehle
        goe.w["car"] = 3
        st.k["probelauf"] = True
        await st.zyklus()
        await st.zyklus()
        assert goe.befehle[2:] == [{"frc": 0}]

        # zurück in den Normalbetrieb, dann Automatik aus -> wieder neutral
        st.k["probelauf"] = False
        await st.zyklus()
        assert goe.befehle[-1] == {"frc": 2, "amp": 12}
        st.setze_automatik(False)
        await st.zyklus()
        assert goe.befehle[-1] == {"frc": 0}
        st.setze_automatik(True)

        # Wallbox weg -> Kachel, kein Absturz
        await goe.stopp()
        s = await st.zyklus()
        assert s["geraete"][0]["text"] == "Nicht erreichbar"
        await goe.start()
    finally:
        for g in (ss, goe):
            await g.stopp()
