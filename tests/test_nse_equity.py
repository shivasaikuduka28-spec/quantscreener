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
                px, prev = px / 2, prev / (2 if i > 300 else 1)  # NSE quotes the unadjusted previous close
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
    acts = pd.DataFrame([(days[300], "SPLIT", 10.0, "Bonus 1:1"), (days[100], "OLD", 10.0, "Interim Dividend - Rs 10 Per Share")],
                        columns=["date", "symbol", "face", "text"])
    p = ne.panels(lg, rename, funds, acts)
    c = p["close"]
    assert set(c.columns) == {"SPLIT", "NEW", "DEAD", "SMALL"}
    assert c["NEW"].notna().all()  # one series across the rename
    r = np.log(c).diff()
    assert r["SPLIT"].abs().max() < 0.06  # no -50% day at the bonus
    assert p["factor"]["SPLIT"].iloc[300] == pytest.approx(0.5)
    assert c["SPLIT"].iloc[-1] == pytest.approx(p["raw_close"]["SPLIT"].iloc[-1])  # today's prices are as quoted
    assert c["SPLIT"].iloc[0] == pytest.approx(p["raw_close"]["SPLIT"].iloc[0] / 2)
    q = p["raw_close"]["NEW"]
    assert c["NEW"].iloc[100] / c["NEW"].iloc[99] == pytest.approx(q.iloc[100] / (q.iloc[99] - 10))  # the dividend is a return


@pytest.mark.parametrize("text,face,want", [
    ("Face Value Split (Sub-Division) - From Rs 10/- Per Share To Re 1/- Per Share", 10, [("split", 0.1)]),
    ("Fv Split Rs.10/- To Rs.2/-", 10, [("split", 0.2)]),
    ("Bonus 1:2", 5, [("split", 2 / 3)]),
    ("Annual General Meeting/Dividend - Rs 5 Per Share/Bonus 4:1", 2, [("split", 0.2), ("dividend", 5)]),
    ("Interim Dividend - Rs 5 Per Share And Special Dividend - Rs 10.50 Per Share", 1, [("dividend", 15.5)]),
    ("Dividend-50%", 10, [("dividend", 5)]),
    ("Rights 1:15 @ Premium Rs 1247/-", 10, [("rights", 1 / 15)]),
    ("Demerger", 2, [("demerger", 0)]),
    ("Scheme Of Arrangement/Bonus Debentures 1:1", 1, [("demerger", 0)]),
    ("Buyback", 1, []), ("Annual General Meeting", 1, []),
])
def test_corporate_action_wording(text, face, want):
    got = ne.parse_action(text, face)
    assert [(k, pytest.approx(a)) for k, a, _ in got] == want


def quoted(path, opens=None):
    """One stock as quoted; opens default to the previous close."""
    days = pd.bdate_range("2024-01-01", periods=len(path))
    c = pd.DataFrame({"X": np.asarray(path, float)}, index=days)
    o = c.shift().fillna(c.iloc[0]) if opens is None else pd.DataFrame({"X": np.asarray(opens, float)}, index=days)
    raw = {"open": o, "high": np.maximum(o, c), "low": np.minimum(o, c), "close": c, "volume": c * 0 + 1, "value": c * 1.0, "delivery": c * np.nan}
    return raw, days


def acts(*rows):
    return pd.DataFrame(rows, columns=["date", "symbol", "face", "text"])


def test_adjustments_are_checked_against_the_price():
    # a 1:5 split that took effect two sessions after the stated day
    path = [100.] * 20 + [20.] * 20
    raw, d = quoted(path, [100.] * 20 + [20.] * 20)
    p = ne.adjust(raw, acts((d[18], "X", 10., "Face Value Split From Rs 10 To Rs 2")))
    assert p["factor"]["X"].iloc[20] == pytest.approx(.2) and (p["close"]["X"] == 20).all()
    # listed, but the price never moved: ignored and noted
    raw, d = quoted([100.] * 40)
    notes = []
    p = ne.adjust(raw, acts((d[18], "X", 10., "Bonus 1:1")), notes)
    assert (p["factor"] == 1).all().all() and "ignored" in notes[0][2]
    # not listed, but exactly half at the open: recognised and noted
    raw, d = quoted([100.] * 20 + [51.] * 20, [100.] * 20 + [50.5] * 20)
    notes = []
    p = ne.adjust(raw, None, notes)
    assert p["factor"]["X"].iloc[20] == pytest.approx(.5) and "inferred" in notes[0][2]
    # a crash during the day is a real loss, whatever its size
    raw, d = quoted([100.] * 20 + [45.] * 20)
    p = ne.adjust(raw, None)
    assert (p["factor"] == 1).all().all() and p["close"]["X"].iloc[20] / p["close"]["X"].iloc[19] == pytest.approx(.45)
    # bonus and split on one day multiply; the same line under two series counts once
    raw, d = quoted([1000.] * 20 + [100.] * 20, [1000.] * 20 + [100.] * 20)
    p = ne.adjust(raw, acts((d[20], "X", 2., "Bonus 4:1"), (d[20], "X", 2., "Face Value Split From Rs 2 To Re 1"), (d[20], "X", 2., "Bonus 4:1 ")))
    assert p["factor"]["X"].iloc[20] == pytest.approx(.1)
    # a demerger takes its size from the opening gap; rights use the issue price
    raw, d = quoted([100.] * 20 + [62.] * 20, [100.] * 20 + [60.] * 20)
    p = ne.adjust(raw, acts((d[20], "X", 2., "Demerger")))
    assert p["close"]["X"].iloc[20] / p["close"]["X"].iloc[19] == pytest.approx(62 / 60)
    raw, d = quoted([100.] * 20 + [90.] * 20, [100.] * 20 + [90.] * 20)
    p = ne.adjust(raw, acts((d[20], "X", 10., "Rights 1:4 @ Premium Rs 40/-")))
    assert p["factor"]["X"].iloc[20] == pytest.approx((100 + .25 * 50) / 125)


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


