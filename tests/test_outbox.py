"""Outbox pre ERP (stowmesh/outbox.py): prenájom, poradie v doklade, ack/nack/dead/requeue, súbeh dvoch adaptérov."""
import itertools
import threading

import pytest

from stowmesh import outbox
from stowmesh.core import DomainError, emit
from stowmesh.domain import _insert

S = "stowmesh"
_n = itertools.count(1)


@pytest.fixture
def erp(world):
    """Vlastný systém ERP pre každý test — testy sa navzájom neovplyvnia."""
    with world.db.begin() as c:
        owner = c.scalar(f"SELECT owner_id FROM {S}.erp_system WHERE id = %(e)s", {"e": world.erp})
        return _insert(c, "erp_system", dict(code=f"OB{next(_n)}", adapter="test", owner_id=owner))


def put(w, erp, *msgs):
    """msgs: (typ, agregát) — seq pridelí emit; vráti id v poradí."""
    with w.db.begin() as c:
        for mtype, agg in msgs:
            emit(c, erp, mtype, "outbound_order", agg, {"agg": agg})
        return c.column(f"SELECT id FROM {S}.outbox_message WHERE erp_system_id = %(e)s ORDER BY id", {"e": erp})


def ids(r):
    return [m["id"] for m in r["messages"]]


def tok(r):
    """id správy → lease_token z fetch."""
    return {m["id"]: m["lease_token"] for m in r["messages"]}


def test_order_within_document_and_ack(world, erp):
    w = world
    a1, a2, b1, c1 = put(w, erp, ("pick.confirmed", 1), ("shipment.confirmed", 1), ("pick.confirmed", 2),
                         ("pick.confirmed", 3))
    r = outbox.fetch(w.db, erp)
    assert ids(r) == [a1, b1, c1]                                      # a2 čaká na a1
    m0 = r["messages"][0]
    assert m0["payload"] == {"agg": 1} and m0["attempts"] == 1
    assert (m0["schema_version"], m0["idempotency_key"]) == (outbox.SCHEMA_VERSION, str(a1))
    assert ids(outbox.fetch(w.db, erp)) == []                          # prenajaté
    res = outbox.ack(w.db, erp, [{"id": a1, "lease_token": tok(r)[a1]}, {"id": 999999, "lease_token": "x"}])
    assert (res["acked"], res["unknown"]) == ([a1], [999999])
    assert outbox.ack(w.db, erp, [{"id": a1, "lease_token": tok(r)[a1]}])["already"] == [a1]
    assert ids(outbox.fetch(w.db, erp)) == [a2]
    assert ids(outbox.fetch(w.db, erp, types=["pick.confirmed"])) == []


def test_nack_retry_reject_requeue(world, erp):
    w = world
    b1, c1 = put(w, erp, ("pick.confirmed", 2), ("pick.confirmed", 3))
    t = tok(outbox.fetch(w.db, erp))
    r = outbox.nack(w.db, erp, b1, "ERP nebeží", lease_token=t[b1])
    assert r["status"] == "pending" and r["retry_in_s"] == 30
    assert outbox.nack(w.db, erp, c1, "Neznámy doklad", lease_token=t[c1], retry=False)["status"] == "rejected"
    assert ids(outbox.fetch(w.db, erp)) == []                          # b1 čaká na ďalší pokus, c1 odmietnutá
    with pytest.raises(DomainError) as e:
        outbox.nack(w.db, erp, c1, "znova", lease_token=t[c1])
    assert e.value.code == "bad_state"
    with pytest.raises(DomainError):
        outbox.nack(w.db, erp, b1, " ", lease_token=t[b1])
    assert outbox.requeue(w.db, erp, c1)["status"] == "pending"
    assert ids(outbox.fetch(w.db, erp)) == [c1]
    with pytest.raises(DomainError) as e:
        outbox.requeue(w.db, erp, c1)
    assert e.value.code == "bad_state"


