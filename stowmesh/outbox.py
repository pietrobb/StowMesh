"""Výdaj správ pre ERP (outbox, Z28, B9): adaptér si správy vyzdvihne, spracuje a potvrdí.

fetch() vydá najstaršie správy, ktorých čas prišiel, a prenajme ich na LEASE sekúnd (stav sent): ak adaptér
do vtedy nepotvrdí, správa príde znova (doručenie aspoň raz — ERP rozpozná opakovanie podľa idempotency_key).
Dva adaptéry naraz nedostanú tú istú správu (PG FOR UPDATE SKIP LOCKED, SQL Server UPDLOCK + READPAST).
Každá správa má obálku: schema_version a idempotency_key (id správy, pri časti príjmu receipt_part:<id>:<číslo
odoslania>). Každý fetch dá svojim správam nový lease_token; ack a nack ho musia poslať — adaptér, ktorému
prenájom prepadol a správu medzitým vydal iný fetch, ju už nepotvrdí ani neodmietne (K25).
Poradie v doklade: správa sa vydá, až keď sú staršie správy toho istého dokladu (seq) vybavené, takže
shipment.confirmed nepredbehne pick.confirmed; chyba jedného dokladu ostatné nezastaví (R4, R7).
ack = ERP správu spracovalo; nack s retry = skúsiť neskôr (rastúci odstup), po MAX_ATTEMPTS dead;
nack bez retry = ERP správu odmietlo (rejected). Odmietnutá aj mŕtva správa blokuje ďalšie správy dokladu (O2),
kým kancelária nerozhodne: requeue = poslať znova, resolve = vec vyriešená ručne v ERP (resolved, s poznámkou).
Časť príjmu (receipt.progress) rozhoduje príkaz časti: resend_receipt_part alebo ack_receipt_part (receipt.py).
"""
import json
import uuid

from .core import NOW, S, DomainError, in_list
from .db import PG

SCHEMA_VERSION = 1          # verzia obálky a obsahu správ (zvýši sa pri nezlučiteľnej zmene)
LEASE = 120                 # s — kým sa nepotvrdená správa vydá znova
MAX_ATTEMPTS = 10
BACKOFF_MAX = 3600          # s
LATER = {PG: "now() + make_interval(secs => %(sec)s)", "mssql": "DATEADD(second, %(sec)s, SYSDATETIMEOFFSET())"}
OPEN = "('pending', 'sent', 'dead', 'rejected')"          # blokujú ďalšie správy dokladu (O2, K5)


def _load(v):
    return json.loads(v) if isinstance(v, str) else v


def fetch(db, erp_system_id, *, limit=50, types=None, lease=LEASE):
    p = {"e": erp_system_id, "limit": int(limit)}
    only = f" AND m.message_type IN ({in_list('t', types, p)})" if types else ""
    with db.begin() as c:
        now = NOW[c.dialect]
        where = f"""m.erp_system_id = %(e)s AND m.status IN ('pending', 'sent') AND m.next_attempt_at <= {now}{only}
   AND NOT EXISTS (SELECT 1 FROM {S}.outbox_message x WHERE x.erp_system_id = m.erp_system_id
                     AND x.aggregate_kind = m.aggregate_kind AND x.aggregate_id = m.aggregate_id
                     AND x.seq < m.seq AND x.status IN {OPEN})"""
        if c.dialect == PG:
            due = c.all(f"SELECT m.id, m.attempts FROM {S}.outbox_message m WHERE {where} ORDER BY m.id "
                        "LIMIT %(limit)s FOR UPDATE OF m SKIP LOCKED", p)
        else:
            due = c.all(f"SELECT TOP (%(limit)s) m.id, m.attempts FROM {S}.outbox_message m "
                        f"WITH (UPDLOCK, ROWLOCK, READPAST) WHERE {where} ORDER BY m.id", p)
        dead = [r.id for r in due if r.attempts >= MAX_ATTEMPTS]
        give = [r.id for r in due if r.attempts < MAX_ATTEMPTS]
        # SQL Server: UPDATE môže prechádzať aj riadky druhého adaptéra a čakať na ich zámok — dva súbežné fetch
        # potom skončia deadlockom 1205; READPAST ich preskočí (vlastné zamknuté riadky nepreskočí)
        mine = "" if c.dialect == PG else " WITH (ROWLOCK, READPAST)"
        if dead:
            q = {}
            c.execute(f"UPDATE {S}.outbox_message{mine} SET status = 'dead', last_error = %(err)s "
                      f"WHERE id IN ({in_list('d', dead, q)})", {**q, "err": f"Nepotvrdené po {MAX_ATTEMPTS} pokusoch"})
        rows = []
        if give:
            q = {"sec": int(lease), "tok": uuid.uuid4().hex}
            ids = in_list("g", give, q)
            c.execute(f"UPDATE {S}.outbox_message{mine} SET status = 'sent', attempts = attempts + 1, lease_token = %(tok)s, "
                      f"handed_at = COALESCE(handed_at, {now}), next_attempt_at = {LATER[c.dialect]} WHERE id IN ({ids})", q)
            # U11: adaptér dostane iba správy s novým tokenom (riadok, ktorý UPDATE preskočil, nie)
            rows = c.all(f"SELECT id, message_type, aggregate_kind, aggregate_id, seq, payload, attempts, created_at, "
                         f"idempotency_key, lease_token FROM {S}.outbox_message WHERE id IN ({ids}) "
                         "AND lease_token = %(tok)s ORDER BY id", q)
    return {"messages": [{**r, "payload": _load(r.payload), "schema_version": SCHEMA_VERSION,
                          "idempotency_key": r.idempotency_key or str(r.id)} for r in rows],
            "dead": dead}


