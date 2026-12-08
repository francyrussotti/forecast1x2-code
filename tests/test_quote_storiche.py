import numpy as np
import pandas as pd

from forecast1x2 import quote_storiche as qs


def _entry(t, price, active=True):
    return {"createdAt": t, "price": price, "limit": 100, "active": active, "exchangeMeta": None}


def test_snapshot_takes_the_last_price_before_each_moment():
    start = pd.Timestamp("2026-03-01T15:00:00Z")
    h = {"bookmakers": {"pinnacle": {"markets": {"1010": {"outcomes": {
        "1010": {"players": {"0": [_entry("2026-02-28T10:00:00+00:00", 1.90), _entry("2026-02-28T16:00:00+00:00", 1.95),
                                   _entry("2026-03-01T13:00:00+00:00", 2.00), _entry("2026-03-01T15:00:00+00:00", 9.9)]}},
        "999": {"players": {"0": [_entry("2026-02-28T10:00:00+00:00", 3.0)]}}}}}},   # outcome we do not keep
        "planetwin365.it": {"markets": {"1010": {"outcomes": {
            "1010": {"players": {"0": [_entry("2026-02-28T10:00:00+00:00", 2.10),
                                       _entry("2026-03-01T11:00:00+00:00", 2.2, active=False)]}}}}}}}}
    rows = pd.DataFrame(qs.snapshot(h, start)).set_index(["bookmaker", "moment"]).price
    assert rows[("pinnacle", "24h")] == 1.90          # 16:00 of the day before is after the 24-hour point
    assert rows[("pinnacle", "3h")] == 1.95
    assert rows[("pinnacle", "close")] == 2.00        # the price at kick-off itself is not the close
    assert rows[("planetwin365.it", "24h")] == 2.10
    assert np.isnan(rows[("planetwin365.it", "3h")])  # suspended
    assert set(pd.DataFrame(qs.snapshot(h, start)).outcome) == {"1010"}


def test_legs_and_decision_inputs():
    fx = pd.DataFrame({"fixtureId": ["a"], "league": ["I1"], "start": ["2026-03-01T15:00:00Z"]})
    rows = []
    for m, (o, u) in {"24h": (2.0, 1.85), "3h": (2.0, 1.85), "close": (1.80, 2.06)}.items():
        rows += [("a", "pinnacle", "1010", m, o), ("a", "pinnacle", "1011", m, u)]
    rows += [("a", "planetwin365.it", "1010", "24h", 2.20)]
    pr = pd.DataFrame(rows, columns=["fixtureId", "bookmaker", "outcome", "moment", "price"])
    d = qs.legs(fx, pr, pd.DataFrame({"fixtureId": ["a"], "hg": [2], "ag": [1]}))
    r = d[(d.outcome == "1010") & (d.moment == "24h")].iloc[0]
    assert r.won == 1.0 and 0.45 < r.p < 0.5 and 0.53 < r.p_close < 0.57
    assert r["planetwin365.it"] * r.p - 1 > 0.02       # a candidate under the rule
    assert r["planetwin365.it"] * r.p_close - 1 > 0.1  # and the line moved its way: positive CLV


def test_italian_books_and_exchange_commission_rule():
    rows = [{"slug": "snai.it"}, {"slug": "pinnacle"}, {"slug": "planetwin365.it"}, {"slug": "betfair-ex"},
            {"slug": "eurobet-it"}, {"slug": "bet365"}]
    assert qs.italian_books(rows) == ["betfair-ex", "eurobet-it", "snai.it"]   # already measured books left out
    assert qs.is_exchange("betfair-ex") and not qs.is_exchange("snai.it")


