import numpy as np
import pandas as pd
from scipy.optimize import check_grad

from forecast1x2.market_ratings import Fitter, blend, market_probs


def synthetic(n_weeks=30, seed=0):
    """A 6-team league whose market probabilities come from known ratings (ordered logit)."""
    rng = np.random.default_rng(seed)
    true = dict(zip("ABCDEF", [0.8, 0.4, 0.1, -0.1, -0.4, -0.8]))
    rows, day = [], pd.Timestamp("2024-08-05")
    for w in range(n_weeks):
        teams = rng.permutation(list(true))
        for i in range(0, 6, 2):
            h, a = teams[i], teams[i + 1]
            z = 0.25 + true[h] - true[a]
            p2, p2x = 1 / (1 + np.exp(-(-0.8 - z))), 1 / (1 + np.exp(-(0.4 - z)))
            p = np.array([1 - p2x, p2x - p2, p2])
            o = 1 / (p * 1.05)   # 5% margin, removed by the proportional de-vig
            rows.append({"date": day + pd.Timedelta(days=7 * w), "home": h, "away": a, "tier": 1,
                         "odds_h": o[0], "odds_d": o[1], "odds_a": o[2], "open_h": np.nan, "open_d": np.nan,
                         "open_a": np.nan})
    return pd.DataFrame(rows), true


def test_market_probs_devig_and_fallback_to_early_odds():
    df = pd.DataFrame({"odds_h": [2.0, np.nan], "odds_d": [3.5, np.nan], "odds_a": [4.0, np.nan],
                       "open_h": [9, 1.5], "open_d": [9, 4.0], "open_a": [9, 6.0]})
    q = market_probs(df)
    assert np.allclose(q.sum(1), 1)
    assert np.allclose(q[0], np.array([1 / 2, 1 / 3.5, 1 / 4]) / (1 / 2 + 1 / 3.5 + 1 / 4))
    assert q[1, 0] > 0.6   # closing odds missing: early odds used


def test_analytic_gradient():
    df, _ = synthetic(8)
    f = Fitter(df)
    w = np.linspace(0.5, 1, len(f.q))
    args = (w, f.hi, f.ai, f.tier, f.q, 0.01)
    t = np.random.default_rng(1).normal(0, 0.3, f.n + 5)
    err = check_grad(lambda x: f.objective(x, *args)[0], lambda x: f.objective(x, *args)[1], t)
    assert err / np.linalg.norm(f.objective(t, *args)[1]) < 1e-5


def test_recovers_ratings_and_reproduces_the_market():
    df, true = synthetic()
    f = Fitter(df).fit("2025-06-01", xi=0.001, l2=1e-4)
    r = f._unpack(f.theta)[0]
    est = np.array([r[f.idx[t]] for t in true])
    assert np.corrcoef(est, list(true.values()))[0, 1] > 0.99
    p = f.predict("A", "F")
    assert np.isclose(p.sum(), 1) and p[0] > 0.7


def test_fit_uses_only_matches_before_the_reference_date():
    df, _ = synthetic()
    f = Fitter(df).fit(df.date.iloc[0], xi=0.03, l2=0.003)   # nothing before the first matchday
    assert f.seen == set() and not f.knows("A")
    f.fit(df.date.iloc[3], xi=0.03, l2=0.003)                  # only the first week
    assert f.seen == set(df.iloc[:3][["home", "away"]].to_numpy().ravel())


def test_blend_weights():
    assert np.allclose(blend([0.5, 0.3, 0.2], [0.3, 0.3, 0.4], 0.1), [0.32, 0.3, 0.38])
