"""Every error code the server can send has a text in the scanner app (app/lib/l10n/en.dart, key err.<code>).

The app shows the server's own message only to people working in the server language; everybody else gets the
translation of the code. A new code without a text would show a general "refused (code)" message, so it fails here.
The Flutter tests then make every other language carry the same keys as English.
"""
import pathlib
import re

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
EN = ROOT / "app" / "lib" / "l10n" / "en.dart"

LITERAL = re.compile(r'(?<!class )(?:DomainError|ApiError)\(\s*(?:\d+\s*,\s*)?"([a-z_]+)"')
ANY_CALL = re.compile(r'(?<!class )(?:DomainError|ApiError)\(')
BODY = re.compile(r'_body\(\s*"([a-z_]+)"')
# codes built at run time: returns.py raises f"{table}_required" for these tables
BUILT = {"returns.py": {"warehouse_required", "erp_system_required"}}


def server_codes():
    codes, built_in = set(), set()
    for p in (ROOT / "stowmesh").rglob("*.py"):
        s = p.read_text(encoding="utf-8")
        codes |= set(LITERAL.findall(s)) | set(BODY.findall(s))
        if len(ANY_CALL.findall(s)) > len(LITERAL.findall(s)):
            built_in.add(p.name)
    return codes, built_in


@pytest.mark.skipif(not EN.exists(), reason="app/ is not in this checkout")
def test_every_server_error_code_has_an_app_text():
    codes, built_in = server_codes()
    assert built_in == set(BUILT), f"error codes built at run time in {sorted(built_in)} — list them in BUILT"
    for extra in BUILT.values():
        codes |= extra
    keys = set(re.findall(r"'err\.([a-z_0-9]+)'", EN.read_text(encoding="utf-8")))
    assert len(codes) > 90                      # the scan itself still works
    missing = sorted(codes - keys)
    assert not missing, f"add err.<code> to app/lib/l10n/*.dart for: {missing}"