def _leases(leases):
    """[{id, lease_token}] (napr. správy z fetch) → {id: token}."""
    out = {}
    for m in leases:
        out[int(m["id"])] = str(m["lease_token"])
    return out


def ack(db, erp_system_id, leases):
    """leases = [{id, lease_token}] z fetch. Potvrdí iba správy, ktorých prenájom adaptér drží (lease_lost = nie)."""
    want = _leases(leases)
    ids = sorted(want)
    if not ids:
        return {"acked": [], "already": [], "unknown": [], "rejected": [], "lease_lost": []}
    p = {"e": erp_system_id}
    with db.begin() as c:
        rows = {r.id: r for r in c.all(f"SELECT id, status, lease_token FROM {S}.outbox_message "
                                       f"WHERE erp_system_id = %(e)s AND id IN ({in_list('i', ids, p)})", p)}
        live = [i for i in ids if i in rows and rows[i].status in ("pending", "sent", "dead")]
        # M17: stav aj token sa overia v samotnom UPDATE — súbežné odmietnutie (rejected) ani nový prenájom sa
        # potvrdením neprepíšu
        todo = [i for i in live if rows[i].lease_token == want[i] and c.execute(
            f"UPDATE {S}.outbox_message SET status = 'acked', last_error = NULL, lease_token = NULL "
            "WHERE id = %(i)s AND status IN ('pending', 'sent', 'dead') AND lease_token = %(t)s",
            {"i": i, "t": want[i]}) == 1]
    return {"acked": todo, "already": [i for i in ids if i in rows and rows[i].status == "acked"],
            "unknown": [i for i in ids if i not in rows],
            "rejected": [i for i in ids if i in rows and rows[i].status == "rejected"],
            "lease_lost": [i for i in live if i not in todo]}


def _row(c, erp_system_id, message_id):
    """Zamknutá správa; erp_system_id=None = ľubovoľný systém (kancelária)."""
    lock_hint = " WITH (UPDLOCK, ROWLOCK)" if c.dialect != PG else ""
    mine = "" if erp_system_id is None else " AND erp_system_id = %(e)s"
    r = c.one(f"SELECT id, message_type, status, attempts, lease_token FROM {S}.outbox_message{lock_hint} WHERE id = %(id)s"
              f"{mine}{' FOR UPDATE' if c.dialect == PG else ''}", {"id": int(message_id), "e": erp_system_id})
    if r is None:
        raise DomainError("not_found", f"Správa {message_id} pre tento systém ERP neexistuje")
    return r


def _check_lease(r, lease_token):
    if r.status != "sent":
        raise DomainError("bad_state", f"Správa {r.id} je {r.status}")
    if r.lease_token != str(lease_token):
        raise DomainError("lease_lost", f"Správu {r.id} medzitým vyzdvihol iný adaptér — prenájom prepadol")


