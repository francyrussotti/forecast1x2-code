"""Meteo all'ora della partita e prova della regola `meteo-v1` (data/regole/meteo-v1.md).

    python -m forecast1x2 meteo-storico     # scarica le stazioni Meteostat e scrive data/raw/meteo/partite_meteo.csv
    python -m forecast1x2 verifica-meteo    # la prova: il meteo migliora le probabilità delle quote?

Fonte: osservazioni orarie Meteostat (bulk.meteostat.net, gratis, senza chiave), stazione più vicina allo stadio
entro 50 km che ha il dato in quelle ore. I file delle stazioni stanno in una cache fuori da git
(data/raw/meteo/stazioni/); su git resta solo il meteo di ogni partita.

La regola è stata scritta prima di scaricare i dati: variabili, stima e soglie qui sotto la seguono alla lettera.
"""
import gzip
import io
import json
import math
from datetime import datetime, timezone

import numpy as np
import pandas as pd

from .data import RAW, ROOT, SEASONS, parse_dates, parse_results_csv, results_path, write_atomic, write_csv_atomic

STADI = ROOT / "data" / "stadi.csv"
METEO = RAW / "meteo"
STATIONS_CACHE = METEO / "stazioni"
MATCH_WEATHER = METEO / "partite_meteo.csv"
RESULT = ROOT / "outputs" / "meteo_v1.json"
STATIONS_URL = "https://bulk.meteostat.net/v2/stations/lite.json.gz"
HOURLY_URL = "https://bulk.meteostat.net/v2/hourly/{}.csv.gz"
HOURLY_COLS = ["date", "hour", "temp", "dwpt", "rhum", "prcp", "snow", "wdir", "wspd", "wpgt", "pres", "tsun", "coco"]
TOP = ["I1", "E0", "SP1", "D1", "F1"]
FIRST_SEASON = "1920"            # prima manca l'ora del calcio d'inizio
MAX_KM = 50.0
N_CANDIDATES = 3                 # stazioni per stadio, dalla più vicina: si usa la prima che ha il dato
CAL = ["2122", "2223", "2324"]
VER = ["2425", "2526"]
FEATURES = ["pioggia", "vento", "freddo", "caldo"]
THRESHOLD = 0.0005
N_BOOT, SEED = 2000, 1


# ------------------------------------------------------------------ stazioni

def km(lat1, lon1, lat2, lon2):
    p = math.pi / 180
    a = (math.sin((lat2 - lat1) * p / 2) ** 2
         + math.cos(lat1 * p) * math.cos(lat2 * p) * math.sin((lon2 - lon1) * p / 2) ** 2)
    return 12742 * math.asin(math.sqrt(a))


def _get(url):
    import requests
    r = requests.get(url, timeout=120)
    r.raise_for_status()
    return r.content


def load_stations(get=_get) -> list:
    STATIONS_CACHE.mkdir(parents=True, exist_ok=True)
    path = STATIONS_CACHE / "stations_lite.json.gz"
    if not path.exists():
        path.write_bytes(get(STATIONS_URL))
    return json.loads(gzip.decompress(path.read_bytes()))


def candidates(lat, lon, stations, start="2019-07-01") -> list:
    """Stazioni con dati orari dopo `start`, entro MAX_KM, dalla più vicina: [(id, km)]."""
    out = []
    for s in stations:
        inv = (s.get("inventory") or {}).get("hourly") or {}
        loc = s.get("location") or {}
        if not inv.get("end") or inv["end"] < start or loc.get("latitude") is None:
            continue
        d = km(lat, lon, loc["latitude"], loc["longitude"])
        if d <= MAX_KM:
            out.append((s["id"], round(d, 1)))
    return sorted(out, key=lambda t: t[1])[:N_CANDIDATES]


