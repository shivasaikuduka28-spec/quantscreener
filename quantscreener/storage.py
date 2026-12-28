"""SQLite persistence: news, alerts, and a prediction log that is scored against
reality as outcomes arrive, so the app keeps a *live* out-of-sample record."""
from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime

SCHEMA = """
CREATE TABLE IF NOT EXISTS news (id TEXT PRIMARY KEY, published TEXT, source TEXT, title TEXT, link TEXT,
    sentiment REAL, impact REAL, symbols TEXT, scored_by TEXT);
CREATE TABLE IF NOT EXISTS alerts (id INTEGER PRIMARY KEY AUTOINCREMENT, created TEXT, kind TEXT, key TEXT,
    title TEXT, body TEXT, payload TEXT, delivered TEXT);
CREATE INDEX IF NOT EXISTS alerts_key ON alerts(key, created);
CREATE TABLE IF NOT EXISTS predictions (id INTEGER PRIMARY KEY AUTOINCREMENT, made_at TEXT, target TEXT,
    symbol TEXT, horizon TEXT, spot REAL, q05 REAL, q25 REAL, q50 REAL, q75 REAL, q95 REAL, p_up REAL,
    realised REAL, scored_at TEXT);
CREATE INDEX IF NOT EXISTS pred_target ON predictions(target, realised);
CREATE TABLE IF NOT EXISTS llm_usage (id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, provider TEXT, model TEXT,
    purpose TEXT, market TEXT, ok INTEGER, input_tokens INTEGER, cached_tokens INTEGER, output_tokens INTEGER,
    searches INTEGER, cost_usd REAL, cost_basis TEXT, raw TEXT);
CREATE INDEX IF NOT EXISTS llm_usage_ts ON llm_usage(ts);
CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT, updated TEXT);
CREATE TABLE IF NOT EXISTS signals (id INTEGER PRIMARY KEY AUTOINCREMENT, market TEXT, symbol TEXT,
    signal TEXT, score REAL, opened_at TEXT, entry_date TEXT, entry REAL, target REAL, stop REAL,
    due_date TEXT, index_symbol TEXT, index_entry REAL, exit_date TEXT, exit REAL, index_exit REAL,
    outcome TEXT, cost REAL);
CREATE INDEX IF NOT EXISTS signals_open ON signals(market, outcome);
CREATE TABLE IF NOT EXISTS option_trades (id INTEGER PRIMARY KEY AUTOINCREMENT, market TEXT, underlying TEXT,
    opened_at TEXT, entry_date TEXT, expiry TEXT, strategy TEXT, view TEXT, legs TEXT, lot_size INTEGER,
    entry_spot REAL, net_premium REAL, expected_pnl REAL, prob_profit REAL, max_loss REAL, cost REAL,
    settle REAL, pnl REAL, exit_date TEXT, outcome TEXT);
CREATE INDEX IF NOT EXISTS option_trades_open ON option_trades(market, outcome);
"""
RANKED = ("Buy list", "Good results")  # signals of the tested ranking (equity/ranking.py); others are from before it
# Columns added after the first release; created on old databases at startup.
MIGRATIONS = {"news": {"market": "TEXT"}, "alerts": {"market": "TEXT"},
              # NULL = our own forecast; otherwise the benchmark it came from (see benchmarks.py)
              "predictions": {"source": "TEXT"}}


