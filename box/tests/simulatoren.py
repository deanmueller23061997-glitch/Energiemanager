"""Simulierte Geräte für Tests: SunSpec-Wechselrichter mit Zähler und Batterie, Shelly Gen2, go-e Charger, OCPP-Wallbox."""
from __future__ import annotations

import asyncio
import json

from aiohttp import web
from ocpp.routing import after, on
from ocpp.v16 import ChargePoint, call, call_result
from websockets.asyncio.client import connect
from pymodbus.datastore import ModbusDeviceContext, ModbusSequentialDataBlock, ModbusServerContext
from pymodbus.server import ModbusTcpServer


def _u16(v):
    return v & 0xFFFF


def sunspec_register(netz_w=-3000, dc_w=8000, soc=85, akku_w=500, hersteller="Fronius", lade_max_w=5000):
    r = [0x5375, 0x6E53]
    name = hersteller.encode().ljust(32, b"\0")
    common = [1, 66] + [int.from_bytes(name[i:i + 2], "big") for i in range(0, 32, 2)] + [0] * 50
    inv = [103, 50] + [0] * 50
    inv[14], inv[15], inv[31], inv[32] = _u16(dc_w - 300), 0, _u16(dc_w), 0
    meter = [203, 105] + [0] * 105
    meter[18], meter[22] = _u16(netz_w), 0
    bat = [802, 62] + [0] * 62
    bat[11], bat[56], bat[47], bat[63] = soc, 0, _u16(akku_w), 0
    # Modell 124 (Basic Storage Controls) laut model_124.json: InWRte in 0,01 % (InOutWRte_SF = -2), 100 % = frei
    sto = [124, 24] + [0] * 24
    sto[2], sto[8], sto[13], sto[18], sto[22], sto[25] = lade_max_w, soc, 10000, 0, 0, _u16(-2)
    return r + common + inv + meter + bat + sto + [0xFFFF, 0]


class SunSpecSim:  # pymodbus-Datenblock zählt ab 1, daher 40001 = Register 40000
    def __init__(self, host="127.0.0.3", port=5020, **werte):
        self.host, self.port = host, port
        self.block = ModbusSequentialDataBlock(40001, sunspec_register(**werte))
        self.ctx = ModbusServerContext(devices={1: ModbusDeviceContext(hr=self.block)}, single=False)
        self.server = None

    async def setze(self, **werte):
        """Neue Messwerte über Modbus-Schreibzugriffe einspielen (wie ein echtes Gerät, das sich ändert)."""
        from pymodbus.client import AsyncModbusTcpClient
        regs = sunspec_register(**werte)
        c = AsyncModbusTcpClient(self.host, port=self.port)
        await c.connect()
        for i in range(0, len(regs), 100):
            await c.write_registers(40000 + i, regs[i:i + 100], device_id=1)
        c.close()

    async def start(self):
        self.server = ModbusTcpServer(self.ctx, address=(self.host, self.port))
        await self.server.listen()

    async def stopp(self):
        await self.server.shutdown()


class ShellySim:
    def __init__(self, host, port=8081, name="Shelly Plus 1", apower=0.0):
        self.host, self.port, self.name, self.an, self.apower, self.befehle = host, port, name, False, apower, []

    async def start(self):
        app = web.Application()
        app.add_routes([
            web.get("/shelly", lambda r: web.json_response({"id": "shellyplus1-abc", "gen": 2, "name": self.name,
                                                            "model": "SNSW-001X16EU"})),
            web.get("/rpc/Switch.GetStatus", lambda r: web.json_response(
                {"id": 0, "output": self.an, "apower": self.apower if self.an else 0.0})),
            web.get("/rpc/Switch.Set", self._set)])
        self.runner = web.AppRunner(app)
        await self.runner.setup()
        await web.TCPSite(self.runner, self.host, self.port).start()

    async def _set(self, r):
        self.an = r.query["on"] == "true"
        self.befehle.append(self.an)
        return web.json_response({"was_on": not self.an})

    async def stopp(self):
        await self.runner.cleanup()


