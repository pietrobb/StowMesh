"""Prihlásenie do API: tokeny zariadení, služobných účtov a relácií; PIN používateľa.

Tri druhy tokenu (tabuľka api_token, v databáze iba SHA-256 odtlačok):
  * zariadenie (čítačka, PC) — trvalý, bez používateľa; smie iba prihlásiť človeka (POST /v1/auth/login);
  * služobný účet (ERP adaptér, kancelária) — trvalý, s pevným používateľom a jeho rolami;
  * relácia — vznikne prihlásením loginom a PIN na zariadení, platí session_hours; nové prihlásenie na tom istom
    zariadení ukončí predošlú reláciu (jedna otvorená relácia na zariadenie, work_session_open).
Do logov ide iba prvých 8 znakov tokenu.
"""
import hashlib
import hmac
import logging
import secrets
import urllib.parse
from dataclasses import dataclass

from fastapi import APIRouter, Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field, model_validator

from ..core import NOW, S, Ctx, insert
from ..db import PG, DatabaseError, is_unique_violation
from .errors import ApiError

log = logging.getLogger("stowmesh.api")

PIN_ITERATIONS = 200_000
PIN_MIN_LEN = 6
PIN_MAX_FAILURES = 5        # chybných PIN po sebe na jeden login …
PIN_DEVICE_FAILURES = 10    # … alebo na jedno zariadenie (hádanie naprieč loginmi) …
PIN_LOCK_MINUTES = 15       # … a prihlásenie je toľko minút zablokované
EXPIRES = {PG: "now() + make_interval(mins => %(m)s)", "mssql": "DATEADD(minute, %(m)s, SYSDATETIMEOFFSET())"}


# ------------------------------------------------------------------ odtlačky

def new_token():
    return secrets.token_urlsafe(32)


def token_hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


def hash_pin(pin):
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", pin.encode(), salt, PIN_ITERATIONS)
    return f"pbkdf2_sha256${PIN_ITERATIONS}${salt.hex()}${dk.hex()}"


_DUMMY = f"pbkdf2_sha256${PIN_ITERATIONS}${'00' * 16}${'00' * 32}"


def verify_pin(pin, stored):
    """Overí PIN; bez platného odtlačku (neexistujúci login, PIN nenastavený) počíta PBKDF2 naprázdno, aby čas
    odpovede neprezradil, či login existuje (K13)."""
    try:
        algo, iterations, salt, dk = stored.split("$")
        if algo != "pbkdf2_sha256":
            raise ValueError(algo)
        salt, iterations = bytes.fromhex(salt), int(iterations)
    except (AttributeError, ValueError):
        algo, iterations, salt, dk = _DUMMY.split("$")
        salt, iterations, dk = bytes.fromhex(salt), int(iterations), None
    got = hashlib.pbkdf2_hmac("sha256", pin.encode(), salt, iterations)
    return dk is not None and hmac.compare_digest(got.hex(), dk)


# ------------------------------------------------------------------ správa (CLI, testy)

def register_device(db, code, kind="scanner"):
    """Id zariadenia s daným kódom; ak neexistuje, založí ho."""
    with db.begin() as c:
        dev = c.scalar(f"SELECT id FROM {S}.device WHERE code = %(c)s", {"c": code})
        return dev if dev is not None else insert(c, "device", dict(code=code, kind=kind))


def issue_token(db, device_code, user_login=None, erp_code=None):
    """Nový trvalý token zariadenia (user_login=None) alebo služobného účtu; erp_code viaže účet na systém ERP.
    Vráti token — zobrazí sa iba raz."""
    token = new_token()
    with db.begin() as c:
        dev = c.scalar(f"SELECT id FROM {S}.device WHERE code = %(c)s", {"c": device_code})
        if dev is None:
            raise ValueError(f"Zariadenie {device_code} neexistuje")
        user = erp = None
        if user_login is not None:
            user = c.scalar(f"SELECT id FROM {S}.app_user WHERE login = %(l)s", {"l": user_login})
            if user is None:
                raise ValueError(f"Používateľ {user_login} neexistuje")
        if erp_code is not None:
            if user is None:
                raise ValueError("Systém ERP sa viaže iba na služobný účet (zadaj aj používateľa)")
            erp = c.scalar(f"SELECT id FROM {S}.erp_system WHERE code = %(c)s", {"c": erp_code})
            if erp is None:
                raise ValueError(f"Systém ERP {erp_code} neexistuje")
        insert(c, "api_token", dict(token_hash=token_hash(token), device_id=dev, user_id=user, erp_system_id=erp))
    return token


