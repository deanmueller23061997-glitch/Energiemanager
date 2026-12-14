"""Akku-Ladegrenze über Herstellerregister (Huawei, Kostal) gegen Modbus-Simulatoren."""
import os
import struct

import pytest
from pymodbus.client import AsyncModbusTcpClient

from energiemanager_box import steuerung as st_mod
from energiemanager_box.geraete import suche
from energiemanager_box.steuerung import Steuerung, pruefe_konfig
from tests.simulatoren import HuaweiSim, KostalSim, SunSpecSim

N = os.environ.get("EM_TEST_NETZ", "127.0.0")
Z, H, K = f"{N}.40", f"{N}.41", f"{N}.42"


async def _regs(host, port, unit, adr, n=2, schreibe=None):
    c = AsyncModbusTcpClient(host, port=port)
    await c.connect()
    if schreibe:
        await c.write_registers(adr, schreibe, device_id=unit)
    r = (await c.read_holding_registers(adr, count=n, device_id=unit)).registers
    c.close()
    return r


async def huawei_grenze(neu=None):
    hi, lo = await _regs(H, 5040, 1, 47075, schreibe=neu and [neu >> 16, neu & 0xFFFF])
    return (hi << 16) | lo


async def kostal_grenze(neu=None):
    r = await _regs(K, 5041, 71, 1038, schreibe=neu and KostalSim.float_cdab(neu))
    return round(struct.unpack(">f", struct.pack(">HH", r[1], r[0]))[0])


@pytest.fixture
def uhr(monkeypatch):
    u = {"h": 9}

    class Zeit(st_mod.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 6, 1, u["h"], 0)
    monkeypatch.setattr(st_mod, "datetime", Zeit)
    return u


def _steuerung(tmp_path, monkeypatch, netz_id, akku):
    st = Steuerung(tmp_path / "k.json")

    async def prognose(_):
        return 20.0
    monkeypatch.setattr(st.dienste, "prognose", prognose)
    st.speichere({"probelauf": True, "netz": {"id": netz_id, "wert": "netz_w"}, "einspeise_limit_w": 2000,
                  "prognose": {"lat": 51, "lon": 13, "kwp": 10},
                  "akku": {"kwh": 10, "min_soc": 20, "leistung_wert": "akku_w", "laden_begrenzen": True, **akku}})
    return st


@pytest.fixture
async def huawei():
    zaehler, hw = SunSpecSim(Z, port=5042, netz_w=-3000), HuaweiSim(H, soc=85, akku_w=500)
    for g in (zaehler, hw):
        await g.start()
    yield zaehler, hw
    for g in (zaehler, hw):
        await g.stopp()


async def test_huawei_suche(huawei):
    f = await suche([H], modbus_port=5040, http_port=8199)
    assert [(x["art"], x["name"], x["id"]) for x in f] == [("huawei", "Huawei SUN2000-10KTL-M1", f"huawei://{H}:5040/1")]
    assert f[0]["werte"] == {"soc": 85.0, "akku_w": 500.0} and "laden_begrenzen" in f[0]["angebot"]
    assert pruefe_konfig({"netz": {"id": f"sunspec://{Z}:5042/1"}, "akku": {"id": f[0]["id"], "kwh": 10}}) is None


async def test_huawei_ladegrenze(huawei, uhr, tmp_path, monkeypatch):
    zaehler, hw = huawei
    st = _steuerung(tmp_path, monkeypatch, f"sunspec://{Z}:5042/1", {"id": f"huawei://{H}:5040/1"})
    g = st._ss(f"huawei://{H}:5040/1")

    await st.zyklus()  # Probelauf: Grenze bleibt frei
    assert await huawei_grenze() == 5000 and g.lade_max_w == 5000
    assert st.status["soc"] == 85 and st.status["akku_w"] == 500

    st.k["probelauf"] = False  # 3000 W Einspeisung + 500 W Akku - 2000 W Limit = 1500 W
    await st.zyklus()
    assert await huawei_grenze() == 1500

    await zaehler.setze(netz_w=-4000)  # neue Grenze 2500 W, aber Sperre von 15 min
    await st.zyklus()
    assert await huawei_grenze() == 1500
    g._geschrieben -= 901
    await st.zyklus()
    assert await huawei_grenze() == 2500
    g._geschrieben -= 901
    await zaehler.setze(netz_w=-4300)  # 2800 W: innerhalb der Totzone von 500 W
    await st.zyklus()
    assert await huawei_grenze() == 2500

    uhr["h"] = 12  # mittags frei laden: Aufheben sofort, ohne Sperre
    await st.zyklus()
    assert await huawei_grenze() == 5000

    uhr["h"] = 9  # Ruhezustand (Automatik aus) hebt auf
    g._geschrieben -= 901
    await st.zyklus()
    assert await huawei_grenze() == 2800
    st.setze_automatik(False)
    await st.zyklus()
    assert await huawei_grenze() == 5000


async def test_huawei_start_hebt_alte_grenze_auf(huawei, uhr, tmp_path, monkeypatch):
    await huawei_grenze(1000)  # Box war mit aktiver Grenze ausgefallen (Huawei hat keine Rückfallzeit)
    st = _steuerung(tmp_path, monkeypatch, f"sunspec://{Z}:5042/1", {"id": f"huawei://{H}:5040/1"})
    await st.zyklus()  # schon im Probelauf
    assert await huawei_grenze() == 5000


@pytest.fixture
async def kostal():
    k = KostalSim(K)
    await k.start()
    yield k
    await k.stopp()


async def test_kostal_ladegrenze(kostal, uhr, tmp_path, monkeypatch):
    kid = f"sunspec://{K}:5041/71"
    st = _steuerung(tmp_path, monkeypatch, kid, {"id": kid, "steuerung": "kostal"})
    await kostal_grenze(4000)
    await st.zyklus()  # Probelauf: nur freigeben (auf das Akku-Maximum)
    assert await kostal_grenze() == 5600 and st._ladegrenze().lade_max_w == 5600

    st.k["probelauf"] = False
    await st.zyklus()
    assert await kostal_grenze() == 1500
    await kostal_grenze(4000)  # in jedem Zyklus neu schreiben, sonst greift der Zeitablauf des Wechselrichters
    await st.zyklus()
    assert await kostal_grenze() == 1500

    st.setze_automatik(False)  # Ruhezustand
    await st.zyklus()
    assert await kostal_grenze() == 5600
    await kostal_grenze(4000)
    await st.zyklus()  # danach nichts mehr schreiben
    assert await kostal_grenze() == 4000


async def test_kostal_ohne_externe_steuerung(uhr, tmp_path, monkeypatch):
    k = KostalSim(K, port=5043, modus=0)  # Batteriesteuerung nicht auf „extern Modbus“
    await k.start()
    try:
        kid = f"sunspec://{K}:5043/71"
        st = _steuerung(tmp_path, monkeypatch, kid, {"id": kid, "steuerung": "kostal"})
        st.k["probelauf"] = False
        await st.zyklus()
        assert st._ladegrenze() is None and st.logik_cfg()["akku_laden_ab_uhr"] == 0
        assert pruefe_konfig({**st.k, "akku": {**st.k["akku"], "steuerung": "sma"}})
    finally:
        await k.stopp()
