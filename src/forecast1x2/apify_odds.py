"""Quote di mercato fresche da Apify (zayne21/football-odds-comparison): probabilità «giuste» del giorno.

Perché: le probabilità del consigliere venivano solo dalle quote medie di football-data (fixtures.csv, di solito
del venerdì). Qui, una volta al giorno nei giorni con partite, si scaricano le quote di quel giorno dei 10
campionati (circa 30 bookmaker per partita, Planetwin365 compreso) con la probabilità senza margine calcolata
come mediana tra i bookmaker. markets.update_fair_odds le preferisce a quelle di football-data.

Costo (piano gratuito, 5 $ al mese): 0,005 $ a partita (prova del 16/11/2026: 0,14 $ per 20 partite di quote
più 13 risultati Sofascore). Tetto MONTHLY_CAP_USD, contato in STATE; oltre il tetto non si scarica e restano le
probabilità di football-data. Senza APIFY_TOKEN non fa nulla.
"""
import json
import os

import numpy as np
import pandas as pd
import requests

from .data import ROOT, write_atomic, write_csv_atomic

ACTOR = "zayne21~football-odds-comparison"
API = "https://api.apify.com/v2/acts/{actor}/run-sync-get-dataset-items"
TOKEN_ENV = "APIFY_TOKEN"
LEAGUE_URLS = {
    "I1": "https://www.flashscore.com/football/italy/serie-a/",
    "I2": "https://www.flashscore.com/football/italy/serie-b/",
    "E0": "https://www.flashscore.com/football/england/premier-league/",
    "E1": "https://www.flashscore.com/football/england/championship/",
    "SP1": "https://www.flashscore.com/football/spain/laliga/",
    "SP2": "https://www.flashscore.com/football/spain/laliga2/",
    "D1": "https://www.flashscore.com/football/germany/bundesliga/",
    "D2": "https://www.flashscore.com/football/germany/2-bundesliga/",
    "F1": "https://www.flashscore.com/football/france/ligue-1/",
    "F2": "https://www.flashscore.com/football/france/ligue-2/",
}
PRICE_PER_MATCH = 0.005
MONTHLY_CAP_USD = 3.0          # circa 2 $ previsti; 1,5 $ per Sofascore (sofascore.py): totale sotto i 5 $ gratuiti
MAX_MATCHES = 100              # un sabato pieno dei 10 campionati è circa 50 partite
RUN_FROM_HOUR = 6              # UTC: prima le quote del giorno sono ancora quelle della sera prima
MIN_NAME = 0.6                 # abbinamento dei nomi: somiglianza minima…
MIN_MARGIN = 0.1               # …e distacco minimo dal secondo candidato
STATE = ROOT / "data" / "apify_state.json"
RAW = ROOT / "data" / "raw" / "apify"
OUT = ROOT / "outputs" / "market_odds.csv"
OUT_COLS = ["league", "kickoff_utc", "home", "away", "p1", "px", "p2", "p_over", "pw_1", "pw_X", "pw_2",
            "pw_over", "pw_under", "bookmakers", "fetched_at"]


def _load(path, default):
    return json.loads(path.read_text()) if path.exists() else default


def team_names() -> dict:
    """League -> football-data team names of the current and previous season (promoted teams included)."""
    from .data import CURRENT_SEASON, SEASONS, load_matches
    m = load_matches()
    recent = m[m.season.isin(SEASONS[SEASONS.index(CURRENT_SEASON) - 1:])]
    return {lg: set(g.home) | set(g.away) for lg, g in recent.groupby("league")}


def map_name(name: str, candidates: set) -> str:
    """Our name for a Flashscore team name, or '' if not clearly identified."""
    from .oddspapi import name_score
    sc = sorted(((name_score(t, name), t) for t in candidates), reverse=True)
    if not sc or sc[0][0] < MIN_NAME or (len(sc) > 1 and sc[0][0] - sc[1][0] < MIN_MARGIN):
        return ""
    return sc[0][1]


def _outcome(item: dict, market: str, outcome: str, line=None):
    for mk in item.get("markets", []):
        if mk.get("market") == market and mk.get("period", "full_time") == "full_time" \
                and (line is None or mk.get("line") == line):
            for oc in mk.get("outcomes", []):
                if oc.get("outcome") == outcome:
                    return oc
    return None


def parse(items: list, names: dict) -> tuple:
    """Rows of OUT_COLS for the matches we can identify, and the names we could not."""
    by_url = {u: lg for lg, u in LEAGUE_URLS.items()}
    rows, missing = [], []
    for it in items:
        lg = by_url.get(it.get("leagueUrl"))
        if lg is None:
            continue
        home, away = map_name(it.get("homeTeam", ""), names.get(lg, set())), map_name(it.get("awayTeam", ""), names.get(lg, set()))
        if not home or not away or home == away:
            missing.append(f"{lg}: {it.get('homeTeam')} – {it.get('awayTeam')}")
            continue
        o = {k: _outcome(it, "1x2", k) for k in ("home", "draw", "away")}
        ov, un = _outcome(it, "over_under", "over", 2.5), _outcome(it, "over_under", "under", 2.5)
        if not all(o.values()) or not ov:
            continue
        pw = lambda oc: (oc or {}).get("odds", {}).get("Planetwin365", np.nan)
        rows.append({"league": lg, "kickoff_utc": pd.Timestamp(it["kickoff"]).strftime("%Y-%m-%dT%H:%M:%SZ"),
                     "home": home, "away": away, "p1": o["home"]["fairProbability"], "px": o["draw"]["fairProbability"],
                     "p2": o["away"]["fairProbability"], "p_over": ov["fairProbability"],
                     "pw_1": pw(o["home"]), "pw_X": pw(o["draw"]), "pw_2": pw(o["away"]), "pw_over": pw(ov),
                     "pw_under": pw(un), "bookmakers": it.get("bookmakerCount"), "fetched_at": it.get("scrapedAt")})
    return pd.DataFrame(rows, columns=OUT_COLS), missing


