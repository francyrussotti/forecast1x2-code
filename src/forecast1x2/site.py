"""Sito statico per GitHub Pages, installabile su iPhone, con i dati cifrati da una password.

    python -m forecast1x2 sito          # costruisce site/ (serve SITE_PASSWORD o ~/.config/forecast1x2/site_password)

La pagina (site/index.html) è pubblica, ma i dati stanno in site/data.json cifrati con AES-GCM: la chiave si
ricava dalla password con PBKDF2-SHA256 e il browser li decifra solo dopo che l'utente l'ha scritta (WebCrypto).
Senza password il sito mostra solo la richiesta di password. I dati non vengono mai scritti in chiaro in site/.
"""
import base64
import hashlib
import json
import os
import struct
import zlib
from pathlib import Path

import numpy as np
import pandas as pd

from .data import LEAGUES, ROOT, DataError, SECOND_DIV, write_atomic

SITE = ROOT / "site"
PASSWORD_ENV = "SITE_PASSWORD"
PASSWORD_FILE = Path.home() / ".config" / "forecast1x2" / "site_password"
ITERATIONS = 250_000
LEAGUE_NAMES = {**{d: v[0] for d, v in LEAGUES.items()}, "I2": "Serie B", "E1": "Championship",
                "SP2": "La Liga 2", "D2": "2. Bundesliga", "F2": "Ligue 2"}
SHOWN_GROUPS = ["1X2", "Doppia chance", "Under/Over", "Goal/No goal", "Multigoal", "Combo 1X2 + U/O",
                "Combo DC + U/O", "Combo DC + GG/NG", "Combo DC + Multigoal", "Primo tempo", "Under/Over squadra"]
PW_BOOK = "planetwin365.it"   # the bookmaker the user plays on: the default version of the advice
CUSTOM_SLIPS = [(1, 1.5), (1, 2.0), (2, 1.5), (2, 2.0), (2, 3.0), (3, 2.5), (3, 3.0), (3, 5.0), (4, 5.0), (5, 8.0)]
DISCLAIMER = ("Le previsioni non sono consigli di scommessa: nessun modo di giocare ha guadagnato in modo affidabile "
              "nello storico. Il gioco può causare dipendenza.")
HISTORY = [["Singola: la più probabile di ogni partita", "60%", "−3,6%"], ["…con quota 1,01-1,30", "83%", "+0,1%"],
           ["Doppia delle più probabili", "37%", "−4,4%"], ["Tripla", "21%", "−10,0%"],
           ["Quadrupla", "13%", "−11,6%"], ["Cinquina", "8%", "−15,9%"],
           ["«Valore» su un solo bookmaker (oltre +5%)", "10%", "−49,5%"]]


# ------------------------------------------------------------------ helpers

def get_password():
    pw = os.environ.get(PASSWORD_ENV, "").strip()
    if not pw and PASSWORD_FILE.exists():
        lines = PASSWORD_FILE.read_text().strip().splitlines()
        pw = lines[0].strip() if lines else ""
    return pw or None


def _f(x, nd=4):
    """JSON-friendly float (None for NaN)."""
    return None if x is None or (isinstance(x, float) and np.isnan(x)) else round(float(x), nd)


def _read(path: Path, **kw):
    return pd.read_csv(path, **kw) if path.exists() else pd.DataFrame()


def encrypt(plaintext: bytes, password: str, salt: bytes = None, iv: bytes = None, iterations: int = ITERATIONS) -> dict:
    """AES-256-GCM with a PBKDF2-SHA256 key: the same scheme the page decrypts with WebCrypto."""
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    salt, iv = salt or os.urandom(16), iv or os.urandom(12)
    key = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, iterations, dklen=32)
    ct = AESGCM(key).encrypt(iv, plaintext, None)
    b64 = lambda b: base64.b64encode(b).decode()
    return {"v": 1, "kdf": "PBKDF2-SHA256", "iter": iterations, "salt": b64(salt), "iv": b64(iv), "ct": b64(ct)}


def decrypt(blob: dict, password: str) -> bytes:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    d = lambda k: base64.b64decode(blob[k])
    key = hashlib.pbkdf2_hmac("sha256", password.encode(), d("salt"), blob["iter"], dklen=32)
    return AESGCM(key).decrypt(d("iv"), d("ct"), None)


