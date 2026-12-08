"""Chyby API: každá odpoveď s chybou má tvar {"error": kód, "message": text[, "data"|"fields"]}.

Kód je strojovo čitateľný (čítačka podľa neho zobrazí hlášku), text je pre človeka. Doménové kódy sa prekladajú
na HTTP stav: forbidden 403, not_found 404, chybné zadanie 422, všetko ostatné (stav dokladu, súbeh, nedostatok
zásoby …) 409. Hodnota, ktorú odmietne databáza (CHECK, dĺžka, rozsah) = 422 invalid_value. Plný zásobník
spojení = 503 s Retry-After; neočakávaná chyba databázy = 500 bez podrobností.
"""
import logging

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from ..core import DomainError
from ..db import DatabaseError, Overloaded, is_data_error

log = logging.getLogger("stowmesh.api")

# chybné zadanie od klienta (oprava je na strane klienta, nie stav skladu)
INVALID = {"bad_qty", "bad_kind", "bad_mode", "bad_reason", "bad_scope", "bad_sscc", "bad_tag", "reason_required",
           "item_required", "tag_required", "device_required", "step_required", "bad_rules", "bad_setting",
           "bad_template", "bad_cart", "bad_space", "bad_payload", "bad_wave", "cart_required",
           "warehouse_required", "location_required", "invalid_request", "order_required"}
STATUS = {"forbidden": 403, "not_found": 404}


class ApiError(Exception):
    def __init__(self, status, code, message):
        super().__init__(message)
        self.status, self.code = status, code


def domain_status(code):
    return STATUS.get(code) or (422 if code in INVALID else 409)


def _body(code, message, **extra):
    return {"error": code, "message": message, **{k: v for k, v in extra.items() if v}}


def install(app: FastAPI):
    @app.exception_handler(ApiError)
    def api_error(request: Request, e: ApiError):
        return JSONResponse(_body(e.code, str(e)), status_code=e.status)

    @app.exception_handler(DomainError)
    def domain_error(request: Request, e: DomainError):
        return JSONResponse(_body(e.code, str(e), data=e.data), status_code=domain_status(e.code))

    @app.exception_handler(Overloaded)
    def overloaded(request: Request, e: Overloaded):
        log.warning("preťažené: %s %s", request.method, request.url.path)
        return JSONResponse(_body("overloaded", "Server je preťažený, skúste znova o chvíľu"), status_code=503,
                            headers={"Retry-After": "1"})

    @app.exception_handler(DatabaseError)
    def database_error(request: Request, e: DatabaseError):
        if is_data_error(e):          # hodnota mimo stĺpca alebo obmedzenia (CHECK, dĺžka, rozsah, cudzí kľúč) — K24
            log.info("odmietnutá hodnota %s %s: %s", request.method, request.url.path, e)
            return JSONResponse(_body("invalid_value", "Hodnota v požiadavke je mimo povoleného rozsahu"),
                                status_code=422)
        log.error("chyba databázy: %s %s", request.method, request.url.path, exc_info=e)
        return JSONResponse(_body("internal", "Interná chyba servera"), status_code=500)

    @app.exception_handler(Exception)
    def unexpected(request: Request, e: Exception):
        # exc_info=e: v handleri už nie je aktívna výnimka, log.exception by zapísal „NoneType: None“ (K24)
        log.error("neočakávaná chyba: %s %s", request.method, request.url.path, exc_info=e)
        return JSONResponse(_body("internal", "Interná chyba servera"), status_code=500)

    @app.exception_handler(RequestValidationError)
    def invalid_request(request: Request, e: RequestValidationError):
        fields = [{"field": ".".join(str(x) for x in err["loc"] if x != "body"), "message": err["msg"]}
                  for err in e.errors()]
        log.info("neplatná požiadavka %s: %s", request.url.path, ", ".join(f["field"] for f in fields))
        return JSONResponse(_body("invalid_request", "Neplatné údaje v požiadavke", fields=fields), status_code=422)
