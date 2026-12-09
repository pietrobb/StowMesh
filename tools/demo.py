"""Demo sklad na skúšanie aplikácie app/ (čítačka alebo mobil s fotoaparátom) bez ostrých dát.

    .venv\\Scripts\\python tools\\demo.py setup          # databáza stowmesh_demo + štítky build/demo/labels.html
    .venv\\Scripts\\python tools\\demo.py serve          # API na 0.0.0.0:8080 + štítky a APK na http://<PC>:8080/demo

setup založí nanovo malý sklad v lokálnom kontajneri (tests/dbs.py, predvolene PostgreSQL): 12 lokácií, 12 artiklov
s EAN, zásobu, 3 výdajky na vychystanie, 2 príjemky, tovar na rampe na zaskladnenie, inventúru dvoch miest a nálepky.
Používateľ demo, PIN 123456. Štítky (QR pripojenia, lokácie, tovar, balíky, nálepky) sa dajú vytlačiť alebo skenovať
priamo z obrazovky. QR pripojenia obsahuje token zariadenia — súbor je iba v build/ (mimo gitu).
Demo beží na http bez TLS, preto APK pre demo treba zostaviť s povoleným http: STOWMESH_HTTP_HOSTS=* (app/README.md).
"""
import argparse
import html
import os
import socket
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from stowmesh.db import MS, PG  # noqa: E402
from stowmesh.domain import Ctx, _insert, run  # noqa: E402

DB_NAME = "stowmesh_demo"
OUT = ROOT / "build" / "demo"
APK_DIR = ROOT / "app" / "build" / "app" / "outputs" / "flutter-apk"
LOGIN, PIN, DEVICE = "demo", "123456", "DEMO-01"

# (kód, druh)
LOCATIONS = [("PRIJEM", "receiving"), ("A-01-1", "storage"), ("A-01-2", "storage"), ("A-01-3", "storage"),
             ("A-02-1", "storage"), ("A-02-2", "storage"), ("A-02-3", "storage"), ("B-01-1", "storage"),
             ("B-01-2", "storage"), ("C-01-1", "storage"), ("C-01-2", "storage"), ("KARANTENA", "quarantine")]
# (sku, názov, prvých 12 číslic EAN — 20… je rozsah pre vnútorné kódy, nikdy nekoliduje so skutočným tovarom)
ITEMS = [("OF-100", "Olejový filter OF-100", "200000100001"),
         ("VF-310", "Vzduchový filter VF-310", "200000100002"),
         ("ZS-K6", "Zapaľovacia sviečka K6", "200000100003"),
         ("BD-220", "Brzdové doštičky predné", "200000100004"),
         ("ZH7-55", "Žiarovka H7 12V 55W", "200000100005"),
         ("ST-550", "Stierač 550 mm", "200000100006"),
         ("PO-10", "Poistka 10 A (bal. 10 ks)", "200000100007"),
         ("KR-13", "Klinový remeň 13x1000", "200000100008"),
         ("SK-M8", "Skrutka M8x20 (bal. 50 ks)", "200000100009"),
         ("MA-M8", "Matica M8 (bal. 100 ks)", "200000100010"),
         ("AK-60", "Autobatéria 60 Ah", "200000100011"),
         ("OL-5W30", "Motorový olej 5W-30 4 l", "200000100012")]
# počiatočná zásoba: (lokácia, sku, ks); polica A-01-1 má tri artikle — na skúšku „celá polica jednou fotkou“
STOCK = [("A-01-1", "OF-100", 12), ("A-01-1", "VF-310", 6), ("A-01-1", "ZS-K6", 20), ("A-01-2", "BD-220", 8),
         ("A-01-3", "ZH7-55", 30), ("A-02-1", "ST-550", 10), ("A-02-2", "PO-10", 15), ("A-02-3", "KR-13", 5),
         ("C-01-1", "SK-M8", 7), ("C-01-2", "MA-M8", 3)]
