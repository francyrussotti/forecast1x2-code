"""Storico delle quote OddsPapi (Pinnacle, Planetwin365, Bet365) e prova della regola `pinnacle-v1`.

    python -m forecast1x2 quote-storiche-scarica   # serve la chiave OddsPapi; pensato per GitHub Actions (~2 ore)
    python -m forecast1x2 verifica-pinnacle        # la prova (data/regole/pinnacle-v1.md), sola lettura

Costo: /v4/fixtures 1 richiesta per campionato (contano nel mese); /v4/historical-odds è gratuito ma con 5 s di
attesa tra due chiamate. Si salvano solo i prezzi che servono alla regola (1X2 e Under/Over 2,5, 24 e 3 ore prima
e alla chiusura), non le serie complete. Il download riparte da dove si era fermato.
"""
import json
import time
from pathlib import Path
from datetime import datetime, timezone

import numpy as np
import pandas as pd
import requests

from .data import RAW, ROOT, DataError, write_atomic, write_csv_atomic

DIR = RAW / "oddspapi_storico"
FIXTURES = DIR / "fixtures.csv"
PRICES = DIR / "prezzi.csv"
RESULT = ROOT / "outputs" / "pinnacle_v1.json"
TOP = ["I1", "E0", "SP1", "D1", "F1"]
BOOKS = ["pinnacle", "planetwin365.it", "bet365.it"]
OUTCOMES = {"101": ("1X2", "1"), "102": ("1X2", "X"), "103": ("1X2", "2"),
            "1010": ("O/U 2,5", "Over"), "1011": ("O/U 2,5", "Under")}
MOMENTS = {"24h": pd.Timedelta(hours=24), "3h": pd.Timedelta(hours=3), "close": pd.Timedelta(0)}
START, END = "2026-01-01T00:00:00Z", "2026-11-16T23:59:59Z"
HIST_COOLDOWN_S = 5.2
THRESHOLDS = [0.0, 0.02, 0.05]
RULE_T, MIN_N, MIN_CLV = 0.02, 50, 0.01
N_BOOT, SEED = 2000, 1


# ------------------------------------------------------------------ parsing

def snapshot(history: dict, start: pd.Timestamp) -> list:
    """Rows (bookmaker, outcomeId, moment, price) from a /v4/historical-odds answer: for each moment, the last price
    recorded at or before it (strictly before kick-off for the close); NaN if it is suspended."""
    rows = []
    for book, b in (history.get("bookmakers") or {}).items():
        for market in (b.get("markets") or {}).values():
            for oid, oc in (market.get("outcomes") or {}).items():
                if str(oid) not in OUTCOMES:
                    continue
                entries = (oc.get("players") or {}).get("0") or []
                ts = pd.to_datetime([e["createdAt"] for e in entries], utc=True, format="ISO8601")
                order = np.argsort(ts.asi8)
                for name, lead in MOMENTS.items():
                    t = start - lead
                    ok = [i for i in order if (ts[i] < t if lead == pd.Timedelta(0) else ts[i] <= t)]
                    if not ok:
                        continue
                    e = entries[ok[-1]]
                    price = float(e["price"]) if e.get("active", True) and e.get("price") else np.nan
                    rows.append({"bookmaker": book, "outcome": str(oid), "moment": name, "price": price})
    return rows


# ------------------------------------------------------------------ download

