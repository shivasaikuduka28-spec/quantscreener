"""The options desk's backtest on NSE end-of-day bhavcopies (offline: a
synthetic file for the parser and archive, Black-Scholes-priced chains for the
backtest itself)."""
import io
import zipfile
from datetime import date

import httpx
import numpy as np
import pandas as pd

from quantscreener.config import Settings
from quantscreener.data.base import NSE
from quantscreener.models.index import IndexService
from quantscreener.options import backtest as obt
from quantscreener.options.analytics import bs_price
from quantscreener.options.bhavcopy import BhavcopyArchive, chain_for, parse, settled_at, url

COLS = ("TradDt,BizDt,Sgmt,Src,FinInstrmTp,FinInstrmId,ISIN,TckrSymb,SctySrs,XpryDt,FininstrmActlXpryDt,StrkPric,"
        "OptnTp,FinInstrmNm,OpnPric,HghPric,LwPric,ClsPric,LastPric,PrvsClsgPric,UndrlygPric,SttlmPric,OpnIntrst,"
        "ChngInOpnIntrst,TtlTradgVol,TtlTrfVal,TtlNbOfTxsExctd,SsnId,NewBrdLotQty,Rmks,Rsvd1,Rsvd2,Rsvd3,Rsvd4")


def _udiff_zip(day: str = "2026-12-03") -> bytes:
    def row(tp, sym, exp, k, ot, close, vol=1000):
        return (f"{day},{day},FO,NSE,{tp},1,,{sym},,{exp},{exp},{k},{ot},{sym}X,{close},{close},{close},{close},"
                f"{close},{close},25700.5,{close},5000,100,{vol},1,1,F1,65,,,,,")
    lines = [COLS,
             row("IDO", "NIFTY", "2026-12-08", 25700, "CE", 120.5),
             row("IDO", "NIFTY", "2026-12-08", 25700, "PE", 110.0),
             row("IDO", "BANKNIFTY", "2026-12-30", 58000, "CE", 400.0),
             row("IDF", "NIFTY", "2026-12-30", "", "", 25800.0),
             row("STO", "RELIANCE", "2026-12-30", 1340, "CE", 20.0)]
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("BhavCopy_NSE_FO_0_0_0_20261203_F_0000.csv", "\n".join(lines))
    return buf.getvalue()


def test_parse_keeps_only_nifty_index_options():
    df = parse(_udiff_zip())
    assert len(df) == 2 and set(df["type"]) == {"C", "P"}
    assert df["expiry"].iloc[0] == date(2026, 12, 8) and df["strike"].iloc[0] == 25700
    assert df["close"].tolist() == [120.5, 110.0] and df["lot"].iloc[0] == 65 and df["underlying"].iloc[0] == 25700.5


def test_archive_caches_days_and_remembers_holidays(tmp_path):
    calls = []
    old_holiday, fresh, broken, good = date(2026, 11, 24), date(2026, 12, 3), date(2026, 11, 20), date(2026, 11, 19)

    def handler(req):
        calls.append(str(req.url))
        if str(req.url) == url(good):
            return httpx.Response(200, content=_udiff_zip())
        if str(req.url) == url(broken):
            return httpx.Response(503)
        return httpx.Response(404)

    arc = BhavcopyArchive(tmp_path, client=httpx.Client(transport=httpx.MockTransport(handler)),
                          today=lambda: date(2026, 12, 4))
    assert len(arc.day(good)) == 2 and len(arc.day(good)) == 2  # second read from disk
    assert arc.day(old_holiday) is None and arc.day(old_holiday) is None  # remembered as "no file"
    assert arc.day(fresh) is None and arc.day(fresh) is None  # may still be published: asked again
    assert arc.day(broken) is None and arc.failures == [f"{broken}: HTTP 503"]
    assert calls.count(url(good)) == 1 and calls.count(url(old_holiday)) == 1 and calls.count(url(fresh)) == 2
    assert arc.day(date(2024, 1, 5)) is None and len(calls) == 5  # before UDiFF: never requested


