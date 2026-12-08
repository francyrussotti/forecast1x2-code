"""Assenze (infortuni, squalifiche, diffidati) da Fantacalcio.it: raccolta storica e indice per squadra.

Le pagine mostrano solo lo stato di oggi, senza storico: per poter verificare un giorno se le assenze
migliorano le previsioni bisogna salvarle noi, a ogni controllo, con data e ora. Qui c'è solo la raccolta e un
indice descrittivo; il modello NON usa queste informazioni (vedi README, sezione «Assenze»).
Le usa solo il consigliere, come controllo di freschezza: una partita con un titolare assente annunciato dopo le
quote da cui vengono le probabilità esce dalle schedine (la probabilità è vecchia, non la si corregge a occhio).

Fonti (HTML pubblico, nessun login):
  - /indisponibili-serie-a       tutte le 20 squadre di Serie A (infortunati, squalificati, diffidati)
  - /indisponibili-euro-leghe    37 squadre delle 5 leghe (selezione fissa del sito, non tutte le squadre)
  - /statistiche-serie-a, /statistiche-euro-leghe   gol, assist, presenze e fantamedia per giocatore

I dati sono di terzi: restano nel repository privato (data/absences/), mai in quello pubblico.
"""
import hashlib
import re
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import requests
from bs4 import BeautifulSoup

from .data import ROOT, DataError

DIR = ROOT / "data" / "absences"
BASE = "https://www.fantacalcio.it"
PAGES = {   # nome → (percorso, campionato di default per le pagine di un solo campionato)
    "indisponibili_serie_a": ("/indisponibili-serie-a", "I1"),
    "indisponibili_euro": ("/indisponibili-euro-leghe", None),
}
STATS_PAGES = {"statistiche_serie_a": ("/statistiche-serie-a", "I1"), "statistiche_euro": ("/statistiche-euro-leghe", None)}
CHAMPIONSHIP = {"21": "I1", "8": "E0", "23": "SP1", "22": "D1", "24": "F1"}
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; forecast1x2/1.0)"}
TIMEOUT = 40
ABS_COLUMNS = ["league", "team_id", "team", "canonical", "player", "status", "description"]

# Nomi italiani di Fantacalcio → nomi di football-data. Quelli uguali (Inter, Roma, Arsenal…) si trovano da soli.
NAME_MAP = {
    "Athletic Bilbao": "Ath Bilbao", "Atletico Madrid": "Ath Madrid", "Barcellona": "Barcelona", "Real Sociedad": "Sociedad",
    "Manchester City": "Man City", "Manchester United": "Man United", "Nottingham Forest": "Nott'm Forest",
    "Bayer Leverkusen": "Leverkusen", "Bayern Monaco": "Bayern Munich", "Borussia Dortmund": "Dortmund",
    "Eintracht": "Ein Frankfurt", "Lipsia": "RB Leipzig", "Stoccarda": "Stuttgart", "Borussia M'gladbach": "M'gladbach",
    "Olympique Marsiglia": "Marseille", "Paris Saint-Germain": "Paris SG", "Racing Strasburgo": "Strasbourg",
    "Olympique Lione": "Lyon", "Verona": "Verona", "Hellas Verona": "Verona", "Celta Vigo": "Celta",
    "Rayo Vallecano": "Vallecano", "Espanyol": "Espanol", "Colonia": "FC Koln", "Amburgo": "Hamburg",
    "Magonza": "Mainz", "Friburgo": "Freiburg", "Norimberga": "Nurnberg", "Brema": "Werder Bremen",
}


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "").replace("\xa0", " ")).strip()


def canonical_name(name: str, known: set) -> str:
    """Nome football-data della squadra, o stringa vuota se non lo si riconosce (non blocca la raccolta)."""
    for cand in (NAME_MAP.get(name), name):
        if cand and cand in known:
            return cand
    return ""


def known_teams() -> dict:
    """Squadre per campionato dalla stagione corrente di football-data (data/raw)."""
    out = {}
    files = sorted((ROOT / "data" / "raw").glob("*_*.csv"))
    for league in ("I1", "E0", "SP1", "D1", "F1"):
        names = set()
        for f in [f for f in files if f.name.endswith(f"_{league}.csv")][-2:]:   # ultime due stagioni (promosse incluse)
            try:
                df = pd.read_csv(f, encoding="latin-1", usecols=["HomeTeam", "AwayTeam"])
            except (ValueError, OSError):
                continue
            names |= set(df.HomeTeam.dropna()) | set(df.AwayTeam.dropna())
        out[league] = names
    return out