def download(key: str, get=requests.get, sleep=time.sleep, limit: int = None) -> int:
    """Finished fixtures of the 5 leagues between START and END, then their price history. Returns fixtures done."""
    from .oddspapi import BASE_URL, REFERENCE, load_json
    ref = load_json(REFERENCE, {})
    tids = {d: ref["tournaments"][d] for d in TOP if d in ref.get("tournaments", {})}
    if len(tids) < len(TOP):
        raise DataError(f"OddsPapi: campionati mancanti nel riferimento: {sorted(set(TOP) - set(tids))}")
    DIR.mkdir(parents=True, exist_ok=True)

    def call(path, cooldown, **params):
        r = get(BASE_URL + path, params={**params, "apiKey": key}, timeout=90)
        sleep(cooldown)
        if r.status_code != 200:   # no URL in the message: it contains the key
            raise DataError(f"OddsPapi {path}: HTTP {r.status_code} {r.text[:200]}")
        return r.json()

    if FIXTURES.exists():
        fx = pd.read_csv(FIXTURES, dtype={"fixtureId": str})
    else:
        rows = []
        for div, tid in tids.items():   # 1 billable request per league
            for f in call("/fixtures", 2.1, tournamentId=tid, statusId=2, **{"from": START, "to": END}):
                rows.append({"fixtureId": str(f["fixtureId"]), "league": div, "start": f["startTime"],
                             "home": f.get("participant1Name", ""), "away": f.get("participant2Name", "")})
        fx = pd.DataFrame(rows).drop_duplicates("fixtureId")
        write_csv_atomic(fx, FIXTURES)
        print(f"storico quote: {len(fx)} partite finite ({len(tids)} richieste a pagamento)")
    done = set(pd.read_csv(PRICES, dtype={"fixtureId": str}).fixtureId) if PRICES.exists() else set()
    todo = [r for r in fx.itertuples() if r.fixtureId not in done][:limit]
    buf, n = [], 0
    for i, r in enumerate(todo):
        try:
            h = call("/historical-odds", HIST_COOLDOWN_S, fixtureId=r.fixtureId, bookmakers=",".join(BOOKS))
            rows = snapshot(h, pd.Timestamp(r.start))
        except DataError as e:
            print(f"storico quote: {r.fixtureId} saltata ({e})")
            continue
        buf += [{"fixtureId": r.fixtureId, **x} for x in rows] or [{"fixtureId": r.fixtureId, "bookmaker": "",
                                                                      "outcome": "", "moment": "", "price": np.nan}]
        n += 1
        if len(buf) and (i % 50 == 49 or i == len(todo) - 1):   # save often: the job can be cut
            old = pd.read_csv(PRICES, dtype={"fixtureId": str, "outcome": str}) if PRICES.exists() else None
            new = pd.DataFrame(buf)
            write_csv_atomic(pd.concat([old, new]) if old is not None else new, PRICES)
            buf = []
            print(f"storico quote: {len(done) + i + 1}/{len(fx)} partite")
    return n


# ------------------------------------------------------------------ test

def _boot(v, weeks, rng):
    g = pd.Series(v).groupby(np.asarray(weeks))
    s, c = g.sum().to_numpy(), g.size().to_numpy()
    if len(s) < 2:
        return [np.nan, np.nan]
    idx = rng.integers(0, len(s), size=(N_BOOT, len(s)))
    b = s[idx].sum(axis=1) / c[idx].sum(axis=1)
    return [float(np.percentile(b, 2.5)), float(np.percentile(b, 97.5))]


def legs(fx: pd.DataFrame, pr: pd.DataFrame, results: pd.DataFrame) -> pd.DataFrame:
    """One row per (fixture, outcome, moment): book prices, Pinnacle fair probability then and at the close, result."""
    from .markets import devig_power
    pr = pr[pr.bookmaker.isin(BOOKS)].copy()
    pr["outcome"] = pr.outcome.astype(str)
    pr["market"] = pr.outcome.map(lambda o: OUTCOMES[o][0])
    pin = pr[pr.bookmaker == "pinnacle"].pivot_table(index=["fixtureId", "moment"], columns="outcome", values="price")
    fair = []
    for mk, ids in [("1X2", ["101", "102", "103"]), ("O/U 2,5", ["1010", "1011"])]:
        if not set(ids) <= set(pin.columns):
            continue
        P = devig_power(*[pin[i] for i in ids])
        for i, p in zip(ids, P):
            fair.append(pd.DataFrame({"fixtureId": pin.index.get_level_values(0), "moment": pin.index.get_level_values(1),
                                      "outcome": i, "p": p}))
    fair = pd.concat(fair).dropna(subset=["p"])
    close = fair[fair.moment == "close"].rename(columns={"p": "p_close"}).drop(columns="moment")
    books = pr[pr.moment.isin(["24h", "3h"])].pivot_table(index=["fixtureId", "outcome", "moment"], columns="bookmaker",
                                                          values="price").reset_index()
    d = books.merge(fair, on=["fixtureId", "moment", "outcome"]).merge(close, on=["fixtureId", "outcome"])
    d = d.merge(fx[["fixtureId", "league", "start"]], on="fixtureId").merge(results, on="fixtureId", how="left")
    d["market"] = d.outcome.map(lambda o: OUTCOMES[o][0])
    tot = d.hg + d.ag
    d["won"] = np.select([d.outcome == "101", d.outcome == "102", d.outcome == "103", d.outcome == "1010"],
                         [d.hg > d.ag, d.hg == d.ag, d.hg < d.ag, tot > 2.5], tot < 2.5).astype(float)
    d.loc[d.hg.isna(), "won"] = np.nan
    st = pd.to_datetime(d.start, utc=True).dt.tz_convert(None)
    d["week"] = st.dt.normalize() - pd.to_timedelta(st.dt.weekday, unit="D")
    return d


