"""Le giocate fatte davvero dall'utente: esito, guadagno e CLV, con le stesse funzioni del registro dei consigli.

File: data/tips/mie_giocate.csv, una riga per partita giocata (gamba). Più gambe con lo stesso `schedina` formano
una multipla; `puntata` è quella dell'intera schedina (ripetuta su ogni gamba). Colonne:
  schedina   un identificativo qualsiasi (es. 2026-11-21-a)
  league     codice football-data (I1, E0, SP1, D1, F1, I2, E1, SP2, D2, F2)
  kickoff_utc  data e ora UTC del calcio d'inizio (2026-11-21T14:00:00Z)
  home, away   nomi come in football-data (gli stessi della dashboard)
  group, market  mercato come nella dashboard (es. 1X2 / 1, Under/Over / Over 2.5, Doppia chance / 1X)
  quota      quota presa
  puntata    euro sull'intera schedina
Una partita rinviata o annullata vale quota 1,00 (regolamento). CLV = quota presa × probabilità di chiusura − 1.
Comando: python -m forecast1x2 mie-giocate
"""
import numpy as np
import pandas as pd

from .data import ROOT

FILE = ROOT / "data" / "tips" / "mie_giocate.csv"
COLS = ["schedina", "league", "kickoff_utc", "home", "away", "group", "market", "quota", "puntata"]


def load(path=FILE) -> pd.DataFrame:
    return pd.read_csv(path, dtype={"schedina": str}) if path.exists() else pd.DataFrame(columns=COLS)


def settle(bets: pd.DataFrame, res: pd.DataFrame, params: dict) -> pd.DataFrame:
    """One row per slip: legs, total odds, stake, status, profit (euro) and CLV."""
    from .tracking import leg_results
    if bets.empty:
        return pd.DataFrame(columns=["schedina", "gambe", "quota", "puntata", "esito", "guadagno", "clv"])
    lr = leg_results(bets[["league", "kickoff_utc", "home", "away", "group", "market"]], res, params)
    b = pd.concat([bets.reset_index(drop=True), lr], axis=1)
    rows = []
    for sid, g in b.groupby("schedina", sort=False):
        stake = float(g.puntata.iloc[0])
        odds = np.where(g.played & g.won.isna(), 1.0, g.quota)   # refunded leg: odds 1.00
        if (g.won == 0).any():
            status, profit = "persa", -stake
        elif g.played.all():
            status, profit = "vinta", stake * (float(np.prod(odds)) - 1)
        else:
            status, profit = "aperta", np.nan
        cp = g.close_prob_power if "close_prob_power" in g and g.close_prob_power.notna().all() else g.close_prob
        clv = float(np.prod(g.quota * cp)) - 1 if cp.notna().all() else np.nan
        rows.append({"schedina": sid, "gambe": len(g), "quota": float(np.prod(g.quota)), "puntata": stake,
                     "esito": status, "guadagno": profit, "clv": clv})
    return pd.DataFrame(rows)


def report(path=FILE) -> str:
    from .markets import load_params
    from .tracking import results_table
    bets = load(path)
    if bets.empty:
        return f"Nessuna giocata in {path.relative_to(ROOT)}: aggiungile lì (colonne nel commento di mybets.py)."
    s = settle(bets, results_table(), load_params())
    done = s[s.esito.isin(["vinta", "persa"])]
    lines = [s.to_string(index=False, float_format=lambda x: f"{x:.2f}"), ""]
    if len(done):
        roi = done.guadagno.sum() / done.puntata.sum()
        lines.append(f"chiuse: {len(done)} schedine, vinte {(done.esito == 'vinta').sum()}, giocati "
                     f"{done.puntata.sum():.2f} €, guadagno {done.guadagno.sum():+.2f} € ({100 * roi:+.1f}%), "
                     f"CLV medio {100 * done.clv.mean():+.1f}% (positivo = hai preso quote migliori della chiusura)")
    return "\n".join(lines)
