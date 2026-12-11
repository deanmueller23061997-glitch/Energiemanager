"""Software-Stückliste (SBOM) im CycloneDX-Format aus requirements.txt und den installierten Paketen.

    python werkzeuge/sbom.py > sbom.cdx.json

Erfasst die gepinnten Pakete und ihre Abhängigkeiten (so wie sie in der aktuellen Umgebung installiert sind).
Ohne Zeitstempel und Seriennummer, damit die Datei nur bei echten Änderungen anders aussieht.
"""
from __future__ import annotations

import json
import sys
from importlib import metadata
from pathlib import Path

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

BOX = Path(__file__).resolve().parent.parent


def lizenz(m: metadata.PackageMetadata) -> list[dict]:
    if ausdruck := m.get("License-Expression"):
        return [{"expression": ausdruck}]
    klassen = [c.split(" :: ")[-1] for c in m.get_all("Classifier") or [] if c.startswith("License ::")]
    if klassen:
        return [{"license": {"name": k}} for k in klassen]
    text = (m.get("License") or "").strip()
    return [{"license": {"name": text}}] if text and "\n" not in text and len(text) < 100 else []


def komponenten(requirements: Path) -> list[dict]:
    offen = [Requirement(z) for z in requirements.read_text().splitlines() if z.strip() and not z.startswith("#")]
    gesehen: dict[str, dict] = {}
    while offen:
        r = offen.pop()
        name = canonicalize_name(r.name)
        if name in gesehen or (r.marker and not r.marker.evaluate({"extra": ""})):
            continue
        m = metadata.metadata(r.name)
        version = m["Version"]
        gesehen[name] = {"type": "library", "name": m["Name"], "version": version,
                         "purl": f"pkg:pypi/{name}@{version}", "bom-ref": f"pkg:pypi/{name}@{version}",
                         "licenses": lizenz(m)}
        offen += [Requirement(z) for z in metadata.requires(r.name) or []]
    return sorted(gesehen.values(), key=lambda k: k["name"].lower())


def main() -> None:
    sys.path.insert(0, str(BOX))
    from energiemanager_box import __version__
    sbom = {"bomFormat": "CycloneDX", "specVersion": "1.5", "version": 1,
            "metadata": {"component": {"type": "application", "name": "energiemanager-box", "version": __version__,
                                       "bom-ref": "energiemanager-box"}},
            "components": komponenten(BOX / "requirements.txt")}
    json.dump(sbom, sys.stdout, indent=2, ensure_ascii=False)
    print()


if __name__ == "__main__":
    main()
