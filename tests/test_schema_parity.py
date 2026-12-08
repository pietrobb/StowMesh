"""Obe schémy sa píšu ručne (design/schema.pg.sql, design/schema.mssql.sql). Po inštalácii sa porovnajú katalógy:
tabuľky, pohľady, stĺpce (typ, dĺžka, NULL), obmedzenia podľa mena a druhu, indexy, prechody stavov, nemennosť.
Akýkoľvek rozdiel = zmena urobená len v jednom súbore."""
import pytest

from stowmesh.db import MS, PG
from stowmesh.ddl import install
from tests.dbs import fresh_db

SCHEMA = "stowmesh"


def _type(dialect, r):
    """Typ stĺpca do spoločného tvaru (PG a SQL Server ho pomenúvajú inak)."""
    t = r.data_type.lower()
    same = {"smallint": "int16", "integer": "int32", "int": "int32", "bigint": "int64", "date": "date",
            "boolean": "bool", "bit": "bool", "uuid": "uuid", "uniqueidentifier": "uuid",
            "timestamp with time zone": "timestamptz", "datetimeoffset": "timestamptz", "jsonb": "text_or_json"}
    if t in same:
        return same[t]
    if t in ("numeric", "decimal"):
        return f"numeric({r.numeric_precision},{r.numeric_scale})"
    if t in ("character", "char", "nchar"):
        return f"char({r.character_maximum_length})"
    if t in ("character varying", "nvarchar", "varchar", "text"):
        n = r.character_maximum_length
        if dialect == MS and t == "nvarchar" and n == -1:
            return "text_or_json"
        return "text_or_json" if n is None else f"varchar({n})"
    return t


def catalog(db):
    with db.connect() as c:
        p = {"s": SCHEMA}
        tables = {(r.table_name, r.table_type) for r in c.all(
            "SELECT table_name, table_type FROM information_schema.tables WHERE table_schema = %(s)s", p)}
        views = {t for t, kind in tables if kind == "VIEW"}
        cols = {}
        for r in c.all("SELECT table_name, column_name, data_type, character_maximum_length, numeric_precision, "
                       "numeric_scale, is_nullable FROM information_schema.columns WHERE table_schema = %(s)s", p):
            # pohľady: typ vypočítaného stĺpca si každá databáza odvodí inak — porovná sa len meno
            cols[(r.table_name, r.column_name)] = (
                "view" if r.table_name in views else (_type(db.dialect, r), r.is_nullable))
        # *_not_null: PG ukazuje NOT NULL ako CHECK; *_json: SQL Server nemá typ JSON, stráži ho CHECK ISJSON
        cons = {(r.table_name, r.constraint_name, r.constraint_type) for r in c.all(
            "SELECT table_name, constraint_name, constraint_type FROM information_schema.table_constraints "
            "WHERE table_schema = %(s)s", p) if not r.constraint_name.endswith(("_not_null", "_json"))}
        if db.dialect == PG:
            idx = c.all("SELECT tablename AS t, indexname AS i FROM pg_indexes WHERE schemaname = %(s)s", p)
            trig = c.column("SELECT DISTINCT event_object_table FROM information_schema.triggers "
                            "WHERE trigger_schema = %(s)s", p)
        else:
            idx = c.all("SELECT o.name AS t, i.name AS i FROM sys.indexes i JOIN sys.objects o ON o.object_id = "
                        "i.object_id WHERE SCHEMA_NAME(o.schema_id) = %(s)s AND i.name IS NOT NULL", p)
            trig = c.column("SELECT DISTINCT OBJECT_NAME(parent_id) FROM sys.triggers WHERE parent_class = 1")
        con_names = {n for _, n, _ in cons}
        indexes = {(r.t, r.i) for r in idx if r.i not in con_names}
        transitions = {(r.entity, r.from_status, r.to_status) for r in c.all(
            f"SELECT entity, from_status, to_status FROM {SCHEMA}.status_transition")}
    return dict(tables=tables, columns=cols, constraints=cons, indexes=indexes, immutable=set(trig),
                transitions=transitions)


@pytest.fixture(scope="module")
def catalogs():
    out = {}
    for d in (PG, MS):
        db = fresh_db(d, db="sm_parity")
        install(db)
        out[d] = catalog(db)
        db.close()
    return out


@pytest.mark.parametrize("part", ["tables", "columns", "constraints", "indexes", "immutable", "transitions"])
def test_same_schema(catalogs, part):
    pg, ms = catalogs[PG][part], catalogs[MS][part]
    if isinstance(pg, dict):
        diff = {k: (pg.get(k), ms.get(k)) for k in pg.keys() | ms.keys() if pg.get(k) != ms.get(k)}
    else:
        diff = {"only_pg": sorted(pg - ms), "only_mssql": sorted(ms - pg)} if pg != ms else {}
    assert not diff, diff
    assert pg, f"{part}: prázdny katalóg"
