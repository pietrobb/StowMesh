"""Zásobník spojení (pool) v stowmesh/db.py: opakované použitie, zahodenie spadnutého spojenia, čisté spojenie
po chybe, plný zásobník = čakanie a potom Overloaded."""
import threading
import time

import pymssql
import pytest

from stowmesh.db import MS, PG, Conn, Database, DatabaseError, Overloaded, is_retryable
from tests.dbs import SERVERS

S = "stowmesh"


@pytest.fixture
def pool(world):
    made = []

    def make(**kw):
        db = Database(world.db.dialect, **world.db.params, **kw)
        made.append(db)
        return db

    yield make
    for db in made:
        db.close()


def ident(c):
    """Identita spojenia (číslo relácie sa po zatvorení môže prideliť znova, preto aj čas / GUID spojenia)."""
    if c.dialect == PG:
        r = c.one("SELECT pid, backend_start AS uid FROM pg_stat_activity WHERE pid = pg_backend_pid()")
    else:
        r = c.one("SELECT session_id AS pid, connection_id AS uid FROM sys.dm_exec_connections "
                  "WHERE session_id = @@SPID")
    return r.pid, r.uid


def pid(db):
    with db.connect() as c:
        return ident(c)


def kill(dialect, p):
    with SERVERS[dialect].connect(autocommit=True) as c:
        if dialect == PG:
            c.scalar("SELECT pg_terminate_backend(%(p)s)", {"p": p[0]})
        else:
            c.execute(f"KILL {int(p[0])}")
    time.sleep(0.2)


def hold_codes(c, code):
    return c.scalar(f"SELECT COUNT(*) FROM {S}.hold_code WHERE code = %(c)s", {"c": code})


def test_commands_reuse_connections(world):
    before = world.db.opened
    for _ in range(30):
        world.do("print_tags", warehouse_id=world.wh, count=1)
    assert world.db.opened - before <= 2


def test_command_uses_one_connection(world, pool):
    """Príkaz si požičia iba jedno spojenie, aj prvý na novej Database (načítanie prechodov stavov). Inak pri plnom
    zásobníku všetky vlákna držia jedno spojenie a čakajú na druhé — zásobník sa zasekne (tools/stress.py)."""
    from stowmesh.domain import Ctx, run
    db = pool(pool_size=1, pool_timeout=0.5)
    out = run(db, Ctx(user_id=world.worker), "print_tags", warehouse_id=world.wh, count=1)
    assert len(out["codes"]) == 1
    assert db.opened == 1


def test_broken_connection_is_discarded(world, pool):
    db = pool(pool_size=2)
    first = pid(db)
    kill(world.dialect, first)
    with pytest.raises(DatabaseError):
        with db.connect() as c:
            c.scalar("SELECT 1")
    assert db._open == 0 and db._idle == []
    assert pid(db) != first
    assert db._open == 1


def test_idle_connection_is_checked_before_use(world, pool):
    db = pool(idle_check=0)
    first = pid(db)
    kill(world.dialect, first)
    assert pid(db) != first                   # bez chyby: SELECT 1 odhalil mŕtve spojenie, otvorilo sa nové
    assert db.opened == 2


@pytest.mark.parametrize("how", ["begin_exception", "begin_sql_error", "connect_without_commit"])
def test_connection_returns_clean(world, pool, how):
    db = pool(pool_size=1)
    first = pid(db)
    code = f"P{how[:6]}{how[-3:]}".upper()
    if how == "connect_without_commit":
        with db.connect() as c:
            c.execute(f"INSERT INTO {S}.hold_code (code, name) VALUES (%(c)s, 'x')", {"c": code})
    else:
        with pytest.raises((ZeroDivisionError, DatabaseError)):
            with db.begin() as c:
                c.execute(f"INSERT INTO {S}.hold_code (code, name) VALUES (%(c)s, 'x')", {"c": code})
                if how == "begin_exception":
                    1 / 0
                c.execute(f"SELECT no_such_column FROM {S}.hold_code")
    with db.connect() as c:                   # to isté spojenie, bez rozrobenej transakcie
        assert ident(c) == first
        assert hold_codes(c, code) == 0
    with db.begin() as c:                     # a dá sa ďalej normálne zapisovať
        c.execute(f"INSERT INTO {S}.hold_code (code, name) VALUES (%(c)s, 'x')", {"c": code})
    with world.db.connect() as c:
        assert hold_codes(c, code) == 1


def test_discarded_connection_is_not_reused(world, pool):
    db = pool()
    with db.connect() as c:
        first = ident(c)
        c.discard()
    assert db._open == 0
    assert pid(db) != first


def test_full_pool_waits_then_overloaded(world, pool):
    db = pool(pool_size=2, pool_timeout=0.3)
    with db.connect(), db.connect():
        t0 = time.monotonic()
        with pytest.raises(Overloaded):
            with db.connect():
                pass
        assert time.monotonic() - t0 >= 0.3
    assert db._open == 2 and len(db._idle) == 2


def test_full_pool_waits_for_returned_connection(world, pool):
    db = pool(pool_size=2, pool_timeout=5)
    started = threading.Event()

    def hold():
        with db.connect():
            started.set()
            time.sleep(0.5)

    t = threading.Thread(target=hold)
    with db.connect():
        t.start()
        started.wait()
        t0 = time.monotonic()
        with db.connect() as c:
            assert c.scalar("SELECT 1") == 1
        waited = time.monotonic() - t0
    t.join()
    assert 0.2 < waited < 5
    assert db.opened == 2


def test_closed_database_refuses(world, pool):
    db = pool()
    pid(db)
    db.close()
    assert db._open == 0
    with pytest.raises(RuntimeError):
        with db.connect():
            pass


def test_driver_error_while_fetching_or_committing_is_retryable():
    """SQL Server ohlási deadlock (1205) často až pri čítaní výsledku; chyba ovládača pri fetchall aj pri commit
    musí prísť ako DatabaseError, inak ju run() neopakuje (nález záťažového testu)."""
    deadlock = pymssql.OperationalError(1205, b"Transaction was deadlocked")

    class Cur:
        rowcount, description = 0, [("x",)]

        def execute(self, sql, params=None):
            pass

        def fetchall(self):
            raise deadlock

        def close(self):
            pass

    class Raw:
        def cursor(self):
            return Cur()

        def commit(self):
            raise deadlock

    c = Conn(Raw(), MS)
    for call in (lambda: c.all("SELECT 1"), lambda: c.scalar("SELECT 1"), lambda: c.column("SELECT 1"), c.commit):
        with pytest.raises(DatabaseError) as e:
            call()
        assert is_retryable(e.value)
