"""Formazioni probabili e indisponibili da Sofascore via Apify (zen-studio/sofascore-scraper): solo raccolta.

Sofascore copre tutte le squadre (Fantacalcio solo la Serie A e 37 squadre delle altre leghe) e per ogni
indisponibile dà motivo, rientro previsto e valore di mercato. Qui si salvano istantanee datate, come per
Fantacalcio, per il test delle assenze (README, sezione «Assenze»): il modello e il consigliere NON le usano.

Due tipi di esecuzione, per stare nel credito gratuito (0,0028 $ a partita con le formazioni):
  - elenco: le prossime partite dei 5 campionati maggiori (circa 60), al massimo ogni LIST_EVERY giorni o quando
    nessuna partita nota cade nei prossimi giorni; dà anche i codici Sofascore delle partite;
  - giorno della partita: dopo RUN_FROM_HOUR UTC, solo le partite di oggi già note, richieste per codice.
Tetto MONTHLY_CAP_USD in STATE (le quote di mercato hanno il loro, in apify_odds.py).
"""
import json
import os

import pandas as pd
import requests

from .data import ROOT, write_atomic, write_csv_atomic

ACTOR = "zen-studio~sofascore-scraper"
TOURNAMENTS = {"I1": 23, "E0": 17, "SP1": 8, "D1": 35, "F1": 34}   # controllati il 16/11/2026
PRICE = 0.0028                  # risultato (0,00199) + sezioni (0,00079)
MONTHLY_CAP_USD = 1.5
LIST_EVERY = pd.Timedelta(days=3)
LIST_MAX = 70
RUN_FROM_HOUR = 6
STATE = ROOT / "data" / "sofascore_state.json"
DIR = ROOT / "data" / "absences"
COLS = ["snapshot", "kind", "match_id", "league", "kickoff_utc", "home", "away", "confirmed", "side", "team",
        "player", "position", "status", "description", "expected_return", "market_value_eur"]


def _rows(items: list, snapshot: str, kind: str, names: dict) -> pd.DataFrame:
    from .apify_odds import map_name
    league_of = {v: k for k, v in TOURNAMENTS.items()}
    rows = []
    for it in items:
        if it.get("type") != "match":
            continue
        lg = league_of.get(it.get("uniqueTournamentId"))
        lu = it.get("lineups") or {}
        if lg is None or not lu:
            continue
        cand = names.get(lg, set())
        home, away = map_name(it.get("homeTeam", ""), cand), map_name(it.get("awayTeam", ""), cand)
        base = {"snapshot": snapshot, "kind": kind, "match_id": it.get("id"), "league": lg,
                "kickoff_utc": it.get("startTime"), "home": home, "away": away, "confirmed": bool(lu.get("confirmed"))}
        for side, team in (("home", home or it.get("homeTeam")), ("away", away or it.get("awayTeam"))):
            s = lu.get(side) or {}
            for p in s.get("players", []):
                if p.get("substitute"):
                    continue
                pl = p.get("player") or {}
                rows.append({**base, "side": side, "team": team, "player": pl.get("name"), "position": pl.get("position"),
                             "status": "titolare", "description": "", "expected_return": "",
                             "market_value_eur": (pl.get("proposedMarketValueRaw") or {}).get("value")})
            for m in s.get("missingPlayers", []):
                pl = m.get("player") or {}
                rows.append({**base, "side": side, "team": team, "player": pl.get("name"), "position": pl.get("position"),
                             "status": m.get("type", "missing"), "description": m.get("description", ""),
                             "expected_return": (m.get("expectedEndDate") or "")[:10],
                             "market_value_eur": (pl.get("proposedMarketValueRaw") or {}).get("value")})
    return pd.DataFrame(rows, columns=COLS)


