"""Lokale OCPP-1.6J-Zentrale: Wallboxen verbinden sich per WebSocket mit der Box (ws://<Box>:8887/<ChargePointId>).

Nachrichten laut OCPP 1.6 Edition 2 (Open Charge Alliance), umgesetzt mit der Bibliothek ocpp (Mobility House).
Gesteuert wird über ein eigenes Ladeprofil (TxDefaultProfile in Ampere, Grenze 0 = Pause) mit Ablaufzeit (validTo):
Fällt die Box aus, lädt die Wallbox nach spätestens 15 Minuten wieder nach ihren eigenen Einstellungen.
Nur Ladepunkte, deren Id als Wallbox eingetragen ist, werden angenommen; andere erscheinen nur in der Suche.
"""
from __future__ import annotations

import logging
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Callable

from ocpp.routing import after, on
from ocpp.v16 import ChargePoint, call, call_result
from websockets.asyncio.server import serve
from websockets.exceptions import ConnectionClosed

_LOG = logging.getLogger(__name__)
PROFIL_ID = 1  # nur dieses Profil wird gesetzt und gelöscht, eigene Profile des Betreibers bleiben
RUECKFALL_S = 900
ID_MUSTER = re.compile(r"[A-Za-z0-9._-]{1,48}")  # passt unverändert in ocpp://<Id>
HOECHSTENS = 8  # gleichzeitige Verbindungen; mehr Wallboxen hat kein Haus, schützt vor Verbindungsfluten
ANGESTECKT = ("Preparing", "Charging", "SuspendedEV", "SuspendedEVSE", "Finishing")
_aktiv: Zentrale | None = None


