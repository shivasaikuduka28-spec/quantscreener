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
from collections import namedtuple
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time, timedelta, timezone

import pandas as pd

from .context import ASKS, EITHER_WAY, HITS, LIFTS, NEWS_DAYS, PERIOD, SAID, WHY, group_members, happened, moved, own_news, tone, view
from .names import PAPER, SHORT
from .papers import generated, newsroom

log = logging.getLogger(__name__)

OWN, KIND, WHOLE = 0.02, 0.01, 0.004  # what counts as a move worth a search: of a stock against its kind, of a sector against the market, of the index
OWN_FOLLOWED = 0.01                   # the same for a stock the app has told people to buy or hold
AGAIN = timedelta(hours=2)            # a day the papers haven't finished with is searched again
SETTLED = timedelta(hours=5)          # after the close they have
KEEP, REMEMBER, WORKERS = 3, 45, 4    # headlines kept a move, days a search is remembered, searches at once (at eight Google starts refusing)
INDEX = "^index"
INDIAN = re.compile(r"\b(?:nifty|sensex|psu|psbs?|rbi|sebi|dalal|indian?|bse|nse|crore)\b", re.I)
WORDS = {"IN": {INDEX: '(Sensex OR Nifty) (closes OR ends OR settles OR falls OR gains)', "PSU banks": '"PSU bank" OR "PSU banks"', "private banks": '"private banks" OR "private bank stocks"', "banks": '"Bank Nifty" OR "bank stocks"',
                "IT companies": '"IT stocks" OR "Nifty IT"', "drug makers": '"pharma stocks" OR "Nifty Pharma"', "car makers": '"auto stocks" OR "Nifty Auto"', "metal companies": '"metal stocks" OR "Nifty Metal"',
                "property developers": '"realty stocks" OR "Nifty Realty"', "consumer goods companies": '"FMCG stocks" OR "Nifty FMCG"', "oil marketing companies": '"OMC stocks" OR "oil marketing companies"',
                "power companies": '"power stocks"', "cement companies": '"cement stocks"', "telecom companies": '"telecom stocks"', "defence companies": '"defence stocks"', "railway companies": '"railway stocks" OR "rail stocks"'},
         "US": {INDEX: '("S&P 500" OR "Wall Street") (stocks OR closes OR falls OR rises)'}}


# a move to explain: what moved, the session before, the day, which way, by how much, and the
# moves of the sessions on the calendar days before and after it (0 when there was none)
Move = namedtuple("Move", "what before day way size prior later", defaults=(0.0, 0.0, 0.0))
LENDS = re.compile(r"\btaps\b|\b(?:loans?|borrow\w*|funds?|crore|cr) from\b", re.I)  # a borrower's news, not the bank's
PERCENT = re.compile(r"(\d{1,3}(?:\.\d+)?) ?(?:%|per ?cent\b|pc\b)", re.I)


def quoted(title: str) -> float | None:
    """The size of the move a headline gives: 0.05 for "falls 5% after a 20% rally"."""
    m = PERCENT.search(SAID.split(title, maxsplit=1)[0])
    return float(m.group(1)) / 100 if m else None


