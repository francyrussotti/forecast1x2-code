"""Registro dei consigli: giocate e schedine salvate prima delle partite, poi esito e CLV.

Ogni aggiornamento salva, per ogni partita con quote, la giocata più probabile e la più conveniente
(advisor.py) e, una volta al giorno, le schedine pronte (advisor.PRESETS). Una riga entra una volta sola,
almeno MIN_LEAD prima del calcio d'inizio, e non viene più modificata se non per l'esito.
Dal 20/11/2026 le giocate si salvano una seconda volta, come tipi a parte con LATE_SUFFIX, quando la partita
inizia entro LATE_WINDOW e le quote del bookmaker sono state scaricate in quella finestra (scarico delle 3 ore
prima, oddspapi.FETCH_BEFORE): la prima registrazione resta com'era.

Dopo la partita:
  - esito: dal risultato finale e del primo tempo (football-data), con le stesse funzioni dei mercati;
  - CLV (closing line value): probabilità del mercato alla chiusura (quote medie di chiusura senza margine,
    stesso motore delle quote giuste) × quota presa − 1. Se in media è positivo, le quote prese erano
    migliori di quelle finali: è il segnale più rapido (bastano poche settimane) che i consigli hanno valore.
"""
import json
from pathlib import Path

import numpy as np
import pandas as pd

from .data import (CURRENT_SEASON, LEAGUES, ROOT, SECOND_DIV, parse_dates, parse_results_csv, results_path,
                   write_csv_atomic)

PICKS = ROOT / "data" / "tips" / "picks_register.csv"
SLIPS = ROOT / "data" / "tips" / "slips_register.csv"
MIN_LEAD = pd.Timedelta(hours=1)
VOID_AFTER = pd.Timedelta(days=7)
UK = "Europe/London"   # football-data dates are UK dates
PICK_COLS = ["logged_at", "kind", "league", "kickoff_utc", "home", "away", "group", "market", "bookmaker", "odds",
             "prob", "value", "status", "profit", "close_prob", "clv", "close_prob_power", "clv_power"]
SLIP_COLS = ["logged_at", "preset", "legs", "odds", "prob", "value", "status", "profit", "clv", "clv_power"]
KEYS = ["league", "home", "away"]
LATE_WINDOW = pd.Timedelta(hours=4)   # scarico 3 ore prima + fino a 1 ora di ritardo del workflow orario
LATE_SUFFIX = ", 3 ore prima"


def late_odds(up: pd.DataFrame, bk: pd.DataFrame, now: pd.Timestamp) -> tuple:
    """Matches starting within LATE_WINDOW, and only the bookmaker prices fetched inside that window."""
    k = pd.to_datetime(up.kickoff_utc, utc=True)
    up = up[k - LATE_WINDOW <= now]
    if up.empty or "fetched_at" not in bk:
        return up.iloc[:0], bk.iloc[:0]
    kick = {(r.league, r.home, r.away): pd.Timestamp(r.kickoff_utc) for r in up.itertuples()}
    kick = {key: (t.tz_localize("UTC") if t.tzinfo is None else t) for key, t in kick.items()}
    fetched = pd.to_datetime(bk.fetched_at, utc=True)
    ok = [key in kick and f >= kick[key] - LATE_WINDOW
          for key, f in zip(zip(bk.league, bk.home, bk.away), fetched)]
    return up, bk[ok]


def _load(path: Path, cols: list) -> pd.DataFrame:
    if not path.exists():
        return pd.DataFrame(columns=cols)
    df = pd.read_csv(path, dtype={"status": str, "home": str, "away": str, "league": str})
    for c in cols:   # registers written before a column was added
        if c not in df:
            df[c] = np.nan
    return df


def _uk_date(kickoff_utc) -> pd.Series:
    return pd.to_datetime(pd.Series(list(kickoff_utc)), utc=True).dt.tz_convert(UK).dt.strftime("%Y-%m-%d")


# ------------------------------------------------------------------ record

