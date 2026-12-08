import pandas as pd

from forecast1x2 import decisioni, shadow


def test_decision_is_written_once_and_never_reopened(tmp_path, monkeypatch):
    f = tmp_path / "d.json"
    assert not decisioni.adopted("tiri-v1", f)
    assert decisioni.record("tiri-v1", {"verdict": "ADOTTARE", "n": 1000}, f)
    assert not decisioni.record("tiri-v1", {"verdict": "SCARTARE", "n": 1200}, f)   # already decided
    assert decisioni.adopted("tiri-v1", f) and decisioni.load(f)["tiri-v1"]["n"] == 1000


def test_check_shots_waits_for_the_full_sample(tmp_path, monkeypatch):
    f = tmp_path / "d.json"
    monkeypatch.setattr(shadow, "load_register", lambda path=None: pd.DataFrame())
    monkeypatch.setattr(shadow, "evaluate", lambda reg, m: {"verdict": "in corso: 40 partite giocate su 1000", "n": 40})
    assert "in corso" in decisioni.check_shots(matches=pd.DataFrame(), path=f) and not f.exists()
    monkeypatch.setattr(shadow, "evaluate", lambda reg, m: {"verdict": "SCARTARE", "n": 1000, "diff": 0.0003, "ci95": [-0.001, 0.0015]})
    assert "DECISO SCARTARE" in decisioni.check_shots(matches=pd.DataFrame(), path=f)
    assert decisioni.load(f)["tiri-v1"]["verdict"] == "SCARTARE" and not decisioni.adopted("tiri-v1", f)