def png(size: int) -> bytes:
    """App icon: green field with a white ball (pure Python, no image library)."""
    rows = []
    c, r = (size - 1) / 2, size * 0.30
    for y in range(size):
        row = bytearray([0])
        for x in range(size):
            d = ((x - c) ** 2 + (y - c) ** 2) ** 0.5
            if d < r:
                inner = d < r * 0.35 or (abs(x - c) < size * 0.02) or (abs(y - c) < size * 0.02)
                row += bytes((20, 60, 40) if inner else (255, 255, 255))
            else:
                row += bytes((22, 128, 76))
        rows.append(bytes(row))
    chunk = lambda t, b: struct.pack(">I", len(b)) + t + b + struct.pack(">I", zlib.crc32(t + b) & 0xFFFFFFFF)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(b"".join(rows), 9)) + chunk(b"IEND", b""))


# --------------------------------------------------------------------- data

def _leg(r) -> dict:
    return {"code": r.league, "league": LEAGUE_NAMES.get(r.league, r.league), "kickoff": r.kickoff_utc, "home": r.home, "away": r.away,
            "group": r.group, "market": r.market, "odds": _f(r.odds, 3), "bookmaker": r.bookmaker,
            "prob": _f(r.prob)}


def _slip(m) -> dict:
    return {"legs": [_leg(r) for r in m["legs"].itertuples()], "odds": _f(m["odds"], 3), "prob": _f(m["prob"]),
            "value": _f(m["value"])}


BANDS = [(0.0, 0.6, "sotto il 60%"), (0.6, 0.7, "60-70%"), (0.7, 0.8, "70-80%"), (0.8, 1.01, "oltre l'80%")]


def reliability(picks: pd.DataFrame, slips: pd.DataFrame = None) -> dict:
    """«When we say X%, it happens Y%»: predicted vs actual win rate of the settled advice, in plain words.

    gap = average distance (points) between predicted and actual, weighted by bets; the verdict gets stronger
    as more matches are settled, because the sample size is part of it."""
    done = picks[picks.status.isin(["vinta", "persa"])] if len(picks) else picks
    if len(done) == 0:
        return {"n": 0}
    y = (done.status == "vinta").to_numpy(float)
    p = done.prob.to_numpy(float)
    bands = []
    for lo, hi, label in BANDS:
        m = (p >= lo) & (p < hi)
        if m.sum():
            n, k = int(m.sum()), y[m].mean()
            half = 1.96 * np.sqrt(max(k * (1 - k), 0.01) / n)   # 95% interval of the actual rate
            bands.append({"label": label, "n": n, "pred": _f(p[m].mean()), "actual": _f(k), "lo": _f(max(0, k - half)),
                          "hi": _f(min(1, k + half))})
    gap = sum(abs(b["pred"] - b["actual"]) * b["n"] for b in bands) / len(done)
    verdict = "ottima" if gap < 0.03 else "buona" if gap < 0.06 else "da verificare"
    n = len(done)
    strength = ("ancora poche partite" if n < 100 else "indicativa" if n < 500 else "solida" if n < 2000
                else "molto solida")
    col = "clv_power" if "clv_power" in done and done.clv_power.notna().any() else "clv"   # power method if available
    clv = done[col].dropna().to_numpy(float) if col in done else np.array([])
    out = {"n": n, "pred": _f(p.mean()), "actual": _f(y.mean()), "gap": _f(gap), "verdict": verdict,
           "strength": strength, "bands": bands, "clv": _f(clv.mean()) if len(clv) else None, "clv_n": int(len(clv)),
           "since": str(done.kickoff_utc.min())[:10]}
    if slips is not None and len(slips):
        s = slips[slips.status.isin(["vinta", "persa"])]
        if len(s):
            out["slips"] = {"n": int(len(s)), "pred": _f(s.prob.mean()), "actual": _f((s.status == "vinta").mean())}
    return out


def _summary(df: pd.DataFrame, by: str = None) -> list:
    from .tracking import summary
    if df.empty:
        return []
    s = summary(df, by)
    return [{"group": str(r.group), "bets": int(r.bets), "wins": int(r.wins), "roi": _f(r.roi), "roi_lo": _f(r.roi_lo),
             "roi_hi": _f(r.roi_hi), "clv": _f(r.clv), "clv_lo": _f(r.clv_lo), "clv_hi": _f(r.clv_hi)}
            for r in s.itertuples()]