def record_picks(vt: pd.DataFrame, reg: pd.DataFrame, now: pd.Timestamp, suffix: str = "") -> pd.DataFrame:
    """Add the most probable and the cheapest pick of every match not yet in the register (one per match and kind).

    suffix tells versions apart, e.g. " (Planetwin365)" for the advice computed on one bookmaker only."""
    from .advisor import best_picks, cheapest_picks
    new = pd.concat([best_picks(vt).assign(kind="più probabile" + suffix),
                     cheapest_picks(vt).assign(kind="più conveniente" + suffix)], ignore_index=True)
    if new.empty:
        return reg
    new = new[pd.to_datetime(new.kickoff_utc, utc=True) - MIN_LEAD > now]
    seen = set(map(tuple, reg[["kind"] + KEYS].astype(str).to_numpy()))
    new = new[[tuple(k) not in seen for k in new[["kind"] + KEYS].astype(str).to_numpy()]]
    if new.empty:
        return reg
    new = new.assign(logged_at=now.isoformat(timespec="seconds"), status="aperta", profit=np.nan,
                     close_prob=np.nan, clv=np.nan, close_prob_power=np.nan, clv_power=np.nan)[PICK_COLS]
    return pd.concat([reg, new], ignore_index=True) if len(reg) else new.reset_index(drop=True)


def record_slips(vt: pd.DataFrame, reg: pd.DataFrame, now: pd.Timestamp) -> pd.DataFrame:
    """Once a day, add the ready-made slips (advisor.PRESETS) whose matches all start at least MIN_LEAD later."""
    from .advisor import PRESETS, best_multiple
    soon = vt[pd.to_datetime(vt.kickoff_utc, utc=True) - MIN_LEAD > now] if len(vt) else vt
    today = now.strftime("%Y-%m-%d")
    done = {(p, str(t)[:10]) for p, t in zip(reg.preset, reg.logged_at)}
    rows = []
    for name, (k, target) in PRESETS.items():
        if (name, today) in done or soon.empty:
            continue
        m = best_multiple(soon, k, target)
        if m is None:
            continue
        legs = m["legs"][["league", "kickoff_utc", "home", "away", "group", "market", "bookmaker", "odds", "prob"]]
        rows.append({"logged_at": now.isoformat(timespec="seconds"), "preset": name,
                     "legs": json.dumps(legs.to_dict("records"), ensure_ascii=False), "odds": round(m["odds"], 4),
                     "prob": round(m["prob"], 5), "value": round(m["value"], 5), "status": "aperta",
                     "profit": np.nan, "clv": np.nan, "clv_power": np.nan})
    if not rows:
        return reg
    new = pd.DataFrame(rows, columns=SLIP_COLS)
    return pd.concat([reg, new], ignore_index=True) if len(reg) else new


# ----------------------------------------------------------------- results

def results_table(seasons=None) -> pd.DataFrame:
    """Played matches with half-time goals and margin-free closing probabilities (1X2 and Over 2.5)."""
    from .markets import _num, devig, devig_power
    seasons = seasons or [CURRENT_SEASON]
    rows = []
    for div in list(LEAGUES) + list(SECOND_DIV.values()):
        for s in seasons:
            path = results_path(s, div)
            if not path.exists():
                continue
            d = parse_results_csv(path.read_bytes()).dropna(subset=["FTHG", "FTAG"])
            h, dr, a = (_num(d, f"AvgC{c}").fillna(_num(d, f"B365C{c}")) for c in "HDA")
            o = _num(d, "AvgC>2.5").fillna(_num(d, "B365C>2.5"))
            u = _num(d, "AvgC<2.5").fillna(_num(d, "B365C<2.5"))
            p1, _, p2 = devig(h, dr, a)
            po, _ = devig(o, u)
            q1, _, q2 = devig_power(h, dr, a)
            qo, _ = devig_power(o, u)
            rows.append(pd.DataFrame({
                "league": div, "date": parse_dates(d.Date).dt.strftime("%Y-%m-%d").to_numpy(),
                "home": d.HomeTeam.str.strip().to_numpy(), "away": d.AwayTeam.str.strip().to_numpy(),
                "hg": pd.to_numeric(d.FTHG).to_numpy(), "ag": pd.to_numeric(d.FTAG).to_numpy(),
                "h1": pd.to_numeric(d.HTHG, errors="coerce").to_numpy(),
                "a1": pd.to_numeric(d.HTAG, errors="coerce").to_numpy(),
                "c1": np.asarray(p1), "c2": np.asarray(p2), "cover": np.asarray(po),
                "c1p": np.asarray(q1), "c2p": np.asarray(q2), "coverp": np.asarray(qo)}))
    cols = ["league", "date", "home", "away", "hg", "ag", "h1", "a1", "c1", "c2", "cover", "c1p", "c2p", "coverp"]
    if not rows:
        return pd.DataFrame(columns=cols)
    return pd.concat(rows, ignore_index=True).drop_duplicates(["league", "date", "home", "away"])[cols]


