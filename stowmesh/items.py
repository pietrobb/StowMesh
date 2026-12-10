"""Kmeňové dáta artikla z ERP (inbox doc_kind 'item'): založenie alebo zmena artikla a jeho kódu v ERP."""
import re

from .core import MEASURE_MAX, NOW, S, DomainError, in_list, insert, lock, normalize_code, quantity

from .orders import remap_error_lines

COMMANDS = ("upsert_item", "add_item_barcodes")


def _measure(v, what):
    return None if v is None else quantity(v, zero=True, maximum=MEASURE_MAX, what=what)


def upsert_item(c, ctx, *, erp_system_id, erp_code, sku, name, uom="ks", weight_kg=None, volume_l=None,
                tag_tracked=False, is_active=True, barcodes=None, fragile=None):
    """Artikel podľa kódu v ERP (erp_item_ref); bez väzby sa hľadá podľa SKU vlastníka ERP, inak sa založí.
    Vlastník = vlastník systému ERP. barcodes = celý zoznam čiarových kódov (None = nemeniť).
    fragile = krehký tovar (poradie trasy „krehké nakoniec“, docs/behaviour.md 3.5; None = nemeniť)."""
    code, sku = normalize_code(erp_code), str(sku).strip()
    if not code or not sku or not str(name).strip():
        raise DomainError("item_required", "Artikel potrebuje kód v ERP, SKU a názov")
    owner = c.scalar(f"SELECT owner_id FROM {S}.erp_system WHERE id = %(e)s", {"e": erp_system_id})
    if owner is None:
        raise DomainError("not_found", f"Systém ERP {erp_system_id} neexistuje")
    vals = dict(sku=sku, name=str(name).strip(), uom=uom, tag_tracked=bool(tag_tracked), is_active=bool(is_active),
                weight_kg=_measure(weight_kg, "weight_kg"), volume_l=_measure(volume_l, "volume_l"))
    if fragile is not None:
        vals["fragile"] = bool(fragile)
    ref_sql = f"SELECT item_id FROM {S}.erp_item_ref WHERE erp_system_id = %(e)s AND erp_code = %(c)s"
    ref = c.column(ref_sql, {"e": erp_system_id, "c": code})
    if not ref:
        # M5: nová väzba pod zámkom systému ERP (ten istý berie map_item pri neznámom kóde) — doklad, ktorý kód
        # práve nenašiel, je potom už potvrdený a premapovanie ho uvidí
        lock(c, "erp_system", erp_system_id, "Systém ERP")
        ref = c.column(ref_sql, {"e": erp_system_id, "c": code})
    if len(ref) > 1:
        raise DomainError("bad_state", f"Kód {code} patrí {len(ref)} artiklom — oprava v kmeňových dátach")
    item_id = ref[0] if ref else c.scalar(f"SELECT id FROM {S}.item WHERE owner_id = %(o)s AND sku = %(s)s",
                                          {"o": owner, "s": sku})
    created = item_id is None
    if created:
        item_id = insert(c, "item", dict(owner_id=owner, **vals))
    else:
        lock(c, "item", item_id, "Artikel")
        clash = c.scalar(f"SELECT id FROM {S}.item WHERE owner_id = %(o)s AND sku = %(s)s AND id <> %(i)s",
                         {"o": owner, "s": sku, "i": item_id})
        if clash is not None:
            raise DomainError("duplicate_doc", f"SKU {sku} už má iný artikel ({clash})")
        p = {**vals, "i": item_id}
        c.execute(f"UPDATE {S}.item SET {', '.join(f'{k} = %({k})s' for k in vals)}, "
                  f"updated_at = {NOW[c.dialect]} WHERE id = %(i)s", p)
    if not ref:
        insert(c, "erp_item_ref", dict(erp_system_id=erp_system_id, owner_id=owner, erp_code=code, item_id=item_id),
               returning=False)
    remapped = remap_error_lines(c, ctx, erp_system_id, code)      # M5: vždy — je idempotentné
    skipped = set_barcodes(c, item_id, barcodes) if barcodes is not None else []
    return {"item_id": item_id, "created": created, **({"remapped": remapped} if remapped else {}),
            **({"skipped_barcodes": skipped} if skipped else {})}


