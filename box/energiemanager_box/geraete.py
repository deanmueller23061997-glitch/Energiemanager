"""Gerätetreiber (lokal, ohne Cloud) und Netzwerksuche.

SunSpec über Modbus TCP: Wechselrichter, Zähler, Speicher vieler Hersteller (Fronius, SMA, Kostal, SolarEdge …).
Shelly: Relais und Schaltsteckdosen über die lokale HTTP-Schnittstelle (Gen1 und Gen2+).
go-e Charger: Wallbox über die lokale HTTP-API v2 (Schlüssel laut github.com/goecharger/go-eCharger-API-v2).
KEBA KeContact P20/P30 (c- und x-Serie): Wallbox über die lokale UDP-Schnittstelle, Port 7090 (KEBA „UDP Programmers Guide“).
Registerlagen laut SunSpec-Modelldefinitionen (pysunspec2), Offsets ab Modellbeginn inkl. ID und L.
"""
from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import socket
import time
import weakref

import aiohttp
from pymodbus.client import AsyncModbusTcpClient

_LOG = logging.getLogger(__name__)

SUNS = (0x5375, 0x6E53)  # "SunS"
BASIS = (40000, 0, 50000)
# Modell -> {Wert: (Offset, SF-Offset)}
MODELLE = {
    **{m: {"ac_w": (14, 15), "dc_w": (31, 32)} for m in (101, 102, 103)},   # Wechselrichter
    **{m: {"netz_w": (18, 22)} for m in (201, 202, 203, 204)},             # Zähler
    124: {"soc": (8, 22)},                                                 # Speicher (alt)
    802: {"soc": (11, 56), "akku_w": (47, 63)},                            # Batterie
}
NAN16 = (0x8000, 0xFFFF)
# Modell 124 (Basic Storage Controls), Offsets laut pysunspec2 model_124.json
WCHAMAX, STORCTL_MOD, INWRTE, RVRTTMS, WCHAMAX_SF, INOUTWRTE_SF = 2, 5, 13, 15, 18, 25
RUECKFALL_S = 900  # fällt die Box aus, lädt der Wechselrichter danach von selbst wieder normal


def _s16(v: int) -> int:
    return v - 0x10000 if v >= 0x8000 else v


