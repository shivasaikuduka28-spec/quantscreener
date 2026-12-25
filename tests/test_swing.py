"""Dips in strong stocks: listed by the rule that was tested, with what it was worth."""
import numpy as np
import pandas as pd
import pytest

from quantscreener.equity import swing


def _row(sym, score=95.0, rsi2=5.0, price=90.0, **kw):
    return {"symbol": sym, "score": score, "rsi2": rsi2, "price": price, "signal": "Buy list", **kw}


def test_only_strong_stocks_in_a_dip_are_listed():
    ix = pd.bdate_range("2026-12-01", "2026-12-24").tz_localize("Asia/Kolkata")
    px = pd.DataFrame({"close": np.linspace(110, 93, len(ix))}, index=ix)
    prices = {"DIP": px, "LATE": px}
    screen = {"rated": True, "generated_at": "x", "ranking": {"as_of": "2026-12-23"},
              "rows": [_row("DIP", 88), _row("CALM", rsi2=40.0), _row("WEAK", 75), _row("LATE", 91), _row("NONE", rsi2=None)]}
    out = swing.build(screen, prices)
    assert [x["symbol"] for x in out["setups"]] == ["LATE", "DIP"] and out["considered"] == 4
    want = float(px["close"].iloc[-11:-1].mean())  # the ten closes up to the ranking's day, not the running one
    assert out["setups"][0]["exit_above"] == pytest.approx(want, abs=.01)
    assert out["setups"][0]["to_exit_pct"] == pytest.approx(100 * (want / 90 - 1), abs=.01)
    assert out["tested"]["won_pct"] > 60 and out["tested"]["avg_net_pct"] < 1  # wins often, earns little: said on the page


def test_nothing_is_listed_where_nothing_was_tested():
    assert swing.build({"rated": False, "rows": [_row("NKE")]}, {})["setups"] == []
    assert swing.build(None, None)["setups"] == []