def leg_results(legs: pd.DataFrame, res: pd.DataFrame, params: dict) -> pd.DataFrame:
    """For each leg (league, kickoff_utc, home, away, group, market): played, won (1/0; NaN if refunded)
    and the closing probability of that market (NaN without closing odds): close_prob with the proportional
    method and the 1X2 calibration, close_prob_power with the power method and no calibration."""
    from .markets import fit_rates, market_outcomes, market_probs, override_1x2
    legs = legs.reset_index(drop=True)
    legs = legs.assign(date=_uk_date(legs.kickoff_utc).to_numpy())
    m = legs.merge(res, on=["league", "date", "home", "away"], how="left")
    played = (m.hg.notna() & m.h1.notna()).to_numpy()
    out = pd.DataFrame({"played": played, "won": np.nan, "close_prob": np.nan, "close_prob_power": np.nan})
    if not played.any():
        return out
    p = m[played]
    Y = market_outcomes(p.hg, p.ag, p.h1, p.a1)
    Y.index = p.index
    nu = params.get("nu", 1.0)

    def probs(c1, c2, co, calibrate):
        q = p[p[[c1, c2, co]].notna().all(axis=1)] if c1 in p else p.iloc[:0]
        if not len(q):
            return None
        lh, la, _ = fit_rates(q[c1].to_numpy(), q[c2].to_numpy(), q[co].to_numpy(), params["rho"], nu)
        P = market_probs(lh, la, params["rho"], params["first_half_share"], nu)
        P = override_1x2(P, q[c1], q[c2], params) if calibrate else P
        P.index = q.index
        return P

    P, PP = probs("c1", "c2", "cover", True), probs("c1p", "c2p", "coverp", False)
    for idx, r in p.iterrows():
        key = (r.group, r.market)
        if key in Y.columns:
            out.loc[idx, "won"] = Y.loc[idx, key]
            if P is not None and idx in P.index:
                out.loc[idx, "close_prob"] = P.loc[idx, key]
            if PP is not None and idx in PP.index:
                out.loc[idx, "close_prob_power"] = PP.loc[idx, key]
    return out


def settle_picks(reg: pd.DataFrame, res: pd.DataFrame, params: dict, now: pd.Timestamp) -> pd.DataFrame:
    reg = reg.copy()
    open_ = reg.index[reg.status == "aperta"]
    if len(open_) == 0:
        return reg
    lr = leg_results(reg.loc[open_], res, params)
    lr.index = open_
    for idx in open_:
        r, x = reg.loc[idx], lr.loc[idx]
        if x.played:
            if np.isnan(x.won):
                reg.loc[idx, "status"], reg.loc[idx, "profit"] = "rimborsata", 0.0
            else:
                reg.loc[idx, "status"] = "vinta" if x.won else "persa"
                reg.loc[idx, "profit"] = float(r.odds) - 1 if x.won else -1.0
            if not np.isnan(x.close_prob):
                reg.loc[idx, "close_prob"] = round(float(x.close_prob), 5)
                reg.loc[idx, "clv"] = round(float(r.odds) * float(x.close_prob) - 1, 5)
            if not np.isnan(x.close_prob_power):
                reg.loc[idx, "close_prob_power"] = round(float(x.close_prob_power), 5)
                reg.loc[idx, "clv_power"] = round(float(r.odds) * float(x.close_prob_power) - 1, 5)
        elif pd.Timestamp(r.kickoff_utc) + VOID_AFTER < now:
            reg.loc[idx, "status"], reg.loc[idx, "profit"] = "annullata", 0.0
    return reg


