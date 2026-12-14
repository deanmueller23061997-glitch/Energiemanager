"""Web-Server der Box: Web-App, Anmeldung und Schnittstelle für Assistent und Dashboard."""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import os
import secrets
import signal
import time
from pathlib import Path

from aiohttp import web

from . import mqtt, update
from .geraete import eigene_ip, suche
from .ocpp_zentrale import Zentrale
from .steuerung import Steuerung, pruefe_konfig

STATIC = Path(__file__).parent / "static"
_LOG = logging.getLogger(__name__)
ZEICHEN = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # ohne 0/O, 1/I – gut vom Aufkleber abzulesen
BREMSE = 1.0  # Sekunden Wartezeit nach Fehlversuch; Tests setzen 0
OFFEN = {"/", "/api/sitzung", "/api/anmelden", "/api/passwort", "/manifest.webmanifest", "/icon.svg"}


class Zugang:
    """Ein Passwort für die Box, gespeichert als scrypt-Hash. Sitzungen nur im Speicher."""

    def __init__(self, datei: Path) -> None:
        self.datei = datei
        self.sitzungen: set[str] = set()

    def gesetzt(self) -> bool:
        return self.datei.exists()

    def setze(self, pw: str) -> None:
        salz = os.urandom(16)
        h = hashlib.scrypt(pw.encode(), salt=salz, n=2 ** 14, r=8, p=1)
        self.datei.parent.mkdir(parents=True, exist_ok=True)
        self.datei.write_text(json.dumps({"salz": salz.hex(), "hash": h.hex()}))
        os.chmod(self.datei, 0o600)
        self.sitzungen.clear()

    def pruefe(self, pw: str) -> bool:
        d = json.loads(self.datei.read_text())
        h = hashlib.scrypt(pw.encode(), salt=bytes.fromhex(d["salz"]), n=2 ** 14, r=8, p=1)
        return hmac.compare_digest(h.hex(), d["hash"])

    def neue_sitzung(self) -> str:
        t = secrets.token_urlsafe(32)
        self.sitzungen.add(t)
        return t


def einrichtungscode(datei: Path) -> str:
    """Code für das erste Passwort. Vorrang: EM_EINRICHTUNGSCODE (Seriengerät), vorhandene Datei, sonst neu."""
    code = os.environ.get("EM_EINRICHTUNGSCODE") or (datei.read_text().strip() if datei.exists() else "")
    if not code:
        code = "-".join("".join(secrets.choice(ZEICHEN) for _ in range(4)) for _ in range(3))
    datei.parent.mkdir(parents=True, exist_ok=True)
    datei.write_text(code + "\n")
    os.chmod(datei, 0o600)
    return code


def _normal(code: str) -> bytes:
    return code.upper().replace("-", "").replace(" ", "").encode()


class Sperre:
    """Nach 10 Fehlversuchen ist eine IP 15 Minuten gesperrt. Nur im Speicher: ein Neustart hebt sie auf."""
    GRENZE, DAUER = 10, 15 * 60

    def __init__(self) -> None:
        self.fehler: dict[str, tuple[int, float]] = {}

    def gesperrt(self, ip: str) -> bool:
        n, zuletzt = self.fehler.get(ip, (0, 0.0))
        if n >= self.GRENZE and time.monotonic() - zuletzt >= self.DAUER:
            del self.fehler[ip]
            return False
        return n >= self.GRENZE

    async def fehlschlag(self, ip: str) -> None:
        n, _ = self.fehler.get(ip, (0, 0.0))
        self.fehler[ip] = (n + 1, time.monotonic())
        await asyncio.sleep(BREMSE)

    def erfolg(self, ip: str) -> None:
        self.fehler.pop(ip, None)


