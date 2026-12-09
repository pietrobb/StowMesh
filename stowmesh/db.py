"""Priamy prístup k databáze — bez ORM a bez generovania SQL.

Čo je napísané v kóde, to ide do databázy. Oba ovládače (psycopg2, pymssql) používajú rovnaký zápis
parametrov %(meno)s, takže ten istý text príkazu funguje na PostgreSQL aj SQL Serveri; kde sa databázy
líšia (zámok, vrátenie id, čas), sú obe verzie napísané v kóde vedľa seba. Na SQL Serveri sa príkaz s parametrami
obalí do sp_executesql (skutočné parametre namiesto hodnôt vložených do textu — jeden plán pre všetky hodnoty).

STOWMESH_SQL_LOG=1 vypíše každý príkaz aj s parametrami na stderr (logger „stowmesh.sql“).

Spojenia sa neotvárajú pre každú transakciu nanovo: Database drží zásobník otvorených spojení (pool), connect()
a begin() si spojenie požičajú a na konci ho vrátia čisté (bez rozrobenej transakcie).
"""
import datetime
import logging
import os
import re
import sys
import threading
import time
import uuid
from contextlib import contextmanager
from decimal import Decimal

import psycopg2
import psycopg2.extensions
import psycopg2.extras
import pymssql
from pymssql import _mssql

PG, MS = "postgresql", "mssql"

log = logging.getLogger("stowmesh.sql")
if os.environ.get("STOWMESH_SQL_LOG"):
    _h = logging.StreamHandler(sys.stderr)
    _h.setFormatter(logging.Formatter("%(asctime)s %(message)s"))
    log.addHandler(_h)
    log.setLevel(logging.INFO)

psycopg2.extras.register_uuid()


class DatabaseError(Exception):
    """Chyba z databázy; pôvodná výnimka ovládača je v .orig (pgcode / číslo chyby SQL Servera)."""

    def __init__(self, orig):
        super().__init__(str(orig))
        self.orig = orig


class IntegrityError(DatabaseError):
    """Databáza odmietla zápis: cudzí kľúč, unikátnosť alebo CHECK."""


class Overloaded(Exception):
    """Všetky spojenia zásobníka boli obsadené dlhšie, ako dovoľuje pool_timeout."""


_INTEGRITY = (psycopg2.IntegrityError, pymssql.IntegrityError)
_DRIVER_ERRORS = (psycopg2.Error, pymssql.Error)


def is_retryable(err):
    """Z14 (N16): deadlock, chyba serializácie a porušenie unikátnosti (súbežné založenie riadku) —
    celá transakcia sa zopakuje v novej transakcii (PostgreSQL po chybe zruší celú transakciu, SQL Server iba príkaz)."""
    o = getattr(err, "orig", None)
    code = getattr(o, "pgcode", None)
    if code is not None:
        return code in ("40P01", "40001", "23505")
    args = getattr(o, "args", ())
    return bool(args) and args[0] in (1205, 3960, 2601, 2627)    # 3960 = konflikt pri SNAPSHOT (ako PG 40001)


def _codes(err):
    o = getattr(err, "orig", None)
    args = getattr(o, "args", ())
    return getattr(o, "pgcode", None), (args[0] if args and isinstance(args[0], int) else None)


def is_unique_violation(err):
    pg, ms = _codes(err)
    return pg == "23505" or ms in (2601, 2627)


# SQL Server: CHECK/cudzí kľúč, NULL, príliš dlhý text, pretečenie a prevod čísla či dátumu
_MS_DATA = (547, 515, 2628, 8152, 8115, 220, 232, 8114, 245, 241, 242, 517)


def is_data_error(err):
    """Trvalá chyba údajov (porušené obmedzenie, zlý typ, príliš dlhá hodnota) — opakovanie nepomôže.
    Porušenie unikátnosti sem nepatrí: môže byť súbeh (is_retryable)."""
    pg, ms = _codes(err)
    if pg is not None:
        return pg[:2] in ("22", "23") and pg != "23505"
    return ms in _MS_DATA


_PLACEHOLDER = re.compile(r"%\((\w+)\)s|%%")
MS_MAX_PARAMS = 2000