TAGGED = ("B-01-1", "BD-220", 4)                      # paleta s nálepkou na regáli B
ORDERS = [("OBJ-1001", [("OF-100", 2), ("ZH7-55", 4)]),
          ("OBJ-1002", [("BD-220", 2), ("ST-550", 1), ("PO-10", 1)]),
          ("OBJ-1003", [("ZS-K6", 4), ("KR-13", 1), ("VF-310", 1)])]
RECEIPTS = [("PRI-2001", [("AK-60", 2), ("OL-5W30", 6)]),
            ("PRI-2002", [("ST-550", 10), ("ZH7-55", 20)])]
ON_DOCK = ("OF-100", 6)                               # prijaté a potvrdené, čaká na zaskladnenie
COUNT_AT = ["C-01-1", "C-01-2"]
RETURN_REASONS = [("ZLY_DIEL", "Nesprávny diel"), ("NEPOTREBNY", "Zákazník nepotrebuje"),
                  ("PREPRAVA", "Poškodené pri preprave"), ("NEFUNKCNY", "Nefunkčný (reklamácia)")]
RETURNS = [("DV-3001", [("OF-100", 1), ("ZS-K6", 2)])]   # vratka ohlásená z ERP
PARCELS, SPARE_TAGS = 8, 4


def check_digit(body):
    """Kontrolná číslica GS1 (EAN-13, SSCC): váhy 3 a 1 sprava."""
    s = sum(int(d) * (3 if i % 2 == 0 else 1) for i, d in enumerate(reversed(body)))
    return str((10 - s % 10) % 10)


def ean13(body12):
    return body12 + check_digit(body12)


def sscc(serial):
    body = f"0200000{serial:010d}"
    return body + check_digit(body)


# ------------------------------------------------------------------ čiarové kódy (SVG)

_L = ["0001101", "0011001", "0010011", "0111101", "0100011", "0110001", "0101111", "0111011", "0110111", "0001011"]
_G = ["0100111", "0110011", "0011011", "0100001", "0011101", "0111001", "0000101", "0010001", "0001001", "0010111"]
_R = ["1110010", "1100110", "1101100", "1000010", "1011100", "1001110", "1010000", "1000100", "1001000", "1110100"]
_PARITY = ["LLLLLL", "LLGLGG", "LLGGLG", "LLGGGL", "LGLLGG", "LGGLLG", "LGGGLL", "LGLGLG", "LGLGGL", "LGGLGL"]

_C128 = ("212222 222122 222221 121223 121322 131222 122213 122312 132212 221213 221312 231212 112232 122132 122231 "
         "113222 123122 123221 223211 221132 221231 213212 223112 312131 311222 321122 321221 312212 322112 322211 "
         "212123 212321 232121 111323 131123 131321 112313 132113 132311 211313 231113 231311 112133 112331 132131 "
         "113123 113321 133121 313121 211331 231131 213113 213311 213131 311123 311321 331121 312113 312311 332111 "
         "314111 221411 431111 111224 111422 121124 121421 141122 141221 112214 112412 122114 122411 142112 142211 "
         "241211 221114 413111 241112 134111 111242 121142 121241 114212 124112 124211 411212 421112 421211 212141 "
         "214121 412121 111143 111341 131141 114113 114311 411113 411311 113141 114131 311141 411131 211412 211214 "
         "211232 2331112").split()


def ean13_modules(code):
    first, left, right = int(code[0]), code[1:7], code[7:]
    bits = "101" + "".join((_L if p == "L" else _G)[int(d)] for p, d in zip(_PARITY[first], left))
    return bits + "01010" + "".join(_R[int(d)] for d in right) + "101"


