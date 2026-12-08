"""Spustenie API a správa prístupov.

Pripojenie k databáze z premenných prostredia:
    STOWMESH_DB_DIALECT (postgresql | mssql), STOWMESH_DB_HOST, STOWMESH_DB_PORT, STOWMESH_DB_USER,
    STOWMESH_DB_PASSWORD, STOWMESH_DB_NAME, voliteľne STOWMESH_POOL_SIZE (20), STOWMESH_SESSION_HOURS (24)

    python -m stowmesh.api serve --host 0.0.0.0 --port 8080
    python -m stowmesh.api serve --no-docs                    # bez popisu API (/docs, /openapi.json) na internete
    python -m stowmesh.api device RF-07 --kind scanner        # zariadenie + jeho token (zobrazí sa iba raz)
    python -m stowmesh.api device RF-07 --server http://10.0.0.5:8080   # aj kód pripojenia pre QR (app/)
    python -m stowmesh.api service ERP-1 erp_adapter --erp ERP1   # token adaptéra ERP viazaný na svoj systém ERP
    python -m stowmesh.api service PC-KANC ucto               # token služobného účtu bez systému ERP
    python -m stowmesh.api pin jano                           # nastaví PIN (pýta sa)
    python -m stowmesh.api revoke RF-07                       # stratené zariadenie: zneplatní tokeny
"""
import argparse
import getpass
import logging
import os

from ..db import Database
from . import auth


def database():
    e = os.environ
    return Database(e["STOWMESH_DB_DIALECT"], host=e["STOWMESH_DB_HOST"], port=e["STOWMESH_DB_PORT"],
                    user=e["STOWMESH_DB_USER"], password=e["STOWMESH_DB_PASSWORD"], dbname=e["STOWMESH_DB_NAME"],
                    pool_size=int(e.get("STOWMESH_POOL_SIZE", 20)))


def main():
    ap = argparse.ArgumentParser(prog="python -m stowmesh.api", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("serve")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8080)
    s.add_argument("--no-docs", action="store_true", help="bez /docs, /redoc a /openapi.json (server na internete)")
    d = sub.add_parser("device")
    d.add_argument("code")
    d.add_argument("--kind", default="scanner", choices=("scanner", "printer", "pc", "scale"))
    d.add_argument("--server", help="adresa servera pre čítačky (napr. http://10.0.0.5:8080) — vypíše aj kód "
                                    "pripojenia na QR")
    sv = sub.add_parser("service")
    sv.add_argument("device_code")
    sv.add_argument("login")
    sv.add_argument("--erp", help="kód systému ERP (erp_system.code) — povinné pre adaptér ERP")
    p = sub.add_parser("pin")
    p.add_argument("login")
    r = sub.add_parser("revoke")
    r.add_argument("code")
    a = ap.parse_args()

    db = database()
    try:
        if a.cmd == "serve":
            import uvicorn
            from .app import create_app
            logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
            uvicorn.run(create_app(db, session_hours=float(os.environ.get("STOWMESH_SESSION_HOURS", 24)),
                                   docs=not a.no_docs),
                        host=a.host, port=a.port)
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
        elif a.cmd == "revoke":
            print(f"zneplatnených tokenov: {auth.revoke_device(db, a.code)}")
    finally:
        db.close()


if __name__ == "__main__":
    main()
