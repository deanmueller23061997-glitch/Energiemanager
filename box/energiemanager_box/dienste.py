"""Freiwillige Internetdienste: Börsenstrompreis (aWATTar, EPEX Day-Ahead DE) und PV-Prognose (Forecast.Solar).

Beide ohne Konto. Fällt das Internet aus, läuft die Steuerung ohne Preis bzw. Prognose weiter.
"""
from __future__ import annotations

import time
from datetime import datetime

import aiohttp

AWATTAR = "https://api.awattar.de/v1/marketdata"
FORECAST = "https://api.forecast.solar/estimate/{lat}/{lon}/{neigung}/{azimut}/{kwp}"


async def _json(url):
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as s:
        async with s.get(url) as r:
            r.raise_for_status()
            return await r.json(content_type=None)


def preis_jetzt(daten: dict, jetzt_ms: float | None = None) -> float | None:
    """ct/kWh für die aktuelle Stunde aus der aWATTar-Antwort (EUR/MWh / 10 = ct/kWh)."""
    t = jetzt_ms if jetzt_ms is not None else time.time() * 1000
    for e in daten.get("data", []):
        if e["start_timestamp"] <= t < e["end_timestamp"]:
            return round(e["marketprice"] / 10, 3)
    return None


def prognose_rest(daten: dict, jetzt: datetime | None = None) -> float:
    """kWh, die heute noch erwartet werden (Forecast.Solar watt_hours_period, Ortszeit)."""
    jetzt = jetzt or datetime.now()
    heute = jetzt.strftime("%Y-%m-%d")
    wh = sum(v for k, v in daten.get("result", {}).get("watt_hours_period", {}).items()
             if k.startswith(heute) and datetime.strptime(k, "%Y-%m-%d %H:%M:%S") > jetzt)
    return round(wh / 1000, 2)


class Dienste:
    def __init__(self) -> None:
        self._preis, self._preis_zeit = None, 0.0
        self._prog, self._prog_zeit = None, 0.0

    async def preis(self) -> float | None:
        if time.time() - self._preis_zeit > 900:  # alle 15 min
            try:
                self._preis, self._preis_zeit = await _json(AWATTAR), time.time()
            except Exception:
                self._preis_zeit = time.time() - 600  # in 5 min erneut versuchen
        return preis_jetzt(self._preis) if self._preis else None

    async def prognose(self, p: dict) -> float:
        if time.time() - self._prog_zeit > 1800:  # kostenloser Zugang: höchstens 12 Abrufe pro Stunde
            try:
                self._prog, self._prog_zeit = await _json(FORECAST.format(**p)), time.time()
            except Exception:
                self._prog_zeit = time.time() - 1500
        return prognose_rest(self._prog) if self._prog else 0.0
