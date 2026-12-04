"""Scheduled market-moving events: the RBI's and the Fed's rate decisions,
India's Union Budget, and the US inflation (CPI) and jobs reports.

Each event is stored at the moment its news lands. It moves the close of the
first session of a market that ends after that moment: a US CPI report at
08:30 New York time moves that day's S&P 500 close, and the next Nifty close,
because NSE has already shut for the day.

The forecast does not model these events, but option prices do: ahead of one,
implied volatility rises, so the model's range can look narrow and selling
premium can look cheap when it isn't. The dashboard, the options desk and the
morning brief therefore name the events ahead.

The dates come from the official calendars and need a yearly update, like the
NSE holidays. The Fed publishes the next year's FOMC dates in the summer, the
BLS its release calendar in the autumn, and the RBI its MPC schedule each
March. `python -m quantscreener check` warns when the list is running out.
Sources: federalreserve.gov/monetarypolicy/fomccalendars.htm (revised 12
November 2026), bls.gov/schedule (2026 and 2027 calendars), and the RBI press
release of 23 March 2026 with the MPC schedule for 2026-27.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time

from .base import ET, IST, Calendar


@dataclass(frozen=True)
class Event:
    when: datetime  # timezone-aware: the moment the news lands
    name: str
    region: str  # "IN" or "US": where it is decided
    kind: str  # rates, inflation, jobs, budget


def _us(d: str, hm: str, name: str, kind: str) -> Event:
    h, m = map(int, hm.split(":"))
    return Event(datetime.combine(date.fromisoformat(d), time(h, m), ET), name, "US", kind)


def _in(d: str, hm: str, name: str, kind: str) -> Event:
    h, m = map(int, hm.split(":"))
    return Event(datetime.combine(date.fromisoformat(d), time(h, m), IST), name, "IN", kind)


FED, CPI, JOBS = "Fed rate decision", "US CPI inflation", "US jobs report"
RBI = "RBI policy decision"

EVENTS: tuple[Event, ...] = tuple(sorted([
    # Fed: the statement comes at 14:00 New York time on the meeting's second
    # day. The 26-27 October 2027 meeting discusses strategy only (no decision).
    _us("2026-12-09", "14:00", FED, "rates"),
    _us("2027-01-27", "14:00", FED, "rates"),
    _us("2027-03-17", "14:00", FED, "rates"),
    _us("2027-04-28", "14:00", FED, "rates"),
    _us("2027-06-09", "14:00", FED, "rates"),
    _us("2027-07-28", "14:00", FED, "rates"),
    _us("2027-09-15", "14:00", FED, "rates"),
    _us("2027-11-17", "14:00", FED, "rates"),
    _us("2028-01-26", "14:00", FED, "rates"),
    # BLS releases come out at 08:30 New York time
    *(_us(d, "08:30", f"{CPI} ({m})", "inflation") for d, m in (
        ("2026-12-10", "November"), ("2027-01-13", "December"), ("2027-02-11", "January"),
        ("2027-03-10", "February"), ("2027-04-13", "March"), ("2027-05-12", "April"), ("2027-06-10", "May"),
        ("2027-07-14", "June"), ("2027-08-11", "July"), ("2027-09-14", "August"), ("2027-10-14", "September"),
        ("2027-11-10", "October"), ("2027-12-10", "November"))),
    *(_us(d, "08:30", f"{JOBS} ({m})", "jobs") for d, m in (
        ("2026-12-04", "November"), ("2027-01-08", "December"), ("2027-02-05", "January"),
        ("2027-03-05", "February"), ("2027-04-02", "March"), ("2027-05-07", "April"), ("2027-06-04", "May"),
        ("2027-07-02", "June"), ("2027-08-06", "July"), ("2027-09-03", "August"), ("2027-10-08", "September"),
        ("2027-11-05", "October"), ("2027-12-03", "November"))),
    # RBI: the MPC's decision is announced at 10:00 IST on the meeting's last
    # day. The 2027-28 schedule comes out around March 2027.
    _in("2026-12-04", "10:00", RBI, "rates"),
    _in("2027-02-05", "10:00", RBI, "rates"),
    # the Union Budget is presented on 1 February at 11:00 IST
    _in("2027-02-01", "11:00", "Union Budget", "budget"),
], key=lambda e: e.when))

# whose events move each market: the Nifty answers to the Fed and US data too
REGIONS = {"IN": ("IN", "US"), "US": ("US",)}


def last_scheduled(region: str, kind: str | None = None) -> date | None:
    """The date of the last event on file for a region (and kind), for the
    staleness check."""
    days = [e.when.date() for e in EVENTS if e.region == region and kind in (None, e.kind)]
    return max(days) if days else None


# what `check` watches: the regular releases, with who publishes the next dates
# and when (the Budget is a single yearly date and is not checked)
WATCH = (("US", "rates", "Fed meetings", "the Fed, in the summer"),
         ("US", "inflation", "US CPI", "the BLS, in the autumn"),
         ("US", "jobs", "US jobs reports", "the BLS, in the autumn"),
         ("IN", "rates", "RBI policy", "the RBI, around the end of March"))


def coverage(today: date, warn_days: int = 21) -> tuple[str, str]:
    """('ok' or 'warn', detail): how far ahead the scheduled events reach."""
    parts, stale = [], []
    for region, kind, label, who in WATCH:
        last = last_scheduled(region, kind)
        parts.append(f"{label} to {last}")
        if last is None or (last - today).days < warn_days:
            stale.append(f"{label} (next dates from {who})")
    if stale:
        return "warn", ("Add the next dates to quantscreener/data/events.py: " + "; ".join(stale) +
                        ". On file: " + ", ".join(parts))
    return "ok", "On file: " + ", ".join(parts)


def events_between(start: datetime, end: datetime, market: str = "IN") -> list[Event]:
    regions = REGIONS.get(market, (market,))
    return [e for e in EVENTS if e.region in regions and start < e.when <= end]


def session_events(cal: Calendar, d: date, market: str = "IN") -> list[Event]:
    """The events that land after the previous session's close and by the
    close of session d, so that d's close is the first to price them in."""
    return events_between(cal.session_close(cal.previous_trading_day(d)), cal.session_close(d), market)


def describe(e: Event, tz, with_day: bool = True) -> dict:
    """An event for the API and the alerts, in a market's own time zone."""
    local = e.when.astimezone(tz)
    when = local.strftime("%a %d %b %H:%M") if with_day else local.strftime("%H:%M")
    return {"name": e.name, "region": e.region, "kind": e.kind, "at": local.isoformat(), "when": when}


def upcoming(cal: Calendar, market: str, now: datetime, sessions: int = 10) -> list[dict]:
    """Events over the next `sessions` sessions, each tagged with the session
    whose close it moves first."""
    days = cal.next_trading_days(now.astimezone(cal.tz).date(), sessions, include_start=True)
    out = []
    for d in days:
        for e in session_events(cal, d, market):
            if e.when > now:
                out.append({**describe(e, cal.tz), "session": d.isoformat()})
    return out