def site_data(now: pd.Timestamp = None) -> dict:
    """Everything the page shows, as plain JSON (encrypted before writing)."""
    from . import advisor
    from .markets import FAIR_ODDS_OUT, fair_odds_for, load_params
    from .oddspapi import BOOKMAKERS, OUT as BOOKMAKER_ODDS, best_prices, value_table
    from .tips import load_register
    from .tracking import PICKS, SLIPS
    now = now if now is not None else pd.Timestamp.now(tz="UTC")
    outputs = ROOT / "outputs"
    meta = json.loads((outputs / "meta.json").read_text()) if (outputs / "meta.json").exists() else {}
    params = load_params()
    cal = _read(outputs / "markets_calibration.csv")
    err = {}
    if len(cal):
        t = cal[cal.period.str.startswith("verifica")]
        err = {(g, m): d for g, m, d in zip(t.group, t.market, t.diff_pp)}
    up, bk = _read(FAIR_ODDS_OUT), _read(BOOKMAKER_ODDS)
    if len(up):
        up = up[pd.to_datetime(up.kickoff_utc, utc=True) > now].sort_values("kickoff_utc")
    # two versions of every piece of advice: only Planetwin365 (the user's bookmaker) and the best of all
    key = lambda df: {(r.league, r.home, r.away): r for r in df.itertuples()} if len(df) else {}
    from .absences import load_starters
    starters = load_starters()
    late = advisor.late_absences(up, starters) if len(up) else {}
    V = {}
    for name, b_ in {"pw": bk[bk.bookmaker == PW_BOOK] if len(bk) else bk, "all": bk}.items():
        vt_ = value_table(up, b_, params, err, best=False) if len(up) and len(b_) else pd.DataFrame()
        vt_ = advisor.drop_matches(vt_, late)   # a starter out after the odds: the probability is stale
        V[name] = {"vt": vt_, "best": best_prices(b_) if len(b_) else b_,
                   "bp": key(advisor.best_picks(vt_)) if len(vt_) else {},
                   "cp": key(advisor.cheapest_picks(vt_)) if len(vt_) else {}}
    pick = lambda p: None if p is None else {"group": p.group, "market": p.market, "odds": _f(p.odds, 3),
                                              "bookmaker": p.bookmaker, "prob": _f(p.prob), "value": _f(p.value)}
    matches = []
    for i, r in enumerate(up.itertuples()):
        fo = fair_odds_for(pd.Series(r._asdict()), params)
        fo = fo[fo.group.isin(SHOWN_GROUPS)]
        prices = {}
        for name, v in V.items():
            b = v["best"]
            b = b[(b.league == r.league) & (b.home == r.home) & (b.away == r.away)] if len(b) else b
            prices[name] = {(g, m): (o, k) for g, m, o, k in zip(b.group, b.market, b.odds, b.bookmaker)} if len(b) else {}
        mk = []
        for f in fo.itertuples():
            o, k = prices["all"].get((f.group, f.market), (None, None))
            mk.append({"g": f.group, "m": f.market, "p": _f(f.prob), "fair": _f(f.fair_odds, 3),
                       "err": _f(err.get((f.group, f.market)), 2), "odds": _f(o, 3), "bk": k,
                       "pw": _f(prices["pw"].get((f.group, f.market), (None, None))[0], 3)})
        ex = advisor.exotic_suggestions(fair_odds_for(pd.Series(r._asdict()), params))
        k3 = (r.league, r.home, r.away)
        matches.append({"id": i, "league": LEAGUE_NAMES.get(r.league, r.league), "kickoff": r.kickoff_utc,
                        "home": r.home, "away": r.away, "xg": [_f(r.exp_home, 2), _f(r.exp_away, 2)],
                        "best": pick(V["all"]["bp"].get(k3)), "cheap": pick(V["all"]["cp"].get(k3)),
                        "best_pw": pick(V["pw"]["bp"].get(k3)), "cheap_pw": pick(V["pw"]["cp"].get(k3)),
                        "markets": mk,
                        "exotic": [{"g": e.group, "m": e.market, "p": _f(e.prob), "fair": _f(e.fair_odds, 3),
                                    "min": _f(e.fair_odds * (1 - advisor.MAX_COST), 2)} for e in ex.itertuples()]})

    variants = {}
    for name, v in V.items():
        presets, custom, systems = [], [], []
        if len(v["vt"]):
            for pname, (k, target) in advisor.PRESETS.items():
                alts = advisor.alternative_slips(v["vt"], k, target, advisor.PRESET_ALTERNATIVES)
                presets.append({"name": pname, "k": k, "slip": _slip(alts[0]) if alts else None,
                                "alts": [_slip(m) for m in alts[1:]]})
            for k, target in CUSTOM_SLIPS:
                for obj in ("prob", "value"):
                    custom.append({"k": k, "target": target, "objective": obj,
                                   "slips": [_slip(m) for m in advisor.alternative_slips(v["vt"], k, target, 5, obj)]})
            for sname, s in advisor.best_systems(v["vt"], stake=1.0).items():   # per euro: the page scales it
                systems.append({"name": sname, "sys": None if s is None else {
                    "legs": [_leg(r) for r in s["legs"].itertuples()], "bets": s["bets"],
                    "win": _f(s["win_prob"]), "profit": _f(s["profit_prob"]), "min": _f(s["min_payout"]),
                    "max": _f(s["max_payout"]), "value": _f(s["value"])}})
        variants[name] = {"presets": presets, "custom": custom, "systems": systems}
    presets, custom = variants["all"]["presets"], variants["all"]["custom"]

    picks, slips = _read(PICKS), _read(SLIPS)
    ou = load_register()
    ou = ou[ou.status.isin(["vinta", "persa"])] if len(ou) else ou
    if len(ou):   # CLV of the over/under register, from the closing odds (as for the other registers)
        from .tracking import leg_results, results_table
        legs = pd.DataFrame({"league": ou.league, "kickoff_utc": ou.kickoff_utc, "home": ou.home, "away": ou.away,
                             "group": "Under/Over", "market": ou.pick + " 2.5"})
        lr = leg_results(legs, results_table(), params)
        ou = ou.reset_index(drop=True).assign(clv=ou.odds_best.to_numpy() * lr.close_prob.to_numpy() - 1)
    done = picks[picks.status.isin(["vinta", "persa", "rimborsata"])] if len(picks) else picks
    recent = done.sort_values("kickoff_utc", ascending=False).head(40) if len(done) else done
    tracking = {
        "reliability": reliability(picks, slips),
        "logged": int(len(picks)), "settled": int(len(done)), "open": int((picks.status == "aperta").sum()) if len(picks) else 0,
        "by_kind": _summary(picks, "kind"), "by_group": _summary(picks, "group")[1:],
        "by_book": _summary(picks.assign(book=picks.bookmaker.map(lambda x: BOOKMAKERS.get(x, x))), "book")[1:]
        if len(picks) else [],
        "slips": _summary(slips.assign(kickoff_utc=slips.logged_at), "preset") if len(slips) else [],
        "ou": _summary(ou) if len(ou) else [],
        "recent": [{"kickoff": r.kickoff_utc, "match": f"{r.home} – {r.away}", "market": r.market,
                    "odds": _f(r.odds, 3), "bookmaker": BOOKMAKERS.get(r.bookmaker, r.bookmaker),
                    "status": r.status, "clv": _f(r.clv_power if pd.notna(getattr(r, "clv_power", np.nan)) else r.clv)}
                   for r in recent.itertuples()],
    }
    return {"updated": meta.get("data_updated_at"), "odds_fetched": bk.fetched_at.max() if len(bk) else None,
            "bookmakers": {b: BOOKMAKERS.get(b, b) for b in sorted(set(bk.bookmaker))}
            if len(bk) and "bookmaker" in bk else BOOKMAKERS, "disclaimer": DISCLAIMER, "history": HISTORY,
            "rules": {"min_odds": advisor.MIN_ODDS, "max_odds": advisor.MAX_ODDS, "max_cost": advisor.MAX_COST},
            "absent": {f"{lg}|{t}": [{"player": p, "role": r, "games": _f(g, 0), "team_games": _f(tg, 0)}
                                     for p, r, g, tg in zip(d.player, d.role, d.games, d.team_games)]
                       for (lg, t), d in starters.groupby(["league", "canonical"])} if len(starters) else {},
            "late": [{"league": LEAGUE_NAMES.get(k[0], k[0]), "home": k[1], "away": k[2], "players": v}
                     for k, v in late.items()],
            "push_key": _push_key(), "survivor": survivor_data(now), "model": model_data(params), "strategy": strategy_data(), "matches": matches, "calendar": calendar_data(now, matches), "presets": presets, "custom": custom, "variants": variants, "tracking": tracking}