def match_results(fx: pd.DataFrame) -> pd.DataFrame:
    """fixtureId -> goals (hg, ag) from football-data, matched like the live odds (league, time, names)."""
    from .oddspapi import match_fixtures
    from .weather import top_matches
    ours = top_matches()
    ours = ours[ours.season.isin(["2526", "2627"])].reset_index(drop=True)
    tids = {d: i for i, d in enumerate(TOP)}
    norm = [{"fixtureId": r.fixtureId, "tournamentId": tids[r.league], "start": pd.Timestamp(r.start),
             "home": r.home, "away": r.away} for r in fx.itertuples()]
    pairs = match_fixtures(ours, norm, tids)
    return pd.DataFrame([{"fixtureId": f["fixtureId"], "hg": ours.hg[i], "ag": ours.ag[i]} for i, f in pairs],
                        columns=["fixtureId", "hg", "ag"])


def run_test() -> dict:
    fx = pd.read_csv(FIXTURES, dtype={"fixtureId": str})
    pr = pd.read_csv(PRICES, dtype={"fixtureId": str, "outcome": str}).dropna(subset=["price"])
    d = legs(fx, pr, match_results(fx))
    rng = lambda: np.random.default_rng(SEED)
    out = {"rule": "pinnacle-v1", "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
           "fixtures": int(fx.fixtureId.nunique()), "with_prices": int(d.fixtureId.nunique()),
           "with_result": int(d.dropna(subset=["won"]).fixtureId.nunique()), "rows": [], "decision": {}}
    for mk in ["1X2", "O/U 2,5"]:
        for book in ["planetwin365.it", "bet365.it"]:
            if book not in d:
                continue
            for moment in ["24h", "3h"]:
                h = d[(d.market == mk) & (d.moment == moment) & d[book].notna()]
                if not len(h):
                    continue
                clv_all = (h[book] * h.p_close - 1).to_numpy()
                base = {"market": mk, "book": book, "moment": moment}
                out["rows"].append({**base, "t": None, "n": int(len(h)), "clv": float(clv_all.mean()),
                                    "clv_ci": _boot(clv_all, h.week, rng())})
                for t in THRESHOLDS:
                    g = h[h[book] * h.p - 1 > t]
                    if not len(g):
                        out["rows"].append({**base, "t": t, "n": 0})
                        continue
                    clv = (g[book] * g.p_close - 1).to_numpy()
                    r = g.dropna(subset=["won"])
                    roi = np.where(r.won == 1, r[book] - 1, -1.0)
                    out["rows"].append({**base, "t": t, "n": int(len(g)), "clv": float(clv.mean()),
                                        "clv_ci": _boot(clv, g.week, rng()), "n_result": int(len(r)),
                                        "roi": float(roi.mean()) if len(r) else None})
        ok = [r for r in out["rows"] if r["market"] == mk and r["book"] == "planetwin365.it" and r["t"] == RULE_T
              and r["n"] >= MIN_N and r["clv"] >= MIN_CLV and r["clv_ci"][0] > 0]
        out["decision"][mk] = "si costruisce l'avviso" if ok else "niente avviso"
    write_atomic(RESULT, json.dumps(out, indent=1, ensure_ascii=False))
    return out


