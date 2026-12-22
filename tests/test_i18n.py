"""Messages of the server: English in the code, a translation per language (stowmesh/i18n.py, stowmesh/locale).

Static checks over the source: every message template has a Slovak and a Hungarian translation with the same
{fields}, no catalog entry is left over, templates are English, every error code the server raises has a text in
the app. Then the API:
the message is written in the user's language, else in the Accept-Language one, else in the server's default."""
import ast
import pathlib
import re
import string
import uuid
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from stowmesh.api import create_app
from stowmesh.api.auth import issue_token, register_device, set_pin
from stowmesh.i18n import Msg, accept_language, catalog, from_json, human_numbers, languages, localize, pick_language, \
    to_json, tr
from stowmesh.locale import hu, sk

ROOT = pathlib.Path(__file__).resolve().parent.parent
SRC = ROOT / "stowmesh"
SLOVAK = re.compile("[áäčďéíĺľňóôŕšťúýžÁÄČĎÉÍĹĽŇÓÔŔŠŤÚÝŽ]|\\b(?:je|nie|sa|na|alebo|iba|pre|ako|ani|pri|bez|aby|treba|"
                    "tento|tomto|toto|mieste|artikel|artikla|jazda|jazdy|riadok|sklad|skladu|kod|uz|este|ziadny)\\b",
                    re.I)
# helpers whose last argument names a row for "... does not exist": a Msg, so that it is translated
NAMED_ROW = {"one": 3, "lock": 3, "cart_run": 3}
# codes that the scanner app never meets (integration or web only)
NOT_IN_APP = {"too_large", "bad_printer", "no_printer", "sscc_exhausted",   # Z88: printing is from the office
              "no_carrier", "bad_carrier", "bad_tracking",                    # Z89: carriers, the office for now
              "place_required",                                               # Z92: new goods are processed by the office
              "not_picker"}                                                   # runs are handed over on the web


def _sources():
    return [p for p in SRC.rglob("*.py") if "locale" not in p.parts]


def _templates():
    """(file:line, code, template, formatted) of every DomainError / ApiError / Msg call with a literal template."""
    out = []
    for path in _sources():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            name = getattr(node.func, "id", None) or getattr(node.func, "attr", None)
            named = [node.args[NAMED_ROW[name]]] if name in NAMED_ROW and len(node.args) > NAMED_ROW[name] else []
            named += [k.value for k in node.keywords if k.arg == "what"]
            for arg in named:
                if isinstance(arg, ast.JoinedStr) or (isinstance(arg, ast.Constant) and isinstance(arg.value, str)
                                                      and not re.fullmatch("[a-z_]+", arg.value)):   # a parameter name
                    out.append((f"{path.relative_to(ROOT)}:{node.lineno}", None, "plain text, use Msg: "
                                + ast.unparse(arg), None))
            if name in NAMED_ROW:
                continue
            pos = {"DomainError": 1, "ApiError": 2, "Msg": 0, "_bad": 0}.get(name)
            if pos is None or len(node.args) <= pos:
                continue
            code = node.args[pos - 1].value if pos and isinstance(node.args[pos - 1], ast.Constant) else None
            formatted = any(k.arg not in ("signals", "replans", "data") for k in node.keywords)
            arg = node.args[pos]
            for t in (arg.body, arg.orelse) if isinstance(arg, ast.IfExp) else (arg,):
                where = f"{path.relative_to(ROOT)}:{node.lineno}"
                if isinstance(t, ast.Constant) and isinstance(t.value, str):
                    out.append((where, code, t.value, formatted))
                elif isinstance(t, ast.JoinedStr):         # cannot be translated: the text is built before
                    out.append((where, code, "f-string " + ast.unparse(t), None))
    return out


def _fields(template):
    return {f for _, f, _, _ in string.Formatter().parse(template) if f is not None}


def _page_texts():
    """{text: template} of every _("...") in the web templates."""
    from jinja2 import nodes
    from stowmesh.web import env
    out = {}
    for path in sorted((SRC / "web/templates").glob("*.html")):
        tree = env.parse(path.read_text(encoding="utf-8"))
        for call in tree.find_all(nodes.Call):
            if isinstance(call.node, nodes.Name) and call.node.name == "_" and call.args \
                    and isinstance(call.args[0], nodes.Const):
                out.setdefault(call.args[0].value, path.name)
    return out


def _string_constants():
    seen = set(_page_texts())
    for path in _sources():
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                seen.add(node.value)
    return seen


def test_catalog_keeps_the_fields_of_english():
    for cat in (sk, hu):
        bad = [(en, tr_) for en, tr_ in cat.MESSAGES.items() if _fields(en) != _fields(tr_) or not tr_.strip()]
        assert not bad


def test_every_template_has_a_slovak_translation():
    for cat in (sk, hu):
        missing = sorted({f"{where}: {t}" for where, _, t, f in _templates() if f is not None and t not in cat.MESSAGES})
        assert not missing, "\n".join(missing)


def test_templates_are_english():
    slovak = sorted(f"{where}: {t}" for where, _, t, f in _templates() if SLOVAK.search(t) or f is None)
    assert not slovak, "\n".join(slovak)