def _push_key():
    """Public VAPID key for the notifications (None without the VAPID_PRIVATE_KEY secret: no button)."""
    try:
        from .notify import public_key
        return public_key()
    except Exception:   # noqa: BLE001  a bad key never blocks the site
        return None


SERVICE_WORKER = """"use strict";
self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", e => e.waitUntil(self.clients.claim()));
self.addEventListener("push", e => {
  let m = {};
  try { m = e.data ? e.data.json() : {}; } catch (err) { m = {body: e.data ? e.data.text() : ""}; }
  e.waitUntil(self.registration.showNotification(m.title || "Forecast 1X2", {
    body: m.body || "", tag: m.tag || "f1x2", icon: "icon-192.png", badge: "icon-192.png", data: {url: m.url || "./"}}));
});
self.addEventListener("notificationclick", e => {
  e.notification.close();
  const url = (e.notification.data && e.notification.data.url) || "./";
  e.waitUntil(self.clients.matchAll({type: "window", includeUncontrolled: true}).then(list => {
    for (const c of list) { if ("focus" in c) { c.navigate(url).catch(() => {}); return c.focus(); } }
    return self.clients.openWindow(url);
  }));
});
"""


# ------------------------------------------------------------- calendario

CALENDAR_DAYS = 14   # orizzonte del calendario della scheda Partite


