"""Web-Server der Box: Web-App, Anmeldung und Schnittstelle für Assistent und Dashboard."""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import os
import secrets
from pathlib import Path

from aiohttp import web

from .geraete import suche
from .steuerung import Steuerung, pruefe_konfig

STATIC = Path(__file__).parent / "static"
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


def baue_app(daten: Path, intervall: int = 60, scan_hosts: list[str] | None = None,
             scan_ports: tuple[int, int] = (502, 80)) -> web.Application:
    st = Steuerung(daten / "konfig.json")
    zg = Zugang(daten / "zugang.json")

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
                                  "eingerichtet": bool(st.k.get("eingerichtet"))})

    async def passwort(req):
        d = await req.json()
        if zg.gesetzt() and req.cookies.get("em") not in zg.sitzungen:
            raise web.HTTPUnauthorized(text="Bitte anmelden")
        pw = str(d.get("passwort", ""))
        if len(pw) < 8:
            return web.json_response({"fehler": "Das Passwort braucht mindestens 8 Zeichen."}, status=400)
        zg.setze(pw)
        return mit_sitzung(web.json_response({"ok": True}))

    async def anmelden(req):
        d = await req.json()
        if not zg.gesetzt() or not zg.pruefe(str(d.get("passwort", ""))):
            await asyncio.sleep(1)  # bremst Rateversuche
            return web.json_response({"fehler": "Passwort stimmt nicht."}, status=401)
        return mit_sitzung(web.json_response({"ok": True}))

    async def status(req):
        return web.json_response(st.status)

    async def konfig_holen(req):
        return web.json_response(st.k)

    async def konfig_setzen(req):
        neu = await req.json()
        if fehler := pruefe_konfig(neu):
            return web.json_response({"fehler": fehler}, status=400)
        st.speichere(neu)
        await st.zyklus()
        return web.json_response({"ok": True, "status": st.status})

    async def suchen(req):
        d = await req.json() if req.can_read_body else {}
        return web.json_response(await suche(d.get("hosts") or scan_hosts, d.get("modbus_port", scan_ports[0]),
                                             d.get("http_port", scan_ports[1])))

    async def automatik(req):
        st.setze_automatik(bool((await req.json()).get("an")))
        await st.zyklus()
        return web.json_response(st.status)

    app = web.Application(middlewares=[schutz])
    app.add_routes([web.get("/", index), web.get("/api/sitzung", sitzung), web.post("/api/passwort", passwort),
                    web.post("/api/anmelden", anmelden), web.get("/api/status", status),
                    web.get("/api/konfig", konfig_holen), web.put("/api/konfig", konfig_setzen),
                    web.post("/api/suche", suchen), web.post("/api/automatik", automatik),
                    web.get("/manifest.webmanifest", lambda r: web.FileResponse(STATIC / "manifest.webmanifest")),
                    web.get("/icon.svg", lambda r: web.FileResponse(STATIC / "icon.svg"))])

    async def start(app):
        app["lauf"] = asyncio.create_task(st.lauf(intervall))

    async def stopp(app):
        app["lauf"].cancel()
        await asyncio.wait([app["lauf"]], timeout=5)  # Steuerschleife hebt dabei die Akku-Ladebegrenzung auf

    app.on_startup.append(start)
    app.on_cleanup.append(stopp)
    app["steuerung"] = st
    return app