class SunSpec:
    """Ein SunSpec-Gerät. Merkt sich die Lage der Modelle nach dem ersten Lesen."""
    schema, art = "sunspec", "sunspec124"  # art: Weg der Ladebegrenzung (Herstellerklassen in akkus.py)

    def __init__(self, host: str, port: int = 502, unit: int = 1) -> None:
        self.host, self.port, self.unit = host, port, unit
        self.modelle: dict[int, int] = {}  # Modell-ID -> Startadresse
        self.hersteller = ""
        self.lade_max_w = 0.0  # WChaMax aus Modell 124, 0 = Ladeleistung nicht steuerbar
        self._in_sf = 0
        self._laden: tuple[float | None, float] | None = None  # zuletzt geschrieben: (Watt | None, Zeitpunkt)

    async def _lies(self, c, adr, n):
        r = await c.read_holding_registers(adr, count=n, device_id=self.unit)
        if r.isError():
            raise IOError(f"Modbus-Fehler bei {adr}")
        return r.registers

    async def erkunde(self, c=None) -> bool:
        eigen = c is None
        if eigen:
            c = AsyncModbusTcpClient(self.host, port=self.port, timeout=2, retries=0)
            if not await c.connect():
                return False
        try:
            for b in BASIS:
                try:
                    if tuple(await self._lies(c, b, 2)) != SUNS:
                        continue
                except (IOError, Exception):
                    continue
                adr, self.modelle = b + 2, {}
                for _ in range(40):
                    mid, ln = await self._lies(c, adr, 2)
                    if mid == 0xFFFF:
                        break
                    self.modelle[mid] = adr
                    if mid == 1:  # Common: Hersteller als Text
                        regs = await self._lies(c, adr + 2, 16)
                        self.hersteller = b"".join(r.to_bytes(2, "big") for r in regs).rstrip(b"\0").decode(
                            "ascii", "ignore").strip()
                    adr += 2 + ln
                return True
            return False
        finally:
            if eigen:
                c.close()

    def angebot(self) -> list[str]:
        """Welche Werte das Gerät liefern kann (und ob es die Akku-Ladeleistung begrenzen kann)."""
        return sorted({w for m in self.modelle if m in MODELLE for w in MODELLE[m]}
                      | ({"laden_begrenzen"} if self.kann_laden_begrenzen() else set()))

    def kann_laden_begrenzen(self) -> bool:
        """Erst nach werte() bekannt."""
        return 124 in self.modelle and self.lade_max_w > 0

    async def begrenze_laden(self, watt: float | None) -> None:
        """Ladeleistung des Akkus begrenzen (None = Begrenzung aufheben) über SunSpec Modell 124.

        InWRte in % von WChaMax, StorCtl_Mod Bit 0 schaltet die Ladegrenze ein, InOutWRte_RvrtTms setzt
        sie nach Ablauf zurück. Quelle Fronius-Handbuch „Modbus TCP & RTU“ (42,0410,2649, manuals.fronius.com),
        Basic Storage Control: StorCtl_Mod = 1 aktiviert die Ladegrenze, InWRte in % von WChaMax (mit SF),
        Modell 124 ab Register 40343 (int+SF) – InOutWRte_RvrtTms liegt dort also bei 40358.
        """
        jetzt, alt = time.monotonic(), self._laden
        if watt is None:
            if alt and alt[0] is None:
                return
        else:
            watt = min(max(0.0, watt), self.lade_max_w)
            if alt and alt[0] is not None and abs(alt[0] - watt) <= 100 and jetzt - alt[1] < RUECKFALL_S / 2:
                return  # Rückfallzeit vor Ablauf erneuern, sonst nur bei spürbarer Änderung schreiben
        c = AsyncModbusTcpClient(self.host, port=self.port, timeout=3, retries=1)
        if not await c.connect():
            raise IOError(f"{self.host} nicht erreichbar")
        try:
            start = self.modelle[124]
            mod = (await self._lies(c, start + STORCTL_MOD, 1))[0]
            if watt is None:
                if mod & 1:  # nur Bit 0 löschen, eine Entladegrenze (Bit 1) bleibt unberührt
                    await self._schreibe(c, start + STORCTL_MOD, mod & ~1)
            else:
                prozent = min(32767, round(min(100.0, max(0.0, watt / self.lade_max_w * 100)) / 10 ** self._in_sf))  # int16
                await self._schreibe(c, start + INWRTE, prozent)
                await self._schreibe(c, start + RVRTTMS, RUECKFALL_S)
                await self._schreibe(c, start + STORCTL_MOD, mod | 1)
            self._laden = (watt, jetzt)
        finally:
            c.close()

    async def _schreibe(self, c, adr, wert):
        r = await c.write_register(adr, wert & 0xFFFF, device_id=self.unit)
        if r.isError():
            raise IOError(f"Modbus-Fehler beim Schreiben von {adr}")

    async def werte(self) -> dict[str, float]:
        c = AsyncModbusTcpClient(self.host, port=self.port, timeout=3, retries=1)
        if not await c.connect():
            raise IOError(f"{self.host} nicht erreichbar")
        try:
            if not self.modelle and not await self.erkunde(c):
                raise IOError(f"{self.host} spricht kein SunSpec")
            out = {}
            for mid, start in self.modelle.items():
                for name, (o, so) in MODELLE.get(mid, {}).items():
                    regs = await self._lies(c, start, max(o, so) + 1)
                    roh, sf = regs[o], _s16(regs[so])
                    if roh in NAN16 or regs[so] == 0x8000:
                        continue
                    wert = (roh if name == "soc" else _s16(roh)) * 10 ** sf
                    out.setdefault(name, wert)
            if 124 in self.modelle:  # Grenzen für die Ladebegrenzung
                r = await self._lies(c, self.modelle[124], INOUTWRTE_SF + 1)
                ok = r[WCHAMAX] != 0xFFFF and 0x8000 not in (r[WCHAMAX_SF], r[INOUTWRTE_SF])
                self.lade_max_w = r[WCHAMAX] * 10 ** _s16(r[WCHAMAX_SF]) if ok else 0.0
                self._in_sf = _s16(r[INOUTWRTE_SF])
            return out
        finally:
            c.close()