def run_actor(payload: dict, token: str, post=requests.post) -> list:
    r = post(API.format(actor=ACTOR), json=payload, headers={"Authorization": f"Bearer {token}"},
             params={"timeout": 280, "format": "json", "clean": "true"}, timeout=300)
    if r.status_code >= 300:   # message without headers: the token never appears
        raise RuntimeError(f"Apify {ACTOR}: HTTP {r.status_code} {r.text[:200]}")
    return r.json()


def due(now: pd.Timestamp, state: dict, kickoffs: pd.Series) -> str:
    """'' if not now; otherwise why: a day with matches still to start, after RUN_FROM_HOUR, not done yet."""
    today = now.strftime("%Y-%m-%d")
    if state.get("last_run_day") == today or now.hour < RUN_FROM_HOUR:
        return ""
    k = pd.to_datetime(kickoffs, utc=True)
    left = k[(k > now) & (k.dt.strftime("%Y-%m-%d") == today)]
    return f"{len(left)} partite oggi" if len(left) else ""


def update_market_odds(now: pd.Timestamp = None, post=requests.post, kickoffs: pd.Series = None,
                       state_path=STATE, out=OUT, raw_dir=RAW, names: dict = None) -> list:
    """Download today's market odds if due and within budget. Returns warnings."""
    now = now if now is not None else pd.Timestamp.now(tz="UTC")
    token = os.environ.get(TOKEN_ENV, "").strip()
    if not token:
        print("quote di mercato Apify: nessun APIFY_TOKEN, restano quelle di football-data")
        return []
    state = _load(state_path, {})
    month = now.strftime("%Y-%m")
    if state.get("month") != month:
        state = {"month": month, "spent_usd": 0.0, "last_run_day": state.get("last_run_day")}
    if kickoffs is None:
        kickoffs = upcoming_kickoffs()
    reason = due(now, state, kickoffs)
    if not reason:
        print(f"quote di mercato Apify: non serve ora (speso questo mese {state['spent_usd']:.2f} $)")
        return []
    n_today = int(reason.split()[0])
    if state["spent_usd"] + n_today * PRICE_PER_MATCH > MONTHLY_CAP_USD:
        return [f"Apify: tetto mensile di {MONTHLY_CAP_USD} $ raggiunto ({state['spent_usd']:.2f} $): "
                "probabilità di football-data"]
    payload = {"countries": ["IT", "GB"], "daysAhead": 0, "maxMatches": MAX_MATCHES, "leagues": list(LEAGUE_URLS.values()),
               "markets": ["1x2", "over_under"], "periods": ["full_time"], "statuses": ["scheduled"],
               "outputFormat": "match", "includeOpeningOdds": False}
    state["last_run_day"] = now.strftime("%Y-%m-%d")   # one attempt a day, even if it fails: never a costly retry loop
    try:
        items = run_actor(payload, token, post)
    except (requests.RequestException, RuntimeError, ValueError) as e:
        write_atomic(state_path, json.dumps(state, indent=1))
        return [f"Apify: quote non scaricate ({e}); probabilità di football-data"]
    state["spent_usd"] = round(state["spent_usd"] + len(items) * PRICE_PER_MATCH, 4)
    write_atomic(state_path, json.dumps(state, indent=1))
    raw_dir.mkdir(parents=True, exist_ok=True)
    (raw_dir / f"quote_{now:%Y-%m-%dT%H%MZ}.json").write_text(json.dumps(items, ensure_ascii=False))
    table, missing = parse(items, names if names is not None else team_names())
    old = pd.read_csv(out) if out.exists() else pd.DataFrame(columns=OUT_COLS)
    if len(old):   # keep only matches still to play; today's download replaces older rows of the same match
        old = old[pd.to_datetime(old.kickoff_utc, utc=True) > now]
        keys = set(zip(table.league, table.home, table.away))
        old = old[[k not in keys for k in zip(old.league, old.home, old.away)]]
    write_csv_atomic(pd.concat([old, table], ignore_index=True) if len(old) else table, out)
    print(f"quote di mercato Apify: {len(items)} partite scaricate, {len(table)} abbinate ({reason}); "
          f"speso questo mese {state['spent_usd']:.2f} $ su {MONTHLY_CAP_USD}")
    return [f"Apify: squadre non riconosciute: {'; '.join(missing)}"] if missing else []


def upcoming_kickoffs() -> pd.Series:
    """Kickoffs of the coming matches of all 10 leagues (calendar of the top 5 + football-data fixtures)."""
    from .data import RAW as DATA_RAW, PROCESSED, parse_fd_fixtures
    from .tips import kickoff_utc
    ks = []
    cal = PROCESSED / "fixtures.csv"
    if cal.exists():
        ks.append(pd.to_datetime(pd.read_csv(cal).kickoff_utc, utc=True))
    fd = DATA_RAW / "fd_fixtures.csv"
    if fd.exists():
        ks.append(kickoff_utc(parse_fd_fixtures(fd.read_bytes())))
    return pd.concat(ks, ignore_index=True).dropna() if ks else pd.Series(dtype="datetime64[ns, UTC]")
