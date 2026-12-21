"""Review v19 — reproductions for recognising a scanned code (GET /v1/scan = api/scan.classify) and adopting codes
printed outside Stowmesh (Z93, foreign_tag_pattern). Each test fails while the finding exists."""
import pytest

from stowmesh.api.scan import classify
from stowmesh.domain import DomainError, _insert

S = "stowmesh"
KOD = r"[0-9A-V][1-9A-C](0[1-9]|[12][0-9]|3[01])[0-9A-Q][0-9A-V]{3}"   # the workshop's old date-and-time codes


@pytest.fixture(scope="module")
def sw(world):
    w = world
    w.set("foreign_tag_pattern", KOD)
    w.do("import_tags", ctx=w.clerk_ctx, codes=["6C21K8B0"], source="dochadzka")
    w.received_stock("X100", 1, to=w.a1, tag_code="6C21K8B0")          # an old label in use on A-01
    return w


def _scan(w, code, context="place", wh="w"):
    with w.db.connect() as c:
        return classify(c, code, w.wh if wh == "w" else wh, context)


def test_V19_S_a_new_old_label_is_not_corrected_into_another_tag(sw):
    """The old system's codes differ in the last character (tenths of a second): 6C21K8BO is a new label stuck on goods,
    6C21K8B0 an old label already on A-01. A scan of the new one must not be read as the other tag (reads.py:206-215
    corrects O/0 and I/1 on every scan, also from the scanner)."""
    r = _scan(sw, "6C21K8BO")
    assert (r["kind"], r["code"]) != ("tag", "6C21K8B0"), f"scanned 6C21K8BO, the server says {r['kind']} {r['code']}"


def test_V19_S_a_mistyped_ean8_does_not_become_a_tag_for_good(sw):
    """21011239 is an EAN-8 with a wrong check digit and has the shape of the workshop pattern. A move into it as a new
    tag adopts it (core.adopt_foreign_tag, source scan) — permanently: nothing deletes it, and the ERP can then not give
    the code to an item."""
    w = sw
    sid = w.received_stock("X100", 1)["stock_id"]
    w.do("putaway", stock_id=sid, qty=1, to_location_id=w.a2, tag_code="21011239")
    with w.db.connect() as c:
        adopted = c.scalar(f"SELECT COUNT(*) FROM {S}.tag_import WHERE code = '21011239'")
    assert adopted == 0, "a code typed or misread once is a tag of the warehouse for good, without a question"


def test_V19_S_a_place_scan_without_warehouse_is_not_the_first_warehouse(sw):
    """The screens send no warehouse_id to /v1/scan (only receive_free.dart). With two warehouses on one server a place
    code that exists in both comes back as the place of the first warehouse (scan.py:53-54), and the pattern of every
    warehouse applies (foreign codes of warehouse B are tags in warehouse A)."""
    w = sw
    with w.db.begin() as c:
        wh2 = _insert(c, "warehouse", dict(code="WA", name="Sklad A"))
        z2 = _insert(c, "zone", dict(warehouse_id=wh2, code="A", name="A"))
        _insert(c, "location", dict(warehouse_id=wh2, zone_id=z2, code="A-01", kind="storage"))
    with_wh, without = _scan(w, "6C21K8D2", wh=wh2), _scan(w, "6C21K8D2", wh=None)
    assert with_wh["kind"] == "unknown"
    assert without["kind"] == with_wh["kind"], f"without a warehouse the code of warehouse A is {without['kind']}"
