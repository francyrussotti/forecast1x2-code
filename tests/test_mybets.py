import numpy as np
import pandas as pd

from forecast1x2 import mybets


def test_settle_single_multiple_refund(monkeypatch):
    bets = pd.DataFrame({"schedina": ["a", "b", "b", "c"], "league": "I1",
                         "kickoff_utc": ["2026-11-21T14:00:00Z"] * 4, "home": ["A", "B", "C", "D"],
                         "away": ["Ax", "Bx", "Cx", "Dx"], "group": "1X2", "market": "1",
                         "quota": [2.0, 1.5, 1.8, 1.6], "puntata": [10, 5, 5, 10]})
    lr = pd.DataFrame({"played": [True, True, True, False], "won": [1.0, 1.0, np.nan, np.nan],
                       "close_prob": [0.55, 0.7, np.nan, np.nan]})
    monkeypatch.setattr("forecast1x2.tracking.leg_results", lambda legs, res, params: lr)
    s = mybets.settle(bets, None, {}).set_index("schedina")
    assert s.loc["a", "esito"] == "vinta" and s.loc["a", "guadagno"] == 10 and np.isclose(s.loc["a", "clv"], 0.1)
    assert s.loc["b", "esito"] == "vinta" and np.isclose(s.loc["b", "guadagno"], 5 * (1.5 - 1))   # refunded leg at 1.00
    assert s.loc["c", "esito"] == "aperta"
    lr2 = lr.assign(won=[0.0, 1.0, 1.0, np.nan])
    monkeypatch.setattr("forecast1x2.tracking.leg_results", lambda legs, res, params: lr2)
    assert mybets.settle(bets, None, {}).set_index("schedina").loc["a", "guadagno"] == -10