def report(out: dict) -> str:
    p = lambda v: "—" if v is None or (isinstance(v, float) and np.isnan(v)) else f"{100 * v:+.2f}%".replace(".", ",")
    lines = [f"Regola pinnacle-v1 · {out['fixtures']} partite, {out['with_prices']} con prezzi, "
             f"{out['with_result']} con risultato"]
    for r in out["rows"]:
        tt = "tutte le quote" if r["t"] is None else f"soglia {int(100 * r['t'])}%"
        if not r["n"]:
            lines.append(f"  {r['market']:8s} {r['book']:16s} {r['moment']:3s} {tt:15s} n=0")
            continue
        extra = f"  rendimento {p(r.get('roi'))} su {r.get('n_result')}" if r["t"] is not None else ""
        lines.append(f"  {r['market']:8s} {r['book']:16s} {r['moment']:3s} {tt:15s} n={r['n']:5d}  CLV {p(r['clv'])} "
                     f"[{p(r['clv_ci'][0])} … {p(r['clv_ci'][1])}]{extra}")
    lines += [f"  Decisione {mk}: {v}" for mk, v in out["decision"].items()]
    return "\n".join(lines)


# ------------------------------------------------------- costo di ogni bookmaker italiano

BOOKS_LIST = DIR / "bookmakers.json"
OTHER_PRICES = DIR / "prezzi_altri.csv"
COSTS = ROOT / "outputs" / "costo_bookmaker.json"
SAMPLE_LEAGUES, SAMPLE_N = ["I1", "E0"], 300   # le partite più recenti già scaricate con i prezzi di Pinnacle
EXCHANGE_COMMISSION = 0.05                     # Betfair Exchange: commissione sulla vincita netta
COST_MOMENT = "3h"
BOOKS_PER_CALL = 3
EXCHANGE_SAMPLE_N = 100   # l'exchange si chiede da solo e un esito per volta (regola dell'API): 5 chiamate a partita


def italian_books(rows: list) -> list:
    """Slugs of the Italian books (.it or -it) and of exchanges, without the ones already in prezzi.csv."""
    out = []
    for r in rows:
        s = str(r.get("slug", "")).lower()
        if (s.endswith(".it") or s.endswith("-it") or "exchange" in s or s.startswith("betfair-ex")) and s not in BOOKS:
            out.append(s)
    return sorted(set(out))


def is_exchange(slug: str) -> bool:
    return "exchange" in slug or slug.startswith("betfair-ex")


def sample_fixtures(fx: pd.DataFrame, pr: pd.DataFrame) -> pd.DataFrame:
    """The SAMPLE_N most recent fixtures of SAMPLE_LEAGUES with Pinnacle closing prices."""
    pin = pr[(pr.bookmaker == "pinnacle") & (pr.moment == "close") & pr.price.notna()].fixtureId.unique()
    s = fx[fx.league.isin(SAMPLE_LEAGUES) & fx.fixtureId.isin(pin)]
    return s.sort_values("start", ascending=False).head(SAMPLE_N)


