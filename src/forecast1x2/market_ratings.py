"""Rating di mercato (regola `mercato-v2`, adottata l'8/12/2026): forza delle squadre stimata dalle quote passate.

Per ogni campionato (prima + seconda divisione) si stima un rating per squadra che riproduce le probabilità senza
margine delle quote delle partite GIÀ GIOCATE (chiusura media; prima del 2019/20 quote del venerdì o bet365):
  z = casa + r_casa − r_trasferta;  P(2) = σ(c1 − z), P(X) = σ(c2 − z) − σ(c1 − z), P(1) = 1 − σ(c2 − z)
con soglie c1 < c2 per divisione, pesi exp(−ξ·giorni) e penalità L2 λ·Σr². La partita prevista non usa nessuna quota.
Previsione finale: a·(ensemble Dixon-Coles + Elo) + (1 − a)·rating di mercato, parametri in outputs/hyperparams.json
(chiave "mercato"). Prova e regola: scripts/prova_rating_mercato.py, outputs/mercato_v2.json, README.
"""
import numpy as np
import pandas as pd
from scipy.optimize import minimize
from scipy.special import expit

MIN_WEIGHT = 0.001


def market_probs(df: pd.DataFrame) -> np.ndarray:
    """Closing average odds when present, otherwise early odds; proportional de-vig. NaN rows if none."""
    close = df[["odds_h", "odds_d", "odds_a"]].to_numpy(float)
    early = df[["open_h", "open_d", "open_a"]].to_numpy(float)
    o = np.where(np.isnan(close).any(1, keepdims=True), early, close)
    q = 1 / o
    return q / q.sum(1, keepdims=True)


class Fitter:
    """Ordered-logit team ratings fitted to past market probabilities, for one league (two divisions)."""

    def __init__(self, hist: pd.DataFrame):
        h = hist.sort_values("date").reset_index(drop=True)
        q = market_probs(h)
        ok = ~np.isnan(q).any(1)
        self.h, self.q = h[ok].reset_index(drop=True), q[ok]
        self.teams = sorted(set(self.h.home) | set(self.h.away))
        self.idx = {t: i for i, t in enumerate(self.teams)}
        self.hi = self.h.home.map(self.idx).to_numpy()
        self.ai = self.h.away.map(self.idx).to_numpy()
        self.tier = (self.h.tier.to_numpy() if "tier" in self.h else np.ones(len(self.h), int)).astype(int) - 1
        self.days = self.h.date.to_numpy("datetime64[D]")
        self.n = len(self.teams)
        self.theta = None
        self.seen = set()   # teams with at least one weighted match in the last fit

    def _unpack(self, t):
        r = t[:self.n]
        home, c1, g = t[self.n], t[self.n + 1:self.n + 3], t[self.n + 3:self.n + 5]
        return r, home, c1, c1 + np.exp(g)

    def objective(self, t, w, hi, ai, tr, q, l2):
        """Weighted cross-entropy + L2 and its analytic gradient."""
        n = self.n
        r, home, c1, c2 = self._unpack(t)
        z = home + r[hi] - r[ai]
        a, b = expit(c1[tr] - z), expit(c2[tr] - z)
        P = np.clip(np.column_stack([1 - b, b - a, a]), 1e-12, 1)
        loss = -(w * (q * np.log(P)).sum(1)).sum() + l2 * (r ** 2).sum()
        da, db = a * (1 - a), b * (1 - b)
        dz = np.column_stack([db, da - db, -da])                    # dP/dz
        dc1 = np.column_stack([np.zeros_like(da), -da, da])         # dP/dc1
        dc2 = np.column_stack([-db, db, np.zeros_like(db)])         # dP/dc2
        gq = -w[:, None] * q / P
        gz = (gq * dz).sum(1)
        grad = np.zeros_like(t)
        np.add.at(grad, hi, gz)
        np.add.at(grad, ai, -gz)
        grad[:n] += 2 * l2 * r
        grad[n] = gz.sum()
        g1, g2 = (gq * dc1).sum(1), (gq * dc2).sum(1)
        for d in (0, 1):
            m = tr == d
            grad[n + 1 + d] = g1[m].sum() + g2[m].sum()
            grad[n + 3 + d] = g2[m].sum() * np.exp(t[n + 3 + d])
        return loss, grad

    def fit(self, ref_date, xi: float, l2: float):
        """Fit on the matches strictly before ref_date (warm start from the previous fit)."""
        ref = np.datetime64(pd.Timestamp(ref_date).date(), "D")
        age = (ref - self.days).astype(float)
        w = np.where(age > 0, np.exp(-xi * np.clip(age, 0, None)), 0.0)
        sel = w > MIN_WEIGHT
        args = (w[sel], self.hi[sel], self.ai[sel], self.tier[sel], self.q[sel], l2)
        self.seen = {self.teams[i] for i in np.r_[self.hi[sel], self.ai[sel]]}
        t0 = self.theta if self.theta is not None else np.r_[np.zeros(self.n), 0.3, -0.9, -0.9, np.log(0.9),
                                                             np.log(0.9)]
        self.theta = minimize(self.objective, t0, args=args, jac=True, method="L-BFGS-B").x
        return self

    def knows(self, team: str) -> bool:
        return team in self.seen

    def predict(self, home: str, away: str) -> np.ndarray:
        """Top-flight 1X2 probabilities; an unknown team counts as average (callers check knows())."""
        r, h, c1, c2 = self._unpack(self.theta)
        z = h + (r[self.idx[home]] if home in self.idx else 0.0) - (r[self.idx[away]] if away in self.idx else 0.0)
        a, b = expit(c1[0] - z), expit(c2[0] - z)
        return np.array([1 - b, b - a, a])


def blend(ensemble, mr, a: float) -> np.ndarray:
    """Final forecast: a x (Dixon-Coles + Elo ensemble) + (1 - a) x market ratings."""
    return a * np.asarray(ensemble) + (1 - a) * np.asarray(mr)


def walk_forward(matches: pd.DataFrame, seasons, xi: float, l2: float, leagues=None) -> pd.DataFrame:
    """Market-rating forecast of every top-flight match of `seasons`, one calendar week at a time, each fitted only
    on matches before that week's Monday (as evaluation.walk_forward). Columns: league, date, home, away, mr_1/X/2."""
    from .data import LEAGUES, league_history
    from .evaluation import week_start
    rows = []
    for div in leagues or LEAGUES:
        hist = league_history(matches, div)
        fit = Fitter(hist)
        top = hist[(hist.tier == 1) & hist.season.isin(list(seasons))].copy()
        top["week_start"] = week_start(top.date)
        for wk, games in top.groupby("week_start"):
            fit.fit(wk, xi, l2)
            for g in games.itertuples():
                p = fit.predict(g.home, g.away)
                rows.append({"league": div, "date": g.date, "home": g.home, "away": g.away,
                             "mr_1": p[0], "mr_X": p[1], "mr_2": p[2]})
    return pd.DataFrame(rows, columns=["league", "date", "home", "away", "mr_1", "mr_X", "mr_2"])