class GoESim:
    """go-e Charger mit lokaler HTTP-API v2. car: 1 kein Auto, 2 lädt, 3 wartet, 4 fertig."""

    def __init__(self, host, port=8181, car=3):
        self.host, self.port, self.befehle = host, port, []
        self.w = {"sse": "123456", "typ": "go-eCharger", "fna": "go-e Garage", "car": car, "amp": 16, "frc": 0}

    def status(self):
        laedt = self.w["car"] == 2
        nrg = [230] * 4 + [self.w["amp"] * laedt] * 3 + [0] * 4 + [self.w["amp"] * 690 * laedt] + [1] * 4
        return {"nrg": nrg, **self.w}  # w["nrg"] überschreibt (z. B. einphasig ladendes Auto)

    async def start(self):
        app = web.Application()
        app.add_routes([web.get("/api/status", self._status), web.get("/api/set", self._set)])
        self.runner = web.AppRunner(app)
        await self.runner.setup()
        await web.TCPSite(self.runner, self.host, self.port).start()

    async def _status(self, r):
        d, f = self.status(), r.query.get("filter")
        return web.json_response({k: d[k] for k in f.split(",") if k in d} if f else d)

    async def _set(self, r):
        neu = {k: json.loads(v) for k, v in r.query.items()}
        self.befehle.append(neu)
        self.w.update(neu)
        if self.w["car"] in (2, 3):  # Auto folgt der Freigabe
            self.w["car"] = 2 if self.w["frc"] == 2 else 3
        return web.json_response({k: True for k in neu})

    async def stopp(self):
        await self.runner.cleanup()


class _SimPunkt(ChargePoint):
    """Ladepunkt-Seite: beantwortet die Befehle der Zentrale und meldet danach den neuen Zustand."""

    def __init__(self, sim):
        super().__init__(sim.cpid, sim.ws)
        self.sim = sim

    @on("SetChargingProfile")
    def _profil(self, connector_id, cs_charging_profiles):
        self.sim.befehle.append(("SetChargingProfile", cs_charging_profiles))
        self.sim.grenze = cs_charging_profiles["charging_schedule"]["charging_schedule_period"][0]["limit"]
        return call_result.SetChargingProfile(status="Accepted")

    @on("ClearChargingProfile")
    def _loeschen(self, **d):
        self.sim.befehle.append(("ClearChargingProfile", d))
        self.sim.grenze = None
        return call_result.ClearChargingProfile(status="Accepted")

    @on("RemoteStartTransaction")
    def _fernstart(self, **d):
        self.sim.befehle.append(("RemoteStartTransaction", d))
        return call_result.RemoteStartTransaction(status="Accepted")

    @on("ChangeConfiguration")
    def _konfig(self, key, value):
        self.sim.befehle.append(("ChangeConfiguration", {key: value}))
        return call_result.ChangeConfiguration(status="Accepted")

    @after("RemoteStartTransaction")
    async def _gestartet(self, **_):
        r = await self.call(call.StartTransaction(connector_id=1, id_tag="Energiemanager", meter_start=0,
                                                  timestamp="2026-06-01T10:00:00Z"))
        self.sim.transaktion = r.transaction_id
        await self.sim.melde()

    @after("SetChargingProfile")
    async def _nach_profil(self, **_):
        await self.sim.melde()

    @after("ClearChargingProfile")
    async def _nach_loeschen(self, **_):
        await self.sim.melde()


class OcppSim:
    """Wallbox mit OCPP 1.6J, die auf Freigabe wartet (RFID/App): ohne Transaktion „Preparing“."""

    def __init__(self, url, cpid="EH123456", status="Preparing", vendor="Easee", model="Home"):
        self.url, self.cpid, self.status, self.vendor, self.model = url, cpid, status, vendor, model
        self.befehle, self.grenze, self.transaktion, self.boot = [], None, None, None

    async def start(self):
        self.ws = await connect(f"{self.url}/{self.cpid}", subprotocols=["ocpp1.6"], proxy=None)
        self.cp = _SimPunkt(self)
        self.task = asyncio.create_task(self.cp.start())
        self.boot = (await self.cp.call(call.BootNotification(charge_point_vendor=self.vendor,
                                                              charge_point_model=self.model))).status
        await self.melde()

    async def melde(self):
        if self.transaktion:  # Ladeprofil gibt den Strom vor, ohne Profil volle 16 A
            self.status = "Charging" if self.grenze is None or self.grenze > 0 else "SuspendedEVSE"
        a = (16 if self.grenze is None else self.grenze) if self.status == "Charging" else 0
        await self.cp.call(call.StatusNotification(connector_id=1, error_code="NoError", status=self.status))
        await self.cp.call(call.MeterValues(connector_id=1, meter_value=[{"timestamp": "2026-06-01T10:00:00Z", "sampled_value": [
            {"value": str(a * 690), "measurand": "Power.Active.Import", "unit": "W"},
            *({"value": str(a), "measurand": "Current.Import", "phase": f"L{i}", "unit": "A"} for i in (1, 2, 3))]}]))

    def aktionen(self, art):
        return [d for a, d in self.befehle if a == art]

    async def stopp(self):
        await self.ws.close()
        await asyncio.gather(self.task, return_exceptions=True)  # endet mit ConnectionClosed
