from datetime import datetime, timezone

import pandas as pd

from forecast1x2 import absences as ab

CARD = """
<div id="team-1" class="card team-card"><header class="team-info"><span class="team-name">Atalanta</span></header>
<div class="row row-responsive">
  <div class="col"><header><a class="label label-secondary" aria-label="Infortunati">In</a></header>
    <ul class="unstyled"><li><strong class="item-name">Kossounou</strong>
      <div class="item-description"><p>Lesione&nbsp;muscolare, rientro a fine novembre.</p></div></li>
    <li><strong class="item-name">Nessuno</strong></li></ul></div>
  <div class="col"><header><strong class="label label-danger">Squalificati</strong></header>
    <ul><li><strong class="item-name">Pasalic</strong><p class="item-description">Squalificato 1/1</p></li></ul>
    <header class="mt-6"><strong class="label label-warn">Diffidati</strong></header>
    <div class="empty-list-message">Nessuno</div></div>
</div></div>
<div id="team-48" data-filter-championship-id="8" class="card team-card"><header><span class="team-name">Arsenal</span></header>
<div class="row"><div class="col"><header><strong class="label">Infortunati</strong></header>
  <ul><li><strong class="item-name">Saka</strong><div class="item-description"><p>Infortunio muscolare.</p></div></li></ul></div></div></div>
"""
STATS = """<table><tbody><tr class="player-row" data-filter-keywords="Raphinha" data-filter-championship-id="23"
 data-filter-role-classic="a"><th class="player-name">Raphinha</th><td class="player-team" data-col-key="sq" data-value="Barcellona"></td>
 <td data-col-key="pg"> 8 </td><td data-col-key="mv"> 7,25 </td><td data-col-key="mfv"> 10,88 </td><td data-col-key="gol"> 9 </td>
 <td data-col-key="ass"> 2 </td><td data-col-key="amm"> 0 </td><td data-col-key="esp"> 0 </td></tr></tbody></table>"""


def test_parse_absences_statuses_and_leagues():
    df = ab.parse_absences(CARD, "I1")
    assert list(zip(df.team, df.player, df.status, df.league)) == [
        ("Atalanta", "Kossounou", "infortunato", "I1"), ("Atalanta", "Pasalic", "squalificato", "I1"),
        ("Arsenal", "Saka", "infortunato", "E0")]   # "Nessuno" e le liste vuote non producono righe
    assert df.description[0] == "Lesione muscolare, rientro a fine novembre."


def test_parse_stats():
    df = ab.parse_stats(STATS)
    r = df.iloc[0]
    assert (r.league, r.team, r.player, r.role) == ("SP1", "Barcellona", "Raphinha", "a")
    assert (r.games, r.mv, r.fm, r.goals, r.assists) == (8, 7.25, 10.88, 9, 2)


def test_canonical_names_do_not_fail_on_unknown_team():
    known = {"Man City", "Inter"}
    assert ab.canonical_name("Manchester City", known) == "Man City"
    assert ab.canonical_name("Inter", known) == "Inter"
    assert ab.canonical_name("Squadra nuova", known) == ""


def test_snapshot_written_only_when_content_changes(tmp_path):
    df = ab.parse_absences(CARD, "I1")
    df["canonical"] = ""
    t1 = datetime(2026, 11, 9, 6, 0, tzinfo=timezone.utc)
    p = ab.save_snapshot(df, "assenze", tmp_path, now=t1)
    assert p.name == "assenze_2026-11-09T0600Z.csv"
    assert ab.save_snapshot(df, "assenze", tmp_path, now=t1.replace(hour=7)) is None   # invariato: nessun file nuovo
    changed = pd.concat([df, df.iloc[:1].assign(player="Altro")], ignore_index=True)
    assert ab.save_snapshot(changed, "assenze", tmp_path, now=t1.replace(hour=8)).name.endswith("0800Z.csv")
    assert len(list(tmp_path.glob("assenze_*.csv"))) == 2


def test_absence_index_shares_of_goals_and_assists():
    stats = pd.DataFrame([
        {"league": "I1", "team": "Atalanta", "player": "Kossounou", "goals": 2, "assists": 2},
        {"league": "I1", "team": "Atalanta", "player": "Pasalic", "goals": 3, "assists": 1},
        {"league": "I1", "team": "Atalanta", "player": "Altro", "goals": 4, "assists": 0}])
    absences = pd.DataFrame([
        {"league": "I1", "team_id": "1", "team": "Atalanta", "canonical": "Atalanta", "player": "Kossounou", "status": "infortunato"},
        {"league": "I1", "team_id": "1", "team": "Atalanta", "canonical": "Atalanta", "player": "Pasalic", "status": "diffidato"},   # gioca
        {"league": "I1", "team_id": "1", "team": "Atalanta", "canonical": "Atalanta", "player": "Sconosciuto", "status": "squalificato"}])
    r = ab.absence_index(absences, stats).iloc[0]
    assert (r.assenti, r.non_trovati, r.indice) == (2, 1, 0.3333)   # 4 su 12 tra gol e assist della squadra


def test_typical_lineup_first_seen_and_missing_starters(tmp_path):
    rows = [("Portiere1", "p", 10, 6.0), ("Portiere2", "p", 4, 6.5)]
    rows += [(f"M{i}", "c", 10 - (i // 4), 6.0 + i / 100) for i in range(12)]   # 12 outfield players, 8-10 games
    rows += [("Riserva", "a", 4, 7.0)]                                             # < half of the games
    stats = pd.DataFrame([{"league": "I1", "team": "Roma", "player": p, "role": r, "games": g, "mv": mv,
                           "goals": 1.0 if p == "M0" else 0.0, "assists": 0.0} for p, r, g, mv in rows])
    xi = ab.typical_lineup(stats)
    assert len(xi) == 11 and (xi.role == "p").sum() == 1 and "Portiere1" in set(xi.player)
    assert "Riserva" not in set(xi.player) and {"M8", "M9"}.isdisjoint(xi.player)   # 8 games, lowest mean grade: out
    assert xi.set_index("player").ga_share["M0"] == 1.0

    def snap(when, players):
        pd.DataFrame([{"league": "I1", "team_id": "1", "team": "Roma", "canonical": "Roma", "player": p,
                       "status": "infortunato", "description": ""} for p in players]
                     ).to_csv(tmp_path / f"assenze_{when}.csv", index=False)
    snap("2026-11-09T0600Z", ["M0", "M1"])
    snap("2026-11-10T0600Z", ["M1"])            # M0 back
    snap("2026-11-11T0600Z", ["M0", "M1", "Riserva"])   # M0 out again: new date
    since = ab.first_seen(tmp_path)
    assert since[("I1", "Roma", "m0")] == pd.Timestamp("2026-11-11T06:00Z")
    assert since[("I1", "Roma", "m1")] == pd.Timestamp("2026-11-09T06:00Z")
    absences = pd.read_csv(tmp_path / "assenze_2026-11-11T0600Z.csv", dtype={"team_id": str})
    m = ab.missing_starters(absences, stats, since)
    assert list(m.player) == ["M0", "M1"] and m.since.iloc[0].startswith("2026-11-11T06:00")
