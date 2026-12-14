"""Einrichtungscode, Anmeldesperre und signierte Updates."""
import asyncio
import hashlib
import io
import json
import os
import stat
import tarfile
from pathlib import Path

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from energiemanager_box import update
from energiemanager_box import web as boxweb
from energiemanager_box.web import ZEICHEN, Sperre, baue_app
from werkzeuge.release_signieren import oeffentlich_hex, signiere

N = os.environ.get("EM_TEST_NETZ", "127.0.0")
BOX = Path(__file__).resolve().parent.parent


@pytest.fixture(autouse=True)
def ohne_bremse(monkeypatch):
    monkeypatch.setattr(boxweb, "BREMSE", 0)
    monkeypatch.delenv("EM_EINRICHTUNGSCODE", raising=False)


def client(app):
    return TestClient(TestServer(app, host=f"{N}.7"))


async def test_einrichtungscode(tmp_path):
    app = baue_app(tmp_path, intervall=3600)
    datei = tmp_path / "einrichtungscode.txt"
    code = datei.read_text().strip()
    assert stat.S_IMODE(datei.stat().st_mode) == 0o600
    teile = code.split("-")
    assert len(teile) == 3 and all(len(t) == 4 and set(t) <= set(ZEICHEN) for t in teile)
    async with client(app) as c:
        assert (await (await c.get("/api/sitzung")).json())["einrichtungscode_noetig"] is True
        assert (await c.post("/api/passwort", json={"passwort": "sonnenschein"})).status == 403
        assert (await c.post("/api/passwort", json={"passwort": "sonnenschein", "einrichtungscode": "AAAA-AAAA-AAAA"})).status == 403
        # Groß-/Kleinschreibung und Bindestriche egal
        r = await c.post("/api/passwort", json={"passwort": "sonnenschein", "einrichtungscode": code.lower().replace("-", "")})
        assert r.status == 200
        assert not datei.exists()
        assert (await (await c.get("/api/sitzung")).json())["einrichtungscode_noetig"] is False
    # nach dem Neustart kein neuer Code, Passwort bleibt
    baue_app(tmp_path, intervall=3600)
    assert not datei.exists()


async def test_einrichtungscode_vorgegeben(tmp_path, monkeypatch):
    monkeypatch.setenv("EM_EINRICHTUNGSCODE", "ABCD-EFGH-JKLM")
    app = baue_app(tmp_path, intervall=3600)
    assert (tmp_path / "einrichtungscode.txt").read_text().strip() == "ABCD-EFGH-JKLM"
    async with client(app) as c:
        assert (await c.post("/api/passwort", json={"passwort": "sonnenschein", "einrichtungscode": "ABCD-EFGH-JKLM"})).status == 200


async def test_sperre(tmp_path, monkeypatch):
    app = baue_app(tmp_path, intervall=3600)
    code = (tmp_path / "einrichtungscode.txt").read_text().strip()
    async with client(app) as c:
        # Code raten wird gesperrt – danach hilft auch der richtige Code nicht
        for _ in range(Sperre.GRENZE):
            assert (await c.post("/api/passwort", json={"passwort": "sonnenschein", "einrichtungscode": "x"})).status == 403
        r = await c.post("/api/passwort", json={"passwort": "sonnenschein", "einrichtungscode": code})
        assert r.status == 429
        monkeypatch.setattr(Sperre, "DAUER", 0)  # Sperrzeit abgelaufen
        assert (await c.post("/api/passwort", json={"passwort": "sonnenschein", "einrichtungscode": code})).status == 200
        monkeypatch.setattr(Sperre, "DAUER", 15 * 60)
        # Passwort raten ebenso
        for _ in range(Sperre.GRENZE):
            assert (await c.post("/api/anmelden", json={"passwort": "falsch!!"})).status == 401
        assert (await c.post("/api/anmelden", json={"passwort": "sonnenschein"})).status == 429


# ---------- Updates ----------

def tar(eintraege: list[tuple[tarfile.TarInfo, bytes]]) -> bytes:
    puffer = io.BytesIO()
    with tarfile.open(fileobj=puffer, mode="w:gz") as t:
        for info, daten in eintraege:
            info.size = len(daten)
            t.addfile(info, io.BytesIO(daten) if info.isfile() else None)
    return puffer.getvalue()


def datei(name: str, daten: bytes = b"") -> tuple[tarfile.TarInfo, bytes]:
    return tarfile.TarInfo(name), daten


