"""Plánovač v procese API: každých N sekúnd wave_tick pre každý sklad — opustené jazdy, vlny šablón v čase a
požiadavky na preplánovanie, ktoré sa po kroku nespracovali (M1). Beží vo vlastnom vlákne; chyba jedného skladu
ani jedného kola plánovač nezastaví. Viac procesov API naraz neprekáža (každá časť wave_tick má vlastnú transakciu
a zámky). Kroky zapisuje pod používateľom LOGIN bez PINu a bez rolí — prihlásiť sa ním nedá.
"""
import logging
import threading

from .core import S, Ctx, insert

log = logging.getLogger("stowmesh.scheduler")

LOGIN = "scheduler"


def scheduler_user(db, login=LOGIN):
    """Id používateľa plánovača; pri prvom spustení ho založí."""
    sql = f"SELECT id FROM {S}.app_user WHERE login = %(l)s"
    with db.connect() as c:
        uid = c.scalar(sql, {"l": login})
    if uid is None:
        try:
            with db.begin() as c:
                uid = insert(c, "app_user", dict(login=login, display_name="Plánovač"))
        except Exception:                       # iný proces API ho založil súčasne
            with db.connect() as c:
                uid = c.scalar(sql, {"l": login})
            if uid is None:
                raise
    return uid


def tick_all(db, ctx):
    """Jedno kolo: wave_tick pre každý sklad. Vráti {sklad: výsledok}; zlyhaný sklad sa zapíše do logu."""
    from .domain import run
    with db.connect() as c:
        whs = c.column(f"SELECT id FROM {S}.warehouse ORDER BY id")
    out = {}
    for wh in whs:
        try:
            out[wh] = res = run(db, ctx, "wave_tick", warehouse_id=wh)
            for e in res["errors"]:
                log.warning("sklad %s: %s %s: %s", wh, e["step"], e["id"], e["message"])
        except Exception:
            log.exception("plánovač: sklad %s", wh)
    return out


class Scheduler:
    def __init__(self, db, seconds=60, login=LOGIN):
        self.db, self.seconds, self.login = db, seconds, login
        self._stop = threading.Event()
        self._thread = None

    def start(self):
        self._thread = threading.Thread(target=self._loop, name="stowmesh-scheduler", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=30)

    def _loop(self):
        ctx = None
        while not self._stop.wait(self.seconds):
            try:
                ctx = ctx or Ctx(user_id=scheduler_user(self.db, self.login))
                tick_all(self.db, ctx)
            except Exception:                   # databáza nedostupná: skúsi v ďalšom kole
                log.exception("plánovač")