def connect_link(server, token):
    """Kód pripojenia pre čítačku (QR): adresa servera + token zariadenia; aplikácia app/ ho prečíta skenom."""
    return "stowmesh://connect?" + urllib.parse.urlencode({"server": server, "token": token})


def revoke_device(db, device_code):
    """Zneplatní všetky tokeny zariadenia (stratená čítačka) a ukončí jeho reláciu."""
    with db.begin() as c:
        p = {"c": device_code}
        dev = f"(SELECT id FROM {S}.device WHERE code = %(c)s)"
        c.execute(f"UPDATE {S}.work_session SET ended_at = {NOW[c.dialect]} WHERE device_id = {dev} "
                  "AND ended_at IS NULL", p)
        return c.execute(f"UPDATE {S}.api_token SET revoked_at = {NOW[c.dialect]} WHERE device_id = {dev} "
                         "AND revoked_at IS NULL", p)


BADGE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"     # bez 0/O a 1/I — kód sa dá aj prečítať z karty


def set_badge(db, login, badge=None):
    """Kód osobnej karty: na zariadení sa naskenuje namiesto písania loginu, PIN ostáva. Bez kódu vygeneruje
    náhodný (12 znakov); prázdny reťazec kartu zruší. Nová karta nahradí starú (stratená karta prestane platiť).
    Vráti kód karty alebo None."""
    if badge is None:
        badge = "".join(secrets.choice(BADGE_ALPHABET) for _ in range(12))
    badge = badge.strip() or None
    if badge is not None and len(badge) > 64:
        raise ValueError("Kód karty môže mať najviac 64 znakov")
    with db.begin() as c:
        try:
            if not c.execute(f"UPDATE {S}.app_user SET badge = %(b)s WHERE login = %(l)s", {"b": badge, "l": login}):
                raise ValueError(f"Používateľ {login} neexistuje")
        except DatabaseError as e:
            if is_unique_violation(e):
                raise ValueError("Túto kartu už má iný používateľ") from None
            raise
    return badge


def set_pin(db, login, pin):
    if not (PIN_MIN_LEN <= len(pin) <= 32):
        raise ValueError(f"PIN musí mať {PIN_MIN_LEN} až 32 znakov")
    with db.begin() as c:
        if not c.execute(f"UPDATE {S}.app_user SET pin_hash = %(h)s WHERE login = %(l)s",
                         {"h": hash_pin(pin), "l": login}):
            raise ValueError(f"Používateľ {login} neexistuje")
        c.execute(f"DELETE FROM {S}.pin_throttle WHERE subject = %(s)s", {"s": _login_subject(c, login)})
        # nový PIN odhlási používateľa zo všetkých zariadení — kto poznal starý PIN, nepracuje ďalej (K24)
        now, p = NOW[c.dialect], {"l": login}
        mine = f"SELECT s.id FROM {S}.work_session s JOIN {S}.app_user u ON u.id = s.user_id " \
               "WHERE u.login = %(l)s AND s.ended_at IS NULL"
        c.execute(f"UPDATE {S}.api_token SET revoked_at = {now} WHERE revoked_at IS NULL AND session_id IN ({mine})", p)
        c.execute(f"UPDATE {S}.work_session SET ended_at = {now} WHERE id IN ({mine})", p)


# ------------------------------------------------------------------ overenie požiadavky

@dataclass(frozen=True)
class Principal:
    """Kto volá: zariadenie, prípadne používateľ a jeho relácia."""
    token_id: int
    device_id: int
    user_id: int | None
    session_id: int | None
    roles: frozenset
    erp_system_id: int | None = None

    def ctx(self, step_id, client_time=None):
        return Ctx(user_id=self.user_id, device_id=self.device_id, session_id=self.session_id,
                   client_step_id=step_id, client_time=client_time)


