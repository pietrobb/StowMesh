"""Chyby API: každá odpoveď s chybou má tvar {"error": kód, "message": text[, "data"|"fields"]}.

Kód je strojovo čitateľný (čítačka podľa neho zobrazí hlášku), text je pre človeka. Doménové kódy sa prekladajú
na HTTP stav: forbidden 403, not_found 404, chybné zadanie 422, všetko ostatné (stav dokladu, súbeh, nedostatok
zásoby …) 409. Hodnota, ktorú odmietne databáza (CHECK, dĺžka, rozsah) = 422 invalid_value. Plný zásobník
spojení = 503 s Retry-After; neočakávaná chyba databázy = 500 bez podrobností.
"""
import email.message
import json
import logging
import re

import anyio
import anyio.to_thread
from anyio.lowlevel import RunVar
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from ..core import MAX_DEPTH, DomainError, bad_text
from ..db import DatabaseError, Overloaded, is_data_error

log = logging.getLogger("stowmesh.api")

# chybné zadanie od klienta (oprava je na strane klienta, nie stav skladu)
INVALID = {"bad_qty", "bad_kind", "bad_mode", "bad_reason", "bad_scope", "bad_sscc", "bad_tag", "reason_required",
           "item_required", "tag_required", "device_required", "step_required", "bad_rules", "bad_setting",
           "bad_template", "bad_cart", "bad_space", "bad_payload", "bad_wave", "cart_required",
           "warehouse_required", "location_required", "invalid_request", "order_required", "invalid_value"}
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
OPEN_BODY = 64 * 1024              # U17: väčšie telo sa číta až po overení tokenu (inak zahltenie bez prihlásenia)
MAX_QUERY_PARAMS = 200
# \u0000 a \uD800–\uDFFF v JSON aj surové bajty polovice páru (CESU-8; json.loads ich prepustí cez surrogatepass) —
# Y13: obe podoby dostanú ten istý kód invalid_value. S6: dva výrazy bez alternatívy — každý použije rýchle
# hľadanie podľa prvého bajtu (s alternatívou prechádzal celé telo znak po znaku v slučke udalostí)
_ESCAPE = re.compile(rb"\\u(?:0000|[dD][89a-fA-F][0-9a-fA-F]{2})")
_CESU = re.compile(rb"\xed[\xa0-\xbf]")
UNREADABLE = f"Telo požiadavky sa nedá prečítať: musí byť JSON v UTF-8 vnorený najviac {MAX_DEPTH} úrovní"


def _needs_check(body):
    """Čo treba v tele overiť: (text, hĺbka). Text = escape NUL alebo polovice páru, surová polovica páru; hĺbka (S4)
    = viac zátvoriek ako dovolená hĺbka — hlboké telo tak dostane invalid_value s escape aj bez neho."""
    text = (b"\\u" in body and _ESCAPE.search(body) is not None) or (b"\xed" in body and _CESU.search(body) is not None)
    return text, body.count(b"{") + body.count(b"[") > MAX_DEPTH + 1


# T1: presný test hĺbky v C. Zátvorky mimo reťazcov vnorené najviac MAX_DEPTH + 1 úrovní (ako _body_problem počíta od
# koreňa). Druh zátvorky sa nekontroluje: nespárované telo nie je JSON a koncový bod ho odmietne rovnako.
_STRUCTURE_ONLY = bytes(b for b in range(256) if b not in b'{}[]"')
_nested = b""
for _ in range(MAX_DEPTH + 1):
    _nested = rb"(?:[\[{]" + _nested + rb"[\]}])*+"
_SHALLOW = re.compile(_nested)
INLINE_CHECK = 1024 * 1024           # T1: väčšie telo (iba s prihlásením) sa meria mimo slučky udalostí


def _structure(body):
    """Zátvorky tela mimo reťazcov; None = nepárne úvodzovky (nie je JSON). Escape \\\\ a \\" preč, nechať iba
    zátvorky a úvodzovky, vyhodiť obsah reťazcov. Dve susedné úvodzovky sú prázdny reťazec alebo dva reťazce bez
    zátvorky medzi nimi — ich vyhodenie štruktúru nezmení a split je potom lacný."""
    t = body.replace(b"\\\\", b"").replace(b'\\"', b"").translate(None, _STRUCTURE_ONLY).replace(b'""', b"")
    if b'"' in t:
        parts = t.split(b'"')
        if len(parts) % 2 == 0:
            return None
        t = b"".join(parts[::2])
    return t


