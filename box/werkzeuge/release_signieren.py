"""Release-Werkzeug des Herstellers (läuft auf dem eigenen Rechner, nie auf der Box).

    python werkzeuge/release_signieren.py schluessel ~/geheim/release.pem      # einmalig
    python werkzeuge/release_signieren.py paket ~/geheim/release.pem --ziel dist

"schluessel" erzeugt das Ed25519-Schlüsselpaar und zeigt den öffentlichen Schlüssel für
energiemanager_box/update.py (OEFFENTLICHER_SCHLUESSEL). Der private Schlüssel gehört NIE ins Repository.
"paket" baut energiemanager-<version>.tar.gz und die signierte update.json; beides auf den Update-Server legen.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import io
import json
import os
import sys
import tarfile
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

BOX = Path(__file__).resolve().parent.parent


def oeffentlich_hex(privat: Ed25519PrivateKey) -> str:
    return privat.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw).hex()


def signiere(beschreibung: dict, privat: Ed25519PrivateKey) -> dict:
    text = json.dumps(beschreibung, sort_keys=True)
    return {"beschreibung": text, "signatur": base64.b64encode(privat.sign(text.encode())).decode()}


def baue_paket() -> bytes:
    """Paket mit energiemanager_box/ und requirements.txt, ohne Caches; Rechte und Besitzer neutral."""
    def sauber(t: tarfile.TarInfo):
        if "__pycache__" in t.name or t.name.endswith(".pyc"):
            return None
        t.uid = t.gid = 0
        t.uname = t.gname = ""
        t.mode = 0o755 if t.isdir() else 0o644
        return t
    puffer = io.BytesIO()
    with tarfile.open(fileobj=puffer, mode="w:gz") as tar:
        for name in ("energiemanager_box", "requirements.txt"):
            tar.add(BOX / name, arcname=name, filter=sauber)
    return puffer.getvalue()


def lade_privat(datei: Path) -> Ed25519PrivateKey:
    return serialization.load_pem_private_key(datei.read_bytes(), password=None)


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    u = p.add_subparsers(dest="befehl", required=True)
    s = u.add_parser("schluessel", help="Schlüsselpaar erzeugen")
    s.add_argument("datei", type=Path)
    k = u.add_parser("paket", help="Paket bauen und Beschreibung signieren")
    k.add_argument("privat", type=Path)
    k.add_argument("--ziel", type=Path, default=Path("dist"))
    a = p.parse_args()

    if a.befehl == "schluessel":
        if a.datei.exists():
            sys.exit(f"{a.datei} existiert schon – nicht überschreiben, sonst passen ausgelieferte Boxen nicht mehr.")
        privat = Ed25519PrivateKey.generate()
        pem = privat.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                   serialization.NoEncryption())
        fd = os.open(a.datei, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(pem)
        print(f"Privater Schlüssel: {a.datei} (sicher aufbewahren, Backup offline)")
        print(f"Öffentlicher Schlüssel für update.py: {oeffentlich_hex(privat)}")
        return

    sys.path.insert(0, str(BOX))
    from energiemanager_box import __version__ as version
    paket = baue_paket()
    name = f"energiemanager-{version}.tar.gz"
    a.ziel.mkdir(parents=True, exist_ok=True)
    (a.ziel / name).write_bytes(paket)
    b = {"version": version, "url": name, "sha256": hashlib.sha256(paket).hexdigest()}
    (a.ziel / "update.json").write_text(json.dumps(signiere(b, lade_privat(a.privat)), indent=2))
    print(f"{a.ziel / name} und {a.ziel / 'update.json'} erstellt (Version {version}).")


if __name__ == "__main__":
    main()
