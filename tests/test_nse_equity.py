"""NSE's daily equity files: parsing, split adjustment, renames, funds and a
universe that only uses what was known at the time."""
import io
import zipfile
from datetime import date

import numpy as np
import pandas as pd
import pytest

from quantscreener.data import nse_equity as ne

FULL = ("SYMBOL, SERIES, DATE1, PREV_CLOSE, OPEN_PRICE, HIGH_PRICE, LOW_PRICE, LAST_PRICE, CLOSE_PRICE, AVG_PRICE, "
        "TTL_TRD_QNTY, TURNOVER_LACS, NO_OF_TRADES, DELIV_QTY, DELIV_PER\n")
CM = "SYMBOL,SERIES,OPEN,HIGH,LOW,CLOSE,LAST,PREVCLOSE,TOTTRDQTY,TOTTRDVAL,TIMESTAMP,TOTALTRADES,ISIN,\n"
UDIFF = ("TradDt,BizDt,Sgmt,Src,FinInstrmTp,FinInstrmId,ISIN,TckrSymb,SctySrs,XpryDt,OpnPric,HghPric,LwPric,ClsPric,LastPric,"
         "PrvsClsgPric,TtlTradgVol,TtlTrfVal,TtlNbOfTxsExctd\n")


def zipped(text):
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        z.writestr("x.csv", text)
    return b.getvalue()


def test_parsers_agree_on_columns_and_units():
    a = ne.parse_full(FULL + "SBIN, EQ, 23-Dec-2026, 1087.00, 1088, 1095, 1080, 1090, 1091.5, 1089, 1000000, 10890.00, 5000, 600000, 60.00\n"
                             "SGBX, GB, 23-Dec-2026, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, -, -\n"
                             "NODEL, BE, 23-Dec-2026, 10, 10, 11, 9, 10, 10, 10, 100, 0.01, 5, -, -\n")
    assert list(a["symbol"]) == ["SBIN", "NODEL"]  # bonds are not equities
    sbin = a.iloc[0]
    assert sbin["value"] == pytest.approx(10890e5) and sbin["delivery"] == 60 and sbin["prev"] == 1087
    assert np.isnan(a.iloc[1]["delivery"])
    b = ne.parse_cm(zipped(CM + "SBIN,EQ,1088,1095,1080,1091.5,1090,1087,1000000,1089000000,02-JAN-2018,5000,INE062A01020,\n"))
    c = ne.parse_cm(zipped(UDIFF + "2026-12-23,2026-12-23,CM,NSE,STK,3045,INE062A01020,SBIN,EQ,,1088,1095,1080,1091.5,1090,1087,1000000,1089000000,5000\n"))
    for x in (b, c):
        assert x.iloc[0]["isin"] == "INE062A01020"
        assert x.iloc[0][["open", "high", "low", "close", "prev", "volume", "value"]].astype(float).tolist() == \
            sbin[["open", "high", "low", "close", "prev", "volume", "value"]].astype(float).tolist()


def make_long(n=400):
    """SPLIT halves by a 1:1 bonus at bar 300, OLD becomes NEW at bar 200, DEAD stops trading at bar 350, FUND is an ETF."""
    days = pd.bdate_range("2024-01-01", periods=n)
    rng = np.random.default_rng(1)
    rows = []
    for sym, vol in (("SPLIT", 1e9), ("OLD", 8e8), ("DEAD", 6e8), ("SMALL", 1e6), ("FUND", 9e9)):
        c = 200 * np.exp(np.cumsum(rng.normal(0, 0.01, n)))
        for i, d in enumerate(days):
            if sym == "DEAD" and i >= 350:
                break
            px, prev = c[i], c[i - 1] if i else c[0]
            if sym == "SPLIT" and i >= 300:
                px, prev = px / 2, prev / 2  # NSE's own previous close is adjusted on the ex-date
            name = "NEW" if sym == "OLD" and i >= 200 else sym
            rows.append((d, name, "EQ", prev, px * .995, px * 1.01, px * .99, px, vol / px, vol, 10., 50.))
    lg = pd.DataFrame(rows, columns=["date", *ne.COLUMNS])
    return lg, days