def download_books(key: str, get=requests.get, sleep=time.sleep) -> int:
    """Bookmaker list (1 billable request, once), then the free price history of the sample for every Italian book."""
    from .oddspapi import BASE_URL

    def call(path, cooldown, **params):
        r = get(BASE_URL + path, params={**params, "apiKey": key}, timeout=90)
        sleep(cooldown)
        if r.status_code != 200:
            raise DataError(f"OddsPapi {path}: HTTP {r.status_code} {r.text[:200]}")
        return r.json()

    if not BOOKS_LIST.exists():
        write_atomic(BOOKS_LIST, json.dumps(call("/bookmakers", 1.1), indent=1, ensure_ascii=False))
    allb = italian_books(json.loads(BOOKS_LIST.read_text()))
    books, exchanges = [b for b in allb if not is_exchange(b)], [b for b in allb if is_exchange(b)]
    print(f"costo bookmaker: {len(allb)} bookmaker da misurare: {', '.join(allb)}", flush=True)
    fx = pd.read_csv(FIXTURES, dtype={"fixtureId": str})
    sample = sample_fixtures(fx, pd.read_csv(PRICES, dtype={"fixtureId": str, "outcome": str}))
    old = pd.read_csv(OTHER_PRICES, dtype={"fixtureId": str, "outcome": str}) if OTHER_PRICES.exists() else None
    done = set(zip(old.fixtureId, old.bookmaker)) if old is not None else set()
    buf, n, errors, refused = [], 0, {}, set()
    for k in range(0, len(books), BOOKS_PER_CALL):
        group = books[k:k + BOOKS_PER_CALL]
        for i, r in enumerate(sample.itertuples()):
            if all((r.fixtureId, b) in done or b in refused for b in group):
                continue
            todo_b = [b for b in group if (r.fixtureId, b) not in done and b not in refused]
            rows, failed = [], []
            try:
                h = call("/historical-odds", HIST_COOLDOWN_S, fixtureId=r.fixtureId, bookmakers=",".join(todo_b))
                rows = [x for x in snapshot(h, pd.Timestamp(r.start)) if x["bookmaker"] in todo_b]
            except (DataError, requests.RequestException, ValueError) as e:   # one refused book fails the whole call
                print(f"costo bookmaker: {r.fixtureId} {','.join(todo_b)}: {e}; riprovo uno alla volta", flush=True)
                for b in todo_b:
                    try:
                        h = call("/historical-odds", HIST_COOLDOWN_S, fixtureId=r.fixtureId, bookmakers=b)
                        rows += [x for x in snapshot(h, pd.Timestamp(r.start)) if x["bookmaker"] == b]
                    except (DataError, requests.RequestException, ValueError) as e2:
                        failed.append(b)
                        errors[b] = errors.get(b, 0) + 1
                        if errors[b] >= 5:   # refused five times: not available for this key
                            refused.add(b)
                            print(f"costo bookmaker: {b} rifiutato ({e2}), lo salto", flush=True)
            got = {x["bookmaker"] for x in rows}
            buf += [{"fixtureId": r.fixtureId, **x} for x in rows]
            ok_b = [b for b in todo_b if b not in failed]
            buf += [{"fixtureId": r.fixtureId, "bookmaker": b, "outcome": "", "moment": "", "price": np.nan}
                    for b in ok_b if b not in got]   # «no prices» is a result too: not asked again
            done |= {(r.fixtureId, b) for b in ok_b}
            n += 1
            if buf and (i % 50 == 49 or i == len(sample) - 1):
                cur = pd.read_csv(OTHER_PRICES, dtype={"fixtureId": str, "outcome": str}) if OTHER_PRICES.exists() else None
                new = pd.DataFrame(buf)
                write_csv_atomic(pd.concat([cur, new]) if cur is not None else new, OTHER_PRICES)
                buf = []
                print(f"costo bookmaker: {', '.join(group)} {i + 1}/{len(sample)}", flush=True)
    for b in exchanges:   # one outcome per call
        for i, r in enumerate(sample.head(EXCHANGE_SAMPLE_N).itertuples()):
            if (r.fixtureId, b) in done:
                continue
            rows, bad = [], 0
            for oid in OUTCOMES:
                try:
                    h = call("/historical-odds", HIST_COOLDOWN_S, fixtureId=r.fixtureId, bookmakers=b, outcomeId=oid)
                    rows += [x for x in snapshot(h, pd.Timestamp(r.start)) if x["bookmaker"] == b]
                except (DataError, requests.RequestException, ValueError) as e:
                    bad += 1
                    print(f"costo bookmaker: {b} {r.fixtureId} {oid}: {e}", flush=True)
            if bad == len(OUTCOMES):
                continue
            buf += [{"fixtureId": r.fixtureId, **x} for x in rows] or [
                {"fixtureId": r.fixtureId, "bookmaker": b, "outcome": "", "moment": "", "price": np.nan}]
            done.add((r.fixtureId, b))
            if buf and (i % 20 == 19 or i == EXCHANGE_SAMPLE_N - 1):
                cur = pd.read_csv(OTHER_PRICES, dtype={"fixtureId": str, "outcome": str}) if OTHER_PRICES.exists() else None
                new = pd.DataFrame(buf)
                write_csv_atomic(pd.concat([cur, new]) if cur is not None else new, OTHER_PRICES)
                buf = []
                print(f"costo bookmaker: {b} {i + 1}/{EXCHANGE_SAMPLE_N}", flush=True)
    if buf:
        cur = pd.read_csv(OTHER_PRICES, dtype={"fixtureId": str, "outcome": str}) if OTHER_PRICES.exists() else None
        write_csv_atomic(pd.concat([cur, pd.DataFrame(buf)]) if cur is not None else pd.DataFrame(buf), OTHER_PRICES)
    return n