def station_hours(sid: str, get=_get, start="2019-07-01") -> pd.DataFrame:
    """Ore UTC della stazione dopo `start`: temp (°C), prcp (mm), wspd (km/h). Cache fuori da git."""
    STATIONS_CACHE.mkdir(parents=True, exist_ok=True)
    path = STATIONS_CACHE / f"{sid}.csv.gz"
    if not path.exists():
        raw = pd.read_csv(io.BytesIO(gzip.decompress(get(HOURLY_URL.format(sid)))), header=None, names=HOURLY_COLS)
        raw = raw[raw.date >= start][["date", "hour", "temp", "prcp", "wspd"]]
        raw.to_csv(path, index=False, compression="gzip")
    df = pd.read_csv(path)
    df["ts"] = pd.to_datetime(df.date) + pd.to_timedelta(df.hour, unit="h")
    return df.set_index("ts")[["temp", "prcp", "wspd"]]


# ------------------------------------------------------------------ partite

def top_matches() -> pd.DataFrame:
    """Partite di prima divisione dal 2019/20: ora UTC, gol, quote medie prima della giornata e di chiusura."""
    rows = []
    for div in TOP:
        for season in [s for s in SEASONS if s >= FIRST_SEASON]:
            p = results_path(season, div)
            if not p.exists():
                continue
            raw = parse_results_csv(p.read_bytes()).dropna(subset=["FTHG", "FTAG", "Time"])
            local = pd.to_datetime(parse_dates(raw.Date).dt.strftime("%Y-%m-%d") + " " + raw.Time, errors="coerce")
            ko = local.dt.tz_localize("Europe/London", ambiguous="NaT", nonexistent="NaT").dt.tz_convert("UTC")
            num = lambda c: pd.to_numeric(raw[c], errors="coerce") if c in raw else pd.Series(np.nan, index=raw.index)
            rows.append(pd.DataFrame({
                "league": div, "season": season, "date": parse_dates(raw.Date), "kickoff_utc": ko,
                "home": raw.HomeTeam, "away": raw.AwayTeam, "hg": num("FTHG"), "ag": num("FTAG"),
                **{f"pre_{k}": num(c) for k, c in [("h", "AvgH"), ("d", "AvgD"), ("a", "AvgA"), ("o", "Avg>2.5"),
                                                    ("u", "Avg<2.5")]},
                **{f"close_{k}": num(c) for k, c in [("h", "AvgCH"), ("d", "AvgCD"), ("a", "AvgCA"), ("o", "AvgC>2.5"),
                                                      ("u", "AvgC<2.5")]}}))
    return pd.concat(rows, ignore_index=True).dropna(subset=["kickoff_utc"]).reset_index(drop=True)


def build_match_weather(get=_get, matches: pd.DataFrame = None) -> pd.DataFrame:
    """Meteo osservato (ora del calcio d'inizio e successiva) per ogni partita con lo stadio in data/stadi.csv."""
    m = matches if matches is not None else top_matches()
    stadi = pd.read_csv(STADI)
    where = {(r.league, r.team): (r.lat, r.lon) for r in stadi.itertuples()}
    stations = load_stations(get)
    cand = {k: candidates(lat, lon, stations) for k, (lat, lon) in where.items()}
    cache = {}

    def hours(sid):
        if sid not in cache:
            try:
                cache[sid] = station_hours(sid, get)
            except Exception as e:   # stazione senza file: si passa alla successiva
                print(f"meteo: stazione {sid} non disponibile ({e})")
                cache[sid] = pd.DataFrame(columns=["temp", "prcp", "wspd"])
        return cache[sid]

    out = []
    for r in m.itertuples():
        rec = {"league": r.league, "season": r.season, "kickoff_utc": r.kickoff_utc, "home": r.home, "away": r.away,
               "prcp": np.nan, "wspd": np.nan, "temp": np.nan, "st_prcp": None, "st_wspd": None, "st_temp": None}
        t0 = r.kickoff_utc.tz_convert(None).floor("h")
        for sid, _ in cand.get((r.league, r.home), []):
            h = hours(sid)
            if not len(h):
                continue
            w = h.reindex([t0, t0 + pd.Timedelta(hours=1)])
            for var, agg in [("prcp", "sum"), ("wspd", "mean"), ("temp", "mean")]:
                if rec[f"st_{var}"] is None and w[var].notna().all():   # entrambe le ore presenti
                    rec[var] = float(getattr(w[var], agg)())
                    rec[f"st_{var}"] = sid
            if all(rec[f"st_{v}"] for v in ["prcp", "wspd", "temp"]):
                break
        out.append(rec)
    df = pd.DataFrame(out)
    METEO.mkdir(parents=True, exist_ok=True)
    write_csv_atomic(df, MATCH_WEATHER)
    cov = df[["prcp", "wspd", "temp"]].notna().mean()
    print(f"meteo: {len(df)} partite, copertura pioggia {cov.prcp:.0%}, vento {cov.wspd:.0%}, temperatura {cov.temp:.0%}")
    return df