def _plan(now: pd.Timestamp, state: dict) -> tuple:
    """('elenco', payload) | ('oggi', payload) | (None, reason)."""
    known = state.get("matches", {})
    soon = [i for i, m in known.items() if now < pd.Timestamp(m) <= now + pd.Timedelta(days=4)]
    last_list = state.get("last_list")
    if not soon or not last_list or now - pd.Timestamp(last_list) >= LIST_EVERY:
        return "elenco", {"tournamentIds": [str(t) for t in TOURNAMENTS.values()], "tournamentMatches": "next",
                          "tournamentSections": ["seasonInfo"], "matchSections": ["details", "lineups"],
                          "maxItems": LIST_MAX}
    today = now.strftime("%Y-%m-%d")
    if now.hour < RUN_FROM_HOUR or state.get("last_today") == today:
        return None, "non serve ora"
    ids = [i for i, m in known.items() if pd.Timestamp(m) > now and pd.Timestamp(m).strftime("%Y-%m-%d") == today]
    if not ids:
        return None, "nessuna partita nota oggi"
    return "oggi", {"matchIds": ids, "matchSections": ["details", "lineups"], "maxItems": len(ids)}


def update_sofascore(now: pd.Timestamp = None, post=requests.post, state_path=STATE, directory=DIR,
                     names: dict = None) -> list:
    from .apify_odds import API, TOKEN_ENV, team_names
    now = now if now is not None else pd.Timestamp.now(tz="UTC")
    token = os.environ.get(TOKEN_ENV, "").strip()
    if not token:
        return []
    state = json.loads(state_path.read_text()) if state_path.exists() else {}
    month = now.strftime("%Y-%m")
    if state.get("month") != month:
        state.update(month=month, spent_usd=0.0)
    kind, payload = _plan(now, state)
    if kind is None:
        print(f"Sofascore: {payload} (speso questo mese {state.get('spent_usd', 0):.2f} $)")
        return []
    expected = payload["maxItems"] * PRICE
    if state.get("spent_usd", 0) + expected > MONTHLY_CAP_USD:
        return [f"Sofascore: tetto mensile di {MONTHLY_CAP_USD} $ raggiunto ({state['spent_usd']:.2f} $)"]
    state["last_list" if kind == "elenco" else "last_today"] = (now.isoformat(timespec="seconds") if kind == "elenco"
                                                                 else now.strftime("%Y-%m-%d"))
    try:
        r = post(API.format(actor=ACTOR), json=payload, headers={"Authorization": f"Bearer {token}"},
                 params={"timeout": 280, "format": "json", "clean": "true"}, timeout=300)
        if r.status_code >= 300:
            raise RuntimeError(f"HTTP {r.status_code} {r.text[:200]}")
        items = r.json()
    except (requests.RequestException, RuntimeError, ValueError) as e:
        write_atomic(state_path, json.dumps(state, indent=1))
        return [f"Sofascore: formazioni non scaricate ({e})"]
    matches = [it for it in items if it.get("type") == "match"]
    state["spent_usd"] = round(state.get("spent_usd", 0) + len(matches) * PRICE, 4)
    known = {i: k for i, k in state.get("matches", {}).items() if pd.Timestamp(k) > now - pd.Timedelta(days=1)}
    known.update({str(it["id"]): it["startTime"] for it in matches if it.get("id") and it.get("startTime")})
    state["matches"] = known
    write_atomic(state_path, json.dumps(state, indent=1))
    snap = now.strftime("%Y-%m-%dT%H%MZ")
    rows = _rows(matches, now.isoformat(timespec="seconds"), kind, names if names is not None else team_names())
    directory.mkdir(parents=True, exist_ok=True)
    write_csv_atomic(rows, directory / f"sofascore_{snap}.csv")
    print(f"Sofascore ({kind}): {len(matches)} partite, {int((rows.status == 'titolare').sum())} titolari probabili, "
          f"{int((rows.status != 'titolare').sum())} indisponibili; speso {state['spent_usd']:.2f} $ su {MONTHLY_CAP_USD}")
    return []