def book_costs(fx_path=None, price_paths=None, period: str = None) -> dict:
    """Average cost of every book (odds 3 hours before × Pinnacle closing fair probability − 1, sign flipped) on the
    sample, by market; then the best combinations of 2 and 3 accounts, taking the highest odds each time.

    Default: the fixed sample of 17/11/2026 (sample_fixtures). With fx_path/price_paths (quarterly window): every
    fixture there with Pinnacle closing prices."""
    from itertools import combinations
    from .markets import devig_power
    read = lambda q: pd.read_csv(q, dtype={"fixtureId": str, "outcome": str})
    if fx_path is None:
        fx = pd.read_csv(FIXTURES, dtype={"fixtureId": str})
        pr = read(PRICES)
        other = read(OTHER_PRICES) if OTHER_PRICES.exists() else pr.iloc[:0]
        sample = sample_fixtures(fx, pr)
    else:
        fx = pd.read_csv(fx_path, dtype={"fixtureId": str})
        pr = pd.concat([read(q) for q in price_paths if Path(q).exists()])
        other = pr.iloc[:0]
        pin_close = pr[(pr.bookmaker == "pinnacle") & (pr.moment == "close") & pr.price.notna()].fixtureId.unique()
        sample = fx[fx.fixtureId.isin(pin_close)]
    allp = pd.concat([pr, other]).dropna(subset=["price"])
    allp = allp[allp.fixtureId.isin(sample.fixtureId) & allp.outcome.isin(list(OUTCOMES))]
    pin = allp[(allp.bookmaker == "pinnacle") & (allp.moment == "close")].pivot_table(
        index="fixtureId", columns="outcome", values="price")
    fair = []
    for ids in [["101", "102", "103"], ["1010", "1011"]]:
        if set(ids) <= set(pin.columns):
            for i, p in zip(ids, devig_power(*[pin[i] for i in ids])):
                fair.append(pd.DataFrame({"fixtureId": pin.index, "outcome": i, "p": p}))
    fair = pd.concat(fair).dropna()
    q = allp[(allp.moment == COST_MOMENT) & (allp.bookmaker != "pinnacle")].copy()
    ex = q.bookmaker.map(is_exchange)
    q.loc[ex, "price"] = 1 + (q.loc[ex, "price"] - 1) * (1 - EXCHANGE_COMMISSION)
    wide = q.pivot_table(index=["fixtureId", "outcome"], columns="bookmaker", values="price").reset_index()
    wide = wide.merge(fair, on=["fixtureId", "outcome"])
    wide["market"] = wide.outcome.map(lambda o: OUTCOMES[o][0])
    names = {r.get("slug"): r.get("bookmakerName") or r.get("name") or r.get("slug")
             for r in (json.loads(BOOKS_LIST.read_text()) if BOOKS_LIST.exists() else [])}
    books = [c for c in wide.columns if c not in ("fixtureId", "outcome", "p", "market")]
    nfx = len(sample)
    out = {"generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "fixtures": int(nfx),
           "leagues": SAMPLE_LEAGUES, "moment": COST_MOMENT, "exchange_commission": EXCHANGE_COMMISSION,
           "period": period or "campione fisso del 17/11/2026", "books": [], "combos": []}
    for mk in ["1X2", "O/U 2,5"]:
        w = wide[wide.market == mk]
        for b in books:
            h = w[w[b].notna()]
            if not len(h):
                continue
            clv = h[b] * h.p - 1
            out["books"].append({"market": mk, "book": b, "name": names.get(b, b), "exchange": is_exchange(b),
                                 "coverage": round(h.fixtureId.nunique() / nfx, 3), "n": int(len(h)),
                                 "cost": round(float(-clv.mean()), 5), "se": round(float(clv.std() / np.sqrt(len(h))), 5)})
    good = sorted({r["book"] for r in out["books"] if r["coverage"] >= 0.6 and not r["exchange"]})
    for k in (2, 3):
        for combo in combinations(good, k):
            row = {"books": list(combo), "names": [names.get(b, b) for b in combo], "k": k}
            for mk in ["1X2", "O/U 2,5"]:
                w = wide[(wide.market == mk)]
                best = w[list(combo)].max(axis=1)
                ok = best.notna()
                row[mk] = round(float(-(best[ok] * w.p[ok] - 1).mean()), 5) if ok.any() else None
            out["combos"].append(row)
    out["combos"].sort(key=lambda r: (r["1X2"] or 1) + (r["O/U 2,5"] or 1))
    write_atomic(COSTS, json.dumps(out, indent=1, ensure_ascii=False))
    return out