def _market(n_days=900, seed=7):
    days = NSE.next_trading_days(date(2023, 3, 1), n_days, include_start=True)
    rng = np.random.default_rng(seed)
    c = 18000 * np.exp(np.cumsum(rng.normal(0.0003, 0.009, len(days))))
    idx = pd.DatetimeIndex([pd.Timestamp(d).tz_localize(NSE.tz) for d in days])
    df = pd.DataFrame({"open": c, "high": c * 1.004, "low": c * 0.996, "close": c, "volume": 1.0}, index=idx)
    vix = pd.Series(14.0, index=idx)
    return df, vix


class _Svc:
    """The slice of IndexService the backtest uses, on synthetic data."""

    def __init__(self, df, vix, tmp_path):
        self.df, self.vix, self.cal, self.daily_bpy = df, vix, NSE, 248
        self.s = Settings(cache_dir=str(tmp_path), daily_vol_model="ewma")

    def _daily_inputs(self):
        return self.df, self.vix, {}

    def _complete_daily(self, df):
        return df

    _align_daily = staticmethod(IndexService._align_daily)


class _Archive:
    """Chains priced by Black-Scholes at 14% implied vol off each day's close."""
    downloaded, failures = 0, []

    def __init__(self, df):
        self.close = {ts.date(): float(c) for ts, c in df["close"].items()}

    def prefetch(self, days):
        pass

    def day(self, d):
        spot = self.close.get(d)
        if spot is None:
            return None
        exps = [x for x in NSE.next_trading_days(d, 12) if x.weekday() == 1][:2]
        rows = []
        for e in exps:
            t = (NSE.session_close(e) - NSE.session_close(d)).total_seconds() / (365 * 86400)
            for k in np.arange(round(spot / 50) * 50 - 1500, round(spot / 50) * 50 + 1550, 50):
                for kind in ("C", "P"):
                    p = max(bs_price(spot, float(k), t, 0.065, 0.14, kind), 0.05)
                    rows.append({"expiry": e, "strike": float(k), "type": kind, "open": p, "high": p, "low": p,
                                 "close": round(p, 2), "last": p, "settle": p, "oi": 1000.0, "chg_oi": 0.0,
                                 "volume": 500.0, "underlying": spot, "lot": 65})
        return pd.DataFrame(rows)


def test_backtest_trades_the_top_pick_and_settles_at_expiry(tmp_path):
    df, vix = _market()
    res = obt.run(_Svc(df, vix, tmp_path), days=40, archive=_Archive(df))
    assert "error" not in res, res
    assert res["days_ranked"] >= 30 and res["underlying_vs_index_close"] == 0.0
    assert {"Iron condor (~1 SD)", "Long straddle", "Bull call spread"} <= set(res["always"])
    desk, anyx, every = res["desk"], res["desk_any_expiry"], res["desk_every_day"]
    assert every["trades"] == res["days_ranked"] and desk["trades"] == sum(res["picks"].values())
    assert desk["trades"] < anyx["trades"] <= every["trades"] and res["max_sessions"] == 2
    assert anyx["trades"] == sum(b["trades"] for b in res["by_sessions"].values())
    # trades settling on one expiry share its outcome: the t-stat counts expiries
    assert desk["expiries"] < desk["trades"] and desk["t_stat"] is not None
    lo, hi = desk["avg_pnl_ci90"]
    assert lo < desk["avg_pnl"] < hi
    closes = {ts.date().isoformat(): float(c) for ts, c in df["close"].items()}
    for t in res["trades"]:
        assert t["taken"] and t["expected_pnl"] > 0 and t["expiry"] > t["date"] and 1 <= t["sessions"] <= 2
        assert t["settle"] == closes[t["expiry"]]  # settled on the expiry-day close
        legs = t["legs"]
        assert all(abs(leg["fill"] - leg["premium"]) >= 0.05 for leg in legs)  # slippage against us
        again = obt.settle_pnl(legs, t["settle"], t["lot"], obt.COST_PER_LEG * len(legs))
        assert np.isclose(again, t["pnl"])
    assert "Desk (EV > 0, expiry <= 2 sessions)" in obt.text(res)