def _ms_type(v):
    """Typ parametra pre sp_executesql; None = hodnota ide do textu ako doteraz (NULL, bajty)."""
    if isinstance(v, bool):
        return "BIT"
    if isinstance(v, int):
        return "BIGINT"
    if isinstance(v, Decimal):
        return "DECIMAL(28,6)"
    if isinstance(v, float):
        return "FLOAT"
    if isinstance(v, str):
        return "NVARCHAR(4000)" if len(v) <= 4000 else "NVARCHAR(MAX)"
    if isinstance(v, datetime.datetime):
        return "DATETIMEOFFSET"
    if isinstance(v, datetime.date):
        return "DATE"
    if isinstance(v, uuid.UUID):
        return "UNIQUEIDENTIFIER"
    return None


def _ms_parameterized(sql, params):
    """pymssql vkladá hodnoty parametrov priamo do textu príkazu, takže SQL Server dostáva zakaždým iný text,
    kompiluje nový plán a plnú pamäť plánov. Príkaz sa preto pošle cez sp_executesql so skutočnými parametrami:
    text a plán sú pre všetky hodnoty rovnaké a pevné hodnoty v texte (qty > 0) ostanú pevné, takže čiastočné
    indexy fungujú (na rozdiel od PARAMETERIZATION FORCED). Hodnoty sa uvádzajú tak, ako by ich uviedol pymssql."""
    decl, args = {}, {}

    def sub(m):
        name = m.group(1)
        if name is None:
            return "%"
        v = params[name]
        t = _ms_type(v)
        if t is None:
            return _quote(v)
        if name not in decl:
            decl[name] = t
            args[name] = _quote(v)
        return "@" + name

    inner = _PLACEHOLDER.sub(sub, sql)
    if not decl:
        return inner, None
    if len(decl) > MS_MAX_PARAMS:
        # U17: SQL Server berie najviac 2 100 parametrov (dlhý zoznam IN) — hodnoty idú do textu ako pri pymssql
        return _PLACEHOLDER.sub(lambda m: "%" if m.group(1) is None else _quote(params[m.group(1)]), sql), None
    text = ("EXEC sp_executesql N'" + inner.replace("'", "''") + "', N'"
            + ", ".join(f"@{n} {t}" for n, t in decl.items()) + "', "
            + ", ".join(f"@{n} = {a}" for n, a in args.items()))
    return text, None


def _quote(v):
    # čas vlastným textom: pymssql pri UTC a bez tzinfo odreže mikrosekundy (aj posun) a z tzname() iného tzinfo
    # (napr. z pydantic) urobí zlý posun; parameter je DATETIMEOFFSET, čas bez tzinfo = UTC ako doteraz
    if isinstance(v, datetime.datetime):
        return "'" + v.isoformat(sep=" ") + "'"
    return _mssql.quote_simple_value(v).decode()


class Row(dict):
    """Riadok výsledku: r["qty"] aj r.qty."""

    __slots__ = ()

    def __getattr__(self, name):
        try:
            return self[name]
        except KeyError:
            raise AttributeError(name) from None


