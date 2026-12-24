"""What the product costs to run: LLM calls (priced per call, see
llm/client.py), the hosting platform, and any fixed monthly costs from
settings, with the free services listed so the total is complete.

GitHub Actions usage is read from GitHub's API by the scheduled job itself
(it has a token for its own repository) and stored for this report.
"""
from __future__ import annotations

import calendar
import logging
import os
from collections import defaultdict
from datetime import datetime, timedelta, timezone

import httpx

log = logging.getLogger(__name__)

# Free tiers and services this app uses (shown as $0 so nothing is hidden)
FREE = [
    ("Yahoo Finance", "Prices, fundamentals, option chains (US), streaming quotes", "Free, unofficial; rate limited"),
    ("NSE", "Option chain, FII/DII flows, daily F&O file", "Free public data"),
    ("Kalshi", "S&P 500 and Nasdaq-100 range-market odds", "Free public market data"),
    ("News feeds", "RSS from Google News, Reuters, Moneycontrol and others", "Free"),
    ("ntfy", "Phone push alerts", "Free on ntfy.sh"),
    ("GitHub Pages", "Hosts the dashboard", "Free"),
]
# GitHub-hosted Linux runner, per minute, when a private repository passes its included minutes.
# Public repositories use standard runners free.
ACTIONS_PRIVATE_PER_MIN = 0.008
ACTIONS_INCLUDED_MIN = 2000


def parse_fixed(spec: str) -> list[dict]:
    """'VPS:6,Domain:1.2' -> [{'name': 'VPS', 'monthly_usd': 6.0}, ...]"""
    out = []
    for part in (spec or "").split(","):
        name, _, amt = part.partition(":")
        try:
            if name.strip() and amt.strip():
                out.append({"name": name.strip(), "monthly_usd": float(amt)})
        except ValueError:
            continue
    return out


def github_usage(token: str | None = None, repo: str | None = None, now: datetime | None = None) -> dict | None:
    """This month's workflow runs and their minutes, from the GitHub API
    (only inside GitHub Actions, where GITHUB_TOKEN and GITHUB_REPOSITORY are set)."""
    token = token or os.environ.get("GITHUB_TOKEN")
    repo = repo or os.environ.get("GITHUB_REPOSITORY")
    if not token or not repo:
        return None
    now = now or datetime.now(timezone.utc)
    start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    h = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"}
    try:
        with httpx.Client(base_url="https://api.github.com", headers=h, timeout=20) as c:
            info = c.get(f"/repos/{repo}").json()
            runs, by_wf, page = 0, defaultdict(lambda: {"runs": 0, "minutes": 0.0}), 1
            while page <= 30:
                r = c.get(f"/repos/{repo}/actions/runs", params={"created": f">={start:%Y-%m-%d}", "per_page": 100,
                                                                  "page": page})
                r.raise_for_status()
                rows = r.json().get("workflow_runs") or []
                for w in rows:
                    try:
                        a = datetime.fromisoformat(w["run_started_at"].replace("Z", "+00:00"))
                        b = datetime.fromisoformat(w["updated_at"].replace("Z", "+00:00"))
                    except (KeyError, TypeError, ValueError):
                        continue
                    # runs are billed per job, rounded up to the minute; the run's wall time is a close lower bound
                    g = by_wf[w.get("name") or "?"]
                    g["runs"] += 1
                    g["minutes"] += max((b - a).total_seconds(), 0) / 60
                    runs += 1
                if len(rows) < 100:
                    break
                page += 1
    except Exception as e:
        log.info("GitHub usage failed: %s", e)
        return {"error": str(e)[:200], "at": now.isoformat()}
    minutes = sum(g["minutes"] for g in by_wf.values())
    private = bool(info.get("private"))
    cost = max(minutes - ACTIONS_INCLUDED_MIN, 0) * ACTIONS_PRIVATE_PER_MIN if private else 0.0
    return {"at": now.isoformat(), "month": f"{start:%Y-%m}", "repo_private": private, "runs": runs,
            "minutes": round(minutes, 1), "cost_usd": round(cost, 2),
            "workflows": {k: {"runs": v["runs"], "minutes": round(v["minutes"], 1)} for k, v in by_wf.items()},
            "note": ("Private repository: Linux minutes beyond the included 2,000 a month are estimated at "
                     f"${ACTIONS_PRIVATE_PER_MIN}/min" if private else
                     "Public repository: standard GitHub-hosted runners are free")}