def test_expiries_settle_at_the_level_nse_used():
    """Since 7 December 2026 that is the average from 15:00 to 15:30. On 22 December options settled at
    25,426.75 while the official close, set by the auction afterwards, was 25,465.20."""
    day = date(2026, 12, 22)
    rows = [{"expiry": day, "strike": k, "type": t, "settle": 25426.75, "underlying": 25465.2} for k in range(25000, 26000, 50) for t in "CP"]
    later = [{"expiry": date(2026, 12, 29), "strike": k, "type": "C", "settle": 26000.0 - k + 90, "underlying": 25465.2} for k in range(25000, 26000, 50)]
    f = pd.DataFrame(rows + later)
    assert settled_at(f, day) == 25426.75
    assert settled_at(f, date(2026, 12, 29)) is None  # still running: these are the options' own prices
    assert settled_at(None, day) is None and settled_at(f, date(2026, 12, 15)) is None
    assert settled_at(f.assign(settle=0.05), day) is None  # not an index level


def test_a_file_s_level_goes_before_the_official_close(tmp_path):
    df, vix = _market()

    class Settled(_Archive):
        def day(self, d):
            x = super().day(d)
            if x is None or d.weekday() != 1:
                return x
            ends = x[x["expiry"] == x["expiry"].min()].assign(expiry=d, settle=round(self.close[d] * 1.002, 2))
            return pd.concat([x, ends], ignore_index=True)
    closes = {ts.date().isoformat(): float(c) for ts, c in df["close"].items()}
    res = obt.run(_Svc(df, vix, tmp_path), days=40, archive=Settled(df))
    assert res["trades"] and all(t["settle"] == round(closes[t["expiry"]] * 1.002, 2) for t in res["trades"])


def test_stats_cluster_trades_by_expiry():
    # four trades on two expiries: two independent outcomes, not four
    one = obt._stats([100.0, 100.0, -50.0, -50.0], [1000.0] * 4, 10, ["a", "a", "b", "b"])
    four = obt._stats([100.0, 100.0, -50.0, -50.0], [1000.0] * 4, 10)
    assert one["expiries"] == 2 and four["expiries"] == 4
    assert abs(one["t_stat"]) < abs(four["t_stat"])  # fewer independent outcomes: less certain
    assert obt._stats([5.0], [10.0], 1)["t_stat"] is None


def test_chain_for_drops_untraded_strikes_and_reads_the_lot():
    a = _Archive(_market(300)[0])
    df = a.day(sorted(a.close)[-1])
    e = sorted(set(df["expiry"]))[0]
    df.loc[(df["expiry"] == e) & (df["strike"] == df["strike"].max()), "volume"] = 0
    ch = chain_for(df, e)
    assert ch["lot_size"] == 65 and len(ch["rows"]) == df[df["expiry"] == e]["strike"].nunique() - 1
    assert all(r["ce_ltp"] > 0 and r["pe_ltp"] > 0 for r in ch["rows"])


def test_a_new_record_reaches_the_tab_in_the_refresh_that_made_it(monkeypatch, tmp_path):
    """The tab is ranked before the backtests are rerun; it must not go on quoting the old record."""
    from quantscreener.engine import Engine
    d = Engine(settings=Settings(_env_file=None, db_path=str(tmp_path / "o.db"), cache_dir=str(tmp_path)), markets="IN").desks["IN"]
    new = {"desk": {"trades": 215, "t_stat": 0.8, "return_on_risk": 0.053}, "expected_vs_realised": {"avg_expected": 833.0, "avg_realised": 436.0},
           "start": "2024-07-08", "end": "2026-12-21"}
    monkeypatch.setattr(d, "s", Settings(_env_file=None, data_mode="live", cache_dir=str(tmp_path)))
    monkeypatch.setattr(d.index, "inputs", lambda: {"daily": None})
    monkeypatch.setattr(d.screener, "load", lambda: None)
    monkeypatch.setattr(d, "_backtest_models", lambda *a: {})
    monkeypatch.setattr(obt, "backtest_days", lambda *a: [])
    monkeypatch.setattr(obt, "run", lambda *a, **k: new)
    d.state["options"] = {"desk": {"active": True, "backtest": {"trades": 103, "t_stat": 1.6}}}
    d._backtests()
    assert d.state["options"]["desk"] == {"active": True, "backtest": {"trades": 215, "t_stat": 0.8, "return_on_risk": 0.053, "avg_expected": 833.0,
                                                                       "avg_realised": 436.0, "start": "2024-07-08", "end": "2026-12-21"}}
    monkeypatch.setattr(obt, "run", lambda *a, **k: {"error": "NSE's files are out of reach"})  # a failed rerun leaves the last record
    d._backtests()
    assert d.state["options"]["desk"]["backtest"]["trades"] == 215