def calendar_data(now: pd.Timestamp, matches: list, days: int = CALENDAR_DAYS) -> list:
    """Upcoming matches of the next `days` days, by kickoff: the 5 leagues from the calendar
    (data/processed/fixtures.csv) with the model's 1X2 where outputs/predictions.csv has it, plus the
    matches with odds (second divisions included). "mid" points to the match detail when there are odds."""
    from .data import PROCESSED
    fx = _read(PROCESSED / "fixtures.csv")
    pr = _read(ROOT / "outputs" / "predictions.csv")
    probs = {(r.league, r.home, r.away): [_f(r.p1), _f(r.px), _f(r.p2)] for r in pr.itertuples()} if len(pr) else {}
    by_name = {v: k for k, v in LEAGUE_NAMES.items()}
    with_odds = {(by_name.get(m["league"], m["league"]), m["home"], m["away"]): m for m in matches}
    rows, seen = [], set()
    if len(fx):
        k = pd.to_datetime(fx.kickoff_utc, utc=True)
        fx = fx[(k > now) & (k <= now + pd.Timedelta(days=days))]
        for r in fx.itertuples():
            key = (r.league, r.home, r.away)
            m = with_odds.get(key)
            rows.append({"kickoff": pd.Timestamp(r.kickoff_utc).isoformat(), "league": LEAGUE_NAMES.get(r.league, r.league),
                         "round": None if pd.isna(r.round) else int(r.round), "home": r.home, "away": r.away,
                         "p": probs.get(key), "mid": m["id"] if m else None})
            seen.add(key)
    for key, m in with_odds.items():   # matches with odds outside the 5 leagues' calendar
        if key not in seen:
            rows.append({"kickoff": pd.Timestamp(m["kickoff"]).isoformat(), "league": m["league"], "round": None,
                         "home": m["home"], "away": m["away"], "p": probs.get(key), "mid": m["id"]})
    return sorted(rows, key=lambda x: (x["kickoff"], x["league"], x["home"]))


# ------------------------------------------------------------- strategia

BOOK_COST_MOMENT = "3h"   # costo di ogni bookmaker: CLV medio di tutte le sue quote 3 ore prima (regola pinnacle-v1)


