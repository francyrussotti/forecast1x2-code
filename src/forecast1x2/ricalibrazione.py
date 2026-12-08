"""Ricalibrazione di stagione con verifica: i parametri del modello si aggiornano da soli solo se migliorano.

    python -m forecast1x2 ricalibra            # stima, verifica e adotta solo se passa (workflow ogni estate)
    python -m forecast1x2 ricalibra --prova    # stima e verifica, senza toccare outputs/hyperparams.json

Regola (fissata il 18/11/2026, prima di qualsiasi esecuzione):
  - ultima stagione conclusa S = la più recente con almeno il 95% delle partite di prima divisione giocate in
    ogni campionato; calibrazione sulle 3 stagioni precedenti a S;
  - si stimano di nuovo ξ e penalità (Dixon-Coles), K e regressione (Elo) e il peso dell'ensemble, con le stesse
    griglie di evaluation.calibrate; peso degli xG e peso modello/mercato restano quelli in uso;
  - vecchi e nuovi parametri si confrontano sulla stagione S (walk-forward, nessuno dei due l'ha usata):
    si adottano i nuovi solo se la log-loss dell'ensemble migliora di almeno MIN_GAIN (la soglia del progetto);
  - l'esito si scrive una volta in data/regole/decisioni.json come «ricalibrazione-S».
"""
import json

import numpy as np
import pandas as pd

from .data import LEAGUES, SEASONS, league_history, load_matches, write_atomic
from .evaluation import (ELO_K_GRID, ELO_REGRESS_GRID, ENSEMBLE_GRID, HYPER_PATH, KEYS, L2_GRID, XI_GRID,
                         elo_predictions, log_loss, outcome_index, probs, walk_forward)

MIN_GAIN = 0.0005
COMPLETE = 0.95
N_CAL = 3


def last_completed_season(matches: pd.DataFrame) -> str:
    """Most recent season in which every top-flight league has at least COMPLETE of its n·(n−1) matches."""
    top = matches[matches.tier == 1]
    for s in reversed(SEASONS):
        ok = True
        for div in LEAGUES:
            g = top[(top.league == div) & (top.season == s)]
            n = len(set(g.home) | set(g.away))
            if n < 2 or len(g) < COMPLETE * n * (n - 1):
                ok = False
                break
        if ok:
            return s
    raise ValueError("nessuna stagione completa nei dati")


def _dc(matches, seasons, xi, l2):
    hist = matches[matches.season <= seasons[-1]]
    return pd.concat([walk_forward(league_history(hist, div), s, xi, l2) for div in LEAGUES for s in seasons],
                     ignore_index=True)


def _elo(matches, seasons, k, reg):
    hist = matches[matches.season <= seasons[-1]]
    p = elo_predictions(hist, seasons, k, reg)
    return p.merge(hist[KEYS + ["result"]], on=KEYS)


def calibrate_on(matches: pd.DataFrame, seasons: list) -> dict:
    grid = []
    for xi in XI_GRID:
        for l2 in L2_GRID:
            p = _dc(matches, seasons, xi, l2)
            grid.append((log_loss(probs(p, "model"), outcome_index(p)).mean(), xi, l2, p))
            print(f"  xi={xi:<6} l2={l2:<5} log-loss {grid[-1][0]:.5f}", flush=True)
    ll, xi, l2, dc = min(grid, key=lambda r: r[0])
    eg = []
    for k in ELO_K_GRID:
        for reg in ELO_REGRESS_GRID:
            p = _elo(matches, seasons, k, reg)
            eg.append((log_loss(probs(p, "elo"), outcome_index(p)).mean(), k, reg, p))
    _, k, reg, elo = min(eg, key=lambda r: r[0])
    both = dc.merge(elo[KEYS + ["elo_1", "elo_X", "elo_2"]], on=KEYS, how="inner")
    y = outcome_index(both)
    a = min(ENSEMBLE_GRID, key=lambda a: log_loss(a * probs(both, "model") + (1 - a) * probs(both, "elo"), y).mean())
    return {"xi": float(xi), "l2": float(l2), "elo_k": int(k), "elo_regress": float(reg), "ensemble_a": float(a)}


def holdout_loss(matches: pd.DataFrame, season: str, h: dict) -> tuple:
    dc = _dc(matches, [season], h["xi"], h["l2"])
    elo = _elo(matches, [season], h["elo_k"], h["elo_regress"])
    both = dc.merge(elo[KEYS + ["elo_1", "elo_X", "elo_2"]], on=KEYS, how="inner")
    P = h["ensemble_a"] * probs(both, "model") + (1 - h["ensemble_a"]) * probs(both, "elo")
    return float(log_loss(P, outcome_index(both)).mean()), int(len(both))


def run(apply: bool = True, matches: pd.DataFrame = None) -> dict:
    from . import decisioni
    matches = matches if matches is not None else load_matches()
    s = last_completed_season(matches)
    rule = f"ricalibrazione-{s}"
    if apply and rule in decisioni.load():
        prev = decisioni.load()[rule]
        return {**prev, "rule": rule, "verdict": "già decisa", "decision": prev.get("verdict")}
    i = SEASONS.index(s)
    cal = SEASONS[max(0, i - N_CAL):i]
    old = json.loads(HYPER_PATH.read_text())
    print(f"{rule}: calibrazione su {', '.join(cal)}, verifica su {s}", flush=True)
    new = calibrate_on(matches, cal)
    keys = ["xi", "l2", "elo_k", "elo_regress", "ensemble_a"]
    ll_old, n = holdout_loss(matches, s, {k: old[k] for k in keys})
    ll_new, _ = holdout_loss(matches, s, new)
    verdict = "ADOTTARE" if ll_new <= ll_old - MIN_GAIN else "SCARTARE"
    out = {"rule": rule, "verdict": verdict, "calibration_seasons": cal, "holdout": s, "n": n,
           "log_loss_old": round(ll_old, 6), "log_loss_new": round(ll_new, 6), "diff": round(ll_new - ll_old, 6),
           "old": {k: old[k] for k in keys}, "new": new}
    if apply:
        decisioni.record(rule, out)
        if verdict == "ADOTTARE":
            write_atomic(HYPER_PATH, json.dumps({**old, **new, "calibration_seasons": cal,
                                                 "recalibrated": rule}, indent=2))
    return out