def test_lease_expiry_and_dead(world, erp):
    w = world
    (m,) = put(w, erp, ("pick.confirmed", 7))
    assert ids(outbox.fetch(w.db, erp, lease=0)) == [m]
    again = outbox.fetch(w.db, erp, lease=0)                          # nepotvrdené -> príde znova
    assert ids(again) == [m] and again["messages"][0]["attempts"] == 2
    with w.db.begin() as c:
        c.execute(f"UPDATE {S}.outbox_message SET attempts = %(a)s WHERE id = %(id)s",
                  {"a": outbox.MAX_ATTEMPTS, "id": m})
    r = outbox.fetch(w.db, erp)
    assert ids(r) == [] and r["dead"] == [m]
    (later,) = put(w, erp, ("shipment.confirmed", 7))[1:]
    assert ids(outbox.fetch(w.db, erp)) == []                          # mŕtva správa blokuje ďalšie v doklade
    outbox.requeue(w.db, erp, m)
    r = outbox.fetch(w.db, erp)
    assert ids(r) == [m]
    assert outbox.ack(w.db, erp, r["messages"])["acked"] == [m]
    assert ids(outbox.fetch(w.db, erp)) == [later]


def test_K25_lease_token(world, erp):
    """Adaptér A si vyzdvihne správu, prenájom mu prepadne a správu vyzdvihne B. A ju už neodmietne ani
    nepotvrdí (lease_lost); B ju potvrdí. Starý token neplatí ani po potvrdení."""
    w = world
    (m,) = put(w, erp, ("pick.confirmed", 11))
    a = outbox.fetch(w.db, erp, lease=0)
    b = outbox.fetch(w.db, erp)
    assert ids(a) == ids(b) == [m] and tok(a)[m] != tok(b)[m]
    with pytest.raises(DomainError) as e:
        outbox.nack(w.db, erp, m, "ERP odmieta", lease_token=tok(a)[m], retry=False)
    assert e.value.code == "lease_lost"
    res = outbox.ack(w.db, erp, a["messages"])
    assert (res["acked"], res["lease_lost"]) == ([], [m])
    assert outbox.ack(w.db, erp, b["messages"])["acked"] == [m]
    with pytest.raises(DomainError) as e:
        outbox.nack(w.db, erp, m, "neskoro", lease_token=tok(b)[m])
    assert e.value.code == "bad_state"


def test_other_erp_is_isolated(world, erp):
    w = world
    (m,) = put(w, erp, ("pick.confirmed", 9))
    with w.db.begin() as c:
        owner = c.scalar(f"SELECT owner_id FROM {S}.erp_system WHERE id = %(e)s", {"e": erp})
        other = _insert(c, "erp_system", dict(code=f"OB{next(_n)}", adapter="test", owner_id=owner))
    assert ids(outbox.fetch(w.db, other)) == []
    t = tok(outbox.fetch(w.db, erp))[m]
    assert outbox.ack(w.db, other, [{"id": m, "lease_token": t}])["unknown"] == [m]
    with pytest.raises(DomainError) as e:
        outbox.nack(w.db, other, m, "x", lease_token=t)
    assert e.value.code == "not_found"


def test_two_adapters_never_get_the_same_message(world, erp):
    w = world
    all_ids = put(w, erp, *[("pick.confirmed", 100 + k) for k in range(40)])
    got, gate, errors = [[], []], threading.Barrier(2), []

    def adapter(k):
        gate.wait()
        try:
            while True:
                r = outbox.fetch(w.db, erp, limit=3)
                if not r["messages"]:
                    return
                got[k] += ids(r)
        except Exception as e:        # chyba vo vlákne by inak bola iba varovanie a test by prešiel
            errors.append(repr(e))

    threads = [threading.Thread(target=adapter, args=(k,)) for k in (0, 1)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    assert not set(got[0]) & set(got[1])
    assert sorted(got[0] + got[1]) == all_ids
