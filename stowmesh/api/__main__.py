"""Spustenie API a správa prístupov.

Pripojenie k databáze z premenných prostredia:
    STOWMESH_DB_DIALECT (postgresql | mssql), STOWMESH_DB_HOST, STOWMESH_DB_PORT, STOWMESH_DB_USER,
    STOWMESH_DB_PASSWORD, STOWMESH_DB_NAME, voliteľne STOWMESH_POOL_SIZE (20), STOWMESH_SESSION_HOURS (24),
    STOWMESH_TICK_SECONDS (60; plánovač v procese API, 0 = vypnutý),
    STOWMESH_IDLE_MINUTES (30; relácia bez požiadavky dlhšie vyprší, 0 = iba STOWMESH_SESSION_HOURS),
    STOWMESH_UI_EVENTS (0; 1 = zapisuje záznam ovládania aplikácie, ui_event — ľudia o tom musia vedieť)

    python -m stowmesh.api serve --host 127.0.0.1 --port 8080   # za reverznou proxy s TLS
    python -m stowmesh.api serve --docs                       # aj popis API (/docs, /openapi.json) — vývoj, skúšky
    python -m stowmesh.api device RF-07 --kind scanner        # zariadenie + jeho token (zobrazí sa iba raz)
    python -m stowmesh.api device RF-07 --server https://wms.example.com   # aj kód pripojenia pre QR (app/)
    python -m stowmesh.api service ERP-1 erp_adapter --erp ERP1   # token adaptéra ERP viazaný na svoj systém ERP
    python -m stowmesh.api service PC-KANC ucto               # token služobného účtu bez systému ERP
    python -m stowmesh.api pin jano                           # nastaví PIN (pýta sa)
    python -m stowmesh.api badge jano                         # nová osobná karta (vypíše kód na tlač čiarového kódu)
    python -m stowmesh.api badge jano --code 004711           # karta s vlastným kódom (napr. dochádzková karta)
    python -m stowmesh.api badge jano --clear                 # zruší kartu
    python -m stowmesh.api revoke RF-07                       # stratené zariadenie: zneplatní tokeny
"""
import argparse
import getpass
import logging
import os

from ..db import Database
from . import auth


def database(serve=True):
    """serve=False: krátky podpríkaz (device, revoke …) — STOWMESH_POOL_SIZE sa nečíta, preklep v ňom tak
    nezablokuje napr. zneplatnenie strateného zariadenia (H5)."""
    from .app import _env_number
    e = os.environ
    pool = _env_number("STOWMESH_POOL_SIZE", None, 20, kind=int, upper=1000, least=1, zero=False) if serve else 2  # T5
    return Database(e["STOWMESH_DB_DIALECT"], host=e["STOWMESH_DB_HOST"], port=e["STOWMESH_DB_PORT"],
                    user=e["STOWMESH_DB_USER"], password=e["STOWMESH_DB_PASSWORD"], dbname=e["STOWMESH_DB_NAME"],
                    pool_size=pool)


def main():
    ap = argparse.ArgumentParser(prog="python -m stowmesh.api", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("serve")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8080)
    s.add_argument("--docs", action="store_true", help="zapne /docs, /redoc a /openapi.json (nie na internete)")
    s.add_argument("--no-docs", action="store_true", help=argparse.SUPPRESS)   # predvolené; staré jednotky služby
    # Q7: premennú prostredia číta až create_app (zlá hodnota nezhodí iné podpríkazy a hranice sú na jednom mieste)
    # H4: text, nie float — overí ho create_app rovnako ako premennú (float by prijal 1e-400, -0, 1_0 aj medzery)
    s.add_argument("--tick-seconds", default=None,
                   help="interval plánovača v procese API (wave_tick pre každý sklad); 0 = vypnutý "
                        "(inak STOWMESH_TICK_SECONDS, inak 60)")
    d = sub.add_parser("device")
    d.add_argument("code")
    d.add_argument("--kind", default="scanner", choices=("scanner", "printer", "pc", "scale"))
    d.add_argument("--server", help="adresa servera pre čítačky (napr. https://wms.example.com) — vypíše aj kód "
                                    "pripojenia na QR")
    sv = sub.add_parser("service")
    sv.add_argument("device_code")
    sv.add_argument("login")
    sv.add_argument("--erp", help="kód systému ERP (erp_system.code) — povinné pre adaptér ERP")
    p = sub.add_parser("pin")
    p.add_argument("login")
    b = sub.add_parser("badge")
    b.add_argument("login")
    bx = b.add_mutually_exclusive_group()
    bx.add_argument("--code", help="kód existujúcej karty (inak sa vygeneruje náhodný)")
    bx.add_argument("--clear", action="store_true", help="zruší kartu")
    r = sub.add_parser("revoke")
    r.add_argument("code")
    a = ap.parse_args()

    db = database(serve=a.cmd == "serve")
    try:
        if a.cmd == "serve":
            import uvicorn
            from .app import create_app
            logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
            tick = a.tick_seconds
            if tick is None and "STOWMESH_TICK_SECONDS" not in os.environ:
                tick = 60                                  # serve: plánovač predvolene beží (create_app: vypnutý)
            uvicorn.run(create_app(db, docs=a.docs, tick_seconds=tick), host=a.host, port=a.port)
        elif a.cmd == "device":
            auth.register_device(db, a.code, a.kind)
            token = auth.issue_token(db, a.code)
            print(token)
            if a.server:
                print(auth.connect_link(a.server, token))
        elif a.cmd == "service":
            auth.register_device(db, a.device_code, "integration")
            print(auth.issue_token(db, a.device_code, a.login, erp_code=a.erp))
        elif a.cmd == "pin":
            pin = getpass.getpass("PIN: ")
            if pin != getpass.getpass("PIN znova: "):
                raise SystemExit("PIN sa nezhoduje")
            auth.set_pin(db, a.login, pin)
        elif a.cmd == "badge":
            try:
                print(auth.set_badge(db, a.login, "" if a.clear else a.code) or "karta zrušená")
            except ValueError as e:
                raise SystemExit(str(e)) from None
        elif a.cmd == "revoke":
            print(f"zneplatnených tokenov: {auth.revoke_device(db, a.code)}")
    finally:
        db.close()


if __name__ == "__main__":
    main()