class Conn:
    """Jedno spojenie. execute/all/one/scalar posielajú text príkazu bez zmeny (SQL Server: v sp_executesql)."""

    def __init__(self, raw, dialect):
        self.raw = raw
        self.dialect = dialect
        self.discarded = False

    def discard(self):
        """Na konci bloku spojenie zatvoriť, nevracať do zásobníka — volá ten, kto zmenil nastavenie relácie
        (napr. EXECUTE AS), ktoré by inak zostalo ďalšiemu používateľovi spojenia."""
        self.discarded = True

    def _run(self, sql, params, fetch):
        """Vykoná príkaz a prečíta výsledok. Chyby ovládača sa prekladajú aj pri čítaní výsledku — SQL Server
        ohlási deadlock (1205) často až vo fetchall, a bez prekladu by ho run() neopakoval."""
        if log.isEnabledFor(logging.INFO):
            log.info("[%s] %s | %r", self.dialect, " ".join(sql.split()), params)
        cur = self.raw.cursor()
        try:
            if self.dialect == MS and isinstance(params, dict) and params:
                sql, params = _ms_parameterized(sql, params)
            if params is None:
                # pymssql berie params=None ako jeden parameter s hodnotou NULL: '%d' v texte by prepísal na NULL
                cur.execute(sql)
            else:
                cur.execute(sql, params)
            return fetch(cur)
        except _INTEGRITY as e:
            raise IntegrityError(e) from e
        except _DRIVER_ERRORS as e:
            raise DatabaseError(e) from e
        finally:
            _close_quietly(cur)

    def execute(self, sql, params=None):
        """Príkaz bez výsledku; vráti počet zasiahnutých riadkov."""
        return self._run(sql, params, lambda cur: cur.rowcount)

    def executemany(self, sql, seq):
        for params in seq:
            self.execute(sql, params)

    def all(self, sql, params=None):
        def fetch(cur):
            names = [d[0] for d in cur.description]
            return [Row(zip(names, r)) for r in cur.fetchall()]
        return self._run(sql, params, fetch)

    def one(self, sql, params=None):
        rows = self.all(sql, params)
        return rows[0] if rows else None

    def scalar(self, sql, params=None):
        """Prvý stĺpec prvého riadku (prípadné ďalšie riadky sa dočítajú, aby spojenie ostalo čisté)."""
        def fetch(cur):
            rows = cur.fetchall()
            return rows[0][0] if rows else None
        return self._run(sql, params, fetch)

    def column(self, sql, params=None):
        return self._run(sql, params, lambda cur: [r[0] for r in cur.fetchall()])

    def script(self, text):
        """Viac príkazov naraz (inštalácia schémy). SQL Server: dávky oddelené riadkom GO."""
        if self.dialect == PG:
            self.execute(text)
            return
        batch = []
        for line in text.splitlines():
            if line.strip().upper() == "GO":
                if "".join(batch).strip():
                    self.execute("\n".join(batch))
                batch = []
            else:
                batch.append(line)
        if "".join(batch).strip():
            self.execute("\n".join(batch))

    def commit(self):
        try:
            self.raw.commit()
        except _INTEGRITY as e:
            raise IntegrityError(e) from e
        except _DRIVER_ERRORS as e:
            raise DatabaseError(e) from e

    def rollback(self):
        self.raw.rollback()


