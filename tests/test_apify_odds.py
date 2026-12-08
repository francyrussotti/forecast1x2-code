import json

import numpy as np
import pandas as pd

from forecast1x2 import apify_odds as ap
from forecast1x2.markets import UPCOMING_COLS, apply_market_odds

NAMES = {"I1": {"Milan", "Inter", "Roma", "Lazio", "Monza"}, "E0": {"Man City", "Man United", "Fulham"}}


def item(lg_url, home, away, ko="2026-11-21T14:00:00Z", p=(0.5, 0.27, 0.23), pover=0.52, pw=1.9):
    oc = lambda name, fp, odds: {"outcome": name, "fairProbability": fp, "odds": {"Planetwin365": odds, "bet365": odds}}
    return {"leagueUrl": lg_url, "homeTeam": home, "awayTeam": away, "kickoff": ko, "bookmakerCount": 30,
            "scrapedAt": "2026-11-21T08:00:00Z",
            "markets": [{"market": "1x2", "period": "full_time", "line": None,
                         "outcomes": [oc("home", p[0], pw), oc("draw", p[1], 3.4), oc("away", p[2], 4.0)]},
                        {"market": "over_under", "period": "full_time", "line": 2.5,
                         "outcomes": [oc("over", pover, 1.85), oc("under", 1 - pover, 1.95)]},
                        {"market": "over_under", "period": "full_time", "line": 1.5,
                         "outcomes": [oc("over", 0.8, 1.2), oc("under", 0.2, 4.5)]}]}


def test_parse_maps_names_and_reads_markets():
    items = [item(ap.LEAGUE_URLS["I1"], "AC Milan", "Inter"),
             item(ap.LEAGUE_URLS["E0"], "Manchester City", "Fulham"),
             item(ap.LEAGUE_URLS["I1"], "Sconosciuta FC", "Roma"),     # not identifiable: skipped and reported
             item("https://www.flashscore.com/football/brazil/serie-a/", "Flamengo", "Santos")]   # not our league
    t, missing = ap.parse(items, NAMES)
    assert list(zip(t.home, t.away)) == [("Milan", "Inter"), ("Man City", "Fulham")]
    r = t.iloc[0]
    assert (r.p1, r.px, r.p2, r.p_over) == (0.5, 0.27, 0.23, 0.52)   # Over 2.5, not 1.5
    assert r.pw_1 == 1.9 and r.pw_over == 1.85 and r.kickoff_utc == "2026-11-21T14:00:00Z"
    assert missing == ["I1: Sconosciuta FC – Roma"]


def test_due_once_a_day_after_six_with_matches_left():
    k = pd.Series(pd.to_datetime(["2026-11-21T14:00:00Z", "2026-11-22T14:00:00Z"], utc=True))
    now = pd.Timestamp("2026-11-21 08:17", tz="UTC")
    assert ap.due(now, {}, k) == "1 partite oggi"
    assert ap.due(now.replace(hour=5), {}, k) == ""                         # too early
    assert ap.due(now, {"last_run_day": "2026-11-21"}, k) == ""             # already done today
    assert ap.due(pd.Timestamp("2026-11-20 08:17", tz="UTC"), {}, k) == ""   # no match that day


class Resp:
    def __init__(self, data, code=200):
        self.data, self.status_code, self.text = data, code, json.dumps(data)

    def json(self):
        return self.data


def test_update_budget_failure_and_output(tmp_path, monkeypatch):
    monkeypatch.setenv(ap.TOKEN_ENV, "SEGRETO")
    paths = dict(state_path=tmp_path / "s.json", out=tmp_path / "m.csv", raw_dir=tmp_path / "raw", names=NAMES)
    k = pd.Series(pd.to_datetime(["2026-11-21T14:00:00Z"] * 3, utc=True))
    now = pd.Timestamp("2026-11-21 08:17", tz="UTC")
    calls = []

    def post(url, json=None, headers=None, params=None, timeout=None):
        calls.append(json)
        return Resp([item(ap.LEAGUE_URLS["I1"], "AC Milan", "Inter")])
    assert ap.update_market_odds(now, post, k, **paths) == []
    assert len(calls) == 1 and calls[0]["daysAhead"] == 0
    st = json.loads(paths["state_path"].read_text())
    assert st["spent_usd"] == ap.PRICE_PER_MATCH and st["last_run_day"] == "2026-11-21"
    assert pd.read_csv(paths["out"]).home.tolist() == ["Milan"]
    assert ap.update_market_odds(now.replace(hour=12), post, k, **paths) == [] and len(calls) == 1   # once a day
    # over budget: no call
    paths["state_path"].write_text(json.dumps({"month": "2026-11", "spent_usd": ap.MONTHLY_CAP_USD}))
    w = ap.update_market_odds(now + pd.Timedelta(days=1), post, k + pd.Timedelta(days=1), **paths)
    assert "tetto" in w[0] and len(calls) == 1
    # failure: one attempt, then football-data; the token never appears in the message
    paths["state_path"].write_text(json.dumps({}))
    w = ap.update_market_odds(now, lambda *a, **kw: Resp({"error": "x"}, 401), k, **paths)
    assert "football-data" in w[0] and "SEGRETO" not in w[0]
    assert json.loads(paths["state_path"].read_text())["last_run_day"] == "2026-11-21"


def test_no_token_no_call(monkeypatch, tmp_path):
    monkeypatch.delenv(ap.TOKEN_ENV, raising=False)
    assert ap.update_market_odds(post=lambda *a, **k: 1 / 0, kickoffs=pd.Series(dtype=float),
                                 state_path=tmp_path / "s.json") == []


def test_apply_market_odds_prefers_fresh_and_adds_missing():
    params = {"rho": -0.05, "nu": 1.0}
    now = pd.Timestamp("2026-11-21 09:00", tz="UTC")
    fd = pd.DataFrame([{"league": "I1", "kickoff_utc": "2026-11-21T14:00:00Z", "home": "Milan", "away": "Inter",
                        "p1": 0.4, "p2": 0.33, "p_over": 0.5, "rate_home": 1.3, "rate_away": 1.2, "exp_home": 1.3,
                        "exp_away": 1.2, "odds_fetched_at": "2026-11-20T18:00:00+00:00", "odds_source": "football-data"}],
                      columns=UPCOMING_COLS)
    mk = pd.DataFrame([{"league": "I1", "kickoff_utc": "2026-11-21T14:00:00Z", "home": "Milan", "away": "Inter",
                        "p1": 0.5, "px": 0.27, "p2": 0.23, "p_over": 0.52, "fetched_at": "2026-11-21T08:00:00Z"},
                       {"league": "I1", "kickoff_utc": "2026-11-21T17:00:00Z", "home": "Roma", "away": "Lazio",
                        "p1": 0.45, "px": 0.28, "p2": 0.27, "p_over": 0.48, "fetched_at": "2026-11-21T08:00:00Z"},
                       {"league": "I1", "kickoff_utc": "2026-11-21T08:00:00Z", "home": "Monza", "away": "Roma",
                        "p1": 0.4, "px": 0.3, "p2": 0.3, "p_over": 0.5, "fetched_at": "2026-11-21T07:00:00Z"}])  # started
    t = apply_market_odds(fd, mk, now, params)
    assert list(t.home) == ["Milan", "Roma"] and set(t.odds_source) == {"apify"}
    r = t.iloc[0]
    assert r.p1 == 0.5 and r.odds_fetched_at.startswith("2026-11-21T08:00") and r.rate_home > r.rate_away
    assert np.isfinite(t[["rate_home", "rate_away", "exp_home", "exp_away"]].to_numpy()).all()
