"""Akku-Ladegrenze über Herstellerregister, für Speicher ohne SunSpec-Modell 124.

Gleiche Schnittstelle wie SunSpec: werte(), kann_laden_begrenzen(), begrenze_laden(watt | None), lade_max_w.

Huawei SUN2000 mit LUNA2000: Registerlagen aus der Bibliothek huawei-solar 3.2.4 (registers.py), Werte big-endian.
Kostal PLENTICORE: „PIKO IQ/PLENTICORE – Interface description MODBUS (TCP) & SunSpec“ Rev. 2.7 (DOC02308910-0016),
Abschnitt 3.4 „External battery management“.
SMA fehlt bewusst: 40149/40151 geben eine feste Lade-/Entladeleistung vor, keine Obergrenze (siehe README).
"""
from __future__ import annotations

import struct
import time

from pymodbus.client import AsyncModbusTcpClient

from .geraete import SunSpec

# Huawei (huawei-solar registers.py)
HW_MODELL = 30000          # MODEL_NAME, Text, 15 Register
HW_LADE_MAX = 37046        # STORAGE_MAXIMUM_CHARGE_POWER, U32 W, nur lesen: was der Akku höchstens kann
HW_SOC = 37760             # STORAGE_STATE_OF_CAPACITY, U16, 0,1 %
HW_LEISTUNG = 37765        # STORAGE_CHARGE_DISCHARGE_POWER, I32 W, positiv = laden
HW_LADEGRENZE = 47075      # STORAGE_MAXIMUM_CHARGING_POWER, U32 W, schreibbar
HW_SPERRE_S = 900          # höchstens eine neue Grenze je 15 min
HW_TOTZONE_W = 500
# Kostal (Rev. 2.7, Abschnitt 3.4), Float = 2 Register
KO_BYTEORDER = 5           # 0 = CDAB (Werkseinstellung), 1 = ABCD
KO_LADEGRENZE = 1038       # Battery max. charge power limit, absolute, W
KO_LADE_MAX = 1076         # Maximum charge power limit (read from battery), W
KO_MODUS = 1080            # Battery management mode: 2 = extern über MODBUS


class Huawei:
    """Huawei SUN2000 mit LUNA2000 über SDongle (Port 502) oder das WLAN des Wechselrichters (Port 6607).

    47075 ist eine Einstellung des Wechselrichters ohne Rückfallzeit. Ob sie im Flash landet, belegt keine Quelle;
    vorsichtshalber wie dauerhaft behandelt: eine neue Grenze höchstens alle 15 min und nur bei > 500 W Änderung.
    Aufheben = zurück auf das Maximum des Akkus (37046); das passiert ohne Sperre, beim Start und im Ruhezustand.
    """
    schema, art = "huawei", "huawei"

    def __init__(self, host: str, port: int = 502, unit: int = 1) -> None:
        self.host, self.port, self.unit = host, port, unit
        self.lade_max_w = 0.0
        self._laden: float | None = -1.0  # -1 = Zustand unbekannt: beim ersten Aufheben immer prüfen
        self._geschrieben = -HW_SPERRE_S  # Zeitpunkt der letzten neuen Grenze

    async def _mit(self, f):
        c = AsyncModbusTcpClient(self.host, port=self.port, timeout=3, retries=1)  # der SDongle ist träge
        if not await c.connect():
            raise IOError(f"{self.host}:{self.port} nicht erreichbar")
        try:
            return await f(c)
        finally:
            c.close()

    async def _lies(self, c, adr, n):
        r = await c.read_holding_registers(adr, count=n, device_id=self.unit)
        if r.isError():
            raise IOError(f"Modbus-Fehler bei {adr}")
        return r.registers

    async def erkunde(self) -> str | None:
        """Modellname aus 30000, z. B. „SUN2000-10KTL-M1“; None, wenn es kein Huawei-Wechselrichter ist."""
        try:
            regs = await self._mit(lambda c: self._lies(c, HW_MODELL, 15))
        except Exception:
            return None
        name = b"".join(r.to_bytes(2, "big") for r in regs).split(b"\0")[0].decode("ascii", "ignore").strip()
        return name if name.startswith("SUN2000") else None

    async def werte(self) -> dict[str, float]:
        async def lies(c):
            m, s, p = await self._lies(c, HW_LADE_MAX, 2), await self._lies(c, HW_SOC, 1), await self._lies(c, HW_LEISTUNG, 2)
            return (m[0] << 16) | m[1], s[0], struct.unpack(">i", struct.pack(">HH", *p))[0]
        lade_max, soc, leistung = await self._mit(lies)
        self.lade_max_w = float(lade_max) if 0 < lade_max < 0xFFFFFFFF else 0.0  # 0: kein Akku angeschlossen
        if not self.lade_max_w or soc == 0xFFFF:
            return {}
        return {"soc": soc / 10, "akku_w": float(leistung)}

    def angebot(self) -> list[str]:
        return ["akku_w", "laden_begrenzen", "soc"] if self.lade_max_w else []

    def kann_laden_begrenzen(self) -> bool:
        return self.lade_max_w > 0

    async def begrenze_laden(self, watt: float | None) -> None:
        jetzt = time.monotonic()
        if watt is None:
            if self._laden is None:
                return
            ziel = round(self.lade_max_w)
        else:
            watt = min(max(0.0, watt), self.lade_max_w)
            if self._laden is not None and self._laden >= 0 and abs(self._laden - watt) <= HW_TOTZONE_W:
                return
            if jetzt - self._geschrieben < HW_SPERRE_S:
                return  # alte Grenze bleibt bis zum Ablauf der Sperre
            ziel = round(watt)

        async def schreibe(c):
            if watt is None and tuple(await self._lies(c, HW_LADEGRENZE, 2)) == (ziel >> 16, ziel & 0xFFFF):
                return  # schon frei: nichts schreiben
            r = await c.write_registers(HW_LADEGRENZE, [ziel >> 16, ziel & 0xFFFF], device_id=self.unit)
            if r.isError():
                raise IOError(f"Modbus-Fehler beim Schreiben von {HW_LADEGRENZE}")
        await self._mit(schreibe)
        self._laden = watt
        if watt is not None:
            self._geschrieben = jetzt


