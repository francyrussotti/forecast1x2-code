import numpy as np
import pandas as pd

from forecast1x2 import shadow as sh


def row(home, ko, b, s):
    return {"league": "I1", "kickoff_utc": ko, "home": home, "away": home + "x",
            "base_1": b[0], "base_X": b[1], "base_2": b[2], "shots_1": s[0], "shots_X": s[1], "shots_2": s[2]}


def test_record_once_and_only_before_kickoff(tmp_path):
    p = tmp_path / "reg.csv"
    now = pd.Timestamp("2026-11-20 10:00", tz="UTC")
    rows = [row("A", "2026-11-21T14:00:00Z", (.5, .3, .2), (.6, .25, .15)),
            row("B", "2026-11-20T09:00:00Z", (.4, .3, .3), (.4, .3, .3))]   # already started: not logged
    assert sh.record(rows, now, p) == 1
    later = [row("A", "2026-11-21T14:00:00Z", (.1, .1, .8), (.1, .1, .8))]   # same match again: first row kept
    assert sh.record(later, now + pd.Timedelta(hours=5), p) == 0
    reg = sh.load_register(p)
    assert len(reg) == 1 and reg.base_1.iloc[0] == .5 and reg.rule.iloc[0] == sh.RULE


def test_evaluate_verdicts(monkeypatch):
    n = 40
    ko = pd.date_range("2026-11-21 14:00", periods=n, freq="2D", tz="UTC")
    reg = pd.DataFrame({"league": "I1", "home": [f"T{i}" for i in range(n)], "away": [f"U{i}" for i in range(n)],
                        "kickoff_utc": ko.strftime("%Y-%m-%dT%H:%M:%SZ"),
                        "base_1": .5, "base_X": .3, "base_2": .2, "shots_1": .6, "shots_X": .25, "shots_2": .15})
    matches = pd.DataFrame({"league": "I1", "date": ko.tz_localize(None).normalize(), "home": reg.home,
                            "away": reg.away, "result": "H"})
    r = sh.evaluate(reg, matches)
    assert r["n"] == n and r["verdict"].startswith("in corso")
    assert np.isclose(r["diff"], np.log(.5) - np.log(.6))   # shots always better here
    monkeypatch.setattr(sh, "DECISION_N", 30)
    assert sh.evaluate(reg, matches)["verdict"] == "ADOTTARE"
    worse = reg.assign(shots_1=.45, shots_X=.32, shots_2=.23)
    assert sh.evaluate(worse, matches)["verdict"] == "SCARTARE"
    assert sh.evaluate(reg.iloc[:0], matches)["n"] == 0


def test_shot_xg_formula(monkeypatch):
    m = pd.DataFrame({"league": ["I1"], "season": ["2627"], "date": [pd.Timestamp("2026-10-01")], "home": ["A"],
                      "away": ["B"], "hxg": [9.0], "axg": [9.0]})
    shots = pd.DataFrame({"league": ["I1"], "season": ["2627"], "date": [pd.Timestamp("2026-10-01")], "home": ["A"],
                          "away": ["B"], "hs": [10], "as_": [4], "hst": [5], "ast": [2]})
    monkeypatch.setattr(sh, "shots_table", lambda _: shots)
    out = sh.with_shot_xg(m)
    assert np.isclose(out.hxg.iloc[0], sh.SHOT_A * 5 + sh.SHOT_B * 5)
    assert np.isclose(out.axg.iloc[0], sh.SHOT_A * 2 + sh.SHOT_B * 2)
