"""Testovacie databázy v Dockeri (tools/test_dbs.cmd): PostgreSQL 17 a SQL Server 2022 s READ_COMMITTED_SNAPSHOT
a ALLOW_SNAPSHOT_ISOLATION."""
import os

from stowmesh.db import MS, PG, Database

DB = "stowmesh_test"
SERVERS = {
    PG: Database(PG, host=os.environ.get("STOWMESH_PG_HOST", "127.0.0.1"),
                 port=os.environ.get("STOWMESH_PG_PORT", 55432), user="postgres",
                 password=os.environ.get("STOWMESH_PG_PASSWORD", "stowmesh"), dbname="postgres"),
    MS: Database(MS, host=os.environ.get("STOWMESH_MSSQL_HOST", "127.0.0.1"),
                 port=os.environ.get("STOWMESH_MSSQL_PORT", 51433), user="sa",
                 password=os.environ.get("STOWMESH_MSSQL_PASSWORD", "Stowmesh_Test_2026"), dbname="master"),
}


def fresh_db(dialect, db=DB):
    """Zmaže a znova založí prázdnu databázu; vráti Database na ňu."""
    with SERVERS[dialect].connect(autocommit=True) as c:
        if dialect == PG:
            c.execute(f"DROP DATABASE IF EXISTS {db} WITH (FORCE)")
            c.execute(f"CREATE DATABASE {db}")
        else:
            c.execute(f"IF DB_ID('{db}') IS NOT NULL BEGIN "
                      f"ALTER DATABASE {db} SET SINGLE_USER WITH ROLLBACK IMMEDIATE; DROP DATABASE {db}; END")
            c.execute(f"CREATE DATABASE {db}")
            c.execute(f"ALTER DATABASE {db} SET READ_COMMITTED_SNAPSHOT ON")
            c.execute(f"ALTER DATABASE {db} SET ALLOW_SNAPSHOT_ISOLATION ON")
    return SERVERS[dialect].with_db(db)