def link(name: str, typ: bytes, ziel: str) -> tuple[tarfile.TarInfo, bytes]:
    t = tarfile.TarInfo(name)
    t.type, t.linkname = typ, ziel
    return t, b""


def gutes_paket(version="3.1.0") -> bytes:
    return tar([datei("energiemanager_box/__init__.py", f'__version__ = "{version}"\n'.encode()),
                datei("requirements.txt", (BOX / "requirements.txt").read_bytes())])


@pytest.fixture
def schluessel(monkeypatch):
    privat = Ed25519PrivateKey.generate()
    monkeypatch.setattr(update, "OEFFENTLICHER_SCHLUESSEL", oeffentlich_hex(privat))
    return privat


@pytest.fixture
def basis(tmp_path):
    """Installation wie nach installieren.sh mit Version 3.0.0."""
    b = tmp_path / "opt"
    alt = b / "versionen" / "3.0.0"
    alt.mkdir(parents=True)
    (alt / "requirements.txt").write_bytes((BOX / "requirements.txt").read_bytes())
    (b / "aktuell").symlink_to(Path("versionen") / "3.0.0")
    return b


@pytest.fixture
async def server():
    """Update-Server; der Test legt Beschreibung und Paket in dateien ab."""
    dateien: dict[str, bytes] = {}
    app = web.Application()
    app.router.add_get("/{name}", lambda r: web.Response(body=dateien[r.match_info["name"]]))
    s = TestServer(app, host=f"{N}.6")
    await s.start_server()
    yield dateien, str(s.make_url("/update.json"))
    await s.close()


def anbieten(dateien, paket: bytes, privat, sha256: str | None = None, version="3.1.0"):
    b = {"version": version, "url": "paket.tar.gz", "sha256": sha256 or hashlib.sha256(paket).hexdigest()}
    dateien["update.json"] = json.dumps(signiere(b, privat)).encode()
    dateien["paket.tar.gz"] = paket


def ziel_von(basis):
    return os.readlink(basis / "aktuell")


async def test_update_gueltig_und_zurueck(server, schluessel, basis):
    dateien, url = server
    anbieten(dateien, gutes_paket(), schluessel)
    assert (await update.angebot(url))["version"] == "3.1.0"
    assert await update.installiere(url, basis) == "3.1.0"
    assert ziel_von(basis) == "versionen/3.1.0"
    assert '"3.1.0"' in (basis / "aktuell" / "energiemanager_box" / "__init__.py").read_text()
    assert not list(basis.glob("versionen/.*"))  # kein Rest vom Entpacken
    update.umschalten(basis, "3.0.0")  # Rollback
    assert ziel_von(basis) == "versionen/3.0.0"
    with pytest.raises(update.UpdateFehler):
        update.umschalten(basis, "9.9.9")


async def test_keine_aeltere_version(server, schluessel, basis):
    dateien, url = server
    anbieten(dateien, gutes_paket("3.0.0"), schluessel, version="3.0.0")
    assert await update.angebot(url) is None


async def test_update_falsche_signatur(server, schluessel, basis):
    dateien, url = server
    anbieten(dateien, gutes_paket(), Ed25519PrivateKey.generate())  # fremder Schlüssel
    with pytest.raises(update.UpdateFehler, match="Signatur"):
        await update.installiere(url, basis)
    # nachträglich veränderte Beschreibung
    anbieten(dateien, gutes_paket(), schluessel)
    dateien["update.json"] = dateien["update.json"].replace(b"3.1.0", b"3.2.0")
    with pytest.raises(update.UpdateFehler, match="Signatur"):
        await update.installiere(url, basis)
    assert ziel_von(basis) == "versionen/3.0.0"


async def test_update_falscher_hash(server, schluessel, basis):
    dateien, url = server
    anbieten(dateien, gutes_paket(), schluessel, sha256="0" * 64)
    with pytest.raises(update.UpdateFehler, match="Prüfsumme"):
        await update.installiere(url, basis)
    assert ziel_von(basis) == "versionen/3.0.0" and not (basis / "versionen" / "3.1.0").exists()


