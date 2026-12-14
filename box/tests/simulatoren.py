"""Simulierte Geräte für Tests: SunSpec-Wechselrichter mit Zähler und Batterie, Shelly Gen2, go-e Charger, KEBA."""
from __future__ import annotations

import asyncio
import json

from aiohttp import web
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


class HuaweiSim(SunSpecSim):
    """Huawei SUN2000 mit LUNA2000: Modellname, Akku-Maximum, Ladestand, Leistung, Ladegrenze 47075 (U32, big-endian)."""

    def __init__(self, host, port=5040, soc=55.5, akku_w=-1200, lade_max_w=5000):
        self.host, self.port, self.server = host, port, None
        r = [0] * 17200
        r[0:8] = [int.from_bytes(b"SUN2000-10KTL-M1"[i:i + 2], "big") for i in range(0, 16, 2)]
        r[7046:7048] = [lade_max_w >> 16, lade_max_w & 0xFFFF]
        r[7760] = round(soc * 10)
        r[7765:7767] = [_u16(akku_w >> 16), _u16(akku_w)]
        r[17075:17077] = [lade_max_w >> 16, lade_max_w & 0xFFFF]
        self.ctx = ModbusServerContext(devices={1: ModbusDeviceContext(hr=ModbusSequentialDataBlock(30001, r))})


class KostalSim(SunSpecSim):
    """Kostal PLENTICORE: SunSpec ab 40000 plus Batterie-Register 1038/1076/1080 als Float in CDAB-Reihenfolge."""

    def __init__(self, host, port=5041, modus=2, lade_max_w=5600.0):
        self.host, self.port, self.server = host, port, None
        r = [0] * 40000 + sunspec_register(hersteller="KOSTAL", lade_max_w=0)
        r[1076:1078] = self.float_cdab(lade_max_w)
        r[1038:1040] = self.float_cdab(lade_max_w)
        r[1080] = modus
        self.ctx = ModbusServerContext(devices={71: ModbusDeviceContext(hr=ModbusSequentialDataBlock(1, r))})

    @staticmethod
    def float_cdab(w):
        import struct
        hi, lo = struct.unpack(">HH", struct.pack(">f", w))
        return [lo, hi]

class KebaSim(asyncio.DatagramProtocol):
    """KEBA KeContact P30 mit UDP-Schnittstelle. Antwortet wie das Gerät an denselben Port des Absenders.
    plug 7 = Auto angesteckt und verriegelt; ohne Freigabe (ena 0) lädt es nicht."""

    def __init__(self, host, port=17090, plug=7, curr_hw=32000):
        self.host, self.port, self.befehle, self.stumm = host, port, [], False
        self.w = {"Plug": plug, "Enable sys": 1, "Curr user": 32000, "Curr HW": curr_hw}

    def bericht(self, n):
        w, laedt = self.w, self.w["Plug"] >= 5 and self.w["Enable sys"] == 1
        max_curr = min(w["Curr user"], w["Curr HW"])
        if n == 1:
            return {"ID": "1", "Product": "KC-P30-EC240422-E00", "Serial": "12345678", "Firmware": "P30 v 3.10.16"}
        if n == 2:
            return {"ID": "2", "State": 3 if laedt else 2 if w["Plug"] >= 5 else 1, "Plug": w["Plug"],
                    "Enable sys": w["Enable sys"], "Enable user": w["Enable sys"], "Max curr": max_curr,
                    "Curr HW": w["Curr HW"], "Curr user": w["Curr user"], "Serial": "12345678"}
        i = max_curr if laedt else 0
        return {"ID": "3", "U1": 230, "U2": 230, "U3": 230, "I1": i, "I2": i, "I3": i, "P": i * 690, "E pres": 0}

    def datagram_received(self, data, addr):
        if self.stumm:
            return
        t = data.decode().strip()
        if t.startswith("report "):
            a = json.dumps(self.bericht(int(t.split()[1])))
        else:
            self.befehle.append(t)
            cmd, _, wert = t.partition(" ")
            if cmd == "ena" and wert in ("0", "1"):
                self.w["Enable sys"], a = int(wert), "TCH-OK :done"
            elif cmd == "curr" and wert.isdigit() and 6000 <= int(wert) <= 63000:
                self.w["Curr user"], a = int(wert), "TCH-OK :done"
            else:
                a = "TCH-ERR"
        self.tr.sendto(a.encode(), (addr[0], self.port))

    async def start(self):
        self.tr, _ = await asyncio.get_running_loop().create_datagram_endpoint(lambda: self, local_addr=(self.host, self.port))

    async def stopp(self):
        self.tr.close()
