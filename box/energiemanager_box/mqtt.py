"""Optionale Anbindung an Home Assistant per MQTT mit MQTT-Discovery (Gerät „Energiemanager“).

Konfiguration: "mqtt": {"host", "port" (1883, mit TLS 8883), "benutzer", "passwort", "tls" (bool),
"ca" (PEM-Text einer eigenen CA, optional)}. Format der Discovery-Nachricht:
https://www.home-assistant.io/integrations/mqtt/ (Abschnitt „Device discovery payload“).
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import random
import secrets
import ssl
from pathlib import Path

import aiomqtt

from . import __version__
from .steuerung import Steuerung

_LOG = logging.getLogger(__name__)
MASKE = "********"  # statt des Passworts an die Web-App
PREISMODI = ["normal", "guenstig", "teuer", "negativ"]
HA = "homeassistant"


def pruefe(k: dict) -> str | None:
    """Fehlertext oder None."""
    m = k.get("mqtt")
    if not m:
        return None
    p = port(m) if isinstance(m, dict) else None
    if p is None or not (isinstance(m.get("host"), str) and m["host"].strip()) or type(p) is not int or not 1 <= p <= 65535:
        return "Bitte bei Home Assistant die Broker-Adresse und einen Port zwischen 1 und 65535 eintragen."
    if not isinstance(m.get("tls", False), bool) or not isinstance(m.get("ca") or "", str):
        return "Einstellung „Verschlüsselt (TLS)“ ist ungültig."
    try:
        tls_kontext(m)
    except (ssl.SSLError, ValueError):
        return "Das CA-Zertifikat ist kein gültiges PEM-Zertifikat (Text ab „-----BEGIN CERTIFICATE-----“)."
    return None


def port(m: dict):
    return m.get("port", 8883 if m.get("tls") else 1883)


def tls_kontext(m: dict) -> ssl.SSLContext | None:
    """Prüft Kette und Hostnamen immer (Standard von create_default_context). Mit eigener CA gilt nur diese,
    sonst die Zertifizierungsstellen des Systems. Einen Schalter ohne Prüfung gibt es bewusst nicht."""
    if not m.get("tls"):
        return None
    return ssl.create_default_context(cadata=(m.get("ca") or "").strip() or None)


def geraete_id(daten: Path) -> str:
    """Bleibt über Neustarts gleich, sonst legt Home Assistant jedes Mal ein neues Gerät an."""
    datei = daten / "mqtt_id.txt"
    if not datei.exists():
        datei.parent.mkdir(parents=True, exist_ok=True)
        datei.write_text("em_" + secrets.token_hex(4) + "\n")
    return datei.read_text().strip()


class Mqtt:
    def __init__(self, st: Steuerung, daten: Path) -> None:
        self.st = st
        self.id = geraete_id(daten)
        basis = f"energiemanager/{self.id}"
        self.t_zustand, self.t_verfuegbar, self.t_befehl = f"{basis}/zustand", f"{basis}/verfuegbar", f"{basis}/automatik/setzen"
        self.t_discovery = f"{HA}/device/{self.id}/config"
        self._neu = asyncio.Event()
        self._task: asyncio.Task | None = None
        self._cfg = None
        st.nach_zyklus.append(lambda s: self._neu.set())  # nur Signal: Senden läuft getrennt, blockiert nie

    # --- Lebenszyklus ---
    def start(self) -> None:
        self._cfg = self.st.k.get("mqtt")
        if self._cfg and not self._task:
            self._task = asyncio.create_task(self._lauf(self._cfg))

    async def stopp(self) -> None:
        if self._task:
            self._task.cancel()
            await asyncio.wait([self._task], timeout=5)
            self._task = None

    async def neu_starten(self) -> None:
        """Nach Konfigurationsänderung; nur wenn sich am MQTT-Teil etwas geändert hat."""
        if self.st.k.get("mqtt") != self._cfg:
            await self.stopp()
            self.start()

    # --- Verbindung ---
    async def _lauf(self, cfg: dict) -> None:
        pause = 1
        while True:
            try:
                async with aiomqtt.Client(
                        cfg["host"], port(cfg), tls_context=tls_kontext(cfg), username=cfg.get("benutzer") or None,
                        password=(cfg.get("passwort") or None) if cfg.get("benutzer") else None, identifier=f"energiemanager-{self.id}", timeout=10,
                        will=aiomqtt.Will(self.t_verfuegbar, "offline", qos=1, retain=True)) as c:
                    try:
                        await c.subscribe(self.t_befehl)
                        await c.subscribe(f"{HA}/status")  # Geburtsnachricht von Home Assistant
                        await self._ankuendigen(c)
                        _LOG.info("MQTT verbunden mit %s", cfg["host"])
                        pause = 1
                        async with asyncio.TaskGroup() as tg:
                            tg.create_task(self._senden(c))
                            tg.create_task(self._empfangen(c))
                    except asyncio.CancelledError:  # sauberes Trennen löst den Last Will nicht aus
                        with contextlib.suppress(Exception):
                            await asyncio.wait_for(c.publish(self.t_verfuegbar, "offline", qos=1, retain=True), 2)
                        raise
            except asyncio.CancelledError:
                raise
            except Exception as e:
                _LOG.warning("MQTT-Broker %s nicht erreichbar (%s), neuer Versuch in %d s", cfg["host"], e, pause)
            await asyncio.sleep(pause)
            pause = min(pause * 2, 300)

    async def _ankuendigen(self, c: aiomqtt.Client) -> None:
        await c.publish(self.t_discovery, json.dumps(self.discovery(), ensure_ascii=False), qos=1, retain=True)
        await c.publish(self.t_verfuegbar, "online", qos=1, retain=True)
        self._neu.set()

    async def _senden(self, c: aiomqtt.Client) -> None:
        while True:
            await self._neu.wait()
            self._neu.clear()
            await c.publish(self.t_zustand, json.dumps(self.zustand(), ensure_ascii=False), qos=1, retain=True)

    async def _empfangen(self, c: aiomqtt.Client) -> None:
        async for m in c.messages:
            text = m.payload.decode(errors="replace") if isinstance(m.payload, bytes) else str(m.payload)
            if m.topic.matches(f"{HA}/status") and text == "online":
                # Home Assistant neu gestartet: laut Doku Discovery erneut senden, mit Zufallsverzögerung
                await asyncio.sleep(random.uniform(0, 2))
                await self._ankuendigen(c)
            elif m.topic.matches(self.t_befehl) and text in ("ON", "OFF"):
                self.st.setze_automatik(text == "ON")
                self._neu.set()  # Schalter sofort bestätigen, Statustext folgt mit dem nächsten Zyklus
                try:
                    await self.st.zyklus()  # wie in der Web-App: sofort umsetzen (z. B. Wallbox freigeben)
                except Exception:
                    _LOG.exception("Zyklus nach MQTT-Befehl fehlgeschlagen")

    # --- Inhalte ---
    def zustand(self) -> dict:
        s = self.st.status
        rund = lambda w: None if w is None else round(w)  # noqa: E731
        return {"status": s.get("status"), "ueberschuss_w": rund(s.get("ueberschuss_w")), "haus_w": rund(s.get("haus_w")),
                "preismodus": s.get("preismodus"), "automatik": "ON" if self.st.automatik else "OFF",
                "probelauf": "ON" if self.st.k.get("probelauf", True) else "OFF"}

    def discovery(self) -> dict:
        def e(schluessel, plattform, name, **x):
            return f"{self.id}_{schluessel}", {"p": plattform, "name": name, "unique_id": f"{self.id}_{schluessel}",
                                                "value_template": f"{{{{ value_json.{schluessel} }}}}", **x}
        leistung = {"device_class": "power", "state_class": "measurement", "unit_of_measurement": "W"}
        return {
            "dev": {"identifiers": [self.id], "name": "Energiemanager", "manufacturer": "Energiemanager",
                    "model": "Energiemanager-Box", "sw_version": __version__},
            "o": {"name": "Energiemanager-Box", "sw_version": __version__},
            # gemeinsam für alle Entitäten: ein JSON-Zustand, eine Verfügbarkeit
            "state_topic": self.t_zustand, "availability_topic": self.t_verfuegbar, "qos": 1,
            "cmps": dict([
                e("status", "sensor", "Status", icon="mdi:solar-power"),
                e("ueberschuss_w", "sensor", "Überschuss", **leistung),
                e("preismodus", "sensor", "Preismodus", device_class="enum", options=PREISMODI),
                e("haus_w", "sensor", "Hausverbrauch", **leistung),
                e("automatik", "switch", "Automatik", command_topic=self.t_befehl),
                e("probelauf", "binary_sensor", "Probelauf"),
            ]),
        }
