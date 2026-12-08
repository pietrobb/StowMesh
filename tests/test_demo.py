"""Demo sklad (tools/demo.py): naplnenie prejde cez doménu bez odchýlok, kódy na štítkoch sú platné."""
import pytest

from stowmesh.ddl import install
from stowmesh.invariants import check
from tests.conftest import DIALECTS
from tests.dbs import fresh_db
from tools import demo


def test_label_codes():
    assert demo.ean13("400638133393") == "4006381333931"
    assert demo.sscc(1) == "020000000000000015" and demo.check_digit(demo.sscc(1)[:-1]) == "5"
    assert len(demo.ean13_modules("4006381333931")) == 95
    assert len(demo.code128_modules("A-01-1")) == 11 * (1 + 6 + 1) + 13          # štart, 6 znakov, kontrola, stop
    assert len(demo.code128_modules(demo.sscc(1))) == 11 * (1 + 9 + 1) + 13      # 18 číslic = 9 párov v sade C


@pytest.mark.parametrize("dialect", DIALECTS)
def test_demo_seed(dialect):
    db = fresh_db(dialect, "sm_demo")
    try:
        install(db)
        info = demo.seed(db)
        with db.connect() as c:
            assert check(c) == {}
            assert c.scalar("SELECT COUNT(*) FROM stowmesh.outbound_order WHERE status = 'released'") == 3
            assert c.scalar("SELECT COUNT(*) FROM stowmesh.inbound_order WHERE status = 'expected' "
                            "AND kind = 'purchase'") == len(demo.RECEIPTS)
            assert c.scalar("SELECT COUNT(*) FROM stowmesh.inbound_order WHERE status = 'expected' "
                            "AND kind = 'customer_return'") == len(demo.RETURNS)
            assert c.scalar("SELECT COUNT(*) FROM stowmesh.return_reason") == len(demo.RETURN_REASONS)
            assert c.scalar("SELECT COUNT(*) FROM stowmesh.count_location") == len(demo.COUNT_AT)
        page = demo.labels_html(info, "http://pc:8080", "stowmesh://connect?server=x&token=y")
        assert all(code in page for code, _ in demo.LOCATIONS) and info["pallet_tag"] in page
        assert all(ean in page for ean in info["ean"].values())
    finally:
        db.close()