def says_why(title: str, way: int) -> bool:
    """Whether a headline names the cause of that move ("falls 3% after ..."), or asks for it."""
    if (HITS if way < 0 else LIFTS).search(title) or ASKS.search(title):
        return True
    m = EITHER_WAY[way < 0].search(title)
    return bool(m and WHY.search(title, m.end()))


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

    def wanted(self, closes: pd.DataFrame, index: pd.Series, sectors: dict[str, str], kinds: dict[str, str], followed, now: datetime, look: int = 23) -> list[Move]:
        """Moves nothing stored explains: the index first, then sectors, then stocks: those the app
        follows, the newest day, the largest move."""
        done, moves = self.searched(), closes.tail(look + 1).ffill().pct_change(fill_method=None).iloc[1:]
        moves = moves[[d > (now - timedelta(days=NEWS_DAYS - 2)).date() for d in moves.index]]  # older headlines aren't used
        if moves.empty:
            return []
        before = dict(zip(moves.index, closes.index[-len(moves) - 1:-1]))
        after = {b: d for d, b in before.items()}

        def move(what, d, r):
            def on(x):  # that session's move, if it was the calendar day next to this one
                return float(r[x]) if x in r.index and abs((x - d).days) == 1 and r[x] == r[x] else 0.0
            return Move(what, before[d].isoformat(), d.isoformat(), 1 if r[d] > 0 else -1, float(r[d]), on(before[d]), on(after.get(d)))

        i = index.dropna()
        i.index = [x.date() if isinstance(x, datetime) else x for x in i.index]
        i = i[~i.index.duplicated(keep="last")].reindex(closes.index).ffill().pct_change(fill_method=None).reindex(moves.index)
        sign = lambda x: 1 if x > 0 else -1
        days = [move(INDEX, d, i) for d, x in i.dropna().items() if abs(x) >= WHOLE]
        said = self.context.market_days([x[1:4] for x in days])
        out = [x for x in sorted(days, key=lambda x: x.day, reverse=True) if x.day not in said and self._open(INDEX, x.day, done, now)]
        groups = []
        for g, who in (group_members(sectors) if self.m.id == "IN" else {}).items():
            here = [s for s in moves if s in who]
            if len(here) < 4 or g not in WORDS["IN"]:
                continue
            typical = moves[here].median(axis=1)  # so that one member, or one kind of bank, doesn't speak for all
            apart = typical - i.fillna(0)
            for d, x in typical.items():
                if abs(x) >= KIND and abs(apart[d]) >= KIND and sign(x) == sign(apart[d]):
                    groups.append(move(g, d, typical))
        out += [x for x in sorted(groups, key=lambda x: x.day, reverse=True) if self._open(x.what, x.day, done, now) and not self.context.group_day(*x[:4])]
        kind = pd.Series({s: kinds.get(s) for s in moves}, dtype=object).dropna()
        own = moves.copy()
        for g, mine in kind.groupby(kind).groups.items():
            if len(mine) > 4:  # against the others of its kind, so a stock doesn't dilute its own move
                total, n = moves[mine].sum(axis=1), moves[mine].notna().sum(axis=1)
                own[mine] = moves[mine].sub(moves[mine].rsub(total, axis=0).div(n - 1, axis=0))
        stocks = [(move(s, d, moves[s]), abs(x)) for s in own for d, x in own[s].dropna().items()
                  if abs(x) >= (OWN_FOLLOWED if s in followed else OWN) and sign(x) == sign(moves.at[d, s]) and self._open(s, d.isoformat(), done, now)]
        big: dict[str, list] = {}
        for x, _ in stocks:
            big.setdefault(x.what, []).append(x[1:4])
        told = self.context.on_big_days(big, sectors, n=2, own=True)
        stocks = [x for x in stocks if x[0].day not in told.get(x[0].what, {})]
        stocks.sort(key=lambda x: (x[0].what in followed, x[0].day, x[1]), reverse=True)
        return out + [x for x, _ in stocks]

    def query(self, what: str) -> str:
        if what in WORDS.get(self.m.id, {}):
            return WORDS[self.m.id][what]
        names = [n for n in (getattr(self.news, "aliases", None) or SHORT.get(self.m.id, {})).get(what, []) if len(n) > 2][:3] or [what]
        return "(" + " OR ".join(f'"{n}"' for n in names) + ") (shares OR stock)"

    def look(self, x: Move) -> list[dict]:
        return self.news.search(self.query(x.what), date.fromisoformat(x.before) - timedelta(days=1), date.fromisoformat(x.day) + timedelta(days=2))

    def written(self, at: datetime, mv: Move, clear: int, size: float | None, title: str = "") -> datetime | None:
        """When a story about that day's move was written, or None when it isn't about that day.
        Of older stories Google gives only the date, that of California: in India such a story came
        out between 13:30 on that day and 13:30 on the next."""
        e, tz = {"when": at.isoformat(), "kind": "news", "title": title}, self.m.cal.tz
        if at.astimezone(timezone.utc).time() not in (time(8), time(7)) or self.m.id != "IN":
            return at if self.context._on(e, mv.before, mv.day) else None
        off = lambda move: abs(size - abs(move)) if move * mv.way > 0 else 9.0  # how badly the size given fits a session's move
        if self.context._on(e, mv.before, mv.day):
            return at if at.date().isoformat() < mv.day or not clear or size is None or off(mv.size) <= off(mv.later) else None
        day = date.fromisoformat(mv.day)
        if clear and at.date() == day - timedelta(days=1) and (mv.prior * mv.way <= 0 or size is not None and off(mv.size) < off(mv.prior)):
            return datetime.combine(day, self.m.cal.open, tz)  # the next morning's story
        return None

    def choose(self, mv: Move, items: list[dict], sectors: dict[str, str]) -> list[dict]:
        """The headlines that say why it moved that way that day, the best first."""
        ctx, best = self.context, []
        for it in items:
            title, source = it["title"], it["source"]
            if generated(title, source):
                continue
            syms, known, t = self.news.tie(title, "", source), newsroom(title, source), PAPER.sub("", title)
            groups = ctx._groups(title, syms)
            row = {**it, "symbols": syms, "groups": groups, "scored_by": "lexicon"}
            e = {"when": it["published"].isoformat(), "title": title, "kind": "sector" if groups else "news"}
            rank = None
            if mv.what == INDEX:
                rank = ctx.why_market({**row, "published": e["when"]}, mv.day, mv.way)
            elif mv.what in groups:
                clear, size = tone(row, group=True) or moved(title), quoted(t)
                if size is not None and size > 3 * abs(mv.size) + 0.02 or PERIOD.search(t):  # another period's move
                    continue
                if clear == mv.way and (known or INDIAN.search(t)) and ctx._on(e, mv.before, mv.day) and ctx._explains(e, clear) >= 4:  # the move alone is known already
                    rank = ctx._explains(e, clear) + known
            elif mv.what in syms and not groups and own_news(title, "financ" in (sectors.get(mv.what) or "").lower()):
                said = SAID.split(t, maxsplit=1)[0]
                up, down = (bool(w.search(said)) for w in EITHER_WAY)
                clear = tone(row) or moved(title) or (0 if up == down else 1 if up else -1) or view(title)
                size = quoted(t) if clear else None
                if clear == -mv.way or size is not None and size > 3 * abs(mv.size) + 0.02:  # the other way, or another period's move
                    continue
                at = self.written(it["published"], mv, clear, size, title)
                if at is None:
                    continue
                row["published"] = at
                first = self.news.tie(re.split(r"[;?|]|\. ", t)[0], "", "")  # "X's promoter sells a stake; A, B among buyers" is X's news
                why, event = up != down and says_why(t, mv.way), mv.what in first and happened(title) and not LENDS.search(t)
                rank = 4 + known + event if why and (known or not ASKS.search(t)) else 2 if event and known else None
            if rank is not None:
                best.append((rank, row))
        seen, out = set(), []
        for _, row in sorted(best, key=lambda x: x[0], reverse=True):
            k = re.sub(r"[^a-z0-9]", "", row["title"].lower())[:80]
            story = re.sub(r"[^a-z0-9]", "", PAPER.sub("", row["title"]).lower())[:60]  # in several papers
            if story not in seen:
                seen.add(story)
                out.append({**row, "id": hashlib.sha1(k.encode()).hexdigest()[:16]})
        return out[:KEEP]

    def run(self, closes: pd.DataFrame, index: pd.Series, sectors: dict[str, str], kinds: dict[str, str], followed, now: datetime, n: int = 16) -> dict:
        """Search for the `n` most useful of them and store what is found (network I/O)."""
        want = self.wanted(closes, index, sectors, kinds, followed, now)
        some = [x for x in want if x.what in WORDS.get(self.m.id, {})][:max(n // 3, 1)]
        some += [x for x in want if x.what not in WORDS.get(self.m.id, {})][:n - len(some)]

        def search(x):
            try:
                return self.look(x)
            except Exception as e:
                log.info("news search for %s on %s failed: %s", x.what, x.day, e)
                return None

        done, read, found, failed = self.searched(), 0, 0, 0
        have = {r["id"] for r in self.context.recent()}
        for i in range(0, len(some), WORKERS):
            part = some[i:i + WORKERS]
            with ThreadPoolExecutor(WORKERS) as ex:
                got = list(ex.map(search, part))
            for x, items in zip(part, got):
                if items is None:
                    failed += 1
                    continue
                read += 1
                keep = self.choose(x, items, sectors)
                for row in keep:
                    if row["id"] not in have:
                        have.add(row["id"])
                        self.store.save_news({**row, **self.news.score(row["title"])}, self.m.id)
                found += bool(keep)
                done[f"{x.what} {x.day}"] = now.isoformat()
            if failed >= WORKERS // 2:
                break  # refused or unreachable: the rest waits for the next refresh
        oldest = (now.date() - timedelta(days=REMEMBER)).isoformat()
        self.store.put(self.key, {k: v for k, v in done.items() if k.rsplit(" ", 1)[1] >= oldest})
        self.context._recent = None
        return {"wanted": len(want), "searched": read, "failed": failed, "found": found}