def strategy_data() -> dict:
    """Data for the «Strategia» tab: what each bookmaker costs (average CLV of all its odds against the Pinnacle
    close: outputs/costo_bookmaker.json for all the Italian books, otherwise outputs/pinnacle_v1.json), the best
    combinations of 2 and 3 accounts, and the user's real bets (data/tips/mie_giocate.csv, settled by mybets)."""
    costs, combos, fixtures = [], [], None
    cb = ROOT / "outputs" / "costo_bookmaker.json"   # all the Italian books (quote_storiche.book_costs), if measured
    pv = ROOT / "outputs" / "pinnacle_v1.json"
    if cb.exists():
        c = json.loads(cb.read_text())
        fixtures = c.get("fixtures")
        for r in c.get("books", []):
            costs.append({"market": r["market"], "book": str(r.get("name") or r["book"]).replace(" IT", ""),
                          "code": r["book"], "cost": _f(r["cost"]), "n": int(r["n"]), "coverage": _f(r.get("coverage"), 3),
                          "exchange": bool(r.get("exchange"))})
        seen = set()   # a 3-account combo costing like a 2-account one adds nothing: shown once, the shorter
        for k in (2, 3):   # books with identical prices give identical combos: one row each, Planetwin365 first
            rows = sorted([x for x in c.get("combos", []) if x.get("k") == k],
                          key=lambda x: ((x.get("1X2") or 1) + (x.get("O/U 2,5") or 1), "planetwin365.it" not in x["books"]))
            keep = []
            for x in rows:
                key = (round(x.get("1X2") or 1, 4), round(x.get("O/U 2,5") or 1, 4))
                if key not in seen:
                    seen.add(key)
                    keep.append(x)
            for r in keep[:3]:
                combos.append({"k": k, "books": [str(n).replace(" IT", "") for n in r["names"]], "codes": r["books"],
                               "1X2": _f(r.get("1X2")), "O/U 2,5": _f(r.get("O/U 2,5"))})
    elif pv.exists():
        from .oddspapi import BOOKMAKERS
        for r in json.loads(pv.read_text()).get("rows", []):
            if r.get("t") is None and r.get("moment") == BOOK_COST_MOMENT and r.get("n"):
                costs.append({"market": r["market"], "book": BOOKMAKERS.get(r["book"], r["book"]), "code": r["book"],
                              "cost": _f(-r["clv"]), "n": int(r["n"])})
    my = []
    try:
        from . import mybets
        bets = mybets.load()
        if len(bets):
            from .markets import load_params
            from .tracking import results_table
            s = mybets.settle(bets, results_table(), load_params())
            first = bets.groupby("schedina", sort=False).kickoff_utc.min()
            my = [{"id": str(r.schedina), "date": str(first.get(r.schedina, ""))[:10], "legs": int(r.gambe),
                   "odds": _f(r.quota, 3), "stake": _f(r.puntata, 2), "status": r.esito, "profit": _f(r.guadagno, 2),
                   "clv": _f(r.clv)} for r in s.itertuples()]
    except Exception as e:   # noqa: BLE001  the user's own file: a mistake there must not block the site
        print(f"strategia: giocate non lette ({e})")
    return {"costs": costs, "combos": combos, "fixtures": fixtures, "my": my}


# ------------------------------------------------------------- il modello

BACKTEST_LABELS = {"ensemble": "Ensemble Dixon-Coles + Elo (in uso)", "model": "Solo Dixon-Coles", "elo": "Solo Elo",
                   "ols": "Regressione lineare (OLS)", "market_open": "Mercato all'apertura",
                   "market": "Mercato di chiusura", "baseline": "Frequenze storiche 1/X/2"}


def model_data(market_params: dict = None) -> dict:
    """Parameters for the «Modello» tab, which explains the calculation in general (the same for every match):
    model hyperparameters, today's league parameters, the market-model parameters and the backtest.
    Read only from outputs/: nothing is re-estimated here."""
    outputs = ROOT / "outputs"
    meta = json.loads((outputs / "meta.json").read_text()) if (outputs / "meta.json").exists() else {}
    hp = {k: _f(meta.get(k)) for k in ["xi", "l2", "ensemble_a", "elo_k", "elo_regress", "xg_weight"]}
    leagues = {}
    for lg, m in (meta.get("model") or {}).items():
        leagues[lg] = {"name": LEAGUE_NAMES.get(lg, lg), "mu": _f(m.get("mu")), "home": _f(m.get("home")),
                       "rho": _f(m.get("rho")), "delta": _f(m.get("delta")), "kappa": _f(m.get("kappa")),
                       "n": int(m.get("train_matches") or 0), "last": m.get("last_train_date")}
    bt = _read(outputs / "backtest_metrics.csv", dtype={"season": str})
    backtest = []
    if len(bt):
        t = bt[(bt.league == "tutti") & (bt.season == "tutte")].set_index("source")
        backtest = [{"label": lab, "n": int(t.n[s]), "log_loss": _f(t.log_loss[s]), "brier": _f(t.brier[s]),
                     "rps": _f(t.rps[s])} for s, lab in BACKTEST_LABELS.items() if s in t.index]
    mp = market_params or {}
    mc = meta.get("mercato") or {}
    if mc:   # mercato-v2: ratings from the odds of past matches, blended with the ensemble (model.predict_all)
        hp["mercato"] = {"xi": _f(mc.get("xi")), "l2": _f(mc.get("l2")), "a": _f(mc.get("a"))}
        check = outputs / "mercato_v2.json"
        if check.exists():
            v = json.loads(check.read_text()).get("verifica") or {}
            hp["mercato"]["verifica"] = {k: _f(v.get(k)) for k in ("ensemble", "nuovo", "mercato_chiusura")}
            hp["mercato"]["verifica"]["n"] = int(v.get("n") or 0)
    return {"hp": hp, "leagues": leagues, "backtest": backtest,
            "markets": {"rho": _f(mp.get("rho")), "nu": _f(mp.get("nu")), "share": _f(mp.get("first_half_share")),
                        "calib": mp.get("calib_1x2")}}


