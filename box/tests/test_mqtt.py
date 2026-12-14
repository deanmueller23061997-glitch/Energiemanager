"""Home-Assistant-Anbindung per MQTT gegen einen echten Broker (mosquitto)."""
import asyncio
import contextlib
import getpass
import json
import os
import shutil
import subprocess

import aiomqtt
import pytest
from aiohttp.test_utils import TestClient, TestServer

from energiemanager_box import mqtt
from energiemanager_box import web as boxweb
from energiemanager_box.web import baue_app
from tests.simulatoren import SunSpecSim

N = os.environ.get("EM_TEST_NETZ", "127.0.0")
BROKER, PORT = f"{N}.20", 18830
MOSQUITTO = shutil.which("mosquitto") or shutil.which("/usr/sbin/mosquitto")
pytestmark = pytest.mark.skipif(not MOSQUITTO, reason="mosquitto nicht installiert")


@pytest.fixture(autouse=True)
def ohne_bremse(monkeypatch):
    monkeypatch.setattr(boxweb, "BREMSE", 0)
    monkeypatch.delenv("EM_EINRICHTUNGSCODE", raising=False)


async def starte_broker(tmp_path):
    conf = tmp_path / "mosquitto.conf"
    conf.write_text(f"listener {PORT} {BROKER}\nallow_anonymous true\npersistence false\n")
    p = subprocess.Popen([MOSQUITTO, "-c", str(conf)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(100):
        with contextlib.suppress(OSError):
            _, w = await asyncio.open_connection(BROKER, PORT)
            w.close()
            return p
        await asyncio.sleep(0.05)
    p.kill()
    raise RuntimeError("Broker startet nicht")


@pytest.fixture
async def broker(tmp_path):
    p = await starte_broker(tmp_path)
    yield p
    p.terminate()
    p.wait()


@contextlib.asynccontextmanager
async def mithoerer():
    """Abonniert alles; liefert die Liste empfangener Nachrichten (topic, text, retain)."""
    nachrichten = []
    async with aiomqtt.Client(BROKER, PORT, identifier="mithoerer") as c:
        await c.subscribe("#")

        async def lesen():
            async for m in c.messages:
                nachrichten.append((str(m.topic), m.payload.decode(), m.retain))
        t = asyncio.create_task(lesen())
        try:
            yield nachrichten
        finally:
            t.cancel()


async def warte(nachrichten, topic, bedingung=lambda text: True, zeit=10.0, ab=0):
    for _ in range(int(zeit / 0.05)):
        for t, text, _ in reversed(nachrichten[ab:]):
            if t == topic and bedingung(text):
                return text
        await asyncio.sleep(0.05)
    raise AssertionError(f"keine passende Nachricht auf {topic}: {nachrichten}")


async def gespeichert(topic, zeit=10.0):
    """Retained-Nachricht, wie sie ein neu verbundener Client (z. B. Home Assistant nach Neustart) bekommt."""
    for _ in range(int(zeit / 0.2)):
        async with aiomqtt.Client(BROKER, PORT, identifier="spaeter") as c:
            await c.subscribe(topic)
            with contextlib.suppress(TimeoutError):
                m = await asyncio.wait_for(anext(aiter(c.messages)), 0.2)
                if m.retain:
                    return m.payload.decode()
    raise AssertionError(f"nichts gespeichert auf {topic}")


def test_pruefe():
    assert mqtt.pruefe({}) is None and mqtt.pruefe({"mqtt": None}) is None
    assert mqtt.pruefe({"mqtt": {"host": "ha.local", "port": 1883}}) is None
    for falsch in ({"host": ""}, {"host": " "}, {"host": "ha", "port": 0}, {"host": "ha", "port": 65536},
                   {"host": "ha", "port": "1883"}, {"port": 1883}, "ha.local"):
        assert mqtt.pruefe({"mqtt": falsch}), falsch


async def test_home_assistant(broker, tmp_path):
    ss = SunSpecSim(f"{N}.21")
    await ss.start()
    try:
        app = baue_app(tmp_path / "daten", intervall=3600)
        st, mq = app["steuerung"], app["mqtt"]
        async with mithoerer() as n, TestClient(TestServer(app, host=f"{N}.7")) as c:
            code = (tmp_path / "daten" / "einrichtungscode.txt").read_text().strip()
            assert (await c.post("/api/passwort", json={"passwort": "sonnenschein", "einrichtungscode": code})).status == 200
            konfig = {"probelauf": True, "netz": {"id": f"sunspec://{N}.21:5020/1", "wert": "netz_w"},
                      "mqtt": {"host": BROKER, "port": PORT, "benutzer": "ha", "passwort": "geheim123"}}
            r = await c.put("/api/konfig", json={**konfig, "mqtt": {**konfig["mqtt"], "port": 0}})
            assert r.status == 400 and "Port" in (await r.json())["fehler"]
            assert (await c.put("/api/konfig", json=konfig)).status == 200

            # Discovery: ein Gerät mit allen Entitäten, retained
            d = json.loads(await warte(n, f"homeassistant/device/{mq.id}/config"))
            assert d["dev"]["identifiers"] == [mq.id] and d["dev"]["name"] == "Energiemanager" and d["o"]["name"]
            assert d["state_topic"] == mq.t_zustand and d["availability_topic"] == mq.t_verfuegbar
            k = {x["unique_id"].removeprefix(mq.id + "_"): x for x in d["cmps"].values()}
            assert {x: k[x]["p"] for x in k} == {"status": "sensor", "ueberschuss_w": "sensor", "preismodus": "sensor",
                                                 "haus_w": "sensor", "automatik": "switch", "probelauf": "binary_sensor"}
            assert all(x["unique_id"] in d["cmps"] and x["value_template"] == f"{{{{ value_json.{s} }}}}" for s, x in k.items())
            assert k["ueberschuss_w"]["device_class"] == "power" and k["ueberschuss_w"]["state_class"] == "measurement"
            assert k["ueberschuss_w"]["unit_of_measurement"] == "W" and k["haus_w"]["device_class"] == "power"
            assert k["preismodus"]["device_class"] == "enum" and "state_class" not in k["preismodus"]
            assert set(k["preismodus"]["options"]) == {"normal", "guenstig", "teuer", "negativ"}
            assert k["automatik"]["command_topic"] == mq.t_befehl
            assert await warte(n, mq.t_verfuegbar) == "online"
            assert json.loads(await gespeichert(f"homeassistant/device/{mq.id}/config")) == d

            # Zustand nach dem Zyklus (ohne PV-Messung kein Hausverbrauch)
            z = json.loads(await warte(n, mq.t_zustand, lambda t: json.loads(t)["ueberschuss_w"] is not None))
            assert z == {"status": st.status["status"], "ueberschuss_w": st.status["ueberschuss_w"], "haus_w": None,
                         "preismodus": "normal", "automatik": "ON", "probelauf": "ON"}

            # Passwort nie im Klartext zurück; maskiert oder leer zurückgeschickt bleibt das alte
            k2 = await (await c.get("/api/konfig")).json()
            assert k2["mqtt"]["passwort"] == mqtt.MASKE and "geheim123" not in json.dumps(k2)
            assert (await c.put("/api/konfig", json=k2)).status == 200
            assert st.k["mqtt"]["passwort"] == "geheim123"
            assert (await c.put("/api/konfig", json={**k2, "mqtt": {**k2["mqtt"], "passwort": ""}})).status == 200
            assert st.k["mqtt"]["passwort"] == "geheim123"

            # Automatik aus Home Assistant schalten
            async with aiomqtt.Client(BROKER, PORT, identifier="ha") as ha:
                ab = len(n)
                await ha.publish(mq.t_befehl, "OFF")
                await warte(n, mq.t_zustand, lambda t: json.loads(t)["status"] == "Automatik ist aus", ab=ab)
                assert st.automatik is False
                ab = len(n)
                await ha.publish(mq.t_befehl, "ON")
                await warte(n, mq.t_zustand, lambda t: json.loads(t)["automatik"] == "ON", ab=ab)
                assert st.automatik is True
                # Home Assistant startet neu: Discovery erneut
                ab = len(n)
                await ha.publish("homeassistant/status", "online")
                await warte(n, mq.t_discovery, ab=ab)

            # MQTT abschalten
            ab = len(n)
            assert (await c.put("/api/konfig", json={**k2, "mqtt": None})).status == 200
            assert await warte(n, mq.t_verfuegbar, lambda t: t == "offline", ab=ab) and mq._task is None
        # gleiche Geräte-ID nach Neustart
        assert baue_app(tmp_path / "daten", intervall=3600)["mqtt"].id == mq.id
    finally:
        await ss.stopp()


async def test_broker_nicht_erreichbar(tmp_path):
    """Ohne Broker läuft die Steuerung weiter; kommt er, verbindet sich die Box von selbst."""
    app = baue_app(tmp_path, intervall=3600)
    st, mq = app["steuerung"], app["mqtt"]
    st.speichere({"probelauf": True, "netz": {"id": f"sunspec://{N}.22:5020/1", "wert": "netz_w"},
                  "mqtt": {"host": BROKER, "port": PORT}})
    mq.start()
    try:
        s = await asyncio.wait_for(st.zyklus(), 10)
        assert s["status"].startswith("Messung fehlt")
        await asyncio.sleep(0.3)
        assert not mq._task.done()  # versucht es weiter
        p = await starte_broker(tmp_path)
        try:
            assert await gespeichert(mq.t_verfuegbar) == "online"
            await mq.stopp()
            assert await gespeichert(mq.t_verfuegbar) == "offline"
        finally:
            p.terminate()
            p.wait()
    finally:
        await mq.stopp()


# --- TLS: eigene Test-CA, ein Listener mit passendem und einer mit falschem Hostnamen ---
P_KLAR, P_TLS, P_FALSCH = 18840, 18841, 18842


def openssl(*args, cwd):
    subprocess.run(["openssl", *args], cwd=cwd, check=True, capture_output=True)


def zertifikate(d):
    """Test-CA und zwei Server-Zertifikate: eins für die Broker-IP, eins für einen anderen Namen."""
    ec = ["-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes"]
    openssl("req", "-x509", *ec, "-keyout", "ca.key", "-out", "ca.pem", "-days", "2", "-subj", "/CN=Test-CA",
            "-addext", "basicConstraints=critical,CA:TRUE", "-addext", "keyUsage=critical,keyCertSign,cRLSign", cwd=d)
    for name, san in (("srv", f"IP:{BROKER}"), ("falsch", "DNS:anderer-broker.test")):
        (d / f"{name}.ext").write_text(f"subjectAltName={san}\nbasicConstraints=CA:FALSE\nkeyUsage=critical,digitalSignature\n"
                                       "extendedKeyUsage=serverAuth\nauthorityKeyIdentifier=keyid\nsubjectKeyIdentifier=hash\n")
        openssl("req", *ec, "-keyout", f"{name}.key", "-out", f"{name}.csr", "-subj", f"/CN={name}", cwd=d)
        openssl("x509", "-req", "-in", f"{name}.csr", "-CA", "ca.pem", "-CAkey", "ca.key", "-CAcreateserial",
                "-out", f"{name}.pem", "-days", "2", "-extfile", f"{name}.ext", cwd=d)
    return (d / "ca.pem").read_text()


@pytest.fixture
async def tls_broker(tmp_path):
    ca = zertifikate(tmp_path)
    conf = tmp_path / "tls.conf"
    # user: als root wechselt mosquitto sonst zum Benutzer "mosquitto" und kann die Testdateien nicht lesen
    conf.write_text(f"user {getpass.getuser()}\nallow_anonymous true\npersistence false\nlistener {P_KLAR} {BROKER}\n"
                    + "".join(f"listener {p} {BROKER}\ncertfile {tmp_path}/{n}.pem\nkeyfile {tmp_path}/{n}.key\n"
                              for p, n in ((P_TLS, "srv"), (P_FALSCH, "falsch"))))
    p = subprocess.Popen([MOSQUITTO, "-c", str(conf)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(100):
        with contextlib.suppress(OSError):
            _, w = await asyncio.open_connection(BROKER, P_FALSCH)
            w.close()
            break
        await asyncio.sleep(0.05)
    yield ca
    p.terminate()
    p.wait()


async def verbindet(m: dict) -> bool:
    try:
        async with aiomqtt.Client(BROKER, mqtt.port(m), tls_context=mqtt.tls_kontext(m), timeout=5):
            return True
    except aiomqtt.MqttError:
        return False


def test_pruefe_tls():
    assert mqtt.port({"tls": True}) == 8883 and mqtt.port({}) == 1883 and mqtt.port({"tls": True, "port": 1}) == 1
    assert mqtt.pruefe({"mqtt": {"host": "ha", "tls": True}}) is None
    assert mqtt.tls_kontext({"tls": True}).check_hostname  # Prüfung immer an
    for falsch in ({"tls": "ja"}, {"tls": True, "ca": "kein Zertifikat"}, {"tls": True, "ca": 5}):
        assert mqtt.pruefe({"mqtt": {"host": "ha", **falsch}}), falsch


async def test_tls(tls_broker, tmp_path):
    ca = tls_broker
    assert await verbindet({"tls": True, "ca": ca, "port": P_TLS})
    assert not await verbindet({"tls": True, "port": P_TLS})  # ohne eigene CA: Kette unbekannt
    assert not await verbindet({"tls": True, "ca": ca, "port": P_FALSCH})  # Zertifikat für anderen Namen
    assert not await verbindet({"port": P_TLS})  # unverschlüsselt an den TLS-Port

    # Box: mit falschem Hostnamen kein Verbindungsaufbau, Steuerung läuft weiter; mit richtigem Port verbunden
    app = baue_app(tmp_path / "daten", intervall=3600)
    st, mq = app["steuerung"], app["mqtt"]
    k = {"probelauf": True, "netz": {"id": f"sunspec://{N}.22:5020/1", "wert": "netz_w"},
         "mqtt": {"host": BROKER, "port": P_FALSCH, "tls": True, "ca": ca}}
    st.speichere(k)
    mq.start()
    try:
        assert (await asyncio.wait_for(st.zyklus(), 10))["status"].startswith("Messung fehlt")
        await asyncio.sleep(0.5)
        assert not mq._task.done()
        async with aiomqtt.Client(BROKER, P_KLAR, identifier="pruefer") as c:
            await c.subscribe(mq.t_verfuegbar)
            with pytest.raises(TimeoutError):
                await asyncio.wait_for(anext(aiter(c.messages)), 0.5)  # nichts angekommen
        st.speichere({**k, "mqtt": {**k["mqtt"], "port": P_TLS}})
        await mq.neu_starten()
        async with aiomqtt.Client(BROKER, P_KLAR, identifier="pruefer") as c:
            await c.subscribe(mq.t_verfuegbar)
            m = await asyncio.wait_for(anext(aiter(c.messages)), 10)
            assert m.payload.decode() == "online"
    finally:
        await mq.stopp()