def baue_app(daten: Path, intervall: int = 60, scan_hosts: list[str] | None = None,
             scan_ports: tuple[int, int] = (502, 80), ocpp: tuple[str, int] | None = None) -> web.Application:
    st = Steuerung(daten / "konfig.json")
    oz = Zentrale(lambda: st.k, *ocpp) if ocpp else None  # (Adresse, Port); ohne: keine OCPP-Wallboxen
    mq = mqtt.Mqtt(st, daten)
    zg = Zugang(daten / "zugang.json")
    sp = Sperre()
    code_datei = daten / "einrichtungscode.txt"
    # Ohne Code könnte beim ersten Start jeder im Heimnetz das Passwort setzen ("wer zuerst kommt").
    code = None if zg.gesetzt() else einrichtungscode(code_datei)
    if code:
        _LOG.warning("Einrichtungscode für das erste Passwort: %s (auch in %s)", code, code_datei)

    @web.middleware
    async def schutz(req, handler):
        if req.path not in OFFEN and not req.path.startswith("/static/"):
            if req.cookies.get("em") not in zg.sitzungen:
                raise web.HTTPUnauthorized(text="Bitte anmelden")
        resp = await handler(req)
        resp.headers.update({"X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY",
                             "Referrer-Policy": "same-origin", "Cache-Control": "no-store"})
        return resp

    def mit_sitzung(resp: web.Response) -> web.Response:
        resp.set_cookie("em", zg.neue_sitzung(), httponly=True, samesite="Strict", max_age=30 * 86400)
        return resp

    async def index(req):
        return web.FileResponse(STATIC / "index.html")

    async def sitzung(req):
        return web.json_response({"passwort_gesetzt": zg.gesetzt(), "angemeldet": req.cookies.get("em") in zg.sitzungen,
                                  "eingerichtet": bool(st.k.get("eingerichtet")), "einrichtungscode_noetig": not zg.gesetzt()})

    def zu_viele(ip: str) -> web.Response | None:
        if sp.gesperrt(ip):
            return web.json_response({"fehler": "Zu viele Fehlversuche. Bitte in 15 Minuten erneut versuchen."},
                                     status=429)
        return None

    async def passwort(req):
        d = await req.json()
        if zg.gesetzt():
            if req.cookies.get("em") not in zg.sitzungen:
                raise web.HTTPUnauthorized(text="Bitte anmelden")
        else:
            if gesperrt := zu_viele(req.remote):
                return gesperrt
            if not hmac.compare_digest(_normal(str(d.get("einrichtungscode", ""))), _normal(code)):
                await sp.fehlschlag(req.remote)
                return web.json_response({"fehler": "Einrichtungscode stimmt nicht."}, status=403)
        pw = str(d.get("passwort", ""))
        if len(pw) < 8:
            return web.json_response({"fehler": "Das Passwort braucht mindestens 8 Zeichen."}, status=400)
        erstes = not zg.gesetzt()
        zg.setze(pw)
        if erstes:
            sp.erfolg(req.remote)
            code_datei.unlink(missing_ok=True)  # Code ist verbraucht
        return mit_sitzung(web.json_response({"ok": True}))

    async def anmelden(req):
        d = await req.json()
        if gesperrt := zu_viele(req.remote):
            return gesperrt
        if not zg.gesetzt() or not zg.pruefe(str(d.get("passwort", ""))):
            await sp.fehlschlag(req.remote)
            return web.json_response({"fehler": "Passwort stimmt nicht."}, status=401)
        sp.erfolg(req.remote)
        return mit_sitzung(web.json_response({"ok": True}))

    async def status(req):
        return web.json_response(st.status)

    async def konfig_holen(req):
        k = st.k
        if (k.get("mqtt") or {}).get("passwort"):  # Passwort verlässt die Box nie
            k = {**k, "mqtt": {**k["mqtt"], "passwort": mqtt.MASKE}}
        return web.json_response(k)

    async def konfig_setzen(req):
        neu = await req.json()
        if fehler := pruefe_konfig(neu) or mqtt.pruefe(neu):
            return web.json_response({"fehler": fehler}, status=400)
        if neu.get("mqtt") and neu["mqtt"].get("passwort") in (None, "", mqtt.MASKE):  # Web-App kennt es nicht
            neu["mqtt"]["passwort"] = (st.k.get("mqtt") or {}).get("passwort", "")
        st.speichere(neu)
        await mq.neu_starten()
        await st.zyklus()
        return web.json_response({"ok": True, "status": st.status})

    async def suchen(req):
        d = await req.json() if req.can_read_body else {}
        return web.json_response(await suche(d.get("hosts") or scan_hosts, d.get("modbus_port", scan_ports[0]),
                                             d.get("http_port", scan_ports[1])) + (oz.funde() if oz else []))

    async def ocpp_info(req):
        """Adresse, die in der Wallbox als OCPP-Server einzutragen ist, und verbundene neue Ladepunkte."""
        return web.json_response({"adresse": f"ws://{eigene_ip()}:{ocpp[1]}/" if oz else None,
                                  "funde": oz.funde() if oz else []})

    async def automatik(req):
        st.setze_automatik(bool((await req.json()).get("an")))
        await st.zyklus()
        return web.json_response(st.status)

    async def update_pruefen(req):
        """Für die Anzeige in der Web-App: laufende Version, ggf. neuere (gültig signierte) Version und Hinweis."""
        d = {"version": update.VERSION, "eingeschaltet": update.eingeschaltet(), "installierbar": update.installierbar(),
             "neu": None, "angebot": None, "hinweis": None}
        if not d["eingeschaltet"]:
            return web.json_response(d)  # nur die Version anzeigen
        try:
            a = await update.angebot()
        except update.UpdateFehler as e:
            return web.json_response({**d, "fehler": str(e)}, status=502)
        d.update(angebot=a, neu=a and a["version"], hinweis="Auf dem neuesten Stand." if not a else None if d["installierbar"]
                 else "Diese Installation aktualisiert sich nicht selbst – bitte das neue Docker-Image verwenden.")
        return web.json_response(d)

    async def update_installieren(req):
        try:
            v = await update.installiere()
        except update.UpdateFehler as e:
            return web.json_response({"fehler": str(e)}, status=400)
        # Beenden genügt: systemd (Restart=always) startet über den umgeschalteten Symlink die neue Version.
        asyncio.get_running_loop().call_later(1, app["neustart"])
        return web.json_response({"ok": True, "version": v})

    app = web.Application(middlewares=[schutz])
    app.add_routes([web.get("/", index), web.get("/api/sitzung", sitzung), web.post("/api/passwort", passwort),
                    web.post("/api/anmelden", anmelden), web.get("/api/status", status),
                    web.get("/api/konfig", konfig_holen), web.put("/api/konfig", konfig_setzen),
                    web.post("/api/suche", suchen), web.get("/api/ocpp", ocpp_info),
                    web.post("/api/automatik", automatik),
                    web.get("/api/update", update_pruefen), web.post("/api/update", update_installieren),
                    web.get("/manifest.webmanifest", lambda r: web.FileResponse(STATIC / "manifest.webmanifest")),
                    web.get("/icon.svg", lambda r: web.FileResponse(STATIC / "icon.svg"))])

    async def start(app):
        if oz:
            try:
                await oz.start()
            except OSError as ex:  # z. B. Port belegt: Box läuft ohne OCPP-Wallboxen weiter
                _LOG.error("OCPP-Zentrale nicht gestartet: %s", ex)
        app["lauf"] = asyncio.create_task(st.lauf(intervall))
        mq.start()

    async def stopp(app):
        await mq.stopp()
        app["lauf"].cancel()
        await asyncio.wait([app["lauf"]], timeout=5)  # Steuerschleife hebt dabei die Akku-Ladebegrenzung auf
        if oz:  # erst danach: der Ruhezustand gibt die OCPP-Wallbox noch frei
            await oz.stopp()

    app.on_startup.append(start)
    app.on_cleanup.append(stopp)
    app["steuerung"] = st
    app["mqtt"] = mq
    app["neustart"] = lambda: os.kill(os.getpid(), signal.SIGTERM)
    return app