# ------------------------------------------------------- squadra della giornata

SURVIVOR = ROOT / "data" / "tips" / "squadra_giornata.csv"   # season,round,team,date: the user's picks, durable copy
SURVIVOR_LEAGUE = "I1"


PLAN_SHORT = 5          # «superare le prossime 5 giornate»: la misura più leggibile del piano
PLAN_HORIZON = 8       # giornate guardate avanti (la pagina offre 5, 8, 12): con 20 la probabilità di superare
                       # le prossime 5 scendeva dal 12% al 5% (17/11/2026), troppo lontano sacrifica il vicino
PLAN_ALTERNATIVES = 8  # squadre della giornata di cui si mostra il costo rispetto al piano migliore


def survivor_plan(win: dict, teams: list, rounds: list, horizon: int = None) -> dict:
    """Best «one different team per round» plan: maximises the chance of surviving every round of the plan.

    win[(team, round)] = probability that the team wins its match of that round (missing = no match).
    Horizon: `horizon` rounds (the page uses PLAN_HORIZON by default), never more than the available teams.
    Exact solution: assignment problem on
    −log(probability), so the product of the probabilities is the largest possible."""
    from scipy.optimize import linear_sum_assignment
    rounds = rounds[:min(len(teams), horizon or len(rounds))]
    if not teams or not rounds:
        return {"rounds": [], "picks": [], "short": None, "all": None}
    C = np.array([[-np.log(max(win.get((t, r), 0.0), 1e-9)) for r in rounds] for t in teams])
    ti, ri = linear_sum_assignment(C)
    picks = sorted([(rounds[j], teams[i], win.get((teams[i], rounds[j]), 0.0)) for i, j in zip(ti, ri)])
    probs = [p for _, _, p in picks]
    return {"rounds": rounds, "picks": [{"round": int(r), "team": t, "win": _f(p)} for r, t, p in picks],
            "short": _f(float(np.prod(probs[:PLAN_SHORT]))), "all": _f(float(np.prod(probs)), 8)}


