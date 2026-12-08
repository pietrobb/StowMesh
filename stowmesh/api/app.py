"""Aplikácia FastAPI: zloženie routerov, chyby, log požiadaviek.

Koncové body sú synchrónne (def): FastAPI ich spúšťa vo vláknach a každý si na krátku transakciu požičia spojenie
zo zásobníka Database. Keď sú všetky spojenia obsadené dlhšie ako pool_timeout, klient dostane 503 (errors.py).
Popis API: /docs (skúšanie požiadaviek) a /openapi.json.
"""
import logging
import time

from fastapi import FastAPI, Request

from . import auth, commands, documents, erp, errors, history, loans, reads, waves, work

log = logging.getLogger("stowmesh.api")


def create_app(db, *, session_hours=24, docs=True):
    """docs=False: bez /docs, /redoc a /openapi.json (server dostupný z internetu)."""
    off = {} if docs else dict(docs_url=None, redoc_url=None, openapi_url=None)
    app = FastAPI(title="Stowmesh API", version="0.1",
                  description="Skladový systém Stowmesh: príkazy skladu, prihlásenie zariadení a ľudí.", **off)
    app.state.db = db
    app.state.session_hours = session_hours
    errors.install(app)
    app.include_router(auth.router)
    app.include_router(commands.router)
    app.include_router(reads.router)
    app.include_router(documents.router)
    app.include_router(loans.router)
    app.include_router(work.router)
    app.include_router(waves.router)
    app.include_router(history.router)
    app.include_router(erp.router)

    @app.middleware("http")
    async def access_log(request: Request, call_next):
        t0 = time.perf_counter()
        response = await call_next(request)
        who = getattr(request.state, "who", None)
        log.info("%s %s %s %.0fms token=%s device=%s user=%s", request.method, request.url.path,
                 response.status_code, (time.perf_counter() - t0) * 1000,
                 getattr(request.state, "token_prefix", "-"), who.device_id if who else "-",
                 who.user_id if who and who.user_id else "-")
        return response

    @app.get("/v1/health", tags=["auth"], summary="Beží server a databáza?")
    def health():
        with db.connect() as c:
            c.scalar("SELECT 1")
        return {"status": "ok"}

    return app