def parse_absences(html: str, default_league: str = None) -> pd.DataFrame:
    """Una riga per giocatore: league, team_id (id della squadra sul sito), team, player, status, description."""
    soup = BeautifulSoup(html, "html.parser")
    rows = []
    for card in soup.select("div.team-card"):
        team = _norm(card.select_one(".team-name").get_text()) if card.select_one(".team-name") else ""
        league = CHAMPIONSHIP.get(card.get("data-filter-championship-id", ""), default_league)
        if not team or not league:
            continue
        team_id = (card.get("id") or "").replace("team-", "")
        for i, col in enumerate(card.select("div.row > div.col")):
            status = "infortunato" if i == 0 else None   # la prima colonna è quella degli infortunati
            for el in col.find_all(["header", "ul"]):
                if el.name == "header":   # un'intestazione può aprire più sezioni (squalificati e diffidati stanno insieme)
                    lab = el.select_one("strong.label, a.label")
                    text = _norm((lab.get("aria-label") or lab.get_text()) if lab else "").lower()
                    for prefix, st in (("infortun", "infortunato"), ("squalific", "squalificato"), ("diffid", "diffidato")):
                        if text.startswith(prefix):
                            status = st
                    continue
                for li in el.find_all("li", recursive=False):
                    name = li.select_one(".item-name")
                    if not name or not status or _norm(name.get_text()).lower() == "nessuno":
                        continue
                    desc = li.select_one(".item-description")
                    rows.append({"league": league, "team_id": team_id, "team": team, "player": _norm(name.get_text()), "status": status,
                                 "description": _norm(desc.get_text()) if desc else ""})
    return pd.DataFrame(rows, columns=["league", "team_id", "team", "player", "status", "description"])


def parse_stats(html: str, default_league: str = None) -> pd.DataFrame:
    """Statistiche per giocatore (stagione mostrata dalla pagina): presenze, fantamedia, gol, assist, ruolo."""
    soup = BeautifulSoup(html, "html.parser")
    out = []
    for tr in soup.select("tr.player-row"):
        league = CHAMPIONSHIP.get(tr.get("data-filter-championship-id", ""), default_league)
        cells = {td.get("data-col-key"): _norm(td.get_text()) for td in tr.find_all(["td", "th"]) if td.get("data-col-key")}
        team_cell = tr.select_one("td.player-team")
        team = _norm(team_cell.get("data-value", "")) if team_cell else ""

        def num(key):
            v = cells.get(key, "").replace(",", ".").split("/")[0].strip()
            try:
                return float(v)
            except ValueError:
                return None
        out.append({"league": league, "team_id": tr.get("data-filter-team-id", ""), "team": team, "player": _norm(tr.get("data-filter-keywords", "")),
                    "role": tr.get("data-filter-role-classic", ""), "games": num("pg"), "fm": num("mfv"), "mv": num("mv"),
                    "goals": num("gol"), "assists": num("ass"), "yellow": num("amm"), "red": num("esp")})
    return pd.DataFrame(out, columns=["league", "team_id", "team", "player", "role", "games", "mv", "fm", "goals", "assists", "yellow", "red"])


def fetch(path: str) -> str:
    try:
        r = requests.get(BASE + path, headers=HEADERS, timeout=TIMEOUT)
    except requests.RequestException as e:
        raise DataError(f"Fantacalcio {path}: richiesta fallita ({type(e).__name__})")
    if r.status_code != 200:
        raise DataError(f"Fantacalcio {path}: HTTP {r.status_code}")
    return r.text


def collect_absences() -> pd.DataFrame:
    """Serie A dalla pagina completa; le altre leghe dalla selezione di 37 squadre (le squadre di Serie A di quella
    pagina si ignorano, per non avere due versioni dello stesso stato)."""
    frames = []
    for name, (path, default) in PAGES.items():
        df = parse_absences(fetch(path), default)
        if name == "indisponibili_euro":
            df = df[df.league != "I1"]
        frames.append(df)
    out = pd.concat(frames, ignore_index=True)
    if out.empty:
        raise DataError("Fantacalcio: nessuna assenza letta (struttura della pagina cambiata?)")
    known = known_teams()
    out["canonical"] = [canonical_name(t, known.get(lg, set())) for t, lg in zip(out.team, out.league)]
    return out[ABS_COLUMNS].sort_values(["league", "team", "status", "player"]).reset_index(drop=True)