@pytest.mark.parametrize("boese", [
    datei("../ausbruch.py", b"x"),
    datei("energiemanager_box/../../ausbruch.py", b"x"),
    datei("/tmp/ausbruch.py", b"x"),
    link("energiemanager_box/link", tarfile.SYMTYPE, "/etc/passwd"),
    link("hart", tarfile.LNKTYPE, "requirements.txt"),
], ids=["punktpunkt", "punktpunkt-tief", "absolut", "symlink", "hardlink"])
async def test_update_boeses_archiv(server, schluessel, basis, boese):
    dateien, url = server
    paket = tar([datei("requirements.txt", (BOX / "requirements.txt").read_bytes()), boese])
    anbieten(dateien, paket, schluessel)  # korrekt signiert – das Archiv selbst ist bösartig
    with pytest.raises(update.UpdateFehler, match="Unzulässig"):
        await update.installiere(url, basis)
    assert ziel_von(basis) == "versionen/3.0.0" and not (basis / "versionen" / "3.1.0").exists()
    assert not (basis / "ausbruch.py").exists() and not (basis / "versionen" / "ausbruch.py").exists()


async def test_update_ueber_web(server, schluessel, basis, tmp_path, monkeypatch):
    dateien, url = server
    anbieten(dateien, gutes_paket(), schluessel)
    monkeypatch.setenv("EM_UPDATE_URL", url)
    monkeypatch.setenv("EM_INSTALLATION", str(basis))
    app = baue_app(tmp_path / "daten", intervall=3600)
    neustarts = []
    app["neustart"] = lambda: neustarts.append(1)
    code = (tmp_path / "daten" / "einrichtungscode.txt").read_text().strip()
    async with client(app) as c:
        assert (await c.get("/api/update")).status == 401
        await c.post("/api/passwort", json={"passwort": "sonnenschein", "einrichtungscode": code})
        d = await (await c.get("/api/update")).json()
        assert d["version"] == "3.0.0" and d["angebot"]["version"] == "3.1.0"
        assert d["neu"] == "3.1.0" and d["eingeschaltet"] and d["installierbar"] and d["hinweis"] is None
        r = await c.post("/api/update")
        assert r.status == 200 and (await r.json())["version"] == "3.1.0"
        await asyncio.sleep(1.2)
    assert neustarts == [1] and ziel_von(basis) == "versionen/3.1.0"


async def test_update_anzeige(server, schluessel, basis, tmp_path, monkeypatch):
    """GET /api/update für die Web-App: aus, aktuell, Docker, Quelle gestört."""
    dateien, url = server
    app = baue_app(tmp_path / "daten", intervall=3600)
    code = (tmp_path / "daten" / "einrichtungscode.txt").read_text().strip()
    async with client(app) as c:
        await c.post("/api/passwort", json={"passwort": "sonnenschein", "einrichtungscode": code})
        lies = lambda: c.get("/api/update")  # noqa: E731
        # ohne Update-Quelle bzw. ohne Release-Schlüssel: nur die Version
        monkeypatch.delenv("EM_UPDATE_URL", raising=False)
        d = await (await lies()).json()
        assert d["version"] == update.VERSION and not d["eingeschaltet"] and d["neu"] is None and "fehler" not in d
        monkeypatch.setenv("EM_UPDATE_URL", url)
        monkeypatch.setattr(update, "OEFFENTLICHER_SCHLUESSEL", "")
        assert not (await (await lies()).json())["eingeschaltet"]
        monkeypatch.setattr(update, "OEFFENTLICHER_SCHLUESSEL", oeffentlich_hex(schluessel))
        # auf dem neuesten Stand
        anbieten(dateien, gutes_paket("3.0.0"), schluessel, version="3.0.0")
        d = await (await lies()).json()
        assert d["eingeschaltet"] and d["neu"] is None and d["hinweis"] == "Auf dem neuesten Stand."
        # neuere Version, aber Docker (kein EM_INSTALLATION): anzeigen, nicht installierbar
        anbieten(dateien, gutes_paket(), schluessel)
        monkeypatch.delenv("EM_INSTALLATION", raising=False)
        d = await (await lies()).json()
        assert d["neu"] == "3.1.0" and not d["installierbar"] and "Docker" in d["hinweis"]
        assert (await c.post("/api/update")).status == 400
        monkeypatch.setenv("EM_INSTALLATION", str(basis))
        assert (await (await lies()).json())["installierbar"]
        # gefälschte Beschreibung: Fehler mit Version, keine Version angeboten
        anbieten(dateien, gutes_paket(), Ed25519PrivateKey.generate())
        r = await lies()
        d = await r.json()
        assert r.status == 502 and "Signatur" in d["fehler"] and d["neu"] is None and d["version"] == update.VERSION