def code128_modules(text):
    """Code 128: číslice v páre (sada C), inak sada B."""
    if len(text) % 2 == 0 and text.isdigit():
        vals = [105] + [int(text[i:i + 2]) for i in range(0, len(text), 2)]
    else:
        vals = [104] + [ord(ch) - 32 for ch in text]
        if any(not 0 <= v <= 94 for v in vals[1:]):
            raise ValueError(f"Code 128 B nepozná znak v {text!r}")
    vals.append((vals[0] + sum(i * v for i, v in enumerate(vals[1:], 1))) % 103)
    bits = ""
    for v in vals + [106]:
        for k, w in enumerate(_C128[v]):
            bits += ("1" if k % 2 == 0 else "0") * int(w)
    return bits


def bars_svg(bits, module_mm, height_mm, quiet=10):
    bits = "0" * quiet + bits + "0" * quiet
    rects, i = [], 0
    while i < len(bits):
        if bits[i] == "1":
            j = i
            while j < len(bits) and bits[j] == "1":
                j += 1
            rects.append(f'<rect x="{i}" y="0" width="{j - i}" height="1"/>')
            i = j
        else:
            i += 1
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{len(bits) * module_mm:.2f}mm" height="{height_mm}mm" '
            f'viewBox="0 0 {len(bits)} 1" preserveAspectRatio="none" shape-rendering="crispEdges">'
            f'<rect width="{len(bits)}" height="1" fill="#fff"/>{"".join(rects)}</svg>')


def qr_img(data, size_mm=45):
    import segno
    uri = segno.make(data, error="m").svg_data_uri(scale=4, border=2)
    return f'<img src="{uri}" style="width:{size_mm}mm;height:{size_mm}mm" alt="QR">'


# ------------------------------------------------------------------ demo sklad