class Kostal(SunSpec):
    """Kostal PLENTICORE (Port 1502, Geräte-ID 71). Messwerte weiter über SunSpec, Ladegrenze über Register 1038.

    Nur wirksam, wenn im Webserver „Batteriesteuerung extern über Protokoll (Modbus TCP)“ eingestellt ist
    (Servicecode, Register 1080 = 2). Kommen keine Befehle mehr, schaltet der Wechselrichter nach der dort
    eingestellten Zeit auf interne Steuerung zurück – deshalb wird die Grenze in jedem Zyklus neu geschrieben.
    """
    art = "kostal"

    def __init__(self, *a, **k) -> None:
        super().__init__(*a, **k)
        self._abcd = False

    def _float(self, regs) -> float:
        return struct.unpack(">f", struct.pack(">HH", *(regs if self._abcd else regs[::-1])))[0]

    async def werte(self) -> dict[str, float]:
        out = await super().werte()
        c = AsyncModbusTcpClient(self.host, port=self.port, timeout=3, retries=1)
        if not await c.connect():
            raise IOError(f"{self.host} nicht erreichbar")
        try:
            self._abcd = (await self._lies(c, KO_BYTEORDER, 1))[0] == 1
            modus = (await self._lies(c, KO_MODUS, 1))[0]
            lade_max = self._float(await self._lies(c, KO_LADE_MAX, 2))
        finally:
            c.close()
        self.lade_max_w = lade_max if modus == 2 and lade_max > 0 else 0.0
        return out

    def kann_laden_begrenzen(self) -> bool:
        return self.lade_max_w > 0

    async def begrenze_laden(self, watt: float | None) -> None:
        if watt is None and self._laden and self._laden[0] is None:
            return  # einmal freigegeben, danach übernimmt der Wechselrichter nach Ablauf seiner Zeit selbst
        wert = self.lade_max_w if watt is None else min(max(0.0, watt), self.lade_max_w)
        regs = list(struct.unpack(">HH", struct.pack(">f", wert)))
        c = AsyncModbusTcpClient(self.host, port=self.port, timeout=3, retries=1)
        if not await c.connect():
            raise IOError(f"{self.host} nicht erreichbar")
        try:
            r = await c.write_registers(KO_LADEGRENZE, regs if self._abcd else regs[::-1], device_id=self.unit)
            if r.isError():
                raise IOError(f"Modbus-Fehler beim Schreiben von {KO_LADEGRENZE}")
        finally:
            c.close()
        self._laden = (watt, time.monotonic())
