import json

import pandas as pd

import pytest

from forecast1x2 import site
from forecast1x2.data import DataError


def test_encrypt_round_trip_and_wrong_password():
    blob = site.encrypt(b'{"a": 1}', "segreta", iterations=1000)
    assert json.loads(site.decrypt(blob, "segreta")) == {"a": 1}
    assert set(blob) == {"v", "kdf", "iter", "salt", "iv", "ct"}
    with pytest.raises(Exception):
        site.decrypt(blob, "sbagliata")
    other = site.encrypt(b'{"a": 1}', "segreta", iterations=1000)
    assert other["ct"] != blob["ct"]   # new salt and nonce every time


def test_build_requires_a_password(tmp_path, monkeypatch):
    monkeypatch.delenv(site.PASSWORD_ENV, raising=False)
    monkeypatch.setattr(site, "PASSWORD_FILE", tmp_path / "missing")
    with pytest.raises(DataError, match="password"):
        site.build_site(tmp_path / "out")
    assert not (tmp_path / "out").exists()


def test_built_site_has_no_plain_data(tmp_path, monkeypatch):
    fake = {"updated": "2026-11-08T10:15:00+00:00", "matches": [{"home": "Squadra Segreta", "away": "Altra"}],
            "presets": [], "custom": [], "tracking": {}}
    monkeypatch.setattr(site, "site_data", lambda now=None: fake)
    monkeypatch.setattr(site, "ITERATIONS", 1000)
    digest = site.build_site(tmp_path, password="prova")
    files = {p.name for p in tmp_path.iterdir()}
    assert {"index.html", "data.json", "manifest.webmanifest", "apple-touch-icon.png", ".nojekyll",
            "version.txt"} <= files
    for p in tmp_path.iterdir():
        assert b"Squadra Segreta" not in p.read_bytes(), p.name
    assert json.loads(site.decrypt(json.loads((tmp_path / "data.json").read_text()), "prova")) == fake
    assert (tmp_path / "version.txt").read_text().strip() == digest
    assert site.build_site(tmp_path, password="altra") == digest   # same content, same version: nothing to publish


def test_reliability_in_plain_numbers():
    import pandas as pd
    picks = pd.DataFrame({"status": ["vinta"] * 7 + ["persa"] * 3 + ["aperta"],
                          "prob": [0.65] * 4 + [0.85] * 6 + [0.7],
                          "clv": [-0.02] * 10 + [None], "kickoff_utc": ["2026-10-24T14:00:00Z"] * 11})
    r = site.reliability(picks)
    assert r["n"] == 10 and r["actual"] == pytest.approx(0.7) and r["pred"] == pytest.approx(0.77)
    assert [b["label"] for b in r["bands"]] == ["60-70%", "oltre l'80%"]
    assert r["strength"] == "ancora poche partite" and r["clv"] == pytest.approx(-0.02)
    assert r["verdict"] in ("ottima", "buona", "da verificare") and r["since"] == "2026-10-24"
    assert site.reliability(picks.iloc[[10]]) == {"n": 0}


def test_icons_are_png():
    data = site.png(32)
    assert data[:8] == b"\x89PNG\r\n\x1a\n" and b"IHDR" in data and data.endswith(b"IEND\xaeB`\x82")