def test_web_pages_are_english_with_a_slovak_translation():
    texts = _page_texts()
    for cat in (sk, hu):
        missing = sorted(f"{where}: {t}" for t, where in texts.items() if t not in cat.MESSAGES)
        assert not missing, "\n".join(missing)
    diacritics = re.compile("[áäčďéíĺľňóôŕšťúýžÁÄČĎÉÍĹĽŇÓÔŔŠŤÚÝŽ]")
    slovak = [f"{p.name}:{i}" for p in (SRC / "web/templates").glob("*.html")
              for i, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1) if diacritics.search(line)]
    assert not slovak, "\n".join(slovak)


def test_no_unused_catalog_entries():
    used = _string_constants()
    for cat in (sk, hu):
        assert not sorted(en for en in cat.MESSAGES if en not in used)


def test_every_error_code_has_a_text_in_the_app():
    en = set(re.findall(r"'err\.([a-z_0-9]+)'", (ROOT / "app/lib/l10n/en.dart").read_text(encoding="utf-8")))
    codes = {code for _, code, _, _ in _templates() if code} - NOT_IN_APP
    assert not sorted(codes - en)


def test_rendering():
    m = Msg("Stock {id} does not have {qty} free", id=5, qty=Decimal("2.500"))
    assert (str(m), tr(m, "sk")) == ("Stock 5 does not have 2.5 free", "Zásoba 5 nemá voľných 2,5")
    nested = Msg("{what} does not exist", what=Msg("Location {id}", id=7))
    assert (str(nested), tr(nested, "sk")) == ("Location 7 does not exist", "Lokácia 7 neexistuje")
    assert tr(from_json(to_json(nested)), "sk") == "Lokácia 7 neexistuje"
    assert tr(Msg("No such template {x}", x=1), "sk") == "No such template 1"     # untranslated = English
    assert tr(Msg("Braces {} stay without fields"), "sk") == "Braces {} stay without fields"
    assert human_numbers("A.01.002 on 16.12.2025: 1.000 and 2.500", "en") == "A.01.002 on 16.12.2025: 1 and 2.5"
    assert catalog("xx") == {} and languages()[:2] == ["en", "sk"]
    res = localize({"status": "pending_replan", "message": str(nested), "message_i18n": to_json(nested)}, "sk")
    assert res == {"status": "pending_replan", "message": "Lokácia 7 neexistuje", "lang": "sk"}
    assert localize({"status": "done"}, "sk") == {"status": "done"}


def test_language_choice():
    assert accept_language("de-DE,de;q=0.9,sk;q=0.95,*;q=0.1,fr;q=0") == ["de-DE", "sk", "de"]
    assert pick_language("de-DE", "SK_sk", "en") == "sk"
    assert pick_language(None, "") is None


@pytest.fixture(scope="module")
def i18n_api(world):
    register_device(world.db, "RF-I18N", "scanner")
    set_pin(world.db, "jano", "123456")
    client = TestClient(create_app(world.db))
    device = issue_token(world.db, "RF-I18N")
    r = client.post("/v1/auth/login", json={"login": "jano", "pin": "123456"},
                    headers={"Authorization": f"Bearer {device}"})
    assert r.status_code == 200, r.text
    return client, r.json()["token"]


def test_api_writes_messages_in_the_callers_language(i18n_api, world):
    client, token = i18n_api
    auth = {"Authorization": f"Bearer {token}"}

    def lost(headers=None):
        r = client.post("/v1/commands/putaway", json={"step_id": str(uuid.uuid4()), "stock_id": 999999, "qty": 1,
                                                      "to_location_id": world.a1}, headers={**auth, **(headers or {})})
        assert r.status_code == 404
        return r.json()

    def set_lang(lang):
        assert client.put("/v1/auth/me/lang", json={"lang": lang}, headers=auth).status_code == 200

    assert client.get("/v1/nothing").json() == {"error": "not_found", "message": "Unknown path", "lang": "en"}
    assert client.get("/v1/nothing", headers={"Accept-Language": "sk-SK,en;q=0.5"}).json()["message"] == "Neznáma cesta"
    assert client.get("/v1/nothing", headers={"Accept-Language": "de"}).json()["lang"] == "en"   # no German catalog
    set_lang(None)
    en, sk_ = lost(), lost({"Accept-Language": "sk"})
    assert (en["lang"], sk_["lang"]) == ("en", "sk") and "does not exist" in en["message"]
    assert "neexistuje" in sk_["message"]
    set_lang("sk")                                       # the user's language wins (the old app sends no header)
    assert lost({"Accept-Language": "en"}) == sk_
    set_lang("fr")                                       # no French catalog: the header, then the server default
    assert lost({"Accept-Language": "sk"})["lang"] == "sk" and lost()["lang"] == "en"
    set_lang(None)
    sk_app = TestClient(create_app(world.db, lang="sk"))
    assert sk_app.get("/v1/nothing").json()["lang"] == "sk"
    # An APK from before localization: no header, user language never chosen, and an sk app shows the message as
    # it comes — a server configured for Slovak (the pilot, STOWMESH_LANG=sk) keeps answering in Slovak.
    r = sk_app.post("/v1/commands/putaway", json={"step_id": str(uuid.uuid4()), "stock_id": 999999, "qty": 1,
                                                  "to_location_id": world.a1}, headers=auth)
    assert r.status_code == 404 and r.json()["lang"] == "sk" and r.json()["message"] == sk_["message"]
    with pytest.raises(ValueError):
        create_app(world.db, lang="xx")
