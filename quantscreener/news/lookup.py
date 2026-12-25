"""Look for the reason.

The market feeds name a few dozen companies a day. So when a stock moves on
its own and nothing stored says why, this asks Google News about that company
and that day, and keeps the few headlines that do. The same for a sector that
parted from the market, and for the index itself. No AI is involved.
"""
from __future__ import annotations

import hashlib
import logging
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta

import pandas as pd

from .context import EVENT, group_members, moved, own_news, tone
from .names import SHORT

log = logging.getLogger(__name__)

OWN, KIND, WHOLE = 0.02, 0.01, 0.004  # what counts as a move worth a search: of a stock against its kind, of a sector against the market, of the index
OWN_FOLLOWED = 0.01                   # the same for a stock the app has told people to buy or hold
AGAIN = timedelta(hours=2)            # a day the papers haven't finished with is searched again
SETTLED = timedelta(hours=5)          # after the close they have
KEEP, REMEMBER, WORKERS = 3, 45, 8
INDEX = "^index"
WORDS = {"IN": {INDEX: '(Sensex OR Nifty) (closes OR ends OR settles OR falls OR gains)', "PSU banks": '"PSU bank" OR "PSU banks"', "private banks": '"private banks" OR "private bank stocks"', "banks": '"Bank Nifty" OR "bank stocks"',
                "IT companies": '"IT stocks" OR "Nifty IT"', "drug makers": '"pharma stocks" OR "Nifty Pharma"', "car makers": '"auto stocks" OR "Nifty Auto"', "metal companies": '"metal stocks" OR "Nifty Metal"',
                "property developers": '"realty stocks" OR "Nifty Realty"', "consumer goods companies": '"FMCG stocks" OR "Nifty FMCG"', "oil marketing companies": '"OMC stocks" OR "oil marketing companies"',
                "power companies": '"power stocks"', "cement companies": '"cement stocks"', "telecom companies": '"telecom stocks"', "defence companies": '"defence stocks"', "railway companies": '"railway stocks" OR "rail stocks"'},
         "US": {INDEX: '("S&P 500" OR "Wall Street") (stocks OR closes OR falls OR rises)'}}