class Shelly:
    """Shelly-Relais/Steckdose. gen 1: /relay, gen 2+: RPC."""

    def __init__(self, host: str, kanal: int = 0, gen: int = 2) -> None:
        self.host, self.kanal, self.gen = host, kanal, gen

    async def _get(self, pfad, **params):
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=3)) as s:
            async with s.get(f"http://{self.host}{pfad}", params=params) as r:
                r.raise_for_status()
                return await r.json(content_type=None)

    async def zustand(self) -> tuple[bool, float | None]:
        if self.gen >= 2:
            d = await self._get("/rpc/Switch.GetStatus", id=self.kanal)
            return bool(d.get("output")), d.get("apower")
        d = await self._get(f"/relay/{self.kanal}")
        st = await self._get("/status")
        meters = st.get("meters") or [{}]
        return bool(d.get("ison")), meters[min(self.kanal, len(meters) - 1)].get("power")

    async def schalte(self, an: bool) -> None:
        if self.gen >= 2:
            await self._get("/rpc/Switch.Set", id=self.kanal, on="true" if an else "false")
        else:
            await self._get(f"/relay/{self.kanal}", turn="on" if an else "off")


class GoE:
    """go-e Charger. Die lokale HTTP-API v2 muss in der go-e-App eingeschaltet sein."""

    _get = Shelly._get

    def __init__(self, host: str) -> None:
        self.host = host

    async def zustand(self) -> dict:
        d = await self._get("/api/status", filter="car,amp,frc,nrg")
        nrg = d.get("nrg") or []
        # car: 1 bereit ohne Auto, 2 lädt, 3 wartet auf Auto, 4 fertig, 0/5 Fehler; nrg[11] = Gesamtleistung
        # freigabe: True = Laden erzwungen, False = gesperrt, None = neutral (die Wallbox entscheidet selbst)
        return {"verbunden": d.get("car") in (2, 3, 4), "laedt": d.get("car") == 2, "ampere": d.get("amp"),
                "leistung_w": nrg[11] if len(nrg) > 11 else None, "frc": d.get("frc"),
                "freigabe": {2: True, 1: False}.get(d.get("frc"))}

    async def setze(self, laden: bool, ampere: int | None = None) -> None:
        # frc 2 = Laden erzwingen, 1 = Laden sperren (0 neutral würde beim Anstecken ungesteuert laden)
        await self._get("/api/set", frc=2 if laden else 1, **({"amp": int(ampere)} if laden and ampere else {}))

    async def freigeben(self) -> None:
        """frc 0: Wallbox lädt wieder nach ihren eigenen Einstellungen (Automatik aus)."""
        await self._get("/api/set", frc=0)


KEBA_PORT = 7090
KEBA_BIND = "0.0.0.0"  # lokale Adresse; Tests setzen eine eigene, weil KEBA stets an Port 7090 des Absenders antwortet
KEBA_ABSTAND_S = 0.1   # Mindestabstand zwischen zwei Befehlen an dieselbe Wallbox (UDP Programmers Guide)
_keba_sperren: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()
_keba_zuletzt: dict[str, float] = {}


class _Empfang(asyncio.DatagramProtocol):
    def __init__(self) -> None:
        self.q: asyncio.Queue = asyncio.Queue()
        self.zu = asyncio.get_running_loop().create_future()

    def datagram_received(self, data, addr) -> None:
        self.q.put_nowait((addr[0], data.decode("utf-8", "ignore").strip()))

    def connection_lost(self, exc) -> None:
        self.zu.set_result(None)


async def _keba_udp(befehl: str, hosts: list[str], port: int, passt, zeit: float) -> dict[str, str]:
    """befehl an alle hosts senden, je Host die erste passende Antwort sammeln.

    Die Antwort kommt an Port 7090 des Absenders, also muss die Box selbst diesen Port belegen. Eine Sperre je
    Ereignisschleife sorgt dafür, dass Suche und Steuerung ihn nicht gleichzeitig öffnen.
    """
    loop = asyncio.get_running_loop()
    async with _keba_sperren.setdefault(loop, asyncio.Lock()):
        tr, pr = await loop.create_datagram_endpoint(_Empfang, local_addr=(KEBA_BIND, port))
        try:
            for h in hosts:
                if (rest := _keba_zuletzt.get(h, 0) + KEBA_ABSTAND_S - time.monotonic()) > 0:
                    await asyncio.sleep(rest)
                tr.sendto(befehl.encode(), (h, port))
                _keba_zuletzt[h] = time.monotonic()
            out, ende = {}, loop.time() + zeit
            while len(out) < len(hosts) and (rest := ende - loop.time()) > 0:
                try:
                    h, text = await asyncio.wait_for(pr.q.get(), rest)
                except asyncio.TimeoutError:
                    break
                try:  # die Wallbox meldet sich auch ungefragt (z. B. {"State": 2}) – nur passende Antworten zählen
                    if h in hosts and h not in out and passt(text):
                        out[h] = text
                except ValueError:
                    pass
            return out
        finally:
            tr.close()
            await pr.zu  # Socket erst danach wirklich frei, sonst schlägt das nächste Binden fehl