def features(w: pd.DataFrame) -> np.ndarray:
    """Variabili della regola meteo-v1; un dato mancante vale 0 (nessuna correzione)."""
    x = np.column_stack([np.log1p(w.prcp.clip(lower=0)), w.wspd / 10,
                         np.maximum(0, 8 - w.temp) / 5, np.maximum(0, w.temp - 25) / 5])
    return np.nan_to_num(x, nan=0.0)


# ------------------------------------------------------------------ prova

def fit_theta(x, hg, ag, mh, ma, iters=30) -> np.ndarray:
    """θ di massima verosimiglianza di Poisson: gol ~ Poisson(gol attesi · exp(θ·x)), stesso x per le due squadre."""
    X = np.vstack([x, x])
    y = np.concatenate([hg, ag])
    off = np.log(np.concatenate([mh, ma]))
    th = np.zeros(X.shape[1])
    for _ in range(iters):
        mu = np.exp(off + X @ th)
        g = X.T @ (y - mu)
        H = X.T @ (X * mu[:, None]) + 1e-8 * np.eye(X.shape[1])
        step = np.linalg.solve(H, g)
        th += step
        if np.abs(step).max() < 1e-9:
            break
    return th


def _probs(rh, ra, rho, nu):
    from .markets import score_matrices, _I, _J
    M = score_matrices(rh, ra, rho, nu=nu)
    p1, px = (M * (_I > _J)).sum(axis=(1, 2)), (M * (_I == _J)).sum(axis=(1, 2))
    return np.column_stack([p1, px, 1 - p1 - px]), (M * (_I + _J > 2.5)).sum(axis=(1, 2))


def _boot(diff, weeks, rng):
    g = pd.Series(diff).groupby(np.asarray(weeks))
    s, n = g.sum().to_numpy(), g.size().to_numpy()
    idx = rng.integers(0, len(s), size=(N_BOOT, len(s)))
    b = s[idx].sum(axis=1) / n[idx].sum(axis=1)
    return float(np.percentile(b, 2.5)), float(np.percentile(b, 97.5))