def collect_stats(absences: pd.DataFrame = None) -> pd.DataFrame:
    """Statistiche per giocatore. La pagina della Serie A indica la squadra con una sigla (BOL): il nome si ricava
    dall'id della squadra, uguale a quello delle pagine delle assenze."""
    frames = []
    for name, (path, default) in STATS_PAGES.items():
        df = parse_stats(fetch(path), default)
        if name == "statistiche_euro":
            df = df[df.league != "I1"]
        frames.append(df)
    out = pd.concat(frames, ignore_index=True)
    if out.empty:
        raise DataError("Fantacalcio: nessuna statistica letta (struttura della pagina cambiata?)")
    if absences is not None and not absences.empty:
        names = {(r.league, r.team_id): r.team for r in absences.drop_duplicates(["league", "team_id"]).itertuples()}
        out["team"] = [names.get((lg, tid), t) for lg, tid, t in zip(out.league, out.team_id, out.team)]
    return out


OUTPUT = ROOT / "outputs" / "assenze_indice.csv"


def absence_index(absences: pd.DataFrame, stats: pd.DataFrame) -> pd.DataFrame:
    """Indice descrittivo per squadra (regola `assenze-v1`, fissata prima di guardare i risultati).

    Peso di un giocatore = quota dei gol + assist della sua squadra nelle statistiche della stagione in corso.
    Indice = somma dei pesi dei giocatori infortunati o squalificati (i diffidati non contano: giocano).
    I giocatori non trovati nelle statistiche pesano 0 e si contano in `non_trovati`. Non entra nel modello.
    """
    key = lambda df: df.assign(_k=df.player.str.lower().str.strip())
    st = key(stats)
    st["_w"] = st.goals.fillna(0) + st.assists.fillna(0)
    totals = st.groupby(["league", "team"])._w.sum()
    rows = []
    for (league, team), grp in key(absences).groupby(["league", "team"]):
        out = grp[grp.status.isin(["infortunato", "squalificato"])]
        weight = st[(st.league == league) & (st.team == team)].drop_duplicates("_k").set_index("_k")._w.astype(float)
        total = totals.get((league, team), 0)
        shares = out._k.map(weight).astype(float)
        rows.append({"league": league, "team": team, "canonical": grp.canonical.iloc[0], "assenti": len(out),
                     "non_trovati": int(shares.isna().sum()), "indice": round(float(shares.fillna(0).sum() / total), 4) if total else None})
    return pd.DataFrame(rows, columns=["league", "team", "canonical", "assenti", "non_trovati", "indice"])


# ------------------------------------------------------------------ titolari (regola `assenze-v2`)

STARTERS_OUT = ROOT / "outputs" / "assenze_titolari.csv"
STARTER_COLS = ["league", "team", "canonical", "player", "role", "games", "team_games", "mv", "goals", "assists",
                "ga_share", "status", "description", "since"]
MIN_SHARE = 0.5   # un titolare deve aver giocato almeno metà delle partite della squadra


def typical_lineup(stats: pd.DataFrame) -> pd.DataFrame:
    """Formazione tipo per squadra (regola `assenze-v2`, fissata il 16/11/2026 prima di guardare i risultati).

    Dalle presenze della stagione in corso: il portiere con più presenze e i 10 giocatori di movimento con più
    presenze (a parità: media voto più alta), purché abbiano giocato almeno metà delle partite della squadra
    (partite della squadra = presenze massime di un suo giocatore). Restituisce le righe dei titolari, con
    team_games e ga_share (quota dei gol + assist della squadra, la misura della regola v1)."""
    st = stats.dropna(subset=["games"]).copy()
    st["team_games"] = st.groupby(["league", "team"]).games.transform("max")
    st["_ga"] = st.goals.fillna(0) + st.assists.fillna(0)
    tot = st.groupby(["league", "team"])._ga.transform("sum")
    st["ga_share"] = (st._ga / tot.where(tot > 0)).round(4)
    st = st[st.games >= MIN_SHARE * st.team_games].sort_values(["games", "mv"], ascending=False)
    gk = st[st.role == "p"].groupby(["league", "team"]).head(1)
    out = st[st.role != "p"].groupby(["league", "team"]).head(10)
    return pd.concat([gk, out]).drop(columns="_ga").sort_values(["league", "team", "games"], ascending=[1, 1, 0])


def _when(path: Path) -> pd.Timestamp:
    return pd.Timestamp(datetime.strptime(path.stem.split("_", 1)[1], "%Y-%m-%dT%H%MZ"), tz="UTC")


def first_seen(directory: Path = DIR) -> dict:
    """(league, team, player in minuscolo) -> istantanea da cui il giocatore è assente senza interruzioni.

    Le istantanee si salvano a ogni cambiamento (controllo ogni 6 ore), quindi l'ora è quella del primo controllo
    che ha visto l'assenza. Chi era già assente nella prima istantanea ha la sua data (non si sa da quando)."""
    since, prev = {}, set()
    for f in sorted(directory.glob("assenze_*.csv")):
        df = pd.read_csv(f, dtype=str).fillna("")
        df = df[df.status.isin(["infortunato", "squalificato"])]
        now = set(zip(df.league, df.team, df.player.str.lower().str.strip()))
        t = _when(f)
        since = {k: (since[k] if k in prev else t) for k in now}
        prev = now
    return since