def settle_slips(reg: pd.DataFrame, res: pd.DataFrame, params: dict, now: pd.Timestamp) -> pd.DataFrame:
    """A slip wins if every leg wins; a refunded or void leg counts at odds 1.00 (as in the betting rules)."""
    reg = reg.copy()
    for idx in reg.index[reg.status == "aperta"]:
        legs = pd.DataFrame(json.loads(reg.loc[idx, "legs"]))
        lr = leg_results(legs, res, params)
        late = (pd.to_datetime(legs.kickoff_utc, utc=True) + VOID_AFTER < now).to_numpy()
        if not (lr.played.to_numpy() | late).all():
            continue
        odds = np.where(lr.played & lr.won.notna(), legs.odds, 1.0)
        if (lr.won == 0).any():
            reg.loc[idx, "status"], reg.loc[idx, "profit"] = "persa", -1.0
        else:
            reg.loc[idx, "status"], reg.loc[idx, "profit"] = "vinta", float(np.prod(odds)) - 1
        if lr.close_prob.notna().all():
            reg.loc[idx, "clv"] = round(float(np.prod(legs.odds.to_numpy() * lr.close_prob.to_numpy())) - 1, 5)
        if lr.close_prob_power.notna().all():
            reg.loc[idx, "clv_power"] = round(float(np.prod(legs.odds.to_numpy() * lr.close_prob_power.to_numpy())) - 1, 5)
    return reg


def backfill_power(picks: pd.DataFrame, slips: pd.DataFrame, res: pd.DataFrame, params: dict):
    """Fill clv_power once for bets settled before the column existed. Only empty cells of the new columns are
    written: status, profit, close_prob and clv stay exactly as they were."""
    picks, slips = picks.copy(), slips.copy()
    todo = picks.index[picks.status.isin(["vinta", "persa"]) & picks.clv_power.isna()]
    if len(todo):
        lr = leg_results(picks.loc[todo], res, params)
        lr.index = todo
        ok = lr.close_prob_power.notna()
        picks.loc[todo[ok], "close_prob_power"] = lr.close_prob_power[ok].round(5)
        picks.loc[todo[ok], "clv_power"] = (picks.loc[todo[ok], "odds"].astype(float) * lr.close_prob_power[ok] - 1).round(5)
    for idx in slips.index[slips.status.isin(["vinta", "persa"]) & slips.clv_power.isna()]:
        legs = pd.DataFrame(json.loads(slips.loc[idx, "legs"]))
        lr = leg_results(legs, res, params)
        if lr.close_prob_power.notna().all():
            slips.loc[idx, "clv_power"] = round(float(np.prod(legs.odds.to_numpy() * lr.close_prob_power.to_numpy())) - 1, 5)
    return picks, slips


# ----------------------------------------------------------------- summary

def summary(reg: pd.DataFrame, by: str = None, n_boot: int = 2000, seed: int = 0) -> pd.DataFrame:
    """Settled bets: count, wins, return and average CLV, with week-bootstrap 95% CIs.

    CLV is clv_power (power method) where the register has it, otherwise the older proportional clv."""
    from .evaluation import _roi_ci
    rng = np.random.default_rng(seed)
    done = reg[reg.status.isin(["vinta", "persa", "rimborsata"])].copy()
    when = done.kickoff_utc if "kickoff_utc" in done else done.logged_at
    done["week"] = pd.to_datetime(when, utc=True).dt.tz_convert(None).dt.to_period("W-SUN").astype(str)
    groups = [("tutte", done)] + (list(done.groupby(by)) if by else [])
    rows = []
    for name, g in groups:
        p = g.profit.to_numpy(dtype=float)
        lo, hi = _roi_ci(p, g.week.to_numpy(), n_boot, rng)
        col = "clv_power" if "clv_power" in g and g.clv_power.notna().any() else "clv"
        c = g.dropna(subset=[col]).assign(clv=lambda d: d[col])
        clo, chi = _roi_ci(c.clv.to_numpy(dtype=float), c.week.to_numpy(), n_boot, rng)
        rows.append({"group": name, "bets": len(g), "wins": int((g.status == "vinta").sum()),
                     "roi": p.mean() if len(p) else np.nan, "roi_lo": lo, "roi_hi": hi,
                     "clv_n": len(c), "clv": c.clv.mean() if len(c) else np.nan, "clv_lo": clo, "clv_hi": chi})
    return pd.DataFrame(rows)


