import pandas as pd

from forecast1x2.auto import last_end_of_day, next_update, triggers, update_due

T = lambda s: pd.Timestamp(s, tz="UTC")
KICKOFFS = pd.Series(["2026-10-17 18:45:00+00:00", "2026-10-18 13:00:00+00:00"])


def test_triggers_around_each_kickoff():
    t = triggers(KICKOFFS)
    assert T("2026-10-16 18:45") in t.tolist()   # 24h before
    assert T("2026-10-17 15:45") in t.tolist()   # 3h before
    assert T("2026-10-17 21:45") in t.tolist()   # 3h after
    assert T("2026-10-19 13:00") in t.tolist()   # 24h after
    assert len(t) == 8


def test_nothing_due_between_events():
    # updated after the evening update; next trigger is 3h before kickoff
    assert update_due(T("2026-10-17 10:00"), KICKOFFS, T("2026-10-16 21:30")) == ""


def test_due_after_a_trigger_passes():
    reason = update_due(T("2026-10-17 16:00"), KICKOFFS, T("2026-10-16 21:30"))
    assert "2026-10-17 15:45" in reason


def test_trigger_consumed_once_updated():
    assert update_due(T("2026-10-17 16:30"), KICKOFFS, T("2026-10-17 16:00")) == ""


def test_heartbeat_and_first_run():
    assert "24 ore" in update_due(T("2026-11-20 10:00"), KICKOFFS, T("2026-11-19 09:00"))
    assert update_due(T("2026-11-20 10:00"), KICKOFFS, None) != ""


def test_next_update():
    # 24h before the second kickoff (18/10 13:00) comes before 3h before the first one (17/10 15:45)
    assert next_update(T("2026-10-17 10:00"), KICKOFFS, T("2026-10-16 19:00")) == T("2026-10-17 13:00")
    # far from any match: the end-of-day update (23:00 in Italy = 22:00 UTC in winter)
    assert next_update(T("2026-12-01 10:00"), KICKOFFS, T("2026-12-01 09:00")) == T("2026-12-01 22:00")


def test_end_of_day_update_every_evening():
    assert last_end_of_day(T("2026-12-01 22:30")) == T("2026-12-01 22:00")   # CET
    assert last_end_of_day(T("2026-12-01 21:59")) == T("2026-11-30 22:00")
    assert last_end_of_day(T("2026-07-01 21:30")) == T("2026-07-01 21:00")   # CEST
    reason = update_due(T("2026-12-01 22:17"), KICKOFFS, T("2026-12-01 09:00"))
    assert "fine giornata" in reason
    assert update_due(T("2026-12-01 22:40"), KICKOFFS, T("2026-12-01 22:17")) == ""