IDLE_EXTEND = {   # M15: token relácie platí idle minút od poslednej požiadavky, najviac hours od prihlásenia
    PG: "CASE WHEN created_at + make_interval(mins => %(h)s) < now() + make_interval(mins => %(i)s) "
        "THEN created_at + make_interval(mins => %(h)s) ELSE now() + make_interval(mins => %(i)s) END",
    "mssql": "CASE WHEN DATEADD(minute, %(h)s, created_at) < DATEADD(minute, %(i)s, SYSDATETIMEOFFSET()) "
             "THEN DATEADD(minute, %(h)s, created_at) ELSE DATEADD(minute, %(i)s, SYSDATETIMEOFFSET()) END"}
SOON = {PG: "now() + make_interval(mins => %(s)s)", "mssql": "DATEADD(minute, %(s)s, SYSDATETIMEOFFSET())"}


def _touch_session(db, token_id, idle_minutes, session_hours):
    """Posunie platnosť tokenu relácie po požiadavke (zapíše najviac raz za minútu). Y10: po každej požiadavke
    platí aspoň idle minút (ako počíta aplikácia) — posun je na idle + 1 min, keď ostáva menej ako idle."""
    with db.begin() as c:
        c.execute(f"UPDATE {S}.api_token SET expires_at = {IDLE_EXTEND[c.dialect]} "
                  f"WHERE id = %(t)s AND expires_at < {SOON[c.dialect]}",
                  {"t": token_id, "h": int(session_hours * 60), "i": idle_minutes + 1, "s": idle_minutes})


def authenticate(db, token, idle_minutes=0, session_hours=24):
    """Principal pre platný token, inak None (neznámy, zneplatnený, expirovaný, neaktívny používateľ, ukončená relácia).
    idle_minutes > 0: token relácie bez požiadavky dlhšie ako idle_minutes vyprší (M15, zdieľané čítačky)."""
    with db.connect() as c:
        t = c.one(f"""
SELECT t.id, t.device_id, t.user_id, t.session_id, t.erp_system_id
  FROM {S}.api_token t
  LEFT JOIN {S}.app_user u ON u.id = t.user_id
  LEFT JOIN {S}.work_session s ON s.id = t.session_id
 WHERE t.token_hash = %(h)s AND t.revoked_at IS NULL
   AND (t.expires_at IS NULL OR t.expires_at > {NOW[c.dialect]})
   AND (t.user_id IS NULL OR u.is_active = %(yes)s)
   AND (t.session_id IS NULL OR s.ended_at IS NULL)""", {"h": token_hash(token), "yes": True})
        if t is None:
            return None
        roles = frozenset(c.column(f"SELECT role FROM {S}.user_role WHERE user_id = %(u)s", {"u": t.user_id})
                          if t.user_id is not None else ())
    if idle_minutes > 0 and t.session_id is not None:
        _touch_session(db, t.id, idle_minutes, session_hours)
    return Principal(t.id, t.device_id, t.user_id, t.session_id, roles, t.erp_system_id)


_bearer = HTTPBearer(auto_error=False)


def principal(request: Request, cred: HTTPAuthorizationCredentials | None = Depends(_bearer)) -> Principal:
    if cred is None:
        raise ApiError(401, "unauthorized", "Chýba token (Authorization: Bearer …)")
    request.state.token_prefix = cred.credentials[:8]
    st = request.app.state
    who = authenticate(st.db, cred.credentials, st.idle_minutes, st.session_hours)
    if who is None:
        raise ApiError(401, "invalid_token", "Neplatný alebo expirovaný token")
    request.state.who = who
    return who


def user(who: Principal = Depends(principal)) -> Principal:
    """Principal s používateľom — token zariadenia sám nestačí, najprv sa treba prihlásiť."""
    if who.user_id is None:
        raise ApiError(403, "login_required", "Token zariadenia smie iba prihlásiť používateľa")
    return who


def staff(who: Principal = Depends(user)) -> Principal:
    """Skladové čítania: token adaptéra ERP (viazaný na systém ERP) ich nesmie — vidí iba výmenu správ a doklady
    svojho systému ERP (K12)."""
    if who.erp_system_id is not None:
        raise ApiError(403, "erp_adapter", "Token adaptéra ERP vidí iba správy a doklady svojho systému ERP")
    return who