def _zeit(dt: datetime | None = None) -> str:
    return (dt or datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ")


def ladepunkt(cpid: str) -> Ladepunkt:
    """Angenommener, verbundener Ladepunkt mit denselben Methoden wie GoE (zustand, setze, freigeben)."""
    lp = _aktiv.punkte.get(cpid) if _aktiv else None
    if not lp or not lp.angenommen:
        raise IOError(f"Ladepunkt {cpid} nicht verbunden")
    return lp


class Ladepunkt(ChargePoint):
    def __init__(self, cpid: str, ws, zentrale: Zentrale) -> None:
        super().__init__(cpid, ws, response_timeout=10)
        self.zentrale, self.name, self.angenommen = zentrale, "", False
        self.status, self.anschluss, self.transaktion = None, 1, None
        self.leistung_w: float | None = None
        self.strom_a: float | None = None
        self._grenze: tuple[int, float] | None = None  # eigenes Profil: (Ampere, Zeitpunkt)

    def _id_tag(self) -> dict:
        return {"status": "Accepted" if self.angenommen else "Invalid"}

    # --- Nachrichten der Wallbox ---
    @on("BootNotification")
    def _boot(self, charge_point_vendor, charge_point_model, **_):
        self.name = f"{charge_point_vendor} {charge_point_model}".strip()
        self.angenommen = self.id in self.zentrale.erlaubt()
        # Rejected: die Wallbox meldet sich nach interval erneut – so wird sie angenommen, sobald sie eingetragen ist
        return call_result.BootNotification(current_time=_zeit(), interval=60 if self.angenommen else 30,
                                            status="Accepted" if self.angenommen else "Rejected")

    @after("BootNotification")
    async def _nach_boot(self, **_):
        if not self.angenommen:
            return
        # Viele Wallboxen melden ab Werk nur den Zählerstand; Leistung und Strom braucht die Phasenerkennung
        for k, v in (("MeterValuesSampledData", "Energy.Active.Import.Register,Power.Active.Import,Current.Import"),
                     ("MeterValueSampleInterval", "30")):
            try:
                await self.call(call.ChangeConfiguration(key=k, value=v))
            except Exception as ex:
                _LOG.info("%s: %s nicht gesetzt: %s", self.id, k, ex)

    @on("Heartbeat")
    def _herzschlag(self):
        return call_result.Heartbeat(current_time=_zeit())

    @on("StatusNotification")
    def _status(self, connector_id, status, **_):
        if connector_id:  # 0 = ganze Wallbox
            self.status, self.anschluss = status, connector_id
            if status != "Charging":
                self.leistung_w = 0.0
        return call_result.StatusNotification()

    @on("MeterValues")
    def _messwerte(self, meter_value, **_):
        for mw in meter_value[-1:]:
            leistung, strom = {}, []
            for s in mw.get("sampled_value", []):
                m, ph = s.get("measurand", "Energy.Active.Import.Register"), s.get("phase")
                if m == "Power.Active.Import":
                    leistung[ph] = float(s["value"]) * (1000 if s.get("unit") == "kW" else 1)
                elif m == "Current.Import" and ph != "N":
                    strom.append(float(s["value"]))
            if leistung:  # Summe fehlt bei manchen Wallboxen, dann Phasen addieren
                self.leistung_w = leistung.get(None, sum(leistung.values()))
            if strom:
                self.strom_a = max(strom)
        return call_result.MeterValues()

    @on("Authorize")
    def _autorisieren(self, **_):
        return call_result.Authorize(id_tag_info=self._id_tag())

    @on("StartTransaction")
    def _start(self, **_):
        self.transaktion = int(time.time()) % 2 ** 31
        return call_result.StartTransaction(transaction_id=self.transaktion, id_tag_info=self._id_tag())

    @on("StopTransaction")
    def _stopp(self, **_):
        self.transaktion, self.leistung_w = None, 0.0
        return call_result.StopTransaction()

    # --- Schnittstelle wie GoE ---
    async def zustand(self) -> dict:
        g = self._grenze
        frisch = g is not None and time.monotonic() - g[1] < RUECKFALL_S / 2  # danach neu senden, bevor es abläuft
        return {"verbunden": self.status in ANGESTECKT, "laedt": self.status == "Charging",
                "ampere": g[0] if frisch and g[0] else self.strom_a, "leistung_w": self.leistung_w,
                "frc": (2 if g[0] else 1) if frisch else 0,  # Bedeutung wie go-e: 0 frei, 1 gesperrt, 2 gesteuert
                "freigabe": (True if g[0] else False) if frisch else None}

    async def setze(self, laden: bool, ampere: int | None = None) -> None:
        grenze, jetzt = int(ampere) if laden else 0, datetime.now(timezone.utc)
        profil = {"charging_profile_id": PROFIL_ID, "stack_level": 0, "charging_profile_purpose": "TxDefaultProfile",
                  "charging_profile_kind": "Absolute", "valid_to": _zeit(jetzt + timedelta(seconds=RUECKFALL_S)),
                  "charging_schedule": {"charging_rate_unit": "A", "start_schedule": _zeit(jetzt - timedelta(minutes=1)),
                                        "charging_schedule_period": [{"start_period": 0, "limit": grenze}]}}
        r = await self.call(call.SetChargingProfile(connector_id=0, cs_charging_profiles=profil))
        if getattr(r, "status", None) != "Accepted":
            raise IOError(f"Ladeprofil abgelehnt: {getattr(r, 'status', r)}")
        self._grenze = (grenze, time.monotonic())
        if grenze and self.status == "Preparing" and self.transaktion is None:
            # Auto steckt, Wallbox wartet auf Freigabe (RFID/App): Ladevorgang selbst starten
            await self.call(call.RemoteStartTransaction(id_tag="Energiemanager", connector_id=self.anschluss))

    async def freigeben(self) -> None:
        """Eigenes Ladeprofil löschen: Wallbox lädt wieder nach ihren eigenen Einstellungen."""
        await self.call(call.ClearChargingProfile(id=PROFIL_ID))
        self._grenze = None


class Zentrale:
    def __init__(self, konfig: Callable[[], dict], host: str = "0.0.0.0", port: int = 8887) -> None:
        self.konfig, self.host, self.port = konfig, host, port
        self.punkte: dict[str, Ladepunkt] = {}
        self._server = None

    def erlaubt(self) -> set[str]:
        gid = str((self.konfig().get("wallbox") or {}).get("id") or "")
        return {gid[len("ocpp://"):]} if gid.startswith("ocpp://") else set()

    def funde(self) -> list[dict]:
        """Verbundene, noch nicht eingetragene Ladepunkte für die Suche."""
        erlaubt = self.erlaubt()
        return [{"art": "ocpp", "id": f"ocpp://{i}", "host": i, "name": lp.name}
                for i, lp in sorted(self.punkte.items()) if lp.name and i not in erlaubt]

    async def start(self) -> None:
        global _aktiv
        self._server = await serve(self._verbindung, self.host, self.port, subprotocols=["ocpp1.6"],
                                   process_request=self._pruefe, max_size=2 ** 16)
        _aktiv = self
        _LOG.info("OCPP-Zentrale wartet auf Wallboxen an Port %d", self.port)

    async def stopp(self) -> None:
        global _aktiv
        if self._server:
            self._server.close()
            await self._server.wait_closed()
        if _aktiv is self:
            _aktiv = None

    def _pruefe(self, ws, anfrage):
        if not ID_MUSTER.fullmatch(anfrage.path.rsplit("/", 1)[-1]):
            return ws.respond(404, "Unbekannter Ladepunkt\n")
        if len(self.punkte) >= HOECHSTENS:
            return ws.respond(503, "Zu viele Verbindungen\n")
        return None

    async def _verbindung(self, ws) -> None:
        cpid = ws.request.path.rsplit("/", 1)[-1]
        lp = Ladepunkt(cpid, ws, self)
        if alt := self.punkte.get(cpid):  # Wallbox hat neu verbunden, alte Verbindung ist tot
            await alt._connection.close()
        self.punkte[cpid] = lp
        try:
            await lp.start()
        except ConnectionClosed:
            pass
        finally:
            if self.punkte.get(cpid) is lp:
                del self.punkte[cpid]
            _LOG.info("Ladepunkt %s getrennt", cpid)