def _depth_ok(body):
    """True = telo nie je vnorené hlbšie, než dovoľuje _body_problem (pre platný JSON presne; pre neplatný na tom
    nezáleží — json.loads ho odmietne). Bez parsovania: _structure, potom jeden posesívny regulárny výraz."""
    t = _structure(body)
    return t is not None and _SHALLOW.fullmatch(t) is not None


def _json_body(scope):
    """T6: telo sa kontroluje iba vtedy, keď ho FastAPI číta ako JSON — bez Content-Type, application/json alebo
    application/*+json (inak ho koncový bod odmietne sám, rovnako pri plytkom aj hlbokom tele). H3: hlavička sa
    číta ako vo FastAPI — latin-1 a email.message (str.strip odstráni aj \\xa0 a \\x85, ktoré h11 prepustí)."""
    head = next((v for k, v in scope.get("headers") or () if k == b"content-type"), None)   # prvá ako Starlette
    if not head:
        return True
    message = email.message.Message()
    message["content-type"] = head.decode("latin-1")
    if message.get_content_maintype() != "application":
        return False
    sub = message.get_content_subtype()
    return sub == "json" or sub.endswith("+json")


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
        messages, size, verified = [], 0, False
        while True:
            m = await receive()
            messages.append(m)
            if m["type"] != "http.request":
                break
            size += len(m.get("body", b""))
            if size > self.max_body:
                return await self._reject(scope, receive, send, 413, "too_large", f"Telo požiadavky má viac ako {self.max_body} B")
            if size > OPEN_BODY and not verified:
                try:
                    who = await run_in_threadpool(_token_ok, scope)
                except Overloaded:                     # Y8: ako v koncových bodoch — 503 s Retry-After, nie 500
                    log.warning("preťažené: %s %s", scope.get("method"), scope.get("path"))
                    return await self._reject(scope, receive, send, 503, "overloaded",
                                              "Server je preťažený, skúste znova o chvíľu", {"Retry-After": "1"})
                if not who:
                    return await self._reject(scope, receive, send, 401, "invalid_token",
                                              "Neplatný alebo expirovaný token")
                if who == "device":                    # Q8: veľké telo iba s prihláseným používateľom alebo ERP
                    return await self._reject(scope, receive, send, 403, "login_required",
                                              "Najprv sa prihláste (PIN)")
                verified = True
            if not m.get("more_body"):
                break
        body = b"".join(m.get("body", b"") for m in messages if m["type"] == "http.request")
        if b"\x00" in body:          # S4: surový NUL v JSON nie je (napr. UTF-16) — ako každé nečitateľné telo
            return await self._reject(scope, receive, send, 422, "invalid_request", UNREADABLE)
        # U3: \u0000 alebo \uD800–\uDFFF v JSON — overí sa text; S4: aj hĺbka (T1: najprv lacno v C)
        text, deep = _needs_check(body) if _json_body(scope) else (False, False)
        if text or (deep and (len(body) > INLINE_CHECK or not _depth_ok(body))):
            problem = await _off_loop(_body_problem, body, text)    # Y7: veľké telo neblokuje slučku udalostí
            if problem:
                return await self._reject(scope, receive, send, 422, "invalid_value", problem)

        async def replay():
            return messages.pop(0) if messages else await receive()
        return await self.app(scope, replay, send)

    @staticmethod
    async def _reject(scope, receive, send, status, code, message, headers=None):
        await JSONResponse(_body(code, message), status_code=status, headers=headers)(scope, receive, send)


# Q8: kontrola tela nezaberie vlákna synchrónnym koncovým bodom. S2: limiter pre každú slučku udalostí — spoločný
# limiter by čakajúcich z inej slučky nezobudil a zasekol sa natrvalo (testy s viacerými klientmi, vnorený server)
_BODY_CHECKS = RunVar("stowmesh_body_checks")
BODY_CHECK_THREADS = 2


def _body_limiter():
    try:
        return _BODY_CHECKS.get()
    except LookupError:
        limiter = anyio.CapacityLimiter(BODY_CHECK_THREADS)
        _BODY_CHECKS.set(limiter)
        return limiter