def add_item_barcodes(c, ctx, *, erp_system_id, erp_code, barcodes):
    """Doplní čiarové kódy existujúcemu artiklu podľa kódu v ERP; ostatné kódy ostanú (ERP, ktorý posiela kódy
    samostatne bez celého artikla)."""
    code = normalize_code(erp_code)
    item_id = c.scalar(f"SELECT item_id FROM {S}.erp_item_ref WHERE erp_system_id = %(e)s AND erp_code = %(c)s",
                       {"e": erp_system_id, "c": code})
    if item_id is None:
        raise DomainError("not_found", f"Artikel s kódom {code} v sklade nie je — najprv kmeňové dáta artikla")
    given = sorted({_code_text(b) for b in barcodes or ()})
    wanted = [b for b in given if _barcode_ok(b)]
    if not wanted:
        raise DomainError("bad_payload", "Čiarový kód musí mať 4 až 64 tlačiteľných znakov a nesmie mať tvar nálepky")
    lock(c, "item", item_id, "Artikel")
    have = set(c.column(f"SELECT barcode FROM {S}.item_barcode WHERE item_id = %(i)s", {"i": item_id}))
    added = [b for b in wanted if b not in have]
    for b in added:
        insert(c, "item_barcode", dict(item_id=item_id, barcode=b), returning=False)
    skipped = [b for b in given if not _barcode_ok(b)]
    return {"item_id": item_id, "added": added, **({"skipped_barcodes": skipped} if skipped else {})}


_TAG_LIKE = re.compile(r"TG[0-9]{10}")            # tvar nálepky (item_barcode_ck2) — kód by sa s ňou plietol


def _code_text(b):
    """S4: None z Pythonu je prázdny (zlý) kód, nie text "None"."""
    return "" if b is None else str(b).strip()


def _barcode_ok(b):
    """Tie isté pravidlá ako CHECK item_barcode (Y5): 4 až 64 tlačiteľných znakov v BMP (SQL Server
    DATALENGTH = 2*LEN), nie tvar nálepky."""
    return (4 <= len(b) <= 64 and b.isprintable() and all(ord(ch) <= 0xFFFF for ch in b)
            and not _TAG_LIKE.fullmatch(b))


def set_barcodes(c, item_id, barcodes):
    """Celý zoznam čiarových kódov artikla (chýbajúce sa zmažú, nové pridajú). U10: neplatný kód (mimo 4 až 64
    tlačiteľných znakov) sa vynechá a vráti — artikel aj jeho doklady kvôli nemu nečakajú. Keď nie je platný ani
    jeden z poslaných kódov, kódy artikla ostanú bez zmeny (Y5). Vráti vynechané kódy."""
    if isinstance(barcodes, (str, bytes)) or not hasattr(barcodes, "__iter__"):
        raise DomainError("bad_payload", "Čiarové kódy sú zoznam")
    given = sorted({_code_text(b) for b in barcodes})    # Q5: prázdny text je zlý kód, nie „bez kódov“
    wanted = [b for b in given if _barcode_ok(b)]
    if given and not wanted:              # Y5: zoznam iba zo zlých kódov je chyba zdroja, nie „zmaž všetky“
        return given
    p = {"i": item_id}
    c.execute(f"DELETE FROM {S}.item_barcode WHERE item_id = %(i)s"
              + (f" AND barcode NOT IN ({in_list('b', wanted, p)})" if wanted else ""), p)
    have = set(c.column(f"SELECT barcode FROM {S}.item_barcode WHERE item_id = %(i)s", {"i": item_id}))
    for b in wanted:
        if b not in have:
            insert(c, "item_barcode", dict(item_id=item_id, barcode=b), returning=False)
    return [b for b in given if not _barcode_ok(b)]