def report(store, settings, usd_inr: float | None = None, now: datetime | None = None, outages: list | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    day0 = now.replace(hour=0, minute=0, second=0, microsecond=0)
    month0 = day0.replace(day=1)
    rows = store.llm_usage(min(month0, day0 - timedelta(days=13)).isoformat())
    mtd = [r for r in rows if r["ts"] >= month0.isoformat()]

    def agg(rs, key):
        out = defaultdict(lambda: {"calls": 0, "failed": 0, "input_tokens": 0, "output_tokens": 0, "searches": 0,
                                   "cost_usd": 0.0})
        for r in rs:
            g = out[key(r)]
            g["calls"] += 1
            g["failed"] += 0 if r["ok"] else 1
            g["input_tokens"] += r["input_tokens"] or 0
            g["output_tokens"] += r["output_tokens"] or 0
            g["searches"] += r["searches"] or 0
            g["cost_usd"] += r["cost_usd"] or 0.0
        return [{"key": k, **v} for k, v in sorted(out.items(), key=lambda kv: -kv[1]["cost_usd"])]

    days = [(day0 - timedelta(days=i)).date().isoformat() for i in range(13, -1, -1)]
    per_day = {d: 0.0 for d in days}
    for r in rows:
        d = r["ts"][:10]
        if d in per_day:
            per_day[d] += r["cost_usd"] or 0.0
    llm_today = sum(r["cost_usd"] or 0 for r in rows if r["ts"] >= day0.isoformat())
    llm_mtd = sum(r["cost_usd"] or 0 for r in mtd)
    dim = calendar.monthrange(now.year, now.month)[1]
    elapsed = max((now - month0).total_seconds() / 86400, 0.5)
    gh = store.get("platform:github") or None
    fixed = parse_fixed(settings.cost_fixed_monthly)
    fixed_mtd = sum(f["monthly_usd"] for f in fixed) * elapsed / dim
    fixed_month = sum(f["monthly_usd"] for f in fixed)
    gh_cost = (gh or {}).get("cost_usd") or 0.0
    total_mtd = llm_mtd + gh_cost + fixed_mtd
    # month-end projection: the recent run-rate (last 7 days) for the LLM; fixed costs in full
    last7 = sum(per_day[d] for d in days[-7:])
    rate = last7 / 7 if any(per_day[d] for d in days[-7:]) else llm_mtd / elapsed
    projected = llm_mtd + rate * max(dim - elapsed, 0) + (gh_cost / elapsed * dim if gh_cost else 0) + fixed_month
    bases = defaultdict(int)
    for r in mtd:
        bases[r["cost_basis"] or "?"] += 1
    return {
        "generated_at": now.isoformat(), "month": f"{month0:%Y-%m}", "currency": "USD", "usd_inr": usd_inr,
        "totals": {"today_llm_usd": llm_today, "month_to_date_usd": total_mtd, "projected_month_usd": projected,
                   "llm_month_to_date_usd": llm_mtd},
        "budget": {"daily_usd": settings.llm_daily_budget_usd, "monthly_usd": settings.llm_monthly_budget_usd,
                   "max_calls_per_hour": settings.llm_max_calls_per_hour},
        "llm": {"by_provider": agg(mtd, lambda r: r["provider"]), "by_purpose": agg(mtd, lambda r: r["purpose"] or "other"),
                "by_model": agg(mtd, lambda r: f"{r['provider']}: {r['model']}"),
                "per_day": [{"date": d, "cost_usd": round(per_day[d], 4)} for d in days],
                "cost_basis": dict(bases), "outages": outages or [],
                "keys": {"xai": bool(settings.xai_api_key), "anthropic": bool(settings.anthropic_api_key)},
                "prices": {"xai": {"input_per_m": settings.xai_price_input_per_m,
                                   "cached_input_per_m": settings.xai_price_cached_input_per_m,
                                   "output_per_m": settings.xai_price_output_per_m,
                                   "search_per_k": settings.xai_price_search_per_k},
                           "anthropic": {"input_per_m": settings.anthropic_price_input_per_m,
                                         "cache_read_per_m": settings.anthropic_price_cache_read_per_m,
                                         "output_per_m": settings.anthropic_price_output_per_m,
                                         "search_per_k": settings.anthropic_price_search_per_k}}},
        "platform": {"github_actions": gh, "fixed": fixed, "fixed_month_to_date_usd": fixed_mtd},
        "free": [{"name": n, "use": u, "note": t} for n, u, t in FREE],
    }
