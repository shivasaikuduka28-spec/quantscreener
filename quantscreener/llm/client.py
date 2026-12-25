"""LLM access: Grok (xAI) for real-time news understanding and, optionally,
Claude as a second analyst. Both are optional; every caller has a non-LLM
fallback. Calls are rate limited to keep API spend predictable."""
from __future__ import annotations

import contextvars
import json
import logging
import re
import threading
import time
from collections import deque
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

import httpx

log = logging.getLogger(__name__)


class _RateLimiter:
    def __init__(self, per_hour: int):
        self.per_hour = per_hour
        self.calls: deque[float] = deque()
        self.lock = threading.Lock()

    def allow(self) -> bool:
        with self.lock:
            now = time.time()
            while self.calls and now - self.calls[0] > 3600:
                self.calls.popleft()
            if len(self.calls) >= self.per_hour:
                return False
            self.calls.append(now)
            return True


def _extract_json(text: str):
    text = text.strip()
    m = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    if m:
        text = m.group(1)
    start = min([i for i in (text.find("{"), text.find("[")) if i >= 0], default=-1)
    if start < 0:
        raise ValueError("no JSON in response")
    return json.loads(text[start:])


# Answers that mean the account, not the request, is the problem: retrying the next call can't help.
ACCOUNT_ERRORS = {401: "the API key was rejected", 402: "the account is out of credit",
                  403: "the account or key isn't allowed to make this call"}
PROBE_EVERY = timedelta(hours=1)  # one test call an hour while a provider is off
PROVIDERS = {"xai": "Grok (xAI)", "anthropic": "Claude (Anthropic)"}
# The most a task may use of the daily budget. A brief costs about $0.23 and a fair-value
# review $0.26, both with web search; scoring 40 headlines costs $0.02 and is of more use.
# Without these limits the first two refreshes of a day spent it all and no headline was read.
SHARE = {"market brief": 0.45, "valuation review": 0.25}

_PURPOSE = contextvars.ContextVar("llm_purpose", default=("other", None))
TICKS_PER_USD = 1e10  # xAI reports cost_in_usd_ticks; checked against our own estimate before it is trusted


_NO_MODEL = object()  # the requested model is not offered


def _get(d, *path, default=0):
    for k in path:
        if not isinstance(d, dict):
            return default
        d = d.get(k)
    return default if d is None else d


def xai_cost(usage: dict, s, tool_calls: int = 0) -> tuple[float, str, dict]:
    """Cost of one xAI call: xAI's own figure when its usage reports one that
    agrees with our estimate within a factor of 20, else the estimate from
    the configured prices. Reasoning tokens are counted as output, which can
    overstate but never understate."""
    usage = usage or {}
    inp = int(_get(usage, "prompt_tokens") or _get(usage, "input_tokens"))
    cached = int(_get(usage, "prompt_tokens_details", "cached_tokens") or _get(usage, "input_tokens_details", "cached_tokens"))
    out = int(_get(usage, "completion_tokens") or _get(usage, "output_tokens"))
    reasoning = int(_get(usage, "completion_tokens_details", "reasoning_tokens")
                    or _get(usage, "output_tokens_details", "reasoning_tokens"))
    searches = int(_get(usage, "num_server_side_tools_used") or tool_calls or _get(usage, "num_sources_used"))
    est = ((inp - cached) * s.xai_price_input_per_m + cached * s.xai_price_cached_input_per_m
           + (out + reasoning) * s.xai_price_output_per_m) / 1e6 + searches * s.xai_price_search_per_k / 1000
    toks = {"input_tokens": inp, "cached_tokens": cached, "output_tokens": out + reasoning, "searches": searches}
    ticks = usage.get("cost_in_usd_ticks")
    if isinstance(ticks, (int, float)) and ticks > 0:
        reported = ticks / TICKS_PER_USD
        if est <= 0 or 0.05 <= reported / est <= 20:
            return reported, "reported by xAI", toks
    return est, "estimate", toks