def test_survivor_lists_every_team_of_the_next_serie_a_round(tmp_path, monkeypatch):
    import pandas as pd
    (tmp_path / "outputs").mkdir()
    (tmp_path / "data" / "tips").mkdir(parents=True)
    pd.DataFrame({"league": ["I1", "I1", "I1", "E0"], "round": [12, 12, 13, 11], "status": ["giornata"] * 4,
                  "kickoff_utc": ["2026-11-21 14:00:00+00:00"] * 4, "home": ["Como", "Lazio", "Roma", "Arsenal"],
                  "away": ["Cagliari", "Lecce", "Milan", "Spurs"], "p1": [0.6, 0.5, 0.4, 0.7],
                  "p2": [0.15, 0.2, 0.3, 0.1]}).to_csv(tmp_path / "outputs" / "predictions.csv", index=False)
    pd.DataFrame({"league": ["I1"], "home": ["Lazio"], "away": ["Lecce"], "p1": [0.7], "p2": [0.1]}).to_csv(
        tmp_path / "outputs" / "fair_odds.csv", index=False)
    (tmp_path / "data" / "tips" / "squadra_giornata.csv").write_text("season,round,team,date\n2026/27,11,Inter,2026-11-08\n")
    monkeypatch.setattr(site, "ROOT", tmp_path)
    monkeypatch.setattr(site, "SURVIVOR", tmp_path / "data" / "tips" / "squadra_giornata.csv")
    import forecast1x2.tracking as tr
    monkeypatch.setattr(tr, "results_table", lambda: pd.DataFrame(
        {"league": ["I1"], "date": ["2026-11-08"], "home": ["Inter"], "away": ["Verona"], "hg": [2], "ag": [0]}))
    s = site.survivor_data()
    assert s["season"] == "2026/27" and s["round"] == 12
    assert [t["team"] for t in s["teams"]] == ["Lazio", "Como", "Cagliari", "Lecce"]   # market odds win for Lazio
    assert s["teams"][0]["src"] == "quote" and s["teams"][1]["src"] == "modello"
    assert s["teams"][2]["win"] == 0.15 and not s["teams"][2]["home"]
    assert s["picks"] == [{"season": "2026/27", "round": 11, "team": "Inter", "date": "2026-11-08"}]
    assert s["results"]["Verona"] == [["2026-11-08", 0, 2]]


def test_model_data_reads_parameters_and_backtest(tmp_path, monkeypatch):
    import pandas as pd
    (tmp_path / "outputs").mkdir()
    (tmp_path / "outputs" / "meta.json").write_text(json.dumps({
        "xi": 0.002, "l2": 0.25, "ensemble_a": 0.6, "elo_k": 15, "elo_regress": 0.1,
        "model": {"I1": {"home": 0.16, "rho": -0.07, "mu": 0.1, "delta": 0.05, "kappa": 0.04,
                         "train_matches": 100, "last_train_date": "2026-11-08"}}}))
    pd.DataFrame({"league": ["tutti", "tutti", "I1"], "season": ["tutte", "tutte", "2425"],
                  "source": ["ensemble", "market", "ensemble"], "n": [10, 10, 5], "log_loss": [0.98, 0.97, 0.99],
                  "brier": [0.58, 0.57, 0.6], "rps": [0.2, 0.19, 0.21]}).to_csv(
        tmp_path / "outputs" / "backtest_metrics.csv", index=False)
    monkeypatch.setattr(site, "ROOT", tmp_path)
    m = site.model_data({"rho": -0.05, "nu": 1.1, "first_half_share": 0.438})
    assert set(m) == {"hp", "leagues", "backtest", "markets"}   # general: nothing per match
    assert m["leagues"]["I1"]["name"] == "Serie A" and m["leagues"]["I1"]["n"] == 100
    assert m["hp"]["ensemble_a"] == 0.6 and m["markets"]["nu"] == 1.1
    assert [b["label"] for b in m["backtest"]] == [site.BACKTEST_LABELS["ensemble"], site.BACKTEST_LABELS["market"]]


def test_survivor_plan_saves_the_strong_team_for_the_hard_round():
    # Inter wins easily in both rounds, Lazio only in round 1: the plan uses Lazio first and keeps Inter
    win = {("Inter", 1): 0.80, ("Inter", 2): 0.75, ("Lazio", 1): 0.70, ("Lazio", 2): 0.30}
    plan = site.survivor_plan(win, ["Inter", "Lazio"], [1, 2])
    assert [(p["round"], p["team"]) for p in plan["picks"]] == [(1, "Lazio"), (2, "Inter")]
    assert abs(plan["all"] - 0.70 * 0.75) < 1e-6
    assert site.survivor_plan(win, ["Inter"], [1, 2])["picks"] == [{"round": 1, "team": "Inter", "win": 0.8}]