# ------------------------------------------------------------------ update

def update_tracking(now: pd.Timestamp = None, picks_path: Path = PICKS, slips_path: Path = SLIPS) -> list:
    """Record today's advice and settle what has been played. Returns warnings."""
    from .markets import FAIR_ODDS_OUT, load_params
    from .oddspapi import OUT as BOOKMAKER_ODDS, value_table
    now = now if now is not None else pd.Timestamp.now(tz="UTC")
    params = load_params()
    picks, slips = _load(picks_path, PICK_COLS), _load(slips_path, SLIP_COLS)
    if FAIR_ODDS_OUT.exists() and BOOKMAKER_ODDS.exists():
        up, bk = pd.read_csv(FAIR_ODDS_OUT), pd.read_csv(BOOKMAKER_ODDS)
        up = up[pd.to_datetime(up.kickoff_utc, utc=True) > now]
        if len(up):   # same rule as the advice: no match with a starter out after the odds
            from .absences import load_starters
            from .advisor import late_absences
            late = set(late_absences(up, load_starters()))
            up = up[[k not in late for k in zip(up.league, up.home, up.away)]]
        if len(up) and len(bk):
            vt = value_table(up, bk, params, {}, best=False)
            several = "bookmaker" in bk and bk.bookmaker.nunique() > 1
            if len(vt):   # with Planetwin365 only, the «best of all» picks would repeat the Planetwin365 ones
                picks = record_picks(vt, picks, now) if several else picks
                slips = record_slips(vt, slips, now)
            pw = bk[bk.bookmaker == "planetwin365.it"] if "bookmaker" in bk else bk.iloc[:0]
            vt_pw = value_table(up, pw, params, {}) if len(pw) else pd.DataFrame()
            if len(vt_pw):   # the user's bookmaker: the advice they can actually play
                picks = record_picks(vt_pw, picks, now, " (Planetwin365)")
            up3, bk3 = late_odds(up, bk, now)   # second record, 3 hours before, with the fresh odds
            if len(up3) and len(bk3):
                vt3 = value_table(up3, bk3, params, {}, best=False)
                if len(vt3) and several:
                    picks = record_picks(vt3, picks, now, " (" + LATE_SUFFIX[2:] + ")")
                pw3 = bk3[bk3.bookmaker == "planetwin365.it"] if "bookmaker" in bk3 else bk3.iloc[:0]
                vt3_pw = value_table(up3, pw3, params, {}) if len(pw3) else pd.DataFrame()
                if len(vt3_pw):
                    picks = record_picks(vt3_pw, picks, now, " (Planetwin365" + LATE_SUFFIX + ")")
    if ((picks.status == "aperta").any() or (slips.status == "aperta").any()
            or picks.clv_power.isna().any() or slips.clv_power.isna().any()):
        res = results_table()
        picks, slips = settle_picks(picks, res, params, now), settle_slips(slips, res, params, now)
        picks, slips = backfill_power(picks, slips, res, params)
    picks_path.parent.mkdir(parents=True, exist_ok=True)
    write_csv_atomic(picks[PICK_COLS], picks_path)
    write_csv_atomic(slips[SLIP_COLS], slips_path)
    print(f"registro consigli: {len(picks)} giocate ({(picks.status == 'aperta').sum()} aperte), "
          f"{len(slips)} schedine ({(slips.status == 'aperta').sum()} aperte)")
    return []
