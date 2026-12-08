import gzip
import json

import numpy as np
import pandas as pd
import pytest

from forecast1x2 import weather


def test_distance_and_candidates_sorted_within_50_km():
    assert weather.km(45.0, 9.0, 45.0, 9.0) == 0
    assert 110 < weather.km(45.0, 9.0, 46.0, 9.0) < 112
    st = [{"id": "far", "location": {"latitude": 46.0, "longitude": 9.0}, "inventory": {"hourly": {"end": "2026-01-01"}}},
          {"id": "b", "location": {"latitude": 45.2, "longitude": 9.0}, "inventory": {"hourly": {"end": "2026-01-01"}}},
          {"id": "a", "location": {"latitude": 45.05, "longitude": 9.0}, "inventory": {"hourly": {"end": "2026-01-01"}}},
          {"id": "old", "location": {"latitude": 45.0, "longitude": 9.0}, "inventory": {"hourly": {"end": "2010-01-01"}}}]
    assert [s for s, _ in weather.candidates(45.0, 9.0, st)] == ["a", "b"]


def test_features_follow_the_rule_and_missing_means_no_correction():
    w = pd.DataFrame({"prcp": [0.0, np.e - 1, np.nan], "wspd": [20.0, 0.0, np.nan], "temp": [3.0, 30.0, np.nan]})
    x = weather.features(w)
    assert np.allclose(x[0], [0, 2, 1, 0]) and np.allclose(x[1], [1, 0, 0, 1]) and np.allclose(x[2], 0)


def test_fit_theta_recovers_a_known_effect():
    rng = np.random.default_rng(0)
    n = 20000
    x = np.column_stack([rng.uniform(0, 2, n), np.zeros(n), np.zeros(n), np.zeros(n)])
    mh, ma = np.full(n, 1.5), np.full(n, 1.1)
    hg, ag = rng.poisson(mh * np.exp(-0.1 * x[:, 0])), rng.poisson(ma * np.exp(-0.1 * x[:, 0]))
    th = weather.fit_theta(x, hg, ag, mh, ma)
    assert th[0] == pytest.approx(-0.1, abs=0.02) and np.allclose(th[1:], 0, atol=1e-6)


def test_match_weather_uses_the_nearest_station_with_both_hours(tmp_path, monkeypatch):
    monkeypatch.setattr(weather, "STATIONS_CACHE", tmp_path / "st")
    monkeypatch.setattr(weather, "METEO", tmp_path)
    monkeypatch.setattr(weather, "MATCH_WEATHER", tmp_path / "m.csv")
    stadi = tmp_path / "stadi.csv"
    stadi.write_text("league,team,stadium,lat,lon\nI1,Como,S,45.81,9.07\n")
    monkeypatch.setattr(weather, "STADI", stadi)
    stations = [{"id": "near", "location": {"latitude": 45.82, "longitude": 9.07}, "inventory": {"hourly": {"end": "2026-01-01"}}},
                {"id": "next", "location": {"latitude": 45.9, "longitude": 9.07}, "inventory": {"hourly": {"end": "2026-01-01"}}}]
    # near: rain only at 14:00 (missing at 15:00) -> rain taken from "next"; wind and temperature from "near"
    row = lambda h, temp, prcp, wspd: f"2025-01-05,{h},{temp},,,{prcp},,,{wspd},,,,\n"   # Meteostat column order
    hourly = {"near": row(14, 4.0, 1.0, 10.0) + row(15, 6.0, "", 30.0),
              "next": row(14, 9.0, 0.5, 99.0) + row(15, 9.0, 1.0, 99.0)}

    def get(url):
        if url == weather.STATIONS_URL:
            return gzip.compress(json.dumps(stations).encode())
        return gzip.compress(hourly[url.split("/")[-1].split(".")[0]].encode())

    m = pd.DataFrame({"league": ["I1"], "season": ["2425"], "home": ["Como"], "away": ["Lecce"],
                      "kickoff_utc": [pd.Timestamp("2025-01-05 14:00", tz="UTC")]})
    w = weather.build_match_weather(get=get, matches=m).iloc[0]
    assert w.prcp == pytest.approx(1.5) and w.st_prcp == "next"
    assert w.wspd == pytest.approx(20.0) and w.temp == pytest.approx(5.0) and w.st_wspd == "near"