def costs_report(out: dict) -> str:
    p = lambda v: "—" if v is None else f"{100 * v:.2f}%".replace(".", ",")
    lines = [f"Costo dei bookmaker · {out['fixtures']} partite ({', '.join(out['leagues'])}), quote {out['moment']} prima"]
    for mk in ["1X2", "O/U 2,5"]:
        lines.append(f"\n{mk}")
        for r in sorted([r for r in out["books"] if r["market"] == mk], key=lambda r: r["cost"]):
            lines.append(f"  {r['name']:28s} costo {p(r['cost'])} ± {p(1.96 * r['se'])}  copertura {r['coverage']:.0%}"
                         f"{'  (exchange, commissione inclusa)' if r['exchange'] else ''}")
    lines.append("\nMigliori combinazioni di conti (quota più alta ogni volta), costo 1X2 / O/U 2,5:")
    for r in out["combos"][:12]:
        lines.append(f"  {' + '.join(r['names']):55s} {p(r['1X2'])} / {p(r['O/U 2,5'])}")
    return "\n".join(lines)


# ------------------------------------------------------- ogni 3 mesi: finestra mobile

WINDOW_DAYS = 90
WINDOW_DIR = DIR / "trimestre"
EXCHANGE_WINDOW_N = 50


def download_window(key: str, now: pd.Timestamp = None, get=requests.get, sleep=time.sleep) -> dict:
    """Quarterly refresh of what every book costs: finished Serie A and Premier League fixtures of the last
    WINDOW_DAYS days (2 billable requests), their free price history for Pinnacle and every Italian book
    (3 books per call, exchanges one outcome at a time on EXCHANGE_WINDOW_N fixtures), then book_costs()
    on that window into outputs/costo_bookmaker.json. Files under data/raw/oddspapi_storico/trimestre/, one set
    per period; a cut run resumes from where it stopped."""
    from .oddspapi import BASE_URL, REFERENCE, load_json
    now = now if now is not None else pd.Timestamp.now(tz="UTC")
    start, end = (now - pd.Timedelta(days=WINDOW_DAYS)).normalize(), now.normalize() - pd.Timedelta(days=1)
    tag = f"{start:%Y-%m-%d}_{end:%Y-%m-%d}"
    WINDOW_DIR.mkdir(parents=True, exist_ok=True)
    fx_path, pr_path = WINDOW_DIR / f"fixtures_{tag}.csv", WINDOW_DIR / f"prezzi_{tag}.csv"

    def call(path, cooldown, **params):
        r = get(BASE_URL + path, params={**params, "apiKey": key}, timeout=90)
        sleep(cooldown)
        if r.status_code != 200:
            raise DataError(f"OddsPapi {path}: HTTP {r.status_code} {r.text[:200]}")
        return r.json()

    ref = load_json(REFERENCE, {})
    if not fx_path.exists():
        rows = []
        for div in SAMPLE_LEAGUES:
            tid = ref.get("tournaments", {}).get(div)
            if tid is None:
                continue
            for f in call("/fixtures", 2.1, tournamentId=tid, statusId=2,
                          **{"from": f"{start:%Y-%m-%dT%H:%M:%SZ}", "to": f"{end:%Y-%m-%dT23:59:59Z}"}):
                rows.append({"fixtureId": str(f["fixtureId"]), "league": div, "start": f["startTime"],
                             "home": f.get("participant1Name", ""), "away": f.get("participant2Name", "")})
        write_csv_atomic(pd.DataFrame(rows, columns=["fixtureId", "league", "start", "home", "away"]).drop_duplicates("fixtureId"), fx_path)
    fx = pd.read_csv(fx_path, dtype={"fixtureId": str})
    if not BOOKS_LIST.exists():
        write_atomic(BOOKS_LIST, json.dumps(call("/bookmakers", 1.1), indent=1, ensure_ascii=False))
    italian = italian_books(json.loads(BOOKS_LIST.read_text()))
    normal = ["pinnacle"] + [b for b in BOOKS if b != "pinnacle"] + [b for b in italian if not is_exchange(b)]
    exchanges = [b for b in italian if is_exchange(b)]
    old = pd.read_csv(pr_path, dtype={"fixtureId": str, "outcome": str}) if pr_path.exists() else None
    done = set(zip(old.fixtureId, old.bookmaker)) if old is not None else set()
    buf = []

    def flush():
        nonlocal buf
        if buf:
            cur = pd.read_csv(pr_path, dtype={"fixtureId": str, "outcome": str}) if pr_path.exists() else None
            write_csv_atomic(pd.concat([cur, pd.DataFrame(buf)]) if cur is not None else pd.DataFrame(buf), pr_path)
            buf = []

    for k in range(0, len(normal), BOOKS_PER_CALL):
        group = normal[k:k + BOOKS_PER_CALL]
        for i, r in enumerate(fx.itertuples()):
            todo = [b for b in group if (r.fixtureId, b) not in done]
            if not todo:
                continue
            got_rows, failed = [], []
            try:
                h = call("/historical-odds", HIST_COOLDOWN_S, fixtureId=r.fixtureId, bookmakers=",".join(todo))
                got_rows = [x for x in snapshot(h, pd.Timestamp(r.start)) if x["bookmaker"] in todo]
            except (DataError, requests.RequestException, ValueError):
                for b in todo:   # one refused book fails the whole call: ask one at a time
                    try:
                        h = call("/historical-odds", HIST_COOLDOWN_S, fixtureId=r.fixtureId, bookmakers=b)
                        got_rows += [x for x in snapshot(h, pd.Timestamp(r.start)) if x["bookmaker"] == b]
                    except (DataError, requests.RequestException, ValueError):
                        failed.append(b)
            ok = [b for b in todo if b not in failed]
            got = {x["bookmaker"] for x in got_rows}
            buf += [{"fixtureId": r.fixtureId, **x} for x in got_rows]
            buf += [{"fixtureId": r.fixtureId, "bookmaker": b, "outcome": "", "moment": "", "price": np.nan} for b in ok if b not in got]
            done |= {(r.fixtureId, b) for b in ok}
            if i % 50 == 49:
                flush()
                print(f"costo trimestrale: {', '.join(group)} {i + 1}/{len(fx)}", flush=True)
        flush()
    for b in exchanges:
        for r in fx.head(EXCHANGE_WINDOW_N).itertuples():
            if (r.fixtureId, b) in done:
                continue
            rows, bad = [], 0
            for oid in OUTCOMES:
                try:
                    h = call("/historical-odds", HIST_COOLDOWN_S, fixtureId=r.fixtureId, bookmakers=b, outcomeId=oid)
                    rows += [x for x in snapshot(h, pd.Timestamp(r.start)) if x["bookmaker"] == b]
                except (DataError, requests.RequestException, ValueError):
                    bad += 1
            if bad < len(OUTCOMES):
                buf += [{"fixtureId": r.fixtureId, **x} for x in rows] or [
                    {"fixtureId": r.fixtureId, "bookmaker": b, "outcome": "", "moment": "", "price": np.nan}]
                done.add((r.fixtureId, b))
        flush()
    out = book_costs(fx_path, [pr_path], period=f"{start:%d/%m/%Y} - {end:%d/%m/%Y}")
    print(costs_report(out), flush=True)
    return out
