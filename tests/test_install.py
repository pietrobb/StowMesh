"""Inštalácia: SQL Server bez READ_COMMITTED_SNAPSHOT sa odmietne (bez neho čítanie blokuje zápis — D2)."""
import pytest

from stowmesh.db import MS
from stowmesh.ddl import install
from tests.dbs import SERVERS, fresh_db


def test_mssql_requires_rcsi():
    db = fresh_db(MS, db="sm_no_rcsi")
    with SERVERS[MS].connect(autocommit=True) as c:
        c.execute("ALTER DATABASE sm_no_rcsi SET READ_COMMITTED_SNAPSHOT OFF WITH ROLLBACK IMMEDIATE")
    with pytest.raises(RuntimeError, match="READ_COMMITTED_SNAPSHOT"):
        install(db)
    db.close()


def test_mssql_requires_snapshot_isolation():
    db = fresh_db(MS, db="sm_no_snap")
    with SERVERS[MS].connect(autocommit=True) as c:
        c.execute("ALTER DATABASE sm_no_snap SET ALLOW_SNAPSHOT_ISOLATION OFF")
    with pytest.raises(RuntimeError, match="ALLOW_SNAPSHOT_ISOLATION"):
        install(db)
    db.close()
