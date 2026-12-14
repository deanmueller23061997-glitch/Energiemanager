"""Signierte Updates: Beschreibung prüfen, Paket laden, sicher entpacken, Version atomar umschalten.

Aufbau unter EM_INSTALLATION (z. B. /opt/energiemanager):
    versionen/<version>/   entpackte Pakete
    aktuell -> versionen/<version>   von systemd gestartet; Rollback = Symlink auf die alte Version zurücksetzen
Die Update-Beschreibung (EM_UPDATE_URL) ist JSON: {"beschreibung": "<JSON-Text mit version, url, sha256>",
"signatur": "<Base64 Ed25519 über genau diesen Text>"}. Erzeugt wird sie mit werkzeuge/release_signieren.py.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import io
import json
import os
import re
import shutil
import tarfile
from pathlib import Path
from urllib.parse import urljoin

import aiohttp
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from . import __version__ as VERSION

# Öffentlicher Release-Schlüssel des Herstellers (hex, 32 Byte). Leer = Updates aus, bis der Hersteller
# mit `release_signieren.py schluessel` sein Schlüsselpaar erzeugt und den öffentlichen Teil hier einträgt.
OEFFENTLICHER_SCHLUESSEL = ""
MAX_PAKET = 50 * 2 ** 20
_VERSION_MUSTER = re.compile(r"\d+(\.\d+){1,3}")  # landet im Verzeichnisnamen, daher streng


class UpdateFehler(Exception):
    pass


def _als_tupel(v: str) -> tuple[int, ...]:
    return tuple(int(x) for x in v.split("."))


def pruefe_beschreibung(roh: dict, schluessel_hex: str | None = None) -> dict:
    """Prüft die Signatur und gibt die Beschreibung zurück. Ohne gültige Signatur wird nichts weiter gelesen."""
    schluessel_hex = OEFFENTLICHER_SCHLUESSEL if schluessel_hex is None else schluessel_hex
    if not schluessel_hex:
        raise UpdateFehler("Kein Release-Schlüssel hinterlegt.")
    try:
        text = roh["beschreibung"]
        Ed25519PublicKey.from_public_bytes(bytes.fromhex(schluessel_hex)).verify(
            base64.b64decode(roh["signatur"]), text.encode())
        b = json.loads(text)
        ok = _VERSION_MUSTER.fullmatch(b["version"]) and re.fullmatch(r"[0-9a-f]{64}", b["sha256"])
    except (InvalidSignature, KeyError, TypeError, ValueError, AttributeError):
        raise UpdateFehler("Signatur der Update-Beschreibung ungültig.") from None
    if not ok or not isinstance(b.get("url"), str):
        raise UpdateFehler("Update-Beschreibung unvollständig.")
    return b


def entpacke(paket: bytes, ziel: Path) -> None:
    """Nur normale Dateien und Ordner mit relativen Pfaden innerhalb von ziel – alles andere wird abgewiesen."""
    with tarfile.open(fileobj=io.BytesIO(paket), mode="r:gz") as tar:
        for m in tar.getmembers():
            teile = Path(m.name).parts
            if not (m.isfile() or m.isdir()) or m.name.startswith(("/", "\\")) or ".." in teile or ":" in m.name:
                raise UpdateFehler(f"Unzulässiger Eintrag im Paket: {m.name}")
        tar.extractall(ziel, filter="data")  # zweite Absicherung durch Python selbst


def umschalten(basis: Path, version: str) -> None:
    """Symlink "aktuell" atomar auf versionen/<version> setzen (rename ersetzt den alten Link in einem Schritt)."""
    if not (basis / "versionen" / version).is_dir():
        raise UpdateFehler(f"Version {version} ist nicht installiert.")
    neu = basis / "aktuell.neu"
    neu.unlink(missing_ok=True)
    neu.symlink_to(Path("versionen") / version)
    os.replace(neu, basis / "aktuell")


async def _hole(url: str) -> bytes:
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=300)) as s:
        async with s.get(url) as r:
            r.raise_for_status()
            if (r.content_length or 0) > MAX_PAKET:
                raise UpdateFehler("Update-Paket zu groß.")
            daten = await r.content.read(MAX_PAKET + 1)
            if len(daten) > MAX_PAKET:
                raise UpdateFehler("Update-Paket zu groß.")
            return daten


def eingeschaltet() -> bool:
    """Updates brauchen beides: den Release-Schlüssel (Hersteller) und eine Update-Quelle (EM_UPDATE_URL)."""
    return bool(OEFFENTLICHER_SCHLUESSEL and os.environ.get("EM_UPDATE_URL"))


def _basis() -> Path | None:
    b = os.environ.get("EM_INSTALLATION", "")
    return Path(b) if b and (Path(b) / "aktuell").is_symlink() else None


def installierbar() -> bool:
    """Nur die Installation per installieren.sh (Symlink "aktuell") kann sich selbst umschalten, Docker nicht."""
    return _basis() is not None


async def angebot(quelle: str | None = None) -> dict | None:
    """Neuere, gültig signierte Version oder None. Quelle leer = Updates ausgeschaltet."""
    quelle = os.environ.get("EM_UPDATE_URL", "") if quelle is None else quelle
    if not quelle:
        return None
    try:
        b = pruefe_beschreibung(json.loads(await _hole(quelle)))
    except (aiohttp.ClientError, TimeoutError, ValueError) as e:
        raise UpdateFehler(f"Update-Quelle nicht erreichbar: {e}") from None
    if _als_tupel(b["version"]) <= _als_tupel(VERSION):
        return None  # nie auf ältere Versionen zurück (Downgrade-Angriff)
    return {**b, "url": urljoin(quelle, b["url"])}


async def installiere(quelle: str | None = None, basis: Path | None = None) -> str:
    """Lädt, prüft und entpackt das Update und schaltet um. Gibt die neue Version zurück."""
    basis = basis or _basis()
    if not basis or not (basis / "aktuell").is_symlink():
        raise UpdateFehler("Diese Installation unterstützt keine Updates (Docker: neues Image verwenden).")
    b = await angebot(quelle)
    if not b:
        raise UpdateFehler("Kein neueres Update vorhanden.")
    try:
        paket = await _hole(b["url"])
    except (aiohttp.ClientError, TimeoutError) as e:
        raise UpdateFehler(f"Download fehlgeschlagen: {e}") from None
    if not hmac.compare_digest(hashlib.sha256(paket).hexdigest(), b["sha256"]):
        raise UpdateFehler("Prüfsumme des Pakets stimmt nicht.")
    ziel = basis / "versionen" / b["version"]
    tmp = ziel.with_name(f".{b['version']}.tmp")
    shutil.rmtree(tmp, ignore_errors=True)
    try:
        entpacke(paket, tmp)
        # Gemeinsame venv: neue Paketabhängigkeiten kann das Update nicht installieren.
        if (tmp / "requirements.txt").read_bytes() != (basis / "aktuell" / "requirements.txt").read_bytes():
            raise UpdateFehler("Update braucht neue Python-Pakete – bitte neu installieren (installieren.sh).")
        shutil.rmtree(ziel, ignore_errors=True)
        tmp.rename(ziel)
    except (tarfile.TarError, OSError) as e:
        raise UpdateFehler(f"Paket defekt: {e}") from None
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    umschalten(basis, b["version"])
    return b["version"]