def test_splits_and_renames_leave_continuous_returns():
    lg, days = make_long()
    isins = pd.DataFrame([(d, s, i) for d in (days[0], days[150], days[250], days[399]) for s, i in (
        ("SPLIT", "INE1"), ("NEW" if d >= days[200] else "OLD", "INE2"), ("DEAD", "INE3"), ("SMALL", "INE4"), ("FUND", "INF9"))],
        columns=["date", "symbol", "isin"])
    rename, funds = ne.companies(isins)
    assert rename == {"OLD": "NEW"} and funds == {"FUND"}
    p = ne.panels(lg, rename, funds)
    c = p["close"]
    assert set(c.columns) == {"SPLIT", "NEW", "DEAD", "SMALL"}
    assert c["NEW"].notna().all()  # one series across the rename
    r = np.log(c).diff()
    assert r["SPLIT"].abs().max() < 0.06  # no -50% day at the bonus
    assert p["factor"]["SPLIT"].iloc[300] == pytest.approx(0.5)
    assert c["SPLIT"].iloc[-1] == pytest.approx(p["raw_close"]["SPLIT"].iloc[-1])  # today's prices are as quoted
    assert c["SPLIT"].iloc[0] == pytest.approx(p["raw_close"]["SPLIT"].iloc[0] / 2)


def test_universe_uses_only_the_past():
    lg, days = make_long()
    p = ne.panels(lg, {"OLD": "NEW"}, {"FUND"})
    u = ne.liquid_universe(p, n=2, window=60, min_history=100)
    assert u.iloc[:95].notna().sum().sum() == 0  # nobody has the history yet
    assert u["DEAD"].iloc[120:].notna().sum() == 0 and u["SMALL"].notna().sum() == 0  # third and fourth by value
    u3 = ne.liquid_universe(p, n=3, window=60, min_history=100)
    assert u3["DEAD"].iloc[340] == 3 and np.isnan(u3["DEAD"].iloc[360])  # in while it traded, out after it stopped
    # the future must not change the past
    short = {k: v.iloc[:300] for k, v in p.items()}
    pd.testing.assert_frame_equal(u3.iloc[:300], ne.liquid_universe(short, n=3, window=60, min_history=100))


class FakeClient:
    def __init__(self, files):
        self.files, self.asked = files, []

    def get(self, url):
        self.asked.append(url)

        class R:
            pass
        r = R()
        body = self.files.get(url.rsplit("/", 1)[-1])
        r.status_code = 200 if body is not None else 404
        r.content = body or b""
        return r


def test_archive_downloads_each_day_once(tmp_path):
    line = "S{i:04d}, EQ, x, 100, 100, 101, 99, 100, 100, 100, 1000, 1.00, 50, 600, 60.00\n"
    body = (FULL + "".join(line.format(i=i) for i in range(150))).encode()
    files = {ne.full_url(date(2026, 12, d)).rsplit("/", 1)[-1]: body for d in (21, 22, 23)}
    c = FakeClient(files)
    arc = ne.EquityArchive(tmp_path, client=c, today=lambda: date(2027, 1, 20), pause=0)
    assert arc.update(date(2026, 12, 19), date(2026, 12, 25), workers=2) == 3
    n = len(c.asked)
    arc2 = ne.EquityArchive(tmp_path, client=c, today=lambda: date(2027, 1, 20), pause=0)
    assert arc2.update(date(2026, 12, 19), date(2026, 12, 25)) == 0 and len(c.asked) == n  # sessions and holidays are remembered
    lg = arc2.long(date(2026, 12, 19), date(2026, 12, 25))
    assert lg["date"].nunique() == 3 and len(lg) == 450