def _bericht_passt(n):
    return lambda t: t.startswith("{") and str(json.loads(t).get("ID")) == str(n)


class Keba:
    """KEBA KeContact P20/P30 (c- und x-Serie). Die UDP-Schnittstelle muss an der Wallbox per DIP-Schalter
    eingeschaltet sein (DSW1.3 = ON laut Installationsanleitung/UDP Programmers Guide)."""

    def __init__(self, host: str, port: int = KEBA_PORT) -> None:
        if ":" in host:  # Netloc aus der ID "keba://HOST[:PORT]"
            host, p = host.rsplit(":", 1)
            port = int(p)
        self.host, self.port = host, port

    async def _frage(self, befehl: str, passt, versuche: int = 2) -> str:
        for _ in range(versuche):  # UDP kann Pakete verlieren; alle Befehle hier sind wiederholbar
            if t := (await _keba_udp(befehl, [self.host], self.port, passt, 1.5)).get(self.host):
                return t
        raise IOError(f"KEBA {self.host} antwortet nicht auf „{befehl}“")

    async def _bericht(self, n: int) -> dict:
        return json.loads(await self._frage(f"report {n}", _bericht_passt(n)))

    async def _befehl(self, befehl: str) -> None:
        t = await self._frage(befehl, lambda t: t.startswith("TCH-"))
        if not t.startswith("TCH-OK"):  # z. B. "TCH-ERR"
            raise IOError(f"KEBA {self.host} lehnt „{befehl}“ ab: {t}")

    async def zustand(self) -> dict:
        r2, r3 = await self._bericht(2), await self._bericht(3)
        # State: 0 Start, 1 nicht bereit, 2 bereit, 3 lädt, 4 Fehler, 5 Autorisierung abgelehnt.
        # Plug: 0 frei, 1/3 Kabel an der Box, 5/7 Kabel auch am Auto. Ströme in mA, P in mW.
        return {"verbunden": (r2.get("Plug") or 0) >= 5, "laedt": r2.get("State") == 3,
                "ampere": round((r2.get("Max curr") or 0) / 1000),
                "leistung_w": r3["P"] / 1000 if isinstance(r3.get("P"), (int, float)) else None,
                "freigabe": r2.get("Enable sys") == 1}

    async def setze(self, laden: bool, ampere: int | None = None) -> None:
        if not laden:
            return await self._befehl("ena 0")
        if ampere:  # erst den Strom, dann freigeben: sonst lädt das Auto kurz mit dem alten, höheren Strom
            await self._befehl(f"curr {min(63000, max(6000, int(ampere) * 1000))}")
        await self._befehl("ena 1")

    async def freigeben(self) -> None:
        """Wie ohne Energiemanager: freigeben mit dem Höchststrom der Wallbox (Curr HW, per DIP-Schalter)."""
        hw = (await self._bericht(2)).get("Curr HW") or 0
        if hw >= 6000:
            await self._befehl(f"curr {min(63000, hw)}")
        await self._befehl("ena 1")


async def _suche_keba(hosts: list[str], port: int) -> list[dict]:
    """Unicast „report 1“ an alle Hosts der Suche; Antwort enthält Produktbezeichnung und Seriennummer."""
    try:
        antworten = await _keba_udp("report 1", hosts, port, _bericht_passt(1), 1.5)
    except OSError as e:  # Port 7090 belegt o. Ä.: Suche der anderen Geräte nicht stören
        _LOG.warning("KEBA-Suche nicht möglich: %s", e)
        return []
    h_id = lambda h: f"keba://{h}" + (f":{port}" if port != KEBA_PORT else "")  # noqa: E731
    return [{"art": "keba", "id": h_id(h), "host": h, "name": json.loads(t).get("Product") or "KEBA KeContact"}
            for h, t in antworten.items()]


def eigene_ip() -> str:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))  # sendet nichts, ermittelt nur die eigene Adresse
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