def test_download_books_retries_one_book_at_a_time(tmp_path, monkeypatch):
    import json as _json

    class R:
        def __init__(self, code, body):
            self.status_code, self._b, self.text = code, body, _json.dumps(body)

        def json(self):
            return self._b

    monkeypatch.setattr(qs, "DIR", tmp_path)
    monkeypatch.setattr(qs, "BOOKS_LIST", tmp_path / "b.json")
    monkeypatch.setattr(qs, "OTHER_PRICES", tmp_path / "o.csv")
    monkeypatch.setattr(qs, "FIXTURES", tmp_path / "f.csv")
    monkeypatch.setattr(qs, "PRICES", tmp_path / "p.csv")
    monkeypatch.setattr(qs, "BOOKS_PER_CALL", 2)
    pd.DataFrame({"fixtureId": ["f1"], "league": ["I1"], "start": ["2026-03-01T15:00:00Z"], "home": ["A"], "away": ["B"]}
                 ).to_csv(tmp_path / "f.csv", index=False)
    pd.DataFrame({"fixtureId": ["f1"], "bookmaker": ["pinnacle"], "outcome": ["101"], "moment": ["close"], "price": [2.0]}
                 ).to_csv(tmp_path / "p.csv", index=False)
    hist = {"bookmakers": {"good.it": {"markets": {"101": {"outcomes": {"101": {"players": {"0": [
        {"createdAt": "2026-03-01T10:00:00+00:00", "price": 2.1, "active": True}]}}}}}}}}

    def get(url, params, timeout):
        if url.endswith("/bookmakers"):
            return R(200, [{"slug": "bad.it"}, {"slug": "good.it"}, {"slug": "pinnacle"}])
        if "bad.it" in params["bookmakers"]:
            return R(400, {"error": "bookmaker non disponibile"})
        return R(200, hist)

    qs.download_books("k", get=get, sleep=lambda s: None)
    o = pd.read_csv(tmp_path / "o.csv", dtype={"fixtureId": str, "outcome": str})
    assert set(o.bookmaker) == {"good.it"} and o.price.max() == 2.1   # bad.it not marked done: asked again next time


def test_quarterly_window_downloads_and_writes_costs(tmp_path, monkeypatch):
    import json as _json
    from forecast1x2 import oddspapi

    class R:
        def __init__(self, body, code=200):
            self.status_code, self._b, self.text = code, body, _json.dumps(body)

        def json(self):
            return self._b

    ref = tmp_path / "ref.json"
    ref.write_text(_json.dumps({"tournaments": {"I1": 23, "E0": 17}}))
    monkeypatch.setattr(oddspapi, "REFERENCE", ref)
    for name, val in [("DIR", tmp_path), ("WINDOW_DIR", tmp_path / "w"), ("BOOKS_LIST", tmp_path / "b.json"),
                      ("COSTS", tmp_path / "costo.json")]:
        monkeypatch.setattr(qs, name, val)
    entry = lambda t, price: {"createdAt": t, "price": price, "active": True}

    def hist(books, start="2026-10-04T15:00:00+00:00"):
        out = {}
        for b, f in [("pinnacle", 1.0), ("planetwin365.it", 0.94), ("bet365.it", 0.96), ("snai.it", 0.95)]:
            if b in books:
                mk = {"101": {"outcomes": {o: {"players": {"0": [entry("2026-10-04T11:00:00+00:00", round(p * f, 3))]}}
                                           for o, p in [("101", 2.0), ("102", 3.6), ("103", 4.2)]}}}
                out[b] = {"markets": mk}
        return {"bookmakers": out}

    calls = []

    def get(url, params, timeout):
        path = url.split("/v4")[-1]
        calls.append((path, params.get("bookmakers")))
        if path == "/fixtures":
            return R([{"fixtureId": f"f{params['tournamentId']}", "startTime": "2026-10-04T15:00:00Z",
                       "participant1Name": "A", "participant2Name": "B"}])
        if path == "/bookmakers":
            return R([{"slug": "snai.it", "bookmakerName": "Snai IT"}, {"slug": "betfair-ex", "bookmakerName": "Betfair Exchange"}])
        if path == "/historical-odds":
            if params["bookmakers"] == "betfair-ex" and "outcomeId" not in params:
                return R({"error": "one outcome"}, 400)
            return R(hist(params["bookmakers"].split(",")))
        raise AssertionError(path)

    out = qs.download_window("k", now=pd.Timestamp("2026-11-18T03:00:00Z"), get=get, sleep=lambda s: None)
    assert [c for c in calls if c[0] == "/fixtures"] == [("/fixtures", None)] * 2   # 2 billable requests
    assert out["fixtures"] == 2 and out["period"] == "20/08/2026 - 17/11/2026"
    cost = {r["book"]: r["cost"] for r in out["books"] if r["market"] == "1X2"}
    assert cost["planetwin365.it"] > cost["snai.it"] > cost["bet365.it"] > 0
    assert _json.loads((tmp_path / "costo.json").read_text())["period"] == out["period"]
    n = len(calls)
    qs.download_window("k", now=pd.Timestamp("2026-11-18T03:00:00Z"), get=get, sleep=lambda s: None)
    assert len([c for c in calls[n:] if c[0] == "/historical-odds" and c[1] != "betfair-ex"]) == 0   # resumed: nothing to ask