def erp_scope(who, erp_system_id):
    """Systém ERP, na ktorý sa obmedzí čítanie dokladov: token adaptéra vždy svoj, ostatní voliteľný filter."""
    if who.erp_system_id is None:
        return erp_system_id
    if erp_system_id is not None and erp_system_id != who.erp_system_id:
        raise ApiError(403, "forbidden", "Adaptér ERP vidí iba doklady svojho systému ERP")
    return who.erp_system_id


# ------------------------------------------------------------------ prihlásenie a odhlásenie

class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    login: str | None = Field(None, min_length=1, max_length=64)
    badge: str | None = Field(None, min_length=1, max_length=64)    # naskenovaná osobná karta namiesto loginu
    pin: str = Field(min_length=1, max_length=32)

    @model_validator(mode="after")
    def _login_or_badge(self):
        if (self.login is None) == (self.badge is None):
            raise ValueError("zadajte login alebo naskenujte osobnú kartu (iba jedno)")
        return self


router = APIRouter(prefix="/v1/auth", tags=["auth"])


def _login_subject(c, login):
    """Počítadlo PIN pre login, bez ohľadu na veľkosť písmen (M22). U17: pre existujúceho používateľa jeho login
    z databázy — tá ho nájde podľa svojej kolácie (pri kolácii *_CI_AI je „Jano“, „JANO“ aj „Jáno“ ten istý),
    takže varianty zápisu, ktoré databáza pustí k jednému používateľovi, nemajú každý svoj limit."""
    found = c.scalar(f"SELECT login FROM {S}.app_user WHERE login = %(l)s", {"l": login})
    return f"login:{(found or login).casefold()}"


def _device_subject(device_id):
    return f"device:{device_id}"


class _Locked(Exception):
    pass


def _ensure_throttle(db, subjects):
    """Založí chýbajúce riadky počítadiel. M22: zo zamknutého zariadenia nový riadok nevznikne (vráti False)
    a pri zakladaní sa zmažú riadky, ktorých okno aj zámok už vypršali (rovnaké ako žiadny riadok)."""
    with db.connect() as c:
        now = NOW[c.dialect]
        rows = {r.subject: r.locked for r in c.all(
            f"SELECT subject, CASE WHEN locked_until > {now} THEN 1 ELSE 0 END AS locked FROM {S}.pin_throttle "
            "WHERE subject IN (%(a)s, %(b)s)", {"a": subjects[0], "b": subjects[1]})}
    if rows.get(subjects[0]):
        return False
    missing = [s for s in subjects if s not in rows]
    if missing:
        with db.begin() as c:
            now = NOW[c.dialect]
            c.execute(f"DELETE FROM {S}.pin_throttle WHERE (window_until <= {now} AND locked_until IS NULL) "
                      f"OR (locked_until <= {now} AND window_until IS NULL)")
    for s in missing:
        try:
            with db.begin() as c:
                insert(c, "pin_throttle", dict(subject=s), returning=False)
        except DatabaseError as e:
            if not is_unique_violation(e):               # súbežný pokus riadok práve založil
                raise
    return True