def run_test(matches: pd.DataFrame = None, weather: pd.DataFrame = None, params: dict = None) -> dict:
    from .elo import week_start
    from .markets import G, devig, expected_goals, fit_rates, load_params, rate_for_mean
    params = params or load_params()
    rho, nu = params["rho"], params.get("nu", 1.0)
    m = (matches if matches is not None else top_matches()).copy()
    w = (weather if weather is not None else pd.read_csv(MATCH_WEATHER)).copy()
    m["kickoff_utc"] = pd.to_datetime(m.kickoff_utc, utc=True)
    w["kickoff_utc"] = pd.to_datetime(w.kickoff_utc, utc=True)
    m = m.merge(w[["league", "kickoff_utc", "home", "away", "prcp", "wspd", "temp"]],
                on=["league", "kickoff_utc", "home", "away"], how="inner")
    m["week"] = week_start(pd.to_datetime(m.date))
    x = features(m)
    out = {"rule": "meteo-v1", "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
           "matches": int(len(m)), "coverage": {v: float(m[v].notna().mean()) for v in ["prcp", "wspd", "temp"]},
           "tests": {}}
    for test, pre in [("A_prima_della_giornata", "pre"), ("B_chiusura", "close")]:
        ok = (m[[f"{pre}_{k}" for k in "hdaou"]].notna().all(axis=1) & (m[f"{pre}_o"] > 1)).to_numpy()
        d, xd = m[ok].reset_index(drop=True), x[ok]
        p1, _, p2 = devig(d[f"{pre}_h"], d[f"{pre}_d"], d[f"{pre}_a"])
        po, _ = devig(d[f"{pre}_o"], d[f"{pre}_u"])
        rh, ra, _ = fit_rates(np.asarray(p1), np.asarray(p2), np.asarray(po), rho, nu)
        mh, ma = expected_goals(rh, ra, rho, nu)          # gol attesi λ, μ
        last_th, pred, mult = None, np.zeros(len(d), dtype=bool), np.ones(len(d))
        for wk in sorted(d.week[d.season.isin(CAL + VER)].unique()):
            past = (d.week < wk).to_numpy()
            last_th = fit_theta(xd[past], d.hg[past].to_numpy(), d.ag[past].to_numpy(), mh[past], ma[past])
            cur = (d.week == wk).to_numpy()
            mult[cur] = np.exp(xd[cur] @ last_th)
            pred |= cur
        # λ' = λ·exp(θx) sui gol attesi, riportato al parametro della distribuzione dei gol
        scale = lambda mean, r: r * rate_for_mean(mean * mult, G, nu) / rate_for_mean(mean, G, nu)
        P0, O0 = _probs(rh, ra, rho, nu)
        P1, O1 = _probs(scale(mh, rh), scale(ma, ra), rho, nu)
        res = np.where(d.hg > d.ag, 0, np.where(d.hg == d.ag, 1, 2))
        over = (d.hg + d.ag > 2.5).to_numpy()
        i = np.arange(len(d))
        ll = {"Over/Under 2,5": (-np.log(np.where(over, O0, 1 - O0)), -np.log(np.where(over, O1, 1 - O1))),
              "1X2": (-np.log(P0[i, res]), -np.log(P1[i, res]))}
        t = {"theta_ultima_settimana": dict(zip(FEATURES, np.round(last_th, 4).tolist())) if last_th is not None else None}
        for mk, (l0, l1) in ll.items():
            for name, seasons in [("calibrazione", CAL), ("verifica", VER)]:
                sel = pred & d.season.isin(seasons).to_numpy()
                diff = l1[sel] - l0[sel]
                lo, hi = _boot(diff, d.week[sel].to_numpy(), np.random.default_rng(SEED))
                t[f"{mk} · {name}"] = {"n": int(sel.sum()), "base": float(l0[sel].mean()), "meteo": float(l1[sel].mean()),
                                       "diff": float(diff.mean()), "ic95": [lo, hi]}
            c = t[f"{mk} · calibrazione"]
            t[f"{mk} · decisione"] = "adottata" if c["diff"] <= -THRESHOLD and c["ic95"][1] < 0 else "scartata"
        out["tests"][test] = t
    write_atomic(RESULT, json.dumps(out, indent=1, ensure_ascii=False))
    return out


def report(out: dict) -> str:
    f = lambda v: f"{v:+.5f}".replace(".", ",")
    c = out["coverage"]
    lines = [f"Regola meteo-v1 · {out['matches']} partite · copertura pioggia {c['prcp']:.0%}, "
             f"vento {c['wspd']:.0%}, temperatura {c['temp']:.0%}"]
    for test, t in out["tests"].items():
        lines.append(f"\n{test.replace('_', ' ')}   θ ultima settimana: {t['theta_ultima_settimana']}")
        for mk in ["Over/Under 2,5", "1X2"]:
            for name in ["calibrazione", "verifica"]:
                r = t[f"{mk} · {name}"]
                lines.append(f"  {mk:15s} {name:12s} n={r['n']:5d}  base {r['base']:.5f}  meteo {r['meteo']:.5f}  "
                             f"diff {f(r['diff'])}  IC95 {f(r['ic95'][0])} … {f(r['ic95'][1])}")
            lines.append(f"  {mk:15s} → {t[f'{mk} · decisione']}")
    return "\n".join(lines)