def nack(db, erp_system_id, message_id, error, *, lease_token, retry=True, ctx=None):
    """lease_token z fetch: odmietnuť smie iba adaptér, ktorý správu drží (K25), inak lease_lost.
    Odmietnutie receipt.progress odmietne aj časť príjmu (ctx = kto, do histórie stavov)."""
    if not error or not str(error).strip():
        raise DomainError("reason_required", "Odmietnutie správy vyžaduje popis chyby")
    with db.begin() as c:
        if not retry and c.scalar(f"SELECT message_type FROM {S}.outbox_message WHERE id = %(id)s",
                                  {"id": int(message_id)}) == "receipt.progress":
            if ctx is None:
                raise DomainError("bad_state", "Odmietnutie časti príjmu potrebuje, kto ho zadal (ctx)")
            from .domain import _allowed
            from .receipt import nack_part_message
            c.allowed = _allowed(db, c)
            return nack_part_message(c, ctx, erp_system_id, message_id, error, lease_token, _check_lease)
        r = _row(c, erp_system_id, message_id)
        _check_lease(r, lease_token)
        p = {"id": r.id, "err": str(error)[:2000]}
        if not retry:
            status = "rejected"
            c.execute(f"UPDATE {S}.outbox_message SET status = 'rejected', last_error = %(err)s, lease_token = NULL "
                      "WHERE id = %(id)s", p)
        elif r.attempts >= MAX_ATTEMPTS:
            status = "dead"
            c.execute(f"UPDATE {S}.outbox_message SET status = 'dead', last_error = %(err)s, lease_token = NULL "
                      "WHERE id = %(id)s", p)
        else:
            status = "pending"
            p["sec"] = min(30 * 2 ** max(r.attempts - 1, 0), BACKOFF_MAX)
            c.execute(f"UPDATE {S}.outbox_message SET status = 'pending', last_error = %(err)s, lease_token = NULL, "
                      f"next_attempt_at = {LATER[c.dialect]} WHERE id = %(id)s", p)
    return {"id": r.id, "status": status, "retry_in_s": p.get("sec")}


def _undecided(r, what):
    if r.status not in ("dead", "rejected"):
        raise DomainError("bad_state", f"{what} iba dead alebo rejected (správa je {r.status})")
    if r.message_type == "receipt.progress" and (r.status == "rejected" or what != "Do fronty sa vracia"):
        raise DomainError("bad_state", "Odmietnutú časť príjmu rieši resend_receipt_part (poslať znova) alebo "
                                       "ack_receipt_part (zaúčtovaná v ERP ručne)")


def requeue(db, erp_system_id, message_id):
    """Vráti mŕtvu správu do fronty s novými pokusmi; handed_at ostáva — ERP ju mohlo zaúčtovať (návrh 10 §2)."""
    with db.begin() as c:
        r = _row(c, erp_system_id, message_id)
        _undecided(r, "Do fronty sa vracia")
        c.execute(f"UPDATE {S}.outbox_message SET status = 'pending', attempts = 0, lease_token = NULL, "
                  f"next_attempt_at = {NOW[c.dialect]} WHERE id = %(id)s", {"id": r.id})
    return {"id": r.id, "status": "pending"}


def resolve(db, message_id, note, *, user_id):
    """Kancelária vyriešila odmietnutú alebo mŕtvu správu ručne v ERP (O2): správa sa uzavrie ako resolved
    a uvoľní ďalšie správy dokladu. ERP ju už nedostane."""
    if not note or not str(note).strip():
        raise DomainError("reason_required", "Vyriešenie správy vyžaduje poznámku, čo sa v ERP urobilo")
    with db.begin() as c:
        r = _row(c, None, message_id)
        _undecided(r, "Vyriešiť ručne sa dá")
        c.execute(f"UPDATE {S}.outbox_message SET status = 'resolved', resolved_by = %(u)s, resolved_note = %(n)s, "
                  "lease_token = NULL WHERE id = %(id)s", {"id": r.id, "u": user_id, "n": str(note).strip()[:500]})
    return {"id": r.id, "status": "resolved"}
