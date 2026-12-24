"""Which point-in-time records does NSE serve to this machine, and how far back?
Prints status, size and a sample of each; decides nothing."""
from __future__ import annotations

import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date

import httpx

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from quantscreener.data.nse_equity import HEADERS, HOST  # noqa: E402

SITE = "https://www.nseindia.com"
H = {**HEADERS, "Accept": "application/json,text/plain,*/*", "Accept-Language": "en-US,en;q=0.9"}
c = httpx.Client(headers=H, timeout=30, follow_redirects=True)


def get(url, n=300, referer=None):
    t = time.time()
    try:
        r = c.get(url, headers={"Referer": referer or f"{SITE}/all-reports"})
        body = r.text.replace("\r", "").replace("\n", " | ")
        return f"{r.status_code} {len(r.content):>9,}b {time.time() - t:4.1f}s {url}\n      {body[:n]}"
    except Exception as e:
        return f"{type(e).__name__} {url}"


print("# What NSE serves\n\n## Session cookies, then the report lists\n\n```")
for u in (SITE, f"{SITE}/all-reports"):
    try:
        r = c.get(u)
        print(r.status_code, u, len(r.content), "cookies:", sorted(c.cookies.keys())[:8])
    except Exception as e:
        print(type(e).__name__, u)
for key in ("CM", "favCapital", "INDEX"):
    print(get(f"{SITE}/api/daily-reports?key={key}", 1500))
print(get(f"{SITE}/api/merged-daily-reports?key=favCapital", 6000))
print("```\n\n## Daily P/E of every stock\n\n```")
days = [date(2010, 6, 1), date(2012, 6, 1), date(2014, 6, 2), date(2016, 6, 1), date(2018, 6, 1), date(2020, 6, 1), date(2022, 6, 1), date(2024, 6, 3),
        date(2025, 6, 2), date(2026, 12, 23)]
urls = [f"{HOST}content/equities/peDetail/PE_{d:%d%m%y}.csv" for d in days]
with ThreadPoolExecutor(4) as ex:
    for x in ex.map(lambda u: get(u, 260), urls):
        print(x)
print("```\n\n## Company events\n\n```")
A = f"{SITE}/api"
ref = f"{SITE}/companies-listing/corporate-filings-financial-results"
for u in (f"{A}/corporates-financial-results?index=equities&period=Quarterly&from_date=01-11-2026&to_date=03-11-2026",
          f"{A}/corporates-financial-results?index=equities&period=Quarterly&from_date=01-11-2018&to_date=03-11-2018",
          f"{A}/corporates-financial-results?index=equities&symbol=SBIN&period=Quarterly",
          f"{A}/corporate-board-meetings?index=equities&from_date=01-01-2027&to_date=31-01-2027",
          f"{A}/corporate-board-meetings?index=equities&from_date=01-10-2015&to_date=07-10-2015",
          f"{A}/event-calendar", f"{A}/event-calendar?index=equities&from_date=01-01-2027&to_date=31-01-2027",
          f"{A}/corporates-pit?index=equities&from_date=01-12-2026&to_date=03-12-2026",
          f"{A}/corporates-pit?index=equities&from_date=01-12-2018&to_date=03-12-2018",
          f"{A}/corporate-share-holdings-master?index=equities&symbol=SBIN",
          f"{A}/corporate-announcements?index=equities&from_date=22-12-2026&to_date=23-12-2026",
          f"{A}/corporate-announcements?index=equities&symbol=SBIN&from_date=14-12-2026&to_date=17-12-2026",
          f"{A}/corporates-corporateActions?index=equities&from_date=01-12-2026&to_date=31-01-2027",
          f"{A}/historical/bulk-deals?from=01-12-2026&to=03-12-2026",
          f"{A}/historicalOR/bulk-block-short-deals?optionType=bulk_deals&from=01-12-2026&to=03-12-2026",
          f"{A}/quote-equity?symbol=SBIN", f"{A}/reportASM?json=true", f"{A}/reportGSM?json=true",
          f"{A}/allIndices"):
    print(get(u, 700, ref))
    time.sleep(0.6)
print("```\n\n## Index history with P/E and P/B; futures and options files; volatility\n\n```")
for u in (f"{HOST}content/indices/ind_close_all_01062012.csv", f"{HOST}content/indices/ind_close_all_01062015.csv",
          f"{HOST}content/historical/DERIVATIVES/2014/JUN/fo02JUN2014bhav.csv.zip", f"{HOST}content/nsccl/fao_participant_oi_02062014.csv",
          f"{HOST}archives/nsccl/volt/CMVOLT_01062018.CSV", f"{HOST}content/fo/fo_secban.csv", f"{HOST}content/equities/bulk.csv",
          f"{HOST}content/equities/block.csv", f"{HOST}archives/equities/mktlots/fo_mktlots.csv",
          f"{HOST}content/cm/BhavCopy_NSE_CM_0_0_0_20261223_F_0000.csv.zip"):
    print(get(u, 330 if u.endswith(("csv", "CSV")) else 0))
print("```")