def test_strategy_data_reads_bookmaker_costs(tmp_path, monkeypatch):
    (tmp_path / "outputs").mkdir()
    (tmp_path / "outputs" / "pinnacle_v1.json").write_text(json.dumps({"rows": [
        {"market": "1X2", "book": "planetwin365.it", "moment": "3h", "t": None, "n": 100, "clv": -0.065},
        {"market": "1X2", "book": "planetwin365.it", "moment": "3h", "t": 0.02, "n": 5, "clv": 0.08},
        {"market": "1X2", "book": "planetwin365.it", "moment": "24h", "t": None, "n": 100, "clv": -0.07}]}))
    monkeypatch.setattr(site, "ROOT", tmp_path)
    from forecast1x2 import mybets
    monkeypatch.setattr(mybets, "FILE", tmp_path / "missing.csv")
    monkeypatch.setattr(mybets, "load", lambda path=None: __import__("pandas").DataFrame(columns=mybets.COLS))
    s = site.strategy_data()
    assert s == {"costs": [{"market": "1X2", "book": "Planetwin365", "code": "planetwin365.it", "cost": 0.065, "n": 100}],
                 "combos": [], "fixtures": None, "my": []}
    # with all the Italian books measured, that file wins
    (tmp_path / "outputs" / "costo_bookmaker.json").write_text(json.dumps({"fixtures": 300, "books": [
        {"market": "1X2", "book": "bet365.it", "name": "bet365 IT", "exchange": False, "coverage": 0.68, "n": 600, "cost": 0.0666}],
        "combos": [{"k": 2, "books": ["bet365.it", "snai.it"], "names": ["bet365 IT", "Snai IT"], "1X2": 0.055, "O/U 2,5": 0.05}]}))
    s = site.strategy_data()
    assert s["fixtures"] == 300 and s["costs"][0]["book"] == "bet365" and s["costs"][0]["coverage"] == 0.68
    assert s["combos"] == [{"k": 2, "books": ["bet365", "Snai"], "codes": ["bet365.it", "snai.it"], "1X2": 0.055, "O/U 2,5": 0.05}]


def test_calendar_data_next_days_with_model_and_odds_links(tmp_path, monkeypatch):
    from forecast1x2 import data
    (tmp_path / "processed").mkdir(); (tmp_path / "outputs").mkdir()
    pd.DataFrame({"league": ["I1", "I1", "E0"], "round": [12, 13, 12],
                  "kickoff_utc": ["2026-11-21 14:00:00+00:00", "2026-12-20 14:00:00+00:00", "2026-11-19 14:00:00+00:00"],
                  "home": ["Como", "Lazio", "Arsenal"], "away": ["Cagliari", "Lecce", "Spurs"],
                  "source": "x", "source_played": False}).to_csv(tmp_path / "processed" / "fixtures.csv", index=False)
    pd.DataFrame({"league": ["I1"], "home": ["Como"], "away": ["Cagliari"], "p1": [0.5], "px": [0.3], "p2": [0.2]}
                 ).to_csv(tmp_path / "outputs" / "predictions.csv", index=False)
    monkeypatch.setattr(data, "PROCESSED", tmp_path / "processed")
    monkeypatch.setattr(site, "ROOT", tmp_path)
    matches = [{"id": 0, "league": "Serie A", "kickoff": "2026-11-21T14:00:00Z", "home": "Como", "away": "Cagliari"},
               {"id": 1, "league": "Serie B", "kickoff": "2026-11-20T19:00:00Z", "home": "Bari", "away": "Pisa"}]
    cal = site.calendar_data(pd.Timestamp("2026-11-20 10:00", tz="UTC"), matches)
    assert [(c["home"], c["mid"]) for c in cal] == [("Bari", 1), ("Como", 0)]   # past and > 14 days left out
    assert cal[1]["p"] == [0.5, 0.3, 0.2] and cal[1]["round"] == 12 and cal[0]["p"] is None