def _take_attempt(db, login, device_id, subject=None):
    """Vezme pokus o PIN ešte pred jeho overením — na zariadenie aj na login (aj neexistujúci, aby 429 neprezradilo,
    či login existuje). Každý podmienený UPDATE zamkne svoj riadok, takže ani súbežné požiadavky neoveria viac ako
    PIN_MAX_FAILURES PIN-ov na login a PIN_DEVICE_FAILURES na zariadenie; potom je prihlásenie zablokované na
    PIN_LOCK_MINUTES. Počíta sa v okne PIN_LOCK_MINUTES od prvej chyby (staré preklepy sa nesčítajú naprieč zmenami).
    subject = vlastné počítadlo namiesto loginu (neznáma karta: 'badge:…').
    Úspešné prihlásenie vynuluje počítadlo svojho loginu, zariadeniu vráti iba svoj pokus — inak by skladník
    vlastným PIN-om medzi pokusmi mazal limit hádania cudzích loginov. Vráti None (pokus vzatý), "device" alebo "login"."""
    with db.connect() as c:
        subjects = (_device_subject(device_id), subject or _login_subject(c, login))
    if not _ensure_throttle(db, subjects):
        return "device"
    try:
        with db.begin() as c:
            now, exp = NOW[c.dialect], EXPIRES[c.dialect]
            fresh = f"(window_until IS NULL OR window_until <= {now})"     # okno vypršalo → počíta sa od nuly
            count = f"CASE WHEN {fresh} THEN 1 ELSE failures + 1 END"
            for what, subject, n in (("device", subjects[0], PIN_DEVICE_FAILURES),
                                     ("login", subjects[1], PIN_MAX_FAILURES)):
                if not c.execute(f"""UPDATE {S}.pin_throttle
   SET locked_until = CASE WHEN {count} >= %(n)s THEN {exp} ELSE NULL END,
       window_until = CASE WHEN {count} >= %(n)s THEN NULL WHEN {fresh} THEN {exp} ELSE window_until END,
       failures = CASE WHEN {count} >= %(n)s THEN 0 ELSE {count} END
 WHERE subject = %(s)s AND (locked_until IS NULL OR locked_until <= {now})""",
                                 {"n": n, "m": PIN_LOCK_MINUTES, "s": subject}):
                    if c.scalar(f"SELECT 1 FROM {S}.pin_throttle WHERE subject = %(s)s", {"s": subject}) is None:
                        continue                      # vypršaný riadok práve zmazal súbežný pokus — nie je zámok
                    raise _Locked(what)
    except _Locked as e:
        return e.args[0]
    return None


@router.post("/login", summary="Prihlásenie človeka na zariadení (token zariadenia + login a PIN)")
def login(body: LoginRequest, request: Request, who: Principal = Depends(principal)):
    if who.user_id is not None:
        raise ApiError(403, "device_token_required", "Prihlásiť sa dá iba tokenom zariadenia")
    db = request.app.state.db
    subject = None
    if body.badge is not None:
        # karta nahrádza iba login: známa karta zdieľa limit PIN so svojím loginom, neznáma má vlastný
        badge = body.badge.strip()
        with db.connect() as c:
            login_name = c.scalar(f"SELECT login FROM {S}.app_user WHERE badge = %(b)s", {"b": badge})
        if login_name is None:
            subject = f"badge:{badge.casefold()}"
        shown = f"karta→{login_name}"                   # kód karty do logu nejde
    else:
        login_name = shown = body.login.strip()
    locked = _take_attempt(db, login_name, who.device_id, subject)
    if locked is not None:
        log.warning("prihlásenie zablokované (%s): login=%r zariadenie=%s", locked, shown, who.device_id)
        if locked == "device":
            raise ApiError(429, "device_locked", f"Priveľa chybných PIN na tomto zariadení — skúste o "
                                                 f"{PIN_LOCK_MINUTES} minút")
        raise ApiError(429, "pin_locked", f"Priveľa chybných PIN — skúste o {PIN_LOCK_MINUTES} minút "
                                          "alebo požiadajte vedúceho o nový PIN")
    u = None
    if login_name is not None:
        with db.connect() as c:
            u = c.one(f"SELECT id, login, display_name, lang, pin_hash, is_active FROM {S}.app_user "
                      "WHERE login = %(l)s", {"l": login_name})
    ok = verify_pin(body.pin, u.pin_hash if u is not None else None)    # PBKDF2 aj bez loginu (rovnaký čas)
    if u is None or not u.is_active or not ok:
        log.warning("prihlásenie zamietnuté: login=%r zariadenie=%s", shown, who.device_id)  # %r: bez CR/LF (M22)
        raise ApiError(401, "bad_login", "Nesprávne meno alebo PIN")
    token = new_token()
    hours = request.app.state.session_hours
    with db.begin() as c:
        now, p = NOW[c.dialect], {"d": who.device_id}
        c.execute(f"UPDATE {S}.api_token SET revoked_at = {now} WHERE session_id IN "
                  f"(SELECT id FROM {S}.work_session WHERE device_id = %(d)s AND ended_at IS NULL)", p)
        c.execute(f"UPDATE {S}.work_session SET ended_at = {now} WHERE device_id = %(d)s AND ended_at IS NULL", p)
        c.execute(f"UPDATE {S}.device SET last_seen = {now} WHERE id = %(d)s", p)
        c.execute(f"UPDATE {S}.pin_throttle SET failures = 0, locked_until = NULL, window_until = NULL "
                  "WHERE subject = %(b)s AND (failures > 0 OR locked_until IS NOT NULL)",
                  {"b": _login_subject(c, login_name)})
        # zariadeniu sa vráti iba tento pokus, chyby pred ním ostanú (K13: vlastný PIN nemaže limit hádania)
        c.execute(f"UPDATE {S}.pin_throttle SET failures = failures - 1 "
                  "WHERE subject = %(a)s AND failures > 0 AND locked_until IS NULL",
                  {"a": _device_subject(who.device_id)})
        sid = insert(c, "work_session", dict(user_id=u.id, device_id=who.device_id))
        tid = insert(c, "api_token", dict(token_hash=token_hash(token), device_id=who.device_id, user_id=u.id,
                                          session_id=sid))
        idle = request.app.state.idle_minutes
        minutes = min(int(hours * 60), idle) if idle > 0 else int(hours * 60)     # M15: potom sa posúva po požiadavkách
        c.execute(f"UPDATE {S}.api_token SET expires_at = {EXPIRES[c.dialect]} WHERE id = %(id)s",
                  {"m": minutes, "id": tid})
        roles = sorted(c.column(f"SELECT role FROM {S}.user_role WHERE user_id = %(u)s", {"u": u.id}))
    return {"token": token, "session_id": sid, "expires_in_hours": hours, "idle_minutes": idle,   # U17: pre aplikáciu
            "user": {"id": u.id, "login": u.login, "display_name": u.display_name, "lang": u.lang}, "roles": roles}


