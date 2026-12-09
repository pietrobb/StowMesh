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


MAX_BODY = 16 * 1024 * 1024        # M22: telo požiadavky najviac 16 MB (najväčšie je import priestoru)
MAX_QUERY_PARAMS = 200


class InputGuard:
    """M12/M22 na jednom mieste, pred každým koncovým bodom: znak NUL v ceste, dotaze alebo tele (JSON \\u0000)
    = 422 (PostgreSQL ho v texte neprijme a ovládač by vyhodil chybu → 500); telo nad MAX_BODY = 413."""

    def __init__(self, app, max_body=MAX_BODY):
        self.app, self.max_body = app, max_body

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        query = scope.get("query_string") or b""
        raw = (scope.get("raw_path") or b"") + b"?" + query
        if b"%00" in raw or "\x00" in scope.get("path", ""):
            return await self._reject(scope, receive, send, 422, "invalid_value", "Požiadavka obsahuje znak NUL")
        if query.count(b"&") >= MAX_QUERY_PARAMS:     # M22: opakované ?status=…; SQL Server najviac 2 100 parametrov
            return await self._reject(scope, receive, send, 422, "invalid_value",
                                      f"Dotaz má viac ako {MAX_QUERY_PARAMS} parametrov")
        messages, size = [], 0
        while True:
            m = await receive()
            messages.append(m)
            if m["type"] != "http.request":
                break
            size += len(m.get("body", b""))
            if size > self.max_body:
                return await self._reject(scope, receive, send, 413, "too_large", f"Telo požiadavky má viac ako {self.max_body} B")
            if not m.get("more_body"):
                break
        body = b"".join(m.get("body", b"") for m in messages if m["type"] == "http.request")
        if b"\\u0000" in body or b"\x00" in body:
            return await self._reject(scope, receive, send, 422, "invalid_value", "Požiadavka obsahuje znak NUL")

        async def replay():
            return messages.pop(0) if messages else await receive()
        return await self.app(scope, replay, send)

    @staticmethod
    async def _reject(scope, receive, send, status, code, message):
        await JSONResponse(_body(code, message), status_code=status)(scope, receive, send)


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