def claude_cost(u, s) -> tuple[float, str, dict]:
    inp = int(getattr(u, "input_tokens", 0) or 0)
    cr = int(getattr(u, "cache_read_input_tokens", 0) or 0)
    cw = int(getattr(u, "cache_creation_input_tokens", 0) or 0)
    out = int(getattr(u, "output_tokens", 0) or 0)
    stu = getattr(u, "server_tool_use", None)
    searches = int(getattr(stu, "web_search_requests", 0) or 0) if stu is not None else 0
    cost = (inp * s.anthropic_price_input_per_m + cr * s.anthropic_price_cache_read_per_m
            + cw * s.anthropic_price_input_per_m * 1.25 + out * s.anthropic_price_output_per_m) / 1e6 \
        + searches * s.anthropic_price_search_per_k / 1000
    return cost, "estimate from list prices", {"input_tokens": inp + cw, "cached_tokens": cr, "output_tokens": out,
                                               "searches": searches}


class LLM:
    def __init__(self, settings, store=None):
        self.s = settings
        self.rl = _RateLimiter(settings.llm_max_calls_per_hour)
        self._anthropic = None
        self.last_error: str | None = None
        self.store = store  # set by the engine: makes limits, spend and outages survive restarts
        self.blocked: str | None = None
        self._down: dict[str, dict] = {}
        self._down_lock = threading.Lock()

    @contextmanager
    def task(self, purpose: str, market: str | None = None):
        """Label the calls made inside, for the cost breakdown."""
        tok = _PURPOSE.set((purpose, market))
        try:
            yield
        finally:
            _PURPOSE.reset(tok)

    # ---------------- provider outages ----------------
    def outage(self, provider: str) -> dict | None:
        """The provider's current account problem ({status, reason, since, last_try}), or None."""
        if provider not in self._down and self.store is not None:
            try:
                self._down[provider] = self.store.get(f"llm:outage:{provider}") or {}
            except Exception as e:
                log.warning("LLM outage lookup failed: %s", e)
        return self._down.get(provider) or None

    def outages(self) -> list[dict]:
        """Configured providers that are off, for the dashboard and the daily warning."""
        have = [p for p, on in (("xai", self.has_grok), ("anthropic", self.has_claude)) if on]
        return [{"provider": p, "name": PROVIDERS[p], **o} for p in have if (o := self.outage(p))]

    def _set_outage(self, provider: str, o: dict | None):
        self._down[provider] = o or {}
        if self.store is not None:
            try:
                self.store.put(f"llm:outage:{provider}", o or {})
            except Exception as e:
                log.warning("LLM outage log failed: %s", e)

    def _usable(self, provider: str) -> bool:
        """False while the provider's account is known to refuse calls, except for one probe an hour."""
        with self._down_lock:
            o = self.outage(provider)
            if not o:
                return True
            now = datetime.now(timezone.utc)
            if now - datetime.fromisoformat(o["last_try"]) < PROBE_EVERY:
                self.blocked = f"{PROVIDERS[provider]} is off: {o['reason']}"
                return False
            self._set_outage(provider, {**o, "last_try": now.isoformat()})
            return True

    def _refused(self, provider: str, status: int):
        now = datetime.now(timezone.utc).isoformat()
        with self._down_lock:
            o = self.outage(provider) or {"since": self._failing_since(provider) or now}
            self._set_outage(provider, {**o, "status": status, "reason": ACCOUNT_ERRORS[status], "last_try": now})
        log.warning("%s is off: %s (HTTP %s). Trying again in an hour.", PROVIDERS[provider], ACCOUNT_ERRORS[status], status)

    def _failing_since(self, provider: str) -> str | None:
        try:
            return self.store.llm_failing_since(provider) if self.store is not None else None
        except Exception as e:
            log.warning("LLM usage lookup failed: %s", e)
            return None

    def _answered(self, provider: str):
        if self.outage(provider):
            with self._down_lock:
                self._set_outage(provider, None)

    def _allow(self) -> bool:
        """The hourly call limit and the daily and monthly budgets. With a
        store they are counted in the database, so a process that restarts
        every few minutes (GitHub Actions) can't reset them."""
        if self.store is not None:
            now = datetime.now(timezone.utc)
            try:
                if self.store.llm_calls_since((now - timedelta(hours=1)).isoformat()) >= self.s.llm_max_calls_per_hour:
                    self.blocked = f"hourly limit of {self.s.llm_max_calls_per_hour} calls reached"
                    return False
                day = now.replace(hour=0, minute=0, second=0, microsecond=0)
                if self.s.llm_daily_budget_usd > 0 and self.store.llm_spend_since(day.isoformat()) >= self.s.llm_daily_budget_usd:
                    self.blocked = f"daily budget of ${self.s.llm_daily_budget_usd:.2f} reached"
                    return False
                task = _PURPOSE.get()[0]
                if task in SHARE and self.s.llm_daily_budget_usd > 0 and \
                        self.store.llm_spend_since(day.isoformat(), task) >= SHARE[task] * self.s.llm_daily_budget_usd:
                    self.blocked = f"{task}: its {SHARE[task]:.0%} of the daily ${self.s.llm_daily_budget_usd:.2f} is used up"
                    return False
                if self.s.llm_monthly_budget_usd > 0 and \
                        self.store.llm_spend_since(day.replace(day=1).isoformat()) >= self.s.llm_monthly_budget_usd:
                    self.blocked = f"monthly budget of ${self.s.llm_monthly_budget_usd:.2f} reached"
                    return False
            except Exception as e:  # never let accounting break the app
                log.warning("LLM budget check failed: %s", e)
            self.blocked = None
        return self.rl.allow()

    def _record(self, provider: str, model: str | None, cost: float, basis: str, toks: dict, ok: bool = True,
                raw: dict | None = None):
        if self.store is None:
            return
        purpose, market = _PURPOSE.get()
        try:
            self.store.log_llm({"ts": datetime.now(timezone.utc).isoformat(), "provider": provider, "model": model,
                                "purpose": purpose, "market": market, "ok": ok, "cost_usd": round(cost, 6),
                                "cost_basis": basis, "raw": raw, **toks})
        except Exception as e:
            log.warning("LLM usage log failed: %s", e)

    @property
    def has_grok(self) -> bool:
        return bool(self.s.xai_api_key)

    @property
    def has_claude(self) -> bool:
        return bool(self.s.anthropic_api_key)

    @property
    def available(self) -> bool:
        return self.has_grok or self.has_claude

    # ---------------- Grok ----------------
    def grok(self, system: str, user: str, want_json: bool = False, live_search: bool = False,
             max_tokens: int = 4000, fast: bool = False) -> str | None:
        """fast=True uses the quicker, cheaper non-reasoning model (headline scoring, the brief);
        if that model is not offered, the call falls back to the main one."""
        model = self.s.xai_fast_model if fast and self.s.xai_fast_model else self.s.xai_model
        if not self.has_grok or not self._usable("xai") or not self._allow():
            return None
        out = self._grok(model, system, user, want_json, live_search, max_tokens)
        if out is _NO_MODEL and model != self.s.xai_model:
            log.warning("Grok model %s is not offered; using %s", model, self.s.xai_model)
            self.s.xai_fast_model = ""
            out = self._grok(self.s.xai_model, system, user, want_json, live_search, max_tokens)
        return None if out is _NO_MODEL else out

    def _grok(self, model, system, user, want_json, live_search, max_tokens):
        headers = {"Authorization": f"Bearer {self.s.xai_api_key}", "Content-Type": "application/json"}
        base = self.s.xai_base_url.rstrip("/")
        try:
            if live_search:
                # Agent Tools API: Grok searches the web and X itself.
                body = {"model": model, "max_output_tokens": max_tokens,
                        "input": [{"role": "system", "content": system}, {"role": "user", "content": user}],
                        "tools": [{"type": "web_search"}, {"type": "x_search"}]}
                r = httpx.post(f"{base}/responses", headers=headers, json=body, timeout=240)
                if r.status_code in (400, 404) and "model" in r.text.lower():
                    return _NO_MODEL
                if r.status_code in ACCOUNT_ERRORS:
                    return self._grok_refused(model, r.status_code)
                if r.status_code == 200:
                    self._answered("xai")
                    data = r.json()
                    calls = sum(1 for item in data.get("output", []) if str(item.get("type", "")).endswith("_call"))
                    cost, basis, toks = xai_cost(data.get("usage") or {}, self.s, calls)
                    self._record("xai", data.get("model") or model, cost, basis, toks, raw=data.get("usage"))
                    texts = [c.get("text", "") for item in data.get("output", []) if item.get("type") == "message"
                             for c in item.get("content", []) if c.get("type") in ("output_text", "text")]
                    if texts:
                        return "\n".join(texts)
                log.info("Grok live search unavailable (%s), falling back to chat", r.status_code)
            body = {"model": model, "max_tokens": max_tokens, "temperature": 0.2,
                    "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}
            if want_json:
                body["response_format"] = {"type": "json_object"}
            r = httpx.post(f"{base}/chat/completions", headers=headers, json=body, timeout=150)
            if r.status_code in (400, 404) and "model" in r.text.lower():
                return _NO_MODEL
            if r.status_code in ACCOUNT_ERRORS:
                return self._grok_refused(model, r.status_code)
            r.raise_for_status()
            self._answered("xai")
            data = r.json()
            cost, basis, toks = xai_cost(data.get("usage") or {}, self.s)
            self._record("xai", data.get("model") or model, cost, basis, toks, raw=data.get("usage"))
            return data["choices"][0]["message"]["content"]
        except Exception as e:
            self.last_error = f"grok: {e}"
            log.warning("Grok call failed: %s", e)
            self._record("xai", model, 0.0, "failed", {}, ok=False)
            return None

    def _grok_refused(self, model: str, status: int):
        self._refused("xai", status)
        self.last_error = f"grok: {ACCOUNT_ERRORS[status]} (HTTP {status})"
        self._record("xai", model, 0.0, "refused", {}, ok=False)
        return None

    # ---------------- Claude ----------------
    def claude(self, system: str, user: str, max_tokens: int = 16000, web_search: bool = False) -> str | None:
        if not self.has_claude or not self._usable("anthropic") or not self._allow():
            return None
        try:
            import anthropic

            if self._anthropic is None:
                self._anthropic = anthropic.Anthropic(api_key=self.s.anthropic_api_key)
            messages = [{"role": "user", "content": user}]
            extra = {"tools": [{"type": "web_search_20260209", "name": "web_search", "max_uses": 6}]} if web_search else {}
            for _ in range(3):  # a long server-side search can pause the turn; resume it
                resp = self._anthropic.beta.messages.create(
                    model=self.s.anthropic_model,
                    max_tokens=max_tokens,
                    betas=["server-side-fallback-2026-07-01"],
                    fallbacks="default",  # re-route automatically if the model declines
                    output_config={"effort": "high"},
                    system=system,
                    messages=messages,
                    **extra,
                )
                self._answered("anthropic")
                cost, basis, toks = claude_cost(resp.usage, self.s)
                self._record("anthropic", getattr(resp, "model", None) or self.s.anthropic_model, cost, basis, toks)
                if resp.stop_reason != "pause_turn":
                    break
                messages = [messages[0], {"role": "assistant", "content": resp.content}]
            if resp.stop_reason == "refusal":
                self.last_error = "claude: request declined"
                return None
            texts = [b.text for b in resp.content if b.type == "text"]
            # with search, the answer is the last text block; earlier ones narrate the search
            return (texts[-1] if web_search and texts else "".join(texts)) or None
        except Exception as e:
            self.last_error = f"claude: {e}"
            log.warning("Claude call failed: %s", e)
            if getattr(e, "status_code", None) in ACCOUNT_ERRORS:
                self._refused("anthropic", e.status_code)
            self._record("anthropic", self.s.anthropic_model, 0.0, "failed", {}, ok=False)
            return None

    # ---------------- helpers ----------------
    def analyst(self, system: str, user: str) -> tuple[str | None, str | None]:
        """Long-form analysis: prefer Claude if configured, else Grok with live search."""
        if self.has_claude:
            txt = self.claude(system, user)
            if txt:
                return txt, "claude"
        if self.has_grok:
            txt = self.grok(system, user, live_search=True)
            if txt:
                return txt, "grok"
        return None, None

    def json_task(self, system: str, user: str):
        txt = self.grok(system, user, want_json=True, fast=True) if self.has_grok else None
        if txt is None and self.has_claude:
            txt = self.claude(system + "\nRespond with JSON only.", user, max_tokens=8000)
        if txt is None:
            return None
        try:
            return _extract_json(txt)
        except Exception as e:
            self.last_error = f"json parse: {e}"
            return None
