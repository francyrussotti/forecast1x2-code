"""Controllo in avanti della regola `tiri-v1` (congelata il 16/11/2026): il modello con i tiri di football-data.

Nella prova sullo storico (scripts/prova_tiri.py) i tiri hanno mancato la soglia sulla calibrazione 2021-24
(+0,00048 contro 0,0005) ma migliorato la verifica 2024-26 (−0,00095, IC 95% da −0,0018 a −0,0002). Quella
verifica è già stata guardata, quindi non può più decidere. Decide un controllo su partite future:

  - a ogni aggiornamento, per ogni partita in programma, si salvano UNA volta (prima del calcio d'inizio) le
    probabilità 1X2 dell'ensemble in uso e di quello con i tiri, in data/tips/shadow_register.csv (solo in
    aggiunta: non modificarlo a mano);
  - regola fissata ORA, prima di qualsiasi risultato: quando ci sono almeno DECISION_N partite giocate, si
    adotta solo se la log-loss media migliora di almeno MIN_GAIN E l'intervallo al 95% (bootstrap su settimane
    intere) sta tutto sotto zero; altrimenti si scarta. Una decisione sola, niente controlli intermedi che la
    anticipino. Coefficienti e peso non si toccano: una regola diversa è `tiri-v2`, con un registro nuovo.
"""
import numpy as np
import pandas as pd

from .data import ROOT, parse_dates, results_path, write_csv_atomic

RULE = "tiri-v1"
SHOT_A, SHOT_B = 0.3214, -0.0125   # gol attesi = A × tiri in porta + B × tiri fuori (minimi quadrati 2015-21)
SHOT_WEIGHT = 0.25                 # peso scelto sulla calibrazione 2021-24
DECISION_N = 1000
MIN_GAIN = 0.0005
REGISTER = ROOT / "data" / "tips" / "shadow_register.csv"
COLS = ["rule", "logged_at", "league", "kickoff_utc", "home", "away", "base_1", "base_X", "base_2",
        "shots_1", "shots_X", "shots_2"]


def shots_table(matches: pd.DataFrame) -> pd.DataFrame:
    """Shots (HS, AS, HST, AST) of every downloaded football-data file, keyed like matches.csv."""
    rows = []
    for (div, season), _ in matches.groupby(["league", "season"]):
        p = results_path(season, div)
        if not p.exists():
            continue
        d = pd.read_csv(p, encoding="latin-1")
        d.columns = [c.strip().lstrip("﻿").lstrip("ï»¿") for c in d.columns]
        if not {"HS", "AS", "HST", "AST"} <= set(d.columns):
            continue
        d = d.dropna(subset=["Date", "HomeTeam", "AwayTeam"])   # empty rows at the end of some files
        rows.append(pd.DataFrame({"league": div, "season": season, "date": parse_dates(d["Date"]),
                                  "home": d.HomeTeam.str.strip(), "away": d.AwayTeam.str.strip(),
                                  "hs": pd.to_numeric(d.HS, errors="coerce"), "as_": pd.to_numeric(d.AS, errors="coerce"),
                                  "hst": pd.to_numeric(d.HST, errors="coerce"), "ast": pd.to_numeric(d.AST, errors="coerce")}))
    cols = ["league", "season", "date", "home", "away", "hs", "as_", "hst", "ast"]
    return pd.concat(rows, ignore_index=True)[cols] if rows else pd.DataFrame(columns=cols)


def with_shot_xg(matches: pd.DataFrame) -> pd.DataFrame:
    """matches with hxg/axg replaced by the expected goals from shots (NaN where shots are missing)."""
    m = matches.drop(columns=[c for c in ("hxg", "axg") if c in matches])
    m = m.merge(shots_table(m), on=["league", "season", "date", "home", "away"], how="left")
    ok = m[["hs", "as_", "hst", "ast"]].notna().all(axis=1) & (m.hs >= m.hst) & (m.as_ >= m.ast)
    m["hxg"] = np.where(ok, SHOT_A * m.hst + SHOT_B * (m.hs - m.hst), np.nan)
    m["axg"] = np.where(ok, SHOT_A * m.ast + SHOT_B * (m.as_ - m.ast), np.nan)
    return m.drop(columns=["hs", "as_", "hst", "ast"])


def load_register(path=REGISTER) -> pd.DataFrame:
    return pd.read_csv(path) if path.exists() else pd.DataFrame(columns=COLS)


def record(rows: list, now: pd.Timestamp, path=REGISTER) -> int:
    """Add the matches not yet in the register (kickoff still ahead). Returns how many were added."""
    reg = load_register(path)
    seen = set(zip(reg.league, reg.home, reg.away, reg.kickoff_utc.astype(str)))
    new = [r for r in rows if (r["league"], r["home"], r["away"], str(r["kickoff_utc"])) not in seen
           and pd.Timestamp(r["kickoff_utc"]) > now]
    if not new:
        return 0
    add = pd.DataFrame(new).assign(rule=RULE, logged_at=now.isoformat(timespec="seconds"))[COLS]
    path.parent.mkdir(parents=True, exist_ok=True)
    write_csv_atomic(pd.concat([reg, add], ignore_index=True) if len(reg) else add, path)
    return len(new)


def evaluate(reg: pd.DataFrame, matches: pd.DataFrame, n_boot: int = 2000, seed: int = 0) -> dict:
    """Log-loss of both versions on the played matches, difference (shots − base), week-block bootstrap, verdict."""
    m = matches.assign(day=pd.to_datetime(matches.date).dt.strftime("%Y-%m-%d"))[["league", "day", "home", "away", "result"]]
    r = reg.assign(day=pd.to_datetime(reg.kickoff_utc, utc=True).dt.tz_convert("Europe/London").dt.strftime("%Y-%m-%d"))
    d = r.merge(m, on=["league", "day", "home", "away"], how="inner")
    out = {"rule": RULE, "n": int(len(d)), "decision_n": DECISION_N}
    if d.empty:
        return {**out, "verdict": f"in corso: 0 partite giocate su {DECISION_N}"}
    k = d.result.map({"H": 0, "D": 1, "A": 2}).to_numpy()
    pick = lambda pre: np.clip(d[[f"{pre}_1", f"{pre}_X", f"{pre}_2"]].to_numpy()[np.arange(len(d)), k], 1e-12, 1)
    lb, ls = -np.log(pick("base")), -np.log(pick("shots"))
    diff = ls - lb
    wk = pd.to_datetime(d.day).dt.to_period("W").astype(str).to_numpy()
    u, inv = np.unique(wk, return_inverse=True)
    sums, cnt = np.bincount(inv, diff), np.bincount(inv)
    rng = np.random.default_rng(seed)
    boots = [sums[i].sum() / cnt[i].sum() for i in (rng.integers(0, len(u), len(u)) for _ in range(n_boot))]
    lo, hi = (float(x) for x in np.percentile(boots, [2.5, 97.5]))
    out.update(base=float(lb.mean()), shots=float(ls.mean()), diff=float(diff.mean()), ci95=[lo, hi])
    if len(d) < DECISION_N:
        out["verdict"] = f"in corso: {len(d)} partite giocate su {DECISION_N}"
    elif diff.mean() <= -MIN_GAIN and hi < 0:
        out["verdict"] = "ADOTTARE"
    else:
        out["verdict"] = "SCARTARE"
    return out
