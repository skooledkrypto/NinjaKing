"""
Phase-0 #2: in LIVE mode, trade_manager must NOT feed reconstructed (price-sample)
P&L into compliance. In PAPER mode it still does (no NT8 account there).
"""
import os, tempfile
from execution.trade_manager import TradeManager, TradePosition


class _FakeCompliance:
    def __init__(self): self.calls = []
    def update_pnl(self, pnl): self.calls.append(pnl)


def _pos():
    # SHORT: entry 100, stop 108 -> a close at 105 is a reconstructed loss
    return TradePosition(ticket="t", signal_id="NK_TEST", direction="SHORT",
                         entry_price=100.0, stop_loss=108.0, tp1=97.0, tp2=94.0,
                         tp3=90.0, contracts=5, paper_trading=False, instrument="MNQ")


def test_live_close_does_not_touch_compliance():
    tm = TradeManager(db_path=os.path.join(tempfile.gettempdir(), "nk_tm.db"),
                      paper_trading=False)
    comp = _FakeCompliance()
    tm._close_position(_pos(), 105.0, "BREAKEVEN", comp)
    assert comp.calls == []   # live: reconstructed P&L NOT fed to compliance


def test_paper_close_updates_compliance():
    tm = TradeManager(db_path=os.path.join(tempfile.gettempdir(), "nk_tm.db"),
                      paper_trading=True)
    comp = _FakeCompliance()
    p = _pos(); p.paper_trading = True
    tm._close_position(p, 105.0, "STOP_LOSS", comp)
    assert len(comp.calls) == 1   # paper: still tracked in Python
