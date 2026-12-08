import json

import pandas as pd

from forecast1x2 import sofascore as so

NAMES = {"I1": {"Milan", "Inter", "Napoli", "Torino"}}


def match(mid, ko, home="AC Milan", away="Inter"):
    pl = lambda n, pos, sub=False: {"player": {"name": n, "position": pos, "proposedMarketValueRaw": {"value": 1}},
                                    "substitute": sub}
    return {"type": "match", "id": mid, "uniqueTournamentId": 23, "startTime": ko, "homeTeam": home, "awayTeam": away,
            "lineups": {"confirmed": False,
                        "home": {"players": [pl("A", "G"), pl("B", "D", True)],
                                 "missingPlayers": [{"player": {"name": "C", "position": "F"}, "type": "missing",
                                                     "description": "Knee Injury", "expectedEndDate": "2026-12-01T00:00:00+00:00"}]},
                        "away": {"players": [pl("D", "M")], "missingPlayers": []}}}


def test_rows_starters_and_missing():
    r = so._rows([{"type": "tournament"}, match(1, "2026-11-22T14:00:00Z")], "s", "elenco", NAMES)
    assert list(r.status) == ["titolare", "missing", "titolare"]          # substitute skipped
    assert set(r.home) == {"Milan"} and r.expected_return.iloc[1] == "2026-12-01"


def test_plan_list_then_today():
    now = pd.Timestamp("2026-11-22 08:17", tz="UTC")
    assert so._plan(now, {})[0] == "elenco"                               # nothing known yet
    st = {"matches": {"1": "2026-11-22T14:00:00Z", "2": "2026-11-23T19:45:00Z"}, "last_list": "2026-11-21T08:00:00+00:00"}
    kind, payload = so._plan(now, st)
    assert kind == "oggi" and payload["matchIds"] == ["1"]
    assert so._plan(now, {**st, "last_today": "2026-11-22"})[0] is None   # once a day
    assert so._plan(now.replace(hour=5), st)[0] is None
    assert so._plan(now, {**st, "last_list": "2026-11-18T08:00:00+00:00"})[0] == "elenco"   # list too old


class Resp:
    def __init__(self, data, code=200):
        self.data, self.status_code, self.text = data, code, json.dumps(data)

    def json(self):
        return self.data


def test_update_budget_and_snapshot(tmp_path, monkeypatch):
    monkeypatch.setenv("APIFY_TOKEN", "SEGRETO")
    now = pd.Timestamp("2026-11-21 08:17", tz="UTC")
    kw = dict(state_path=tmp_path / "s.json", directory=tmp_path / "abs", names=NAMES)
    assert so.update_sofascore(now, lambda *a, **k: Resp([match(1, "2026-11-22T14:00:00Z")]), **kw) == []
    st = json.loads(kw["state_path"].read_text())
    assert st["matches"] == {"1": "2026-11-22T14:00:00Z"} and st["spent_usd"] == so.PRICE
    assert len(list((tmp_path / "abs").glob("sofascore_*.csv"))) == 1
    kw["state_path"].write_text(json.dumps({"month": "2026-11", "spent_usd": so.MONTHLY_CAP_USD}))
    w = so.update_sofascore(now, lambda *a, **k: 1 / 0, **kw)
    assert "tetto" in w[0]
    kw["state_path"].write_text("{}")
    w = so.update_sofascore(now, lambda *a, **k: Resp({"e": 1}, 401), **kw)
    assert "non scaricate" in w[0] and "SEGRETO" not in w[0]