class Database:
    """Kam sa pripájať a zásobník otvorených spojení (pool) k tejto databáze.

    connect() a begin() si spojenie požičajú zo zásobníka a na konci ho vrátia čisté (rollback). Naraz je otvorených
    najviac pool_size spojení; keď sú všetky požičané, ďalšie čaká najviac pool_timeout sekúnd, potom Overloaded.
    Spojenie, ktoré sa po chybe nedá vrátiť späť (spadnuté spojenie), sa zahodí; spojenie nečinné dlhšie ako
    idle_check sekúnd sa pred požičaním overí príkazom SELECT 1. connect(autocommit=True) (správa databáz)
    otvorí samostatné spojenie mimo zásobníka.
    """

    def __init__(self, dialect, *, host, port, user, password, dbname, pool_size=20, pool_timeout=5.0,
                 idle_check=30.0):
        if dialect not in (PG, MS):
            raise ValueError(dialect)
        self.dialect = dialect
        self.params = dict(host=host, port=int(port), user=user, password=password, dbname=dbname)
        self.pool_size, self.pool_timeout, self.idle_check = pool_size, pool_timeout, idle_check
        self.opened = 0          # koľko spojení zásobník doteraz otvoril
        self._idle = []          # voľné spojenia: (spojenie, čas vrátenia)
        self._open = 0           # otvorené spojenia zásobníka (voľné aj požičané)
        self._cond = threading.Condition()
        self._closed = False

    def with_db(self, dbname):
        return Database(self.dialect, **{**self.params, "dbname": dbname}, pool_size=self.pool_size,
                        pool_timeout=self.pool_timeout, idle_check=self.idle_check)

    def raw_connect(self, autocommit=False):
        p = self.params
        if self.dialect == PG:
            raw = psycopg2.connect(host=p["host"], port=p["port"], user=p["user"], password=p["password"],
                                   dbname=p["dbname"])
            raw.autocommit = autocommit
            # JSON vráti ako text rovnako ako SQL Server (NVARCHAR) — dekóduje sa explicitne v programe
            psycopg2.extras.register_default_json(raw, loads=str)
            psycopg2.extras.register_default_jsonb(raw, loads=str)
            return raw
        return pymssql.connect(server=p["host"], port=str(p["port"]), user=p["user"], password=p["password"],
                               database=p["dbname"], autocommit=autocommit)

    def _take(self, deadline):
        """Voľné spojenie (spojenie, čas vrátenia), alebo (None, None) = miesto na nové spojenie je rezervované."""
        with self._cond:
            while True:
                if self._closed:
                    raise RuntimeError("Database.close(): zásobník spojení je zatvorený")
                if self._idle:
                    return self._idle.pop()
                if self._open < self.pool_size:
                    self._open += 1
                    self.opened += 1
                    return None, None
                left = deadline - time.monotonic()
                if left <= 0:
                    raise Overloaded(f"všetkých {self.pool_size} spojení je obsadených dlhšie ako "
                                     f"{self.pool_timeout} s (preťažené)")
                self._cond.wait(left)

    def _acquire(self):
        deadline = time.monotonic() + self.pool_timeout
        while True:
            raw, since = self._take(deadline)
            if raw is None:
                try:
                    return self.raw_connect()
                except BaseException:
                    self._release(None, broken=True)
                    raise
            if time.monotonic() - since < self.idle_check or self._alive(raw):
                return raw
            self._release(raw, broken=True)

    def _alive(self, raw):
        if log.isEnabledFor(logging.INFO):
            log.info("[%s] SELECT 1 | overenie nečinného spojenia", self.dialect)
        try:
            cur = raw.cursor()
            cur.execute("SELECT 1")
            cur.fetchall()
            cur.close()
            raw.rollback()
            return True
        except Exception:  # noqa: BLE001 — akákoľvek chyba = spojenie sa zahodí
            return False

    def _clean(self, raw):
        """Vráti späť rozrobenú transakciu; False = spojenie je pokazené."""
        try:
            raw.rollback()
        except Exception:  # noqa: BLE001
            return False
        return not (self.dialect == PG and raw.closed)

    def _release(self, raw, broken):
        with self._cond:
            if raw is not None and not broken and not self._closed:
                self._idle.append((raw, time.monotonic()))
                raw = None
            else:
                self._open -= 1
            self._cond.notify()
        if raw is not None:
            _close_quietly(raw)

    def close(self):
        """Zatvorí voľné spojenia; požičané sa zatvoria pri vrátení. Ďalšie požičanie skončí chybou."""
        with self._cond:
            self._closed = True
            idle, self._idle = self._idle, []
            self._open -= len(idle)
            self._cond.notify_all()
        for raw, _ in idle:
            _close_quietly(raw)

    @contextmanager
    def connect(self, autocommit=False):
        """Spojenie bez automatického potvrdenia — čo sa nepotvrdí cez commit(), na konci sa vráti späť."""
        if autocommit:
            raw = self.raw_connect(autocommit=True)
            try:
                yield Conn(raw, self.dialect)
            finally:
                raw.close()
            return
        raw = self._acquire()
        conn = Conn(raw, self.dialect)
        try:
            yield conn
        finally:
            self._release(raw, broken=conn.discarded or not self._clean(raw))

    @contextmanager
    def begin(self, snapshot=False):
        """Jedna transakcia: potvrdí sa na konci bloku, pri výnimke sa vráti späť.
        snapshot=True: všetky príkazy transakcie čítajú jeden stav databázy (PG REPEATABLE READ, SQL Server
        SNAPSHOT — databáza musí mať ALLOW_SNAPSHOT_ISOLATION ON). Na SQL Serveri je úroveň nastavenie relácie
        a pymssql už má otvorenú transakciu: nastaví sa, prázdna transakcia sa potvrdí (ďalšia začne v SNAPSHOT)
        a spojenie sa potom nevráti do zásobníka."""
        raw = self._acquire()
        conn = Conn(raw, self.dialect)
        try:
            if snapshot:
                if self.dialect == PG:
                    conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
                else:
                    conn.discard()
                    conn.execute("SET TRANSACTION ISOLATION LEVEL SNAPSHOT")
                    conn.commit()
            yield conn
            conn.commit()                       # chyba pri potvrdení (serializácia na PG) sa tiež dá zopakovať
        except BaseException:
            self._release(raw, broken=conn.discarded or not self._clean(raw))
            raise
        self._release(raw, broken=conn.discarded)


def _close_quietly(raw):
    try:
        raw.close()
    except Exception:  # noqa: BLE001 — zatvára sa aj spadnuté spojenie
        pass