class Lookup:
    def __init__(self, news, context, store, m):
        self.news, self.context, self.store, self.m = news, context, store, m
        self.key = f"lookups:{m.id}"

    def searched(self) -> dict[str, str]:
        """{"AXISBANK 2026-12-18": when it was searched}"""
        return self.store.get(self.key) or {}

    def nothing_found(self) -> dict[str, set[str]]:
        """{stock: days searched}, for the page to say so."""
        out: dict[str, set[str]] = {}
        for k in self.searched():
            what, day = k.rsplit(" ", 1)
            out.setdefault(what, set()).add(day)
        return out

    def _open(self, what: str, day: str, done: dict[str, str], now: datetime) -> bool:
        """Whether a day is still worth a search."""
        last = done.get(f"{what} {day}")
        if last is None:
            return True
        last = datetime.fromisoformat(last)
        settled = datetime.combine(date.fromisoformat(day), self.m.cal.close, self.m.cal.tz) + SETTLED
        return last < settled and now - last >= AGAIN

    def wanted(self, closes: pd.DataFrame, index: pd.Series, sectors: dict[str, str], kinds: dict[str, str], followed, now: datetime, look: int = 23) -> list[tuple[str, str, str, int]]:
        """Moves nothing stored explains, as (what moved, the session before, the day, which way):
        the index first, then sectors, then stocks: those the app follows, the newest day, the largest move."""
        done, moves = self.searched(), closes.tail(look + 1).ffill().pct_change(fill_method=None).iloc[1:]
        if moves.empty:
            return []
        before = dict(zip(moves.index, closes.index[-len(moves) - 1:-1]))
        i = index.dropna()
        i.index = [x.date() if isinstance(x, datetime) else x for x in i.index]
        i = i[~i.index.duplicated(keep="last")].reindex(closes.index).ffill().pct_change(fill_method=None).reindex(moves.index)
        sign = lambda x: 1 if x > 0 else -1
        days = [(before[d].isoformat(), d.isoformat(), sign(x)) for d, x in i.dropna().items() if abs(x) >= WHOLE]
        said = self.context.market_days(days)
        out = [(INDEX, a, b, w) for a, b, w in sorted(days, key=lambda x: x[1], reverse=True) if b not in said and self._open(INDEX, b, done, now)]
        groups = []
        for g, who in (group_members(sectors) if self.m.id == "IN" else {}).items():
            here = [s for s in moves if s in who]
            if len(here) < 4 or g not in WORDS["IN"]:
                continue
            typical = moves[here].median(axis=1)  # so that one member, or one kind of bank, doesn't speak for all
            apart = typical - i.fillna(0)
            for d, x in typical.items():
                if abs(x) >= KIND and abs(apart[d]) >= KIND and sign(x) == sign(apart[d]):
                    groups.append((g, before[d].isoformat(), d.isoformat(), sign(x)))
        out += [x for x in sorted(groups, key=lambda x: x[2], reverse=True) if self._open(x[0], x[2], done, now) and not self.context.group_day(*x)]
        kind = pd.Series({s: kinds.get(s) for s in moves}, dtype=object).dropna()
        own = moves.copy()
        for g, mine in kind.groupby(kind).groups.items():
            if len(mine) > 4:  # against the others of its kind, so a stock doesn't dilute its own move
                total, n = moves[mine].sum(axis=1), moves[mine].notna().sum(axis=1)
                own[mine] = moves[mine].sub(moves[mine].rsub(total, axis=0).div(n - 1, axis=0))
        stocks = [(s, before[d].isoformat(), d.isoformat(), sign(x), abs(x)) for s in own for d, x in own[s].dropna().items()
                  if abs(x) >= (OWN_FOLLOWED if s in followed else OWN) and sign(x) == sign(moves.at[d, s]) and self._open(s, d.isoformat(), done, now)]
        big: dict[str, list] = {}
        for s, a, b, w, _ in stocks:
            big.setdefault(s, []).append((a, b, w))
        told = self.context.on_big_days(big, sectors, n=2, own=True)
        stocks = [x for x in stocks if x[2] not in told.get(x[0], {})]
        stocks.sort(key=lambda x: (x[0] in followed, x[2], x[4]), reverse=True)
        return out + [x[:4] for x in stocks]

    def query(self, what: str) -> str:
        if what in WORDS.get(self.m.id, {}):
            return WORDS[self.m.id][what]
        names = [n for n in (getattr(self.news, "aliases", None) or SHORT.get(self.m.id, {})).get(what, []) if len(n) > 2][:3] or [what]
        return "(" + " OR ".join(f'"{n}"' for n in names) + ") (shares OR stock)"

    def choose(self, what: str, before: str, day: str, way: int, items: list[dict], sectors: dict[str, str]) -> list[dict]:
        """The headlines that say why it moved that way that day, the best first."""
        ctx, best = self.context, []
        for it in items:
            syms = self.news.tie(it["title"], "", "Google News")
            groups = ctx._groups(it["title"], syms)
            row = {**it, "symbols": syms, "groups": groups, "scored_by": "lexicon"}
            e = {"when": it["published"].isoformat(), "title": it["title"], "kind": "news"}
            if what == INDEX:
                rank = ctx.why_market({**row, "published": e["when"]}, day, way)
            elif what in groups:
                clear = tone(row, group=True) or moved(it["title"])
                rank = ctx._explains({**e, "kind": "sector"}, clear) if clear == way and ctx._on(e, before, day) else 0
                rank = rank if rank >= 4 else None  # the move alone is known already
            elif what in syms and not groups and own_news(it["title"], "financ" in (sectors.get(what) or "").lower()) and ctx._on(e, before, day):
                clear = tone(row) or moved(it["title"])
                rank = ctx._explains(e, clear) + 2 * bool(EVENT.search(it["title"]))
                rank = rank if rank >= 3 and clear != -way else None
            else:
                rank = None
            if rank is not None:
                best.append((rank, row))
        seen, out = set(), []
        for _, row in sorted(best, key=lambda x: x[0], reverse=True):
            k = re.sub(r"[^a-z0-9]", "", row["title"].lower())[:80]
            if k not in seen:
                seen.add(k)
                out.append({**row, "id": hashlib.sha1(k.encode()).hexdigest()[:16]})
        return out[:KEEP]

    def run(self, closes: pd.DataFrame, index: pd.Series, sectors: dict[str, str], kinds: dict[str, str], followed, now: datetime, n: int = 16) -> dict:
        """Search for the `n` most useful of them and store what is found (network I/O)."""
        want = self.wanted(closes, index, sectors, kinds, followed, now)
        some = [x for x in want if x[0] in WORDS.get(self.m.id, {})][:max(n // 3, 1)]
        some += [x for x in want if x[0] not in WORDS.get(self.m.id, {})][:n - len(some)]

        def search(x):
            what, before, day, _ = x
            try:
                return self.news.search(self.query(what), date.fromisoformat(before) - timedelta(days=1), date.fromisoformat(day) + timedelta(days=2))
            except Exception as e:
                log.info("news search for %s on %s failed: %s", what, day, e)
                return None

        done, found, failed = self.searched(), 0, 0
        have = {r["id"] for r in self.context.recent()}
        for i in range(0, len(some), WORKERS):
            part = some[i:i + WORKERS]
            with ThreadPoolExecutor(WORKERS) as ex:
                got = list(ex.map(search, part))
            for (what, before, day, way), items in zip(part, got):
                if items is None:
                    failed += 1
                    continue
                keep = self.choose(what, before, day, way, items, sectors)
                for row in keep:
                    if row["id"] not in have:
                        have.add(row["id"])
                        self.store.save_news({**row, **self.news.score(row["title"])}, self.m.id)
                found += bool(keep)
                done[f"{what} {day}"] = now.isoformat()
            if failed > WORKERS // 2:
                break  # refused or unreachable: the rest waits for the next refresh
        oldest = (now.date() - timedelta(days=REMEMBER)).isoformat()
        self.store.put(self.key, {k: v for k, v in done.items() if k.rsplit(" ", 1)[1] >= oldest})
        self.context._recent = None
        return {"wanted": len(want), "searched": len(some) - failed, "failed": failed, "found": found}