def lan_ip():
    """Adresa PC v miestnej sieti (bez odosielania dát — UDP socket iba zvolí rozhranie)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


def seed(db):
    """Naplní prázdnu databázu (po install) demo skladom; vráti, čo treba na štítky."""
    with db.begin() as c:
        wh = _insert(c, "warehouse", dict(code="DEMO", name="Demo sklad"))
        zone = _insert(c, "zone", dict(warehouse_id=wh, code="A", name="Regály"))
        loc = {code: _insert(c, "location", dict(warehouse_id=wh, zone_id=zone, code=code, kind=kind))
               for code, kind in LOCATIONS}
        owner = _insert(c, "owner", dict(code="DEMO", name="Demo Parts"))
        erp = _insert(c, "erp_system", dict(code="DEMO", adapter="demo", owner_id=owner))
        item, ean = {}, {}
        for sku, name, body in ITEMS:
            item[sku] = _insert(c, "item", dict(owner_id=owner, sku=sku, name=name))
            ean[sku] = ean13(body)
            _insert(c, "item_barcode", dict(item_id=item[sku], barcode=ean[sku]), returning=False)
            _insert(c, "erp_item_ref", dict(erp_system_id=erp, owner_id=owner, erp_code=sku, item_id=item[sku]),
                    returning=False)
        user = _insert(c, "app_user", dict(login=LOGIN, display_name="Demo skladník", lang="sk"))
        boss = _insert(c, "app_user", dict(login="demo-setup", display_name="Príprava dema", lang="sk"))
        for role in ("picker", "receiver", "counter", "packer", "supervisor"):
            _insert(c, "user_role", dict(user_id=user, role=role), returning=False)
        for role in ("supervisor", "office"):
            _insert(c, "user_role", dict(user_id=boss, role=role), returning=False)
    ctx = Ctx(user_id=boss)

    def do(command, **kw):
        return run(db, ctx, command, **kw)

    def inbound(doc, lines, kind="purchase"):
        return do("create_inbound_order", warehouse_id=wh, erp_system_id=erp, erp_doc_id=doc, erp_doc_no=doc,
                  lines=[(str(n), sku, q) for n, (sku, q) in enumerate(lines, 1)], kind=kind)

    def confirm(order_id):
        """ERP potvrdí prijaté a príjemka sa uzavrie (v zozname príjmu ostanú iba demo príjemky)."""
        do("ack_receipt_part", part_id=do("close_receipt_part", order_id=order_id)["part_id"])
        do("close_receipt", order_id=order_id)

    # počiatočný stav: príjem na rampu, potvrdenie ERP, zaskladnenie na miesta; paleta s nálepkou na B-01-1
    tags = do("print_tags", warehouse_id=wh, count=1 + SPARE_TAGS)["codes"]
    pallet_tag, spare_tags = tags[0], tags[1:]
    first = inbound("PRI-0001", [(sku, q) for _, sku, q in STOCK] + [(TAGGED[1], TAGGED[2])])
    received = [do("receive", inbound_line_id=ln["line_id"], qty=q, location_id=loc["PRIJEM"])["stock_id"]
                for ln, (_, _, q) in zip(first["lines"], STOCK)]
    do("receive", inbound_line_id=first["lines"][-1]["line_id"], qty=TAGGED[2], location_id=loc["PRIJEM"],
       tag_code=pallet_tag)
    confirm(first["order_id"])
    for stock_id, (code, _, q) in zip(received, STOCK):
        do("putaway", stock_id=stock_id, qty=q, to_location_id=loc[code])
    do("tag_move", tag_code=pallet_tag, to_location_id=loc[TAGGED[0]])

    for doc, lines in ORDERS:
        o = do("create_outbound_order", warehouse_id=wh, erp_system_id=erp, erp_doc_id=doc, erp_doc_no=doc,
               lines=[(str(n), sku, q) for n, (sku, q) in enumerate(lines, 1)])
        do("allocate", order_id=o["order_id"])
        do("release", order_id=o["order_id"])

    dock = inbound("PRI-0002", [ON_DOCK])                  # po rezerváciách, aby výdajky nebrali z rampy
    do("receive", inbound_line_id=dock["lines"][0]["line_id"], qty=ON_DOCK[1], location_id=loc["PRIJEM"])
    confirm(dock["order_id"])

    for doc, lines in RECEIPTS:
        inbound(doc, lines)
    for code, name in RETURN_REASONS:
        do("upsert_return_reason", code=code, name=name)
    for doc, lines in RETURNS:
        inbound(doc, lines, kind="customer_return")
    do("create_count", warehouse_id=wh, location_ids=[loc[code] for code in COUNT_AT])
    return dict(ean=ean, pallet_tag=pallet_tag, spare_tags=spare_tags)


# ------------------------------------------------------------------ štítky

CSS = """
body { font-family: Arial, sans-serif; margin: 10mm; color: #000; }
h1 { font-size: 20pt; margin: 0 0 4mm; } h2 { font-size: 14pt; margin: 8mm 0 3mm; break-after: avoid; }
p, li { font-size: 10pt; } .grid { display: flex; flex-wrap: wrap; gap: 4mm; }
.box { border: 1px dashed #888; padding: 3mm; break-inside: avoid; display: flex; flex-direction: column; gap: 2mm; }
.shelf { border: 2px solid #000; padding: 3mm; break-inside: avoid; margin-bottom: 4mm; display: flex; gap: 4mm;
         align-items: flex-start; } .big { font-size: 18pt; font-weight: bold; } .small { font-size: 8pt; color: #444; }
.code { font-family: monospace; font-size: 10pt; letter-spacing: 1px; } .note { font-size: 9pt; color: #333; }
@media print { body { margin: 6mm; } .noprint { display: none; } }
"""


def item_label(sku, name, ean, qty=None):
    q = f' <span class="small">— v systéme {qty} ks</span>' if qty is not None else ""
    return (f'<div class="box"><div><b>{html.escape(name)}</b>{q}</div><div class="small">{html.escape(sku)}</div>'
            f'{bars_svg(ean13_modules(ean), 0.33, 15)}<div class="code">{ean}</div></div>')


def place_label(code, title=None):
    t = f'<div class="small">{html.escape(title)}</div>' if title else ""
    return (f'<div class="box">{t}<div class="big">{html.escape(code)}</div>'
            f'{bars_svg(code128_modules(code), 0.4, 14)}</div>')


def labels_html(info, server, connect):
    names = {sku: name for sku, name, _ in ITEMS}
    ean = info["ean"]
    out = [f"<!doctype html><html lang='sk'><meta charset='utf-8'><title>Stowmesh — demo štítky</title>"
           f"<style>{CSS}</style><body>",
           "<h1>Stowmesh — demo sklad</h1>",
           "<h2>1. Inštalácia a pripojenie</h2><div class='grid'>"]
    out.append(f"<div class='box'><b>Aplikácia (APK)</b>{qr_img(server + '/demo/app.apk', 40)}"
               f"<div class='small'>{html.escape(server)}/demo/app.apk</div></div>")
    out.append(f"<div class='box'><b>Pripojenie k serveru</b>{qr_img(connect, 40)}"
               f"<div class='small'>v aplikácii: Skenovať fotoaparátom</div></div>")
    out.append(f"<div class='box'><b>Prihlásenie</b><div>Meno: <span class='big'>{LOGIN}</span></div>"
               f"<div>PIN: <span class='big'>{PIN}</span></div><div class='note'>Server: {html.escape(server)}</div>"
               "</div></div>")
    out.append("<h2>2. Čo sa dá skúsiť</h2><ul>"
               f"<li><b>Vychystávanie:</b> {', '.join(d for d, _ in ORDERS)} — najprv štítok balíka (časť 5), potom "
               "miesto, tovar a počet. Iný tovar ako treba aplikácia odmietne.</li>"
               f"<li><b>Zaskladnenie:</b> na mieste PRIJEM čaká {ON_DOCK[1]} ks {names[ON_DOCK[0]]} — naskenuj "
               "PRIJEM alebo tovar, potom cieľové miesto (napr. B-01-2, je prázdne).</li>"
               f"<li><b>Príjem:</b> {', '.join(d for d, _ in RECEIPTS)} — miesto PRIJEM, tovar, počet; "
               "na paletu nálepka TG z časti 6.</li>"
               f"<li><b>Inventúra:</b> miesta {', '.join(COUNT_AT)} — naslepo, stav nevidíš.</li>"
               f"<li><b>Vratky:</b> {', '.join(d for d, _ in RETURNS)} z ERP alebo „Nová vratka“ bez dokladu — "
               "tovar, počet, stav a dôvod; predajný na PRIJEM, poškodený iba na KARANTENA.</li>"
               "<li><b>Celá polica jednou fotkou:</b> miesto A-01-1, potom fotoaparátom „Celá polica“ na tri štítky "
               "pod ním; schovaj jeden (chýba) alebo pridaj iný tovar (navyše).</li></ul>")
    out.append("<h2>3. Miesta a tovar na nich</h2>")
    by_place = {}
    for code, sku, q in STOCK:
        by_place.setdefault(code, []).append((sku, q))
    for code, kind in LOCATIONS:
        if kind == "receiving":
            continue
        title = {"B-01-1": "paleta s nálepkou", "B-01-2": "prázdne miesto",
                 "KARANTENA": "karanténa — poškodený tovar z vratiek"}.get(code)
        if code in COUNT_AT:
            title = "inventúra"
        out.append(f"<div class='shelf'>{place_label(code, title)}<div class='grid'>")
        for sku, q in by_place.get(code, []):
            out.append(item_label(sku, names[sku], ean[sku], q))
        if code == TAGGED[0]:
            out.append(place_label(info["pallet_tag"], f"nálepka palety: {names[TAGGED[1]]} {TAGGED[2]} ks"))
            out.append(item_label(TAGGED[1], names[TAGGED[1]], ean[TAGGED[1]]))
        out.append("</div></div>")
    out.append("<h2>4. Príjem</h2><div class='shelf'>" + place_label("PRIJEM", "príjmová rampa") +
               "<div class='grid'>")
    incoming = []
    for _, lines in RECEIPTS:
        incoming += [sku for sku, _ in lines if sku not in incoming]
    for sku in [ON_DOCK[0]] + incoming:
        out.append(item_label(sku, names[sku], ean[sku]))
    out.append("</div></div>")
    out.append("<h2>5. Štítky balíkov (SSCC)</h2><div class='grid'>")
    for n in range(1, PARCELS + 1):
        code = sscc(n)
        out.append(f"<div class='box'><b>Balík {n}</b>{bars_svg(code128_modules(code), 0.33, 14)}"
                   f"<div class='code'>{code}</div></div>")
    out.append("</div><h2>6. Voľné nálepky palety</h2><div class='grid'>")
    out += [place_label(t, "nálepka") for t in info["spare_tags"]]
    out.append("</div></body></html>")
    return "\n".join(out)


# ------------------------------------------------------------------ príkazy

def cmd_setup(a):
    from stowmesh.api.auth import connect_link, issue_token, register_device, set_pin
    from stowmesh.ddl import install
    from stowmesh.invariants import check
    from tests.dbs import fresh_db

    server = a.server or f"http://{lan_ip()}:{a.port}"
    db = fresh_db(a.dialect, DB_NAME)
    try:
        install(db)
        info = seed(db)
        set_pin(db, LOGIN, PIN)
        register_device(db, DEVICE, "scanner")
        connect = connect_link(server, issue_token(db, DEVICE))
        with db.connect() as c:
            bad = check(c)
        if bad:
            raise SystemExit(f"kontrolór invariantov: {bad}")
    finally:
        db.close()
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "labels.html").write_text(labels_html(info, server, connect), encoding="utf-8")
    (OUT / "dialect").write_text(a.dialect, encoding="utf-8")
    print(f"databáza {DB_NAME} ({a.dialect}) hotová; štítky: {OUT / 'labels.html'}")
    print(f"server pre aplikáciu: {server}  (spusti: python tools/demo.py serve --port {a.port})")


def cmd_serve(a):
    import uvicorn
    from fastapi.responses import FileResponse, HTMLResponse

    from stowmesh.api import create_app
    from tests.dbs import SERVERS

    labels = OUT / "labels.html"
    if not labels.exists():
        raise SystemExit("najprv: python tools/demo.py setup")
    dialect = (OUT / "dialect").read_text(encoding="utf-8").strip()
    db = SERVERS[dialect].with_db(DB_NAME)
    app = create_app(db, docs=True, tick_seconds=60)

    @app.get("/demo", include_in_schema=False)
    def demo_labels():
        return HTMLResponse(labels.read_text(encoding="utf-8"))

    @app.get("/demo/app.apk", include_in_schema=False)
    def demo_apk():
        for name in ("app-release.apk", "app-debug.apk"):
            if (APK_DIR / name).exists():
                return FileResponse(APK_DIR / name, media_type="application/vnd.android.package-archive",
                                    filename="stowmesh.apk")
        return HTMLResponse("APK nie je zostavené (cd app && STOWMESH_HTTP_HOSTS=* flutter build apk)", status_code=404)

    print(f"štítky: http://{lan_ip()}:{a.port}/demo", flush=True)
    try:
        uvicorn.run(app, host=a.host, port=a.port)
    finally:
        db.close()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("setup")
    s.add_argument("--dialect", choices=(PG, MS), default=PG)
    s.add_argument("--server", help="adresa servera pre QR pripojenia (predvolene IP tohto PC v miestnej sieti)")
    s.add_argument("--port", type=int, default=8080)
    v = sub.add_parser("serve")
    v.add_argument("--host", default="0.0.0.0")
    v.add_argument("--port", type=int, default=8080)
    a = ap.parse_args()
    sys.stdout.reconfigure(errors="replace")
    {"setup": cmd_setup, "serve": cmd_serve}[a.cmd](a)


if __name__ == "__main__":
    main()
