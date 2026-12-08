"""SQL Server: príkazy s parametrami idú cez sp_executesql — jeden plán pre všetky hodnoty, pevné hodnoty v texte
ostanú pevné (čiastočné indexy s qty > 0)."""
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from stowmesh.db import MS, _ms_parameterized


def test_text_and_declarations():
    sql, params = _ms_parameterized(
        "SELECT 1 WHERE 'a%%' LIKE %(p)s AND x = %(i)s AND y = %(i)s AND z > 0 AND q = %(q)s AND n = %(n)s",
        {"p": "it's", "i": 5, "q": Decimal("1.5"), "n": None})
    assert params is None
    assert sql == ("EXEC sp_executesql N'SELECT 1 WHERE ''a%'' LIKE @p AND x = @i AND y = @i AND z > 0 "
                   "AND q = @q AND n = NULL', N'@p NVARCHAR(4000), @i BIGINT, @q DECIMAL(28,6)', "
                   "@p = N'it''s', @i = 5, @q = 1.5")


def test_only_untyped_values_stay_in_text():
    assert _ms_parameterized("SELECT %(n)s, '100%%'", {"n": None}) == ("SELECT NULL, '100%'", None)


@pytest.mark.parametrize("text", ["%d1", "%s1 a %d2", "100%", "a%%b"])
def test_percent_in_values_stays_intact(world, text):
    """Hodnota s %s/%d sa nesmie zmeniť (pymssql pri params=None vkladal NULL namiesto %d)."""
    with world.db.connect() as c:
        assert c.scalar("SELECT %(t)s", {"t": text}) == text
        assert c.scalar("SELECT CASE WHEN %(t)s LIKE %(p)s THEN 1 ELSE 0 END",
                        {"t": text, "p": "%" + text[-1] + "%"}) == 1


@pytest.mark.parametrize("tz", [timezone.utc, timezone(timedelta(hours=1)), None])
def test_datetime_keeps_microseconds(world, tz):
    """pymssql pri UTC (a bez tzinfo) odrezal mikrosekundy aj posun: čas z SYSDATETIMEOFFSET() poslaný späť ako
    parameter bol o zlomok milisekundy skôr než udalosť pred ním a dotaz „occurred_at <= now“ ju nenašiel."""
    v = datetime(2026, 1, 1, 12, 0, 0, 123456, tzinfo=tz)
    with world.db.connect() as c:
        got = c.scalar("SELECT %(v)s", {"v": v})
    assert (got if tz else got.replace(tzinfo=None)) == v


def test_one_plan_for_all_values(world):
    if world.dialect != MS:
        pytest.skip("iba SQL Server")
    mark = uuid.uuid4().hex
    sql = f"SELECT /* {mark} */ id FROM stowmesh.stock WHERE item_id = %(item)s AND qty > 0"
    with world.db.connect() as c:
        for item in (1, 2, 3, 4):
            c.all(sql, {"item": item})
        plans = c.column("SELECT cp.usecounts FROM sys.dm_exec_cached_plans cp "
                         "CROSS APPLY sys.dm_exec_sql_text(cp.plan_handle) t "
                         "WHERE t.text LIKE %(m)s AND t.text NOT LIKE %(self)s",
                         {"m": f"%{mark}%", "self": "%dm_exec_cached_plans%"})
    assert plans == [4]