def missing_starters(absences: pd.DataFrame, stats: pd.DataFrame, since: dict = None) -> pd.DataFrame:
    """Titolari della formazione tipo oggi infortunati o squalificati, con la data da cui risultano assenti."""
    since = since or {}
    xi = typical_lineup(stats).assign(_k=lambda d: d.player.str.lower().str.strip())
    a = absences[absences.status.isin(["infortunato", "squalificato"])].assign(_k=lambda d: d.player.str.lower().str.strip())
    m = a.merge(xi.drop(columns="player"), on=["league", "team", "_k"], suffixes=("", "_st"))
    m["since"] = [since[k].isoformat() if k in since else "" for k in zip(m.league, m.team, m._k)]
    return m[STARTER_COLS].sort_values(["league", "team", "games"], ascending=[1, 1, 0]).reset_index(drop=True)


def rebuild_starters(directory: Path = DIR, out: Path = STARTERS_OUT) -> pd.DataFrame:
    """Titolari assenti dalle ultime istantanee salvate (senza rete)."""
    a, st = sorted(directory.glob("assenze_*.csv")), sorted(directory.glob("statistiche_*.csv"))
    if not a or not st:
        return pd.DataFrame(columns=STARTER_COLS)
    xi = missing_starters(pd.read_csv(a[-1], dtype={"team_id": str}).fillna(""), pd.read_csv(st[-1]), first_seen(directory))
    out.parent.mkdir(parents=True, exist_ok=True)
    xi.to_csv(out, index=False)
    return xi


def load_starters(path: Path = STARTERS_OUT) -> pd.DataFrame:
    if not path.exists():
        return pd.DataFrame(columns=STARTER_COLS)
    return pd.read_csv(path, dtype={"since": str}).fillna({"since": "", "description": ""})


def _digest(df: pd.DataFrame) -> str:
    return hashlib.sha1(df.to_csv(index=False).encode("utf-8")).hexdigest()


def save_snapshot(df: pd.DataFrame, prefix: str, directory: Path = DIR, now: datetime = None) -> Path:
    """Salva un'istantanea datata (UTC) solo se il contenuto è cambiato dall'ultima. Restituisce None se invariato."""
    directory.mkdir(parents=True, exist_ok=True)
    now = now or datetime.now(timezone.utc)
    previous = sorted(directory.glob(f"{prefix}_*.csv"))
    if previous and _digest(pd.read_csv(previous[-1], dtype=str).fillna("")) == _digest(df.astype(str).fillna("")):
        return None
    path = directory / f"{prefix}_{now:%Y-%m-%dT%H%MZ}.csv"
    df.to_csv(path, index=False)
    return path


def run_collect(directory: Path = DIR) -> int:
    """Comando `assenze`: istantanea delle assenze (a ogni cambiamento) e delle statistiche (idem)."""
    absences = collect_absences()
    p = save_snapshot(absences, "assenze", directory)
    print(f"assenze: {len(absences)} giocatori in {absences.team.nunique()} squadre "
          f"({absences.groupby('league').team.nunique().to_dict()}) → {p.name if p else 'invariato, nessun file nuovo'}")
    miss = absences[absences.canonical == ""].team.unique()
    if len(miss):
        print(f"ATTENZIONE: squadre senza nome football-data (aggiungile a NAME_MAP): {sorted(miss)}")
    try:
        stats = collect_stats(absences)
        q = save_snapshot(stats, "statistiche", directory)
        print(f"statistiche: {len(stats)} giocatori → {q.name if q else 'invariato, nessun file nuovo'}")
        idx = absence_index(absences, stats)
        OUTPUT.parent.mkdir(parents=True, exist_ok=True)
        idx.to_csv(OUTPUT, index=False)
        print(f"indice assenze: {len(idx)} squadre, non trovati nelle statistiche: {int(idx.non_trovati.sum())}")
        xi = missing_starters(absences, stats, first_seen(directory))
        xi.to_csv(STARTERS_OUT, index=False)
        print(f"titolari assenti (assenze-v2): {len(xi)} in {xi.team.nunique()} squadre")
    except DataError as e:   # le statistiche sono accessorie: non bloccano la raccolta delle assenze
        print(f"ATTENZIONE: {e}")
    return 0