async def _off_loop(fn, *args):
    return await anyio.to_thread.run_sync(fn, *args, limiter=_body_limiter())


def _body_problem(body, text=True):
    """Chyba textu v tele. Q6: hĺbka sa počíta od koreňa tela — o úroveň voľnejšie ako doména a inbox, ktoré ju
    počítajú od argumentov príkazu a od payload (rovnaký vstup = rovnaká odpoveď s escape aj bez neho).
    T1: bez podozrivého textu môže byť chybou iba hĺbka — tá sa zmeria v C a pomalý prechod bad_text sa vynechá.
    Hĺbka sa meria na texte tela, takže sa počíta aj hodnota zdvojeného kľúča, ktorú json.loads zahodí.
    H2: bez podozrivého textu sa telo neparsuje ani vtedy, keď je hlboké — stačí, že úvodzovky aj počty zátvoriek
    sedia (inak to nie je JSON a parsovanie rozhodne, že odpovie koncový bod)."""
    deep = f"Údaje sú vnorené hlbšie ako {MAX_DEPTH} úrovní"
    t = _structure(body)
    shallow = t is not None and _SHALLOW.fullmatch(t) is not None
    if not text:
        if shallow:
            return None
        if t is not None and t.count(b"{") + t.count(b"[") == t.count(b"}") + t.count(b"]"):
            return deep
    try:
        data = json.loads(body)
    except ValueError:                                 # nie je JSON: odpovie koncový bod
        return None
    except RecursionError:
        return deep
    return (bad_text(data, MAX_DEPTH + 1) or (None if shallow else deep)) if text else deep


def _token_ok(scope):
    """Token v hlavičke Authorization (bez posunutia relácie — to urobí koncový bod): None = neplatný,
    "device" = token zariadenia bez prihlásenia, inak True."""
    from .auth import authenticate
    state = getattr(scope.get("app"), "state", None)
    db = getattr(state, "db", None)
    if db is None:
        return True                                    # aplikácia bez databázy (nemá čo chrániť)
    head = dict(scope.get("headers") or ()).get(b"authorization", b"").decode("latin-1")
    scheme, _, token = head.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        return None
    who = authenticate(db, token.strip())
    if who is None:
        return None
    return True if who.user_id is not None or who.erp_system_id is not None else "device"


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

    @app.exception_handler(UnicodeEncodeError)
    def unencodable(request: Request, e: UnicodeEncodeError):     # U3: poistka za InputGuard (napr. text v dotaze)
        log.info("nezakódovateľný text %s %s", request.method, request.url.path)
        return JSONResponse(_body("invalid_value", "Text obsahuje neplatný znak"), status_code=422)

    @app.exception_handler(Exception)
    def unexpected(request: Request, e: Exception):
        # exc_info=e: v handleri už nie je aktívna výnimka, log.exception by zapísal „NoneType: None“ (K24)
        log.error("neočakávaná chyba: %s %s", request.method, request.url.path, exc_info=e)
        return JSONResponse(_body("internal", "Interná chyba servera"), status_code=500)

    @app.exception_handler(StarletteHTTPException)
    def http_error(request: Request, e: StarletteHTTPException):
        # U17: aj chyby rámca (neznáma cesta, zlá metóda, nečitateľné telo — napr. hlboko vnorený JSON) vo formáte API
        if e.status_code == 404:
            return JSONResponse(_body("not_found", "Neznáma cesta"), status_code=404)
        if e.status_code == 400:   # Q6: telo sa nedá rozparsovať (nie UTF-8, extrémne vnorenie) = chybné zadanie
            log.info("nečitateľné telo %s %s: %s", request.method, request.url.path, e.detail)
            return JSONResponse(_body("invalid_request", UNREADABLE), status_code=422)
        return JSONResponse(_body("invalid_request", str(e.detail)), status_code=e.status_code,
                            headers=getattr(e, "headers", None))

    @app.exception_handler(RequestValidationError)
    def invalid_request(request: Request, e: RequestValidationError):
        fields = [{"field": ".".join(str(x) for x in err["loc"] if x != "body"), "message": err["msg"]}
                  for err in e.errors()]
        log.info("neplatná požiadavka %s: %s", request.url.path, ", ".join(f["field"] for f in fields))
        return JSONResponse(_body("invalid_request", "Neplatné údaje v požiadavke", fields=fields), status_code=422)
