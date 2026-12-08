import json

import pandas as pd

from forecast1x2 import decisioni, ricalibrazione as rc


def _matches(seasons_full, season_partial=None):
    rows = []
    teams = ["A", "B", "C"]
    for div in rc.LEAGUES:
        for s in seasons_full + ([season_partial] if season_partial else []):
            pairs = [(h, a) for h in teams for a in teams if h != a]
            if s == season_partial:
                pairs = pairs[:3]
            rows += [{"league": div, "season": s, "tier": 1, "home": h, "away": a} for h, a in pairs]
    return pd.DataFrame(rows)


def test_last_completed_season_skips_the_one_in_progress():
    assert rc.last_completed_season(_matches(["2425", "2526"], "2627")) == "2526"


def test_adopts_only_with_the_gain_and_records_once(tmp_path, monkeypatch):
    hp = tmp_path / "hyper.json"
    hp.write_text(json.dumps({"xi": 0.002, "l2": 0.25, "elo_k": 15, "elo_regress": 0.1, "ensemble_a": 0.6, "w": 0.0}))
    monkeypatch.setattr(rc, "HYPER_PATH", hp)
    monkeypatch.setattr(decisioni, "FILE", tmp_path / "d.json")
    monkeypatch.setattr(rc, "last_completed_season", lambda m: "2526")
    new = {"xi": 0.003, "l2": 0.1, "elo_k": 20, "elo_regress": 0.2, "ensemble_a": 0.7}
    monkeypatch.setattr(rc, "calibrate_on", lambda m, seasons: new)
    losses = {0.002: 0.9900, 0.003: 0.9898}   # new better by 0.0002 < 0.0005: kept the old ones
    monkeypatch.setattr(rc, "holdout_loss", lambda m, s, h: (losses[h["xi"]], 1752))
    out = rc.run(apply=True, matches=pd.DataFrame())
    assert out["verdict"] == "SCARTARE" and out["calibration_seasons"] == ["2223", "2324", "2425"]
    assert json.loads(hp.read_text())["xi"] == 0.002
    assert rc.run(apply=True, matches=pd.DataFrame())["verdict"] == "già decisa"
    # next season, a real gain: adopted, and the other settings are kept
    monkeypatch.setattr(rc, "last_completed_season", lambda m: "2627")
    losses[0.003] = 0.9890
    out = rc.run(apply=True, matches=pd.DataFrame())
    h = json.loads(hp.read_text())
    assert out["verdict"] == "ADOTTARE" and h["xi"] == 0.003 and h["w"] == 0.0 and h["recalibrated"] == "ricalibrazione-2627"
    assert set(decisioni.load(tmp_path / "d.json")) == {"ricalibrazione-2526", "ricalibrazione-2627"}
