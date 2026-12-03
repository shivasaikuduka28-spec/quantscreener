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
CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT, updated TEXT);
"""


class Store:
    def __init__(self, path: str):
        self.path = path
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.executescript(SCHEMA)

    def _exec(self, sql, args=()):
        with self._lock:
            cur = self._conn.execute(sql, args)
            self._conn.commit()
            return cur

    def _query(self, sql, args=()):
        with self._lock:
            return [dict(r) for r in self._conn.execute(sql, args).fetchall()]

    # news
    def save_news(self, it: dict):
        self._exec("INSERT OR REPLACE INTO news VALUES (?,?,?,?,?,?,?,?,?)", (
            it["id"], it["published"].isoformat(), it["source"], it["title"], it.get("link"),
            it["sentiment"], it["impact"], json.dumps(it.get("symbols", [])), it.get("scored_by")))

    # alerts
    def recent_alert(self, key: str, since_iso: str) -> bool:
        return bool(self._query("SELECT 1 FROM alerts WHERE key=? AND created>=? LIMIT 1", (key, since_iso)))

    def save_alert(self, a: dict, delivered: list[str]) -> int:
        cur = self._exec("INSERT INTO alerts (created, kind, key, title, body, payload, delivered) VALUES (?,?,?,?,?,?,?)",
                         (a["created"], a["kind"], a["key"], a["title"], a["body"], json.dumps(a.get("payload", {})),
                          ",".join(delivered)))
        return cur.lastrowid

    def alerts(self, limit: int = 100) -> list[dict]:
        rows = self._query("SELECT * FROM alerts ORDER BY id DESC LIMIT ?", (limit,))
        for r in rows:
            r["payload"] = json.loads(r["payload"] or "{}")
        return rows

    # predictions
    def log_prediction(self, made_at: str, target: str, symbol: str, horizon: str, spot: float, q: dict, p_up: float):
        # one prediction per (symbol, horizon, target) per hour keeps the log tidy
        hour = made_at[:13]
        if self._query("SELECT 1 FROM predictions WHERE symbol=? AND horizon=? AND target=? AND substr(made_at,1,13)=?",
                       (symbol, horizon, target, hour)):
            return
        self._exec("INSERT INTO predictions (made_at,target,symbol,horizon,spot,q05,q25,q50,q75,q95,p_up) "
                   "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                   (made_at, target, symbol, horizon, spot, q["q05"], q["q25"], q["q50"], q["q75"], q["q95"], p_up))

    def pending_predictions(self, before_iso: str) -> list[dict]:
        return self._query("SELECT * FROM predictions WHERE realised IS NULL AND target<=?", (before_iso,))

    def score_prediction(self, pid: int, realised: float):
        self._exec("UPDATE predictions SET realised=?, scored_at=? WHERE id=?", (realised, datetime.now().isoformat(), pid))

    def track_record(self) -> dict:
        rows = self._query("SELECT * FROM predictions WHERE realised IS NOT NULL")
        out: dict = {}
        for r in rows:
            g = out.setdefault(r["horizon"], {"n": 0, "dir_hits": 0, "in50": 0, "in90": 0, "abs_err_pct": 0.0})
            g["n"] += 1
            g["dir_hits"] += int((r["realised"] > r["spot"]) == (r["p_up"] > 0.5))
            g["in50"] += int(r["q25"] <= r["realised"] <= r["q75"])
            g["in90"] += int(r["q05"] <= r["realised"] <= r["q95"])
            g["abs_err_pct"] += abs(r["realised"] / r["q50"] - 1) * 100
        for g in out.values():
            n = g["n"]
            g.update({"direction_hit_rate": g.pop("dir_hits") / n, "band50_coverage": g.pop("in50") / n,
                      "band90_coverage": g.pop("in90") / n, "mean_abs_error_pct": g.pop("abs_err_pct") / n})
        return out

    # kv
    def put(self, k: str, v):
        self._exec("INSERT OR REPLACE INTO kv VALUES (?,?,?)", (k, json.dumps(v, default=str), datetime.now().isoformat()))

    def get(self, k: str, default=None):
        r = self._query("SELECT v FROM kv WHERE k=?", (k,))
        return json.loads(r[0]["v"]) if r else default
