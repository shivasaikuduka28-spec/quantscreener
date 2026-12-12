import httpx
import pandas as pd

from quantscreener.data import nse_indices
from quantscreener.news.engine import match_symbols, name_aliases
from quantscreener.picks import select

CSV = "﻿Company Name,Industry,Symbol,Series,ISIN Code\n" + "\n".join(
    f"Company {i} Ltd.,Industry {i % 3},SYM{i},EQ,INE{i:09d}" for i in range(12)) + \
    "\nSome Bond Co.,Financial Services,BONDX,N1,INE999999999\n"


def _client(files: dict[str, str]):
    def handler(req: httpx.Request):
        name = req.url.path.rsplit("/", 1)[-1]
        return httpx.Response(200, text=files[name]) if name in files else httpx.Response(404)
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_parse_keeps_equity_series_only():
    rows = nse_indices.parse(CSV)
    assert len(rows) == 12 and rows[0] == {"symbol": "SYM0", "name": "Company 0 Ltd.", "industry": "Industry 0"}


def test_resolve_segments_first_list_wins_and_caches(tmp_path):
    mid = CSV.replace("SYM0,", "SYM0,").replace("SYM1,", "MID1,")  # SYM0 is in both lists: stays large
    c = _client({"ind_nifty100list.csv": CSV, "ind_niftymidcap100list.csv": mid})
    r = nse_indices.resolve("large:nifty100,mid:midcap100", tmp_path, live=True, client=c)
    assert r["segments"]["SYM0"] == "large" and r["segments"]["MID1"] == "mid"
    assert [(i["segment"], i["count"], i["source"]) for i in r["info"]] == [("large", 12, "nse"), ("mid", 1, "nse")]
    assert r["names"]["SYM3"] == "Company 3 Ltd." and r["universe"]["SYM3"] == "Industry 0"
    # NSE down: the cached copy is used; nothing cached: a labelled built-in sample
    down = _client({})
    again = nse_indices.resolve("large:nifty100", tmp_path, live=True, client=down)
    assert len(again["universe"]) == 12
    stale = nse_indices.constituents("nifty100", tmp_path, down, max_age=0)
    assert stale[1] == "cache"
    fresh = nse_indices.resolve("small:smallcap100", tmp_path / "empty", live=True, client=down)
    assert fresh["info"][0]["source"] == "built-in sample" and fresh["info"][0]["count"] > 5


def test_segment_spec_detection():
    assert nse_indices.is_segment_spec("segments") and nse_indices.is_segment_spec("large:nifty100,small:smallcap250")
    assert not nse_indices.is_segment_spec("nifty50") and not nse_indices.is_segment_spec("RELIANCE,TCS")


def test_scores_rank_within_each_segment():
    from quantscreener.equity.screener import Screener
    from types import SimpleNamespace
    df = pd.DataFrame({"segment": ["large"] * 3 + ["small"] * 3,
                       "upside_pct": [10, 20, 30, 1, 2, 3], "pe": 15.0, "sector_pe": 15.0, "pb": 2.0, "roe": .1,
                       "margin": .1, "de": 1.0, "eps_growth": .1, "mom_12_1": .1, "rel_60": .1, "sma200_dist": .1,
                       "pred_ret_10d": 0.0, "rsi": 50.0, "valuation_flag": None}, index=list("ABCDEF"))
    sc = Screener.__new__(Screener)
    sc._score(df, 0.0)
    # the best small cap scores like the best large cap, though its upside is 10x smaller
    assert df.loc["F", "score_value"] == df.loc["C", "score_value"]


def _row(sym, seg, score):
    return {"symbol": sym, "segment": seg, "signal": "Buy candidate", "score": score, "price": 100, "target_10d": 110,
            "stop_loss": 95, "reward_risk": 2.0}


def test_picks_take_up_to_three_per_segment_in_order():
    rows = [_row(f"L{i}", "large", 90 - i) for i in range(5)] + [_row("S1", "small", 99)] + \
           [_row(f"M{i}", "mid", 80 - i) for i in range(4)]
    assert [p["symbol"] for p in select(rows)] == ["L0", "L1", "L2", "M0", "M1", "M2", "S1"]
    assert select(rows)[-1]["segment"] == "small"


def test_company_names_become_headline_aliases():
    a = name_aliases({"FEDERALBNK": "The Federal Bank Ltd.", "DIXON": "Dixon Technologies (India) Ltd.",
                      "BANKINDIA": "Bank of India", "MRF": "MRF Ltd.", "TCS": "Tata Consultancy Services Ltd."},
                     {"TCS": ["tcs"]})
    assert a == {"FEDERALBNK": ["federal bank"], "DIXON": ["dixon technologies"], "BANKINDIA": ["bank of india"]}
    assert match_symbols("Dixon Technologies jumps; Federal Bank slips", "IN", a) == ["FEDERALBNK", "DIXON"]
