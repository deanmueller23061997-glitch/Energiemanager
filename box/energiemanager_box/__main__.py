"""Start: python -m energiemanager_box --port 8080 --daten /var/lib/energiemanager"""
import argparse
import logging
from pathlib import Path

from aiohttp import web

from .web import baue_app


def main() -> None:
    p = argparse.ArgumentParser(description="Energiemanager-Box")
    p.add_argument("--port", type=int, default=8080)
    p.add_argument("--daten", type=Path, default=Path("daten"))
    p.add_argument("--intervall", type=int, default=60)
    p.add_argument("--ocpp-port", type=int, default=8887, help="Port für OCPP-Wallboxen, 0 = aus")
    a = p.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    web.run_app(baue_app(a.daten, a.intervall, ocpp=("0.0.0.0", a.ocpp_port) if a.ocpp_port else None), port=a.port)


if __name__ == "__main__":
    main()