def eigenes_netz() -> ipaddress.IPv4Network:
    return ipaddress.ip_network(f"{eigene_ip()}/24", strict=False)


async def _offen(host, port, t=0.6) -> bool:
    try:
        _, w = await asyncio.wait_for(asyncio.open_connection(host, port), t)
        w.close()
        return True
    except (OSError, asyncio.TimeoutError):
        return False


async def _pruefe_shelly(host, port):
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=1.5)) as s:
            async with s.get(f"http://{host}:{port}/shelly") as r:
                d = await r.json(content_type=None)
    except Exception:
        return None
    gen = d.get("gen", 1)
    name = d.get("name") or d.get("model") or d.get("type") or "Shelly"
    kanaele = d.get("num_outputs", 1)
    if not (gen >= 2 or "type" in d):
        return None
    ergebnis = []
    for k in range(max(1, kanaele)):
        sh = Shelly(f"{host}:{port}" if port != 80 else host, k, gen)
        try:
            an, w = await sh.zustand()
        except Exception:
            continue
        ergebnis.append({"art": "shelly", "id": f"shelly://{sh.host}/{k}", "host": sh.host, "kanal": k, "gen": gen,
                         "name": f"{name} – Kanal {k + 1}" if kanaele > 1 else name, "an": an, "leistung_w": w})
    return ergebnis


async def _pruefe_goe(host, port):
    h = f"{host}:{port}" if port != 80 else host
    try:
        d = await GoE(h)._get("/api/status", filter="sse,typ,fna")
    except Exception:
        return None
    if not isinstance(d, dict) or not d.get("sse"):
        return None
    return {"art": "goe", "id": f"goe://{h}", "host": h, "name": d.get("fna") or d.get("typ") or "go-e Charger"}


async def suche(hosts: list[str] | None = None, modbus_port: int = 502, http_port: int = 80,
                keba_port: int = KEBA_PORT) -> list[dict]:
    """Sucht im Heimnetz nach SunSpec-Geräten, Huawei-Wechselrichtern, Shellys, go-e- und KEBA-Wallboxen."""
    from .akkus import Huawei  # akkus.py baut auf SunSpec auf
    hosts = hosts or [str(h) for h in eigenes_netz().hosts()]
    sem = asyncio.Semaphore(64)
    funde: list[dict] = []

    async def ein_host(h):
        async with sem:
            gefunden = False
            # gängige Geräteadressen; Kostal PLENTICORE antwortet auf Port 1502 mit Geräte-ID 71
            for port, units in ((modbus_port, (1, 126, 0)), (1502, (71,))):
                if gefunden or not await _offen(h, port):
                    continue
                for unit in units:
                    g = SunSpec(h, port, unit)
                    try:
                        if await g.erkunde():
                            werte = await g.werte()
                            funde.append({"art": "sunspec", "id": f"sunspec://{h}:{port}/{unit}", "host": h,
                                          "port": port, "unit": unit, "name": g.hersteller or "SunSpec-Gerät",
                                          "angebot": g.angebot(), "werte": werte})
                            gefunden = True
                            break
                    except Exception as e:  # Gerät antwortet, aber nicht wie erwartet
                        _LOG.debug("SunSpec %s/%s: %s", h, unit, e)
            # Huawei spricht kein SunSpec: SDongle Port 502, WLAN des Wechselrichters Port 6607; Geräte-ID 1 oder 0
            for port in (modbus_port, 6607):
                if gefunden or not await _offen(h, port):
                    continue
                for unit in (1, 0):
                    g = Huawei(h, port, unit)
                    if name := await g.erkunde():
                        try:
                            werte = await g.werte()
                        except Exception as e:
                            _LOG.debug("Huawei %s/%s: %s", h, unit, e)
                            werte = {}
                        funde.append({"art": "huawei", "id": f"huawei://{h}:{port}/{unit}", "host": h, "port": port,
                                      "unit": unit, "name": f"Huawei {name}", "angebot": g.angebot(), "werte": werte})
                        gefunden = True
                        break
            if await _offen(h, http_port):
                funde.extend(await _pruefe_shelly(h, http_port) or [])
                if g := await _pruefe_goe(h, http_port):
                    funde.append(g)

    *_, keba = await asyncio.gather(*(ein_host(h) for h in hosts), _suche_keba(hosts, keba_port))
    funde.extend(keba)
    return sorted(funde, key=lambda f: (f["art"] not in ("sunspec", "huawei"), f["id"]))