def full_file(d, i0=0):
    line = "S{i:04d}, EQ, {d:%d-%b-%Y}, 100, 100, 101, 99, 100, {c}, 100, 1000, 1.00, 50, 600, 60.00\n"
    return (FULL + "".join(line.format(i=i, d=d, c=100 + i0 + i % 7) for i in range(150))).encode()


def test_archive_downloads_each_day_once(tmp_path):
    files = {ne.full_url(date(2026, 12, d)).rsplit("/", 1)[-1]: full_file(date(2026, 12, d), d) for d in (21, 22, 23)}
    # asked for Christmas, NSE sends the 23rd again
    files[ne.full_url(date(2026, 12, 25)).rsplit("/", 1)[-1]] = files[ne.full_url(date(2026, 12, 23)).rsplit("/", 1)[-1]]
    c = FakeClient(files)
    arc = ne.EquityArchive(tmp_path, client=c, today=lambda: date(2027, 1, 20), pause=0)
    assert arc.update(date(2026, 12, 19), date(2026, 12, 25), workers=2) == 3
    n = len(c.asked)
    arc2 = ne.EquityArchive(tmp_path, client=c, today=lambda: date(2027, 1, 20), pause=0)
    assert arc2.update(date(2026, 12, 19), date(2026, 12, 25)) == 0 and len(c.asked) == n  # sessions and holidays are remembered
    lg = arc2.long(date(2026, 12, 19), date(2026, 12, 25))
    assert lg["date"].nunique() == 3 and len(lg) == 450


def test_repeats_saved_by_an_earlier_version_are_dropped(tmp_path):
    a, b = (ne.parse_full(full_file(date(2026, 12, d), d).decode()) for d in (22, 23))
    arc = ne.EquityArchive(tmp_path, client=FakeClient({}), today=lambda: date(2026, 12, 25), pause=0)
    arc._save(2026, {"days": {date(2026, 12, 22): a, date(2026, 12, 23): b, date(2026, 12, 24): b.copy(), date(2026, 12, 25): b.copy()}, "closed": set()})
    arc.update(date(2026, 12, 22))
    rec = arc._load(2026)
    assert sorted(rec["days"]) == [date(2026, 12, 22), date(2026, 12, 23)] and date(2026, 12, 24) in rec["closed"]


def test_results_days_are_kept_by_month(tmp_path, monkeypatch):
    """Only meetings about results count; a past month is asked for once."""
    calls = []
    rows = {"10-2026": [{"bm_date": "17-Oct-2026", "bm_symbol": "HDFCBANK", "bm_purpose": "Financial Results", "bm_desc": "to approve results"},
                        {"bm_date": "20-Oct-2026", "bm_symbol": "ACME", "bm_purpose": "Buyback", "bm_desc": "to consider a buyback"},
                        {"bm_date": "21-Oct-2026", "bm_symbol": "SBIN", "bm_purpose": "Board Meeting Intimation",
                         "bm_desc": "approve the Unaudited Financial results for the quarter"}]}

    class Client:
        def get(self, url):
            calls.append(url)
            m = url.split("from_date=01-")[1][:7] if "from_date" in url else ""
            return type("R", (), {"status_code": 200, "json": lambda self: rows.get(m, [])})()

    arc = ne.EquityArchive(tmp_path, pause=0)
    monkeypatch.setattr(arc, "_client", Client())
    monkeypatch.setattr(arc, "_today", lambda: date(2026, 11, 10))
    got = arc.results_days(date(2026, 10, 1), date(2026, 11, 30))
    assert list(got["symbol"]) == ["HDFCBANK", "SBIN"] and got["date"].iloc[0] == pd.Timestamp("2026-10-17")
    n = sum("from_date" in c for c in calls)
    arc.results_days(date(2026, 10, 1), date(2026, 11, 30))
    assert n == 2 and sum("from_date" in c for c in calls) == 3  # October is kept, November asked for again