@router.post("/logout", summary="Odhlásenie — ukončí reláciu a zneplatní jej token")
def logout(request: Request, who: Principal = Depends(principal)):
    if who.session_id is None:
        raise ApiError(403, "session_required", "Odhlásiť sa dá iba token relácie")
    with request.app.state.db.begin() as c:
        now, p = NOW[c.dialect], {"s": who.session_id}
        c.execute(f"UPDATE {S}.api_token SET revoked_at = {now} WHERE session_id = %(s)s AND revoked_at IS NULL", p)
        c.execute(f"UPDATE {S}.work_session SET ended_at = {now} WHERE id = %(s)s AND ended_at IS NULL", p)
    return {"session_id": who.session_id, "ended": True}


@router.get("/me", summary="Kto som a ktoré príkazy smiem volať")
def me(request: Request, who: Principal = Depends(principal)):
    from .commands import allowed_commands
    out = {"device_id": who.device_id, "user_id": who.user_id, "session_id": who.session_id,
           "erp_system_id": who.erp_system_id,
           "roles": sorted(who.roles), "commands": allowed_commands(who.roles) if who.user_id else [],
           "ui_events": bool(getattr(request.app.state, "ui_events", False))}   # aplikácia zapisuje svoje ovládanie
    if who.user_id is not None:
        with request.app.state.db.connect() as c:
            u = c.one(f"SELECT login, display_name, lang FROM {S}.app_user WHERE id = %(u)s", {"u": who.user_id})
        out["user"] = dict(u)
    return out


class LangRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    lang: str | None = Field(pattern=r"^[a-z]{2,3}$")      # ISO 639; null = jazyk zariadenia


@router.put("/me/lang", summary="Jazyk prihláseného človeka (aplikácia ho ukáže na každom zariadení)")
def set_my_lang(body: LangRequest, request: Request, who: Principal = Depends(principal)):
    if who.session_id is None:
        raise ApiError(403, "session_required", "Jazyk si nastaví iba prihlásený človek")
    with request.app.state.db.begin() as c:
        c.execute(f"UPDATE {S}.app_user SET lang = %(l)s WHERE id = %(u)s", {"l": body.lang, "u": who.user_id})
    return {"lang": body.lang}
