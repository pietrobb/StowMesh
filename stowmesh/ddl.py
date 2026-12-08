"""Inštalácia schémy: spustí design/schema.pg.sql alebo design/schema.mssql.sql tak, ako sú napísané.

Oba súbory sú zdroj pravdy a píšu sa ručne; že sa nerozišli, stráži tests/test_schema_parity.py.
"""
from pathlib import Path

from .db import MS, PG

DESIGN = Path(__file__).resolve().parent.parent / "design"
FILES = {PG: DESIGN / "schema.pg.sql", MS: DESIGN / "schema.mssql.sql"}


def require_rcsi(conn):
    """SQL Server bez READ_COMMITTED_SNAPSHOT = čítanie blokuje zápis (častá príčina deadlockov, D2);
    bez ALLOW_SNAPSHOT_ISOLATION nejde db.begin(snapshot=True) — čítanie z jedného stavu databázy (v4f, R2)."""
    r = conn.one("SELECT is_read_committed_snapshot_on AS rcsi, snapshot_isolation_state AS snap "
                 "FROM sys.databases WHERE name = DB_NAME()")
    if not r.rcsi:
        raise RuntimeError("SQL Server databáza musí mať READ_COMMITTED_SNAPSHOT ON "
                           "(ALTER DATABASE … SET READ_COMMITTED_SNAPSHOT ON)")
    if r.snap != 1:
        raise RuntimeError("SQL Server databáza musí mať ALLOW_SNAPSHOT_ISOLATION ON "
                           "(ALTER DATABASE … SET ALLOW_SNAPSHOT_ISOLATION ON)")


def install(db):
    """Vytvorí schému v prázdnej databáze (tabuľky, nemennosť, pohľady, práva, prechody stavov)."""
    with db.begin() as conn:
        if db.dialect == MS:
            require_rcsi(conn)
        conn.script(FILES[db.dialect].read_text(encoding="utf-8"))