class Store:
    def __init__(self, path: str):
        self.path = path
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.executescript(SCHEMA)
        for table, cols in MIGRATIONS.items():
            have = {r[1] for r in self._conn.execute(f"PRAGMA table_info({table})")}
            for col, typ in cols.items():
                if col not in have:
                    self._conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {typ}")
        if self._conn.execute("PRAGMA user_version").fetchone()[0] < 1:
            # Until 28 December 2026 a signal whose time had run out was closed at the last trade before the closing
            # auction, that day even at the morning auction's price. Open again, it ends at the official close.
            self._conn.execute(f"UPDATE signals SET exit_date=NULL, exit=NULL, index_exit=NULL, outcome=NULL "
                               f"WHERE outcome='time' AND signal NOT IN ({','.join('?' * len(RANKED))})", RANKED)
            self._conn.execute("PRAGMA user_version = 1")
        self._conn.commit()

    def _exec(self, sql, args=()):
        with self._lock:
            cur = self._conn.execute(sql, args)
            self._conn.commit()
            return cur

    def _query(self, sql, args=()):
        with self._lock:
            return [dict(r) for r in self._conn.execute(sql, args).fetchall()]

    # news
    def save_news(self, it: dict, market: str = "IN"):
        self._exec("INSERT OR REPLACE INTO news (id, published, source, title, link, sentiment, impact, symbols, "
                   "scored_by, market) VALUES (?,?,?,?,?,?,?,?,?,?)", (
                       it["id"], it["published"].isoformat(), it["source"], it["title"], it.get("link"),
                       it["sentiment"], it["impact"], json.dumps(it.get("symbols", [])), it.get("scored_by"), market))

    def recent_news(self, market: str, since_iso: str) -> list[dict]:
        rows = self._query("SELECT * FROM news WHERE market=? AND published>=?", (market, since_iso))
        for r in rows:
            r["symbols"] = json.loads(r.get("symbols") or "[]")
        return rows

    # LLM usage and spend (timestamps are UTC ISO strings)
    def log_llm(self, row: dict):
        self._exec("INSERT INTO llm_usage (ts,provider,model,purpose,market,ok,input_tokens,cached_tokens,output_tokens,"
                   "searches,cost_usd,cost_basis,raw) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                   (row["ts"], row["provider"], row.get("model"), row.get("purpose"), row.get("market"),
                    int(row.get("ok", 1)), row.get("input_tokens", 0), row.get("cached_tokens", 0),
                    row.get("output_tokens", 0), row.get("searches", 0), row.get("cost_usd", 0.0),
                    row.get("cost_basis"), json.dumps(row.get("raw"), default=str)[:4000] if row.get("raw") else None))

    def llm_calls_since(self, since_iso: str) -> int:
        return self._query("SELECT COUNT(*) AS n FROM llm_usage WHERE ts>=?", (since_iso,))[0]["n"]

    def llm_spend_since(self, since_iso: str, purpose: str | None = None) -> float:
        only = " AND purpose=?" if purpose else ""
        return float(self._query(f"SELECT COALESCE(SUM(cost_usd),0) AS c FROM llm_usage WHERE ts>=?{only}",
                                 (since_iso, purpose) if purpose else (since_iso,))[0]["c"])

    def llm_failing_since(self, provider: str) -> str | None:
        """When the provider's calls began to fail: the first failure after its last answer."""
        return self._query("SELECT MIN(ts) AS t FROM llm_usage WHERE provider=? AND ok=0 AND ts > "
                           "COALESCE((SELECT MAX(ts) FROM llm_usage WHERE provider=? AND ok=1), '')", (provider, provider))[0]["t"]

    def llm_usage(self, since_iso: str) -> list[dict]:
        return self._query("SELECT ts,provider,model,purpose,market,ok,input_tokens,cached_tokens,output_tokens,"
                           "searches,cost_usd,cost_basis FROM llm_usage WHERE ts>=? ORDER BY ts", (since_iso,))

    def llm_last_raw(self, provider: str) -> dict | None:
        r = self._query("SELECT raw, model, cost_basis FROM llm_usage WHERE provider=? AND raw IS NOT NULL "
                        "ORDER BY ts DESC LIMIT 1", (provider,))
        return {"model": r[0]["model"], "cost_basis": r[0]["cost_basis"], "usage": json.loads(r[0]["raw"])} if r else None

    # alerts
    def recent_alert(self, key: str, since_iso: str) -> bool:
        return bool(self._query("SELECT 1 FROM alerts WHERE key=? AND created>=? LIMIT 1", (key, since_iso)))

    def save_alert(self, a: dict, delivered: list[str]) -> int:
        cur = self._exec("INSERT INTO alerts (created, kind, key, title, body, payload, delivered, market) "
                         "VALUES (?,?,?,?,?,?,?,?)",
                         (a["created"], a["kind"], a["key"], a["title"], a["body"], json.dumps(a.get("payload", {})),
                          ",".join(delivered), a.get("market")))
        return cur.lastrowid

    def alerts(self, limit: int = 100, market: str | None = None) -> list[dict]:
        if market:
            rows = self._query("SELECT * FROM alerts WHERE market=? ORDER BY id DESC LIMIT ?", (market, limit))
        else:
            rows = self._query("SELECT * FROM alerts ORDER BY id DESC LIMIT ?", (limit,))
        for r in rows:
            r["payload"] = json.loads(r["payload"] or "{}")
        return rows

    # predictions
    def log_prediction(self, made_at: str, target: str, symbol: str, horizon: str, spot: float, q: dict,
                       p_up: float | None, source: str | None = None):
        # one prediction per (symbol, horizon, target, source) per hour keeps the log tidy
        hour = made_at[:13]
        if self._query("SELECT 1 FROM predictions WHERE symbol=? AND horizon=? AND target=? AND substr(made_at,1,13)=? "
                       "AND source IS ?", (symbol, horizon, target, hour, source)):
            return
        self._exec("INSERT INTO predictions (made_at,target,symbol,horizon,spot,q05,q25,q50,q75,q95,p_up,source) "
                   "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                   (made_at, target, symbol, horizon, spot, q["q05"], q["q25"], q["q50"], q["q75"], q["q95"], p_up,
                    source))

    def scored_predictions(self, symbol: str) -> list[dict]:
        """Every scored forecast of one symbol, ours and the benchmarks'."""
        return self._query("SELECT * FROM predictions WHERE realised IS NOT NULL AND symbol=?", (symbol,))

    def pending_symbols(self, before_iso: str) -> list[str]:
        return [r["symbol"] for r in self._query(
            "SELECT DISTINCT symbol FROM predictions WHERE realised IS NULL AND target<=?", (before_iso,))]

    def pending_predictions(self, before_iso: str, symbol: str | None = None) -> list[dict]:
        """Unscored predictions whose target time has passed. Targets are stored
        in the symbol's exchange time, so compare within one symbol."""
        if symbol:
            return self._query("SELECT * FROM predictions WHERE realised IS NULL AND symbol=? AND target<=?",
                               (symbol, before_iso))
        return self._query("SELECT * FROM predictions WHERE realised IS NULL AND target<=?", (before_iso,))

    def score_prediction(self, pid: int, realised: float):
        self._exec("UPDATE predictions SET realised=?, scored_at=? WHERE id=?", (realised, datetime.now().isoformat(), pid))

    def track_record(self, symbol: str | None = None) -> dict:
        if symbol:
            rows = self._query("SELECT * FROM predictions WHERE realised IS NOT NULL AND symbol=? AND source IS NULL",
                               (symbol,))
        else:
            rows = self._query("SELECT * FROM predictions WHERE realised IS NOT NULL AND source IS NULL")
        out: dict = {}
        for r in rows:
            g = out.setdefault(r["horizon"], {"n": 0, "dir_hits": 0, "in50": 0, "in90": 0, "abs_err_pct": 0.0, "days": set()})
            g["n"] += 1
            g["days"].add(r["target"][:10])
            g["dir_hits"] += int((r["realised"] > r["spot"]) == (r["p_up"] > 0.5))
            g["in50"] += int(r["q25"] <= r["realised"] <= r["q75"])
            g["in90"] += int(r["q05"] <= r["realised"] <= r["q95"])
            g["abs_err_pct"] += abs(r["realised"] / r["q50"] - 1) * 100
        for g in out.values():
            n = g["n"]
            g["days"] = len(g["days"])  # forecasts repeat all day: these are the outcomes there really were
            g.update({"direction_hit_rate": g.pop("dir_hits") / n, "band50_coverage": g.pop("in50") / n,
                      "band90_coverage": g.pop("in90") / n, "mean_abs_error_pct": g.pop("abs_err_pct") / n})
        return out

    # paper trades of the screener's buy signals
    def open_signal(self, market: str, symbol: str, signal: str, score: float, opened_at: str, entry_date: str,
                    entry: float, target: float | None, stop: float | None, due_date: str | None, index_symbol: str,
                    index_entry: float, cost: float) -> bool:
        """Open a paper position unless one is already open for this stock. A
        due date of None: held until the weekly review drops the stock."""
        if self._query("SELECT 1 FROM signals WHERE market=? AND symbol=? AND outcome IS NULL", (market, symbol)):
            return False
        self._exec("INSERT INTO signals (market,symbol,signal,score,opened_at,entry_date,entry,target,stop,due_date,"
                   "index_symbol,index_entry,cost) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                   (market, symbol, signal, score, opened_at, entry_date, entry, target, stop, due_date,
                    index_symbol, index_entry, cost))
        return True

    def open_signals(self, market: str) -> list[dict]:
        return self._query("SELECT * FROM signals WHERE market=? AND outcome IS NULL ORDER BY opened_at", (market,))

    def signals_since(self, market: str, since: str) -> list[dict]:
        """Open signals, and those closed on or after a date."""
        return self._query("SELECT * FROM signals WHERE market=? AND (outcome IS NULL OR exit_date>=?) ORDER BY opened_at",
                           (market, since))

    def close_signal(self, sid: int, exit_date: str, exit_: float, index_exit: float | None, outcome: str, entry: float | None = None):
        """`entry`: the entry on the same price basis as the exit, when a split or a
        dividend has re-adjusted the history since."""
        self._exec("UPDATE signals SET exit_date=?, exit=?, index_exit=?, outcome=?, entry=COALESCE(?, entry) WHERE id=?",
                   (exit_date, exit_, index_exit, outcome, entry, sid))

    def signal_record(self, market: str, limit: int = 100) -> dict:
        """`summary`: signals of the tested ranking. `old`: the ones before it,
        with a 10-session target and a stop."""
        closed = self._query("SELECT * FROM signals WHERE market=? AND outcome IS NOT NULL "
                             "ORDER BY exit_date DESC, id DESC", (market,))
        for r in closed:
            r["ret"] = r["exit"] / r["entry"] - 1 - (r["cost"] or 0)
            r["index_ret"] = (r["index_exit"] / r["index_entry"] - 1) if r["index_exit"] and r["index_entry"] else None
            r["excess"] = r["ret"] - r["index_ret"] if r["index_ret"] is not None else None
            r["rule"] = "ranking" if r["signal"] in RANKED else "target and stop"
        open_ = self.open_signals(market)

        def summary(ranked: bool) -> dict:
            mine = [r for r in closed if (r["signal"] in RANKED) == ranked]
            n, ex = len(mine), [r["excess"] for r in mine if r["excess"] is not None]
            out = {"closed": n, "open": sum((r["signal"] in RANKED) == ranked for r in open_)}
            if n:
                out |= {"win_rate": sum(r["ret"] > 0 for r in mine) / n, "avg_return": sum(r["ret"] for r in mine) / n,
                        "avg_excess_vs_index": sum(ex) / len(ex) if ex else None,
                        "beat_index_rate": sum(e > 0 for e in ex) / len(ex) if ex else None}
                if not ranked:
                    out |= {"hit_target": sum(r["outcome"] == "target" for r in mine) / n, "stopped_out": sum(r["outcome"] == "stop" for r in mine) / n}
            return out
        return {"summary": summary(True), "old": summary(False), "closed": closed[:limit]}

    # paper trades of the options desk's top pick
    def open_option_trade(self, market: str, underlying: str, opened_at: str, entry_date: str, expiry: str,
                          strategy: str, view: str, legs: list[dict], lot_size: int, entry_spot: float,
                          net_premium: float, expected_pnl: float, prob_profit: float, max_loss: float | None,
                          cost: float) -> bool:
        """One paper position per trading day and expiry."""
        if self._query("SELECT 1 FROM option_trades WHERE market=? AND entry_date=? AND expiry=?",
                       (market, entry_date, expiry)):
            return False
        self._exec("INSERT INTO option_trades (market,underlying,opened_at,entry_date,expiry,strategy,view,legs,"
                   "lot_size,entry_spot,net_premium,expected_pnl,prob_profit,max_loss,cost) "
                   "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                   (market, underlying, opened_at, entry_date, expiry, strategy, view, json.dumps(legs), lot_size,
                    entry_spot, net_premium, expected_pnl, prob_profit, max_loss, cost))
        return True

    def open_option_trades(self, market: str) -> list[dict]:
        rows = self._query("SELECT * FROM option_trades WHERE market=? AND outcome IS NULL ORDER BY opened_at",
                           (market,))
        for r in rows:
            r["legs"] = json.loads(r["legs"])
        return rows

    def close_option_trade(self, tid: int, exit_date: str, settle: float, pnl: float, outcome: str):
        self._exec("UPDATE option_trades SET exit_date=?, settle=?, pnl=?, outcome=? WHERE id=?",
                   (exit_date, settle, pnl, outcome, tid))

    def option_trade_record(self, market: str, limit: int = 100) -> dict:
        closed = self._query("SELECT * FROM option_trades WHERE market=? AND outcome IS NOT NULL "
                             "ORDER BY exit_date DESC, id DESC", (market,))
        for r in closed:
            r["legs"] = json.loads(r["legs"])
        n = len(closed)
        summary = {"closed": n, "open": len(self.open_option_trades(market))}
        if n:
            by: dict[str, dict] = {}
            for r in closed:
                b = by.setdefault(r["strategy"], {"trades": 0, "wins": 0, "pnl": 0.0, "expected": 0.0})
                b["trades"] += 1
                b["wins"] += r["pnl"] > 0
                b["pnl"] += r["pnl"]
                b["expected"] += r["expected_pnl"] or 0.0
            summary.update({
                "win_rate": sum(r["pnl"] > 0 for r in closed) / n,
                "total_pnl": sum(r["pnl"] for r in closed),
                "avg_pnl": sum(r["pnl"] for r in closed) / n,
                "avg_expected_pnl": sum(r["expected_pnl"] or 0.0 for r in closed) / n,
                "by_strategy": {k: {"trades": v["trades"], "win_rate": v["wins"] / v["trades"],
                                    "avg_pnl": v["pnl"] / v["trades"], "avg_expected_pnl": v["expected"] / v["trades"]}
                                for k, v in by.items()},
            })
        return {"summary": summary, "closed": closed[:limit]}

    # kv
    def put(self, k: str, v):
        self._exec("INSERT OR REPLACE INTO kv VALUES (?,?,?)", (k, json.dumps(v, default=str), datetime.now().isoformat()))

    def get(self, k: str, default=None):
        r = self._query("SELECT v FROM kv WHERE k=?", (k,))
        return json.loads(r[0]["v"]) if r else default
