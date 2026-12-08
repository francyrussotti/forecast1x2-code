import sys
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

ROOT = Path(__file__).resolve().parents[1]
NEEDED = ["predictions.csv", "meta.json", "backtest_metrics.csv", "backtest_bootstrap.csv", "backtest_matches.csv"]


@pytest.fixture
def keep_modules():
    """AppTest reimporta i moduli forecast1x2 già caricati: i test successivi terrebbero copie vecchie
    (monkeypatch senza effetto, scritture sui file veri come data/regole/decisioni.json). Si rimettono quelli di prima."""
    mine = lambda k: k == "forecast1x2" or k.startswith("forecast1x2.")
    saved = {k: m for k, m in sys.modules.items() if mine(k)}
    yield
    for k in [k for k in sys.modules if mine(k)]:
        del sys.modules[k]
    sys.modules.update(saved)


@pytest.mark.skipif(not all((ROOT / "outputs" / f).exists() for f in NEEDED),
                    reason="outputs/ non ancora generati (lancia aggiorna e backtest)")
def test_dashboard_pages_render_without_errors(keep_modules):
    at = AppTest.from_file(str(ROOT / "app" / "dashboard.py"), default_timeout=60).run()
    assert not at.exception
    at.sidebar.radio[0].set_value("Backtest").run()
    assert not at.exception
    at.selectbox[1].set_value("2526").run()   # season filter
    assert not at.exception
