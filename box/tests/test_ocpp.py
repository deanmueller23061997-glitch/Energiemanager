"""OCPP 1.6J: Wallbox verbindet sich mit der Box, wird nur eingetragen angenommen und über Ladeprofile gesteuert."""
import asyncio
import os

import pytest
from aiohttp.test_utils import TestClient, TestServer
from websockets.asyncio.client import connect
from websockets.exceptions import InvalidStatus

from energiemanager_box import logik
from energiemanager_box.ocpp_zentrale import Zentrale, ladepunkt
from energiemanager_box.steuerung import Steuerung, pruefe_konfig
from energiemanager_box.web import baue_app
from tests.simulatoren import OcppSim, SunSpecSim

N = os.environ.get("EM_TEST_NETZ", "127.0.0")
H = f"{N}.40"
URL = f"ws://{H}:18887"


async def warte(bedingung, s=3.0):
    for _ in range(int(s / 0.02)):
        if bedingung():
            return
        await asyncio.sleep(0.02)
    raise AssertionError("Zeit abgelaufen")


@pytest.fixture
async def anlage(tmp_path, monkeypatch):
    monkeypatch.setitem(logik.STANDARD, "ein_s", 0)
    monkeypatch.setitem(logik.STANDARD, "aus_s", 0)
    ss = SunSpecSim(H, port=5040, netz_w=-6000)
    await ss.start()
    st = Steuerung(tmp_path / "k.json")
    st.speichere({"probelauf": False, "netz": {"id": f"sunspec://{H}:5040/1", "wert": "netz_w"},
                  "akku": {"id": f"sunspec://{H}:5040/1", "kwh": 10, "min_soc": 20, "leistung_wert": "akku_w"},
                  "wallbox": {"id": "ocpp://EH123456", "phasen": 3, "min_a": 6, "max_a": 16, "netzladen_a": 0}})
    z = Zentrale(lambda: st.k, H, 18887)
    await z.start()
    yield ss, st, z
    await z.stopp()
    await ss.stopp()


async def test_nur_eingetragene_wallbox(anlage):
    _, st, z = anlage
    assert pruefe_konfig(st.k) is None and pruefe_konfig({**st.k, "wallbox": {**st.k["wallbox"], "id": "ocpp://"}})
    fremd = OcppSim(URL, cpid="FREMD-1", vendor="Alfen", model="Eve Single")
    await fremd.start()
    assert fremd.boot == "Rejected" and z.funde() == [{"art": "ocpp", "id": "ocpp://FREMD-1", "host": "FREMD-1",
                                                       "name": "Alfen Eve Single"}]
    with pytest.raises(IOError):
        ladepunkt("FREMD-1")
    for pfad in ("a%20b", "x?y=1", ""):  # Ids, die nicht in ocpp://<Id> passen, schon beim Verbindungsaufbau abweisen
        with pytest.raises(InvalidStatus):
            await connect(f"{URL}/{pfad}", subprotocols=["ocpp1.6"], proxy=None)
    wb = OcppSim(URL)
    await wb.start()
    assert wb.boot == "Accepted" and ladepunkt("EH123456").name == "Easee Home"
    await warte(lambda: len(wb.aktionen("ChangeConfiguration")) == 2)  # Leistung und Strom anfordern
    assert [x["id"] for x in z.funde()] == ["ocpp://FREMD-1"]
    await fremd.stopp()
    await wb.stopp()


async def test_laden_pause_ruhe(anlage):
    ss, st, z = anlage
    wb = OcppSim(URL)
    await wb.start()
    await warte(lambda: ladepunkt("EH123456").status == "Preparing")

    # 6000 W Einspeisung + 500 W Akku -> 9 A dreiphasig: Ladeprofil, dann Ladevorgang starten (Wallbox wartet auf Freigabe)
    await st.zyklus()
    p = wb.aktionen("SetChargingProfile")[-1]
    assert (p["charging_profile_purpose"], p["charging_schedule"]["charging_rate_unit"]) == ("TxDefaultProfile", "A")
    assert wb.grenze == 9 and p["valid_to"] and len(wb.aktionen("RemoteStartTransaction")) == 1
    await warte(lambda: wb.status == "Charging" and ladepunkt("EH123456").leistung_w == 9 * 690)
    await ss.setze(netz_w=0)  # die Wallbox nimmt jetzt den Überschuss ab
    s = await st.zyklus()  # gleiche Lage: nichts Neues senden
    assert len(wb.aktionen("SetChargingProfile")) == 1
    assert s["geraete"][0]["text"] == "Lädt mit 9 A (6,2 kW)" and s["geraete"][0]["etikett"] == "Lädt"

    # Bezug -> Pause mit Grenze 0
    await ss.setze(netz_w=3000)
    s = await st.zyklus()
    assert wb.grenze == 0
    await warte(lambda: ladepunkt("EH123456").status == "SuspendedEVSE")
    s = await st.zyklus()
    assert s["geraete"][0]["etikett"] == "Pause" and len(wb.aktionen("SetChargingProfile")) == 2

    # Probelauf: einmal Ruhezustand (Profil löschen), danach nichts mehr senden
    await ss.setze(netz_w=-8000)
    st.k["probelauf"] = True
    await st.zyklus()
    await st.zyklus()
    assert wb.befehle[-1][0] == "ClearChargingProfile" and len(wb.aktionen("ClearChargingProfile")) == 1
    assert len(wb.aktionen("SetChargingProfile")) == 2
    await warte(lambda: wb.status == "Charging")  # ohne Profil lädt die Wallbox nach ihren Einstellungen

    # Normalbetrieb, dann Automatik aus -> Profil gelöscht
    st.k["probelauf"] = False
    await st.zyklus()
    assert wb.grenze == 12
    st.setze_automatik(False)
    await st.zyklus()
    assert wb.grenze is None and len(wb.aktionen("ClearChargingProfile")) == 2

    # Verbindung weg -> Kachel, kein Absturz
    st.setze_automatik(True)
    await wb.stopp()
    await warte(lambda: "EH123456" not in z.punkte)
    s = await st.zyklus()
    assert s["geraete"][0]["text"] == "Nicht erreichbar"


async def test_web_adresse_und_suche(tmp_path):
    app = baue_app(tmp_path, intervall=3600, scan_hosts=[f"{N}.49"], ocpp=(H, 18888))
    async with TestClient(TestServer(app)) as c:
        code = (tmp_path / "einrichtungscode.txt").read_text().strip()
        await c.post("/api/passwort", json={"passwort": "sonnenschein", "einrichtungscode": code})
        wb = OcppSim(f"ws://{H}:18888", cpid="ALFEN01", vendor="Alfen", model="Eve")
        await wb.start()
        o = await (await c.get("/api/ocpp")).json()
        assert o["adresse"].startswith("ws://") and o["adresse"].endswith(":18888/") and o["funde"][0]["name"] == "Alfen Eve"
        f = await (await c.post("/api/suche", json={"modbus_port": 5049, "http_port": 8149})).json()
        assert f == o["funde"]
        await wb.stopp()