def survivor_data(now: pd.Timestamp = None) -> dict:
    """Serie A, next round: every team's chance of winning its match, for «one team per round, never the same twice».

    Probability: from the market's fair odds when they exist (outputs/fair_odds.csv, about 24 hours before the
    match), otherwise from the model (outputs/predictions.csv). Picks: data/tips/squadra_giornata.csv (durable)
    plus the ones tapped on the page (saved on the device); the page merges them and hides the used teams.
    Results of the season are passed so the page can say whether each pick won.

    Plan: the best assignment of the still available teams to the next rounds (survivor_plan), with this round
    from the odds when there are any and the later rounds from the model (outputs/stagione_I1.csv); and, for the
    strongest teams of this round, how much choosing them now costs against the best plan.
    Late absences: starters announced out after the odds used (advisor.late_absences): the number may be stale."""
    from .data import CURRENT_SEASON
    from .tracking import results_table
    now = now if now is not None else pd.Timestamp.now(tz="UTC")
    season = f"20{CURRENT_SEASON[:2]}/{CURRENT_SEASON[2:]}"
    pr = _read(ROOT / "outputs" / "predictions.csv")
    pr = pr[(pr.league == SURVIVOR_LEAGUE) & (pr.status == "giornata")] if len(pr) else pr
    teams, rnd, late = [], None, {}
    if len(pr):
        rnd = int(pr["round"].min())
        pr = pr[pr["round"] == rnd]
        fo_all = _read(ROOT / "outputs" / "fair_odds.csv")
        fo_all = fo_all[fo_all.league == SURVIVOR_LEAGUE] if len(fo_all) else fo_all
        fo = {(r.home, r.away): r for r in fo_all.itertuples()} if len(fo_all) else {}
        try:
            from .absences import load_starters
            from .advisor import late_absences
            late = late_absences(fo_all, load_starters()) if len(fo_all) else {}
        except Exception as e:   # noqa: BLE001  absences are an extra: never block the page
            print(f"survival: assenze non disponibili ({e})")
        for r in pr.itertuples():
            m = fo.get((r.home, r.away))
            p1, p2, src = (m.p1, m.p2, "quote") if m is not None else (r.p1, r.p2, "modello")
            out_ = late.get((SURVIVOR_LEAGUE, r.home, r.away), [])
            for team, opp, home, pw, pl in [(r.home, r.away, True, p1, p2), (r.away, r.home, False, p2, p1)]:
                gone = [x[:-len(team) - 3] for x in out_ if x.endswith(f"({team})")]
                teams.append({"team": team, "opp": opp, "home": home, "kickoff": r.kickoff_utc, "win": _f(pw),
                              "draw": _f(1 - p1 - p2), "loss": _f(pl), "src": src, "late": gone})
        teams.sort(key=lambda t: -(t["win"] or 0))
    picks = _read(SURVIVOR, dtype={"season": str})
    picks = [{"season": str(r.season), "round": int(r.round), "team": str(r.team), "date": str(r.date)[:10]}
             for r in picks.itertuples()] if len(picks) else []
    res = results_table()
    res = res[res.league == SURVIVOR_LEAGUE] if len(res) else res
    results = {}
    for r in res.itertuples():
        results.setdefault(r.home, []).append([r.date, int(r.hg), int(r.ag)])
        results.setdefault(r.away, []).append([r.date, int(r.ag), int(r.hg)])
    # every remaining round: this one from `teams` (odds or model), the later ones from the model
    win = {}
    st = _read(ROOT / "outputs" / f"stagione_{SURVIVOR_LEAGUE}.csv")
    for r in (st.itertuples() if len(st) else []):
        if rnd is not None and int(r.round) <= rnd:
            continue
        for team, p in [(r.home, r.p1), (r.away, r.p2)]:
            win[(team, int(r.round))] = max(win.get((team, int(r.round)), 0.0), float(p))
    for t in teams:
        win[(t["team"], rnd)] = max(win.get((t["team"], rnd), 0.0), t["win"] or 0.0)
    future = sorted({r for _, r in win})
    return {"season": season, "round": rnd, "teams": teams, "picks": picks, "results": results,
            "win": [[t, r, _f(p)] for (t, r), p in win.items()], "future_rounds": future}


# -------------------------------------------------------------------- build

def build_site(out: Path = SITE, password: str = None, now: pd.Timestamp = None) -> str:
    """Write the encrypted site to `out`. Returns the content hash (unchanged hash = nothing new to publish)."""
    password = password or get_password()
    if not password:
        raise DataError(f"manca la password del sito ({PASSWORD_ENV} o {PASSWORD_FILE}): senza non si pubblica nulla")
    data = site_data(now)
    plain = json.dumps(data, ensure_ascii=False, separators=(",", ":"), default=str).encode()
    template = (Path(__file__).parent / "site_template.html").read_text()
    digest = hashlib.sha256(plain + template.encode() + SERVICE_WORKER.encode()).hexdigest()[:16]   # new data or new page: republish
    out.mkdir(parents=True, exist_ok=True)
    write_atomic(out / "data.json", json.dumps(encrypt(plain, password)))
    write_atomic(out / "index.html", template)
    write_atomic(out / "manifest.webmanifest", json.dumps({
        "name": "Forecast 1X2", "short_name": "Forecast 1X2", "start_url": ".", "display": "standalone",
        "background_color": "#0f1712", "theme_color": "#16804c",
        "icons": [{"src": "icon-192.png", "sizes": "192x192", "type": "image/png"},
                  {"src": "icon-512.png", "sizes": "512x512", "type": "image/png"}]}, indent=1))
    for size, name in [(180, "apple-touch-icon.png"), (192, "icon-192.png"), (512, "icon-512.png")]:
        (out / name).write_bytes(png(size))
    write_atomic(out / "sw.js", SERVICE_WORKER)
    (out / ".nojekyll").write_text("")
    write_atomic(out / "version.txt", digest + "\n")
    print(f"sito: {len(data['matches'])} partite, {len(data['presets'])} schedine pronte, contenuto {digest}")
    return digest
