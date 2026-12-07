"""LLM access: Grok (xAI) for real-time news understanding and, optionally,
Claude as a second analyst. Both are optional; every caller has a non-LLM
fallback. Calls are rate limited to keep API spend predictable."""
from __future__ import annotations

import json
import logging
import re
import threading
import time
from collections import deque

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


class LLM:
    def __init__(self, settings):
        self.s = settings
        self.rl = _RateLimiter(settings.llm_max_calls_per_hour)
        self._anthropic = None
        self.last_error: str | None = None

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
             max_tokens: int = 4000) -> str | None:
        if not self.has_grok or not self.rl.allow():
            return None
        headers = {"Authorization": f"Bearer {self.s.xai_api_key}", "Content-Type": "application/json"}
        base = self.s.xai_base_url.rstrip("/")
        try:
            if live_search:
                # Agent Tools API: Grok searches the web and X itself.
                body = {"model": self.s.xai_model, "max_output_tokens": max_tokens,
                        "input": [{"role": "system", "content": system}, {"role": "user", "content": user}],
                        "tools": [{"type": "web_search"}, {"type": "x_search"}]}
                r = httpx.post(f"{base}/responses", headers=headers, json=body, timeout=120)
                if r.status_code == 200:
                    data = r.json()
                    texts = [c.get("text", "") for item in data.get("output", []) if item.get("type") == "message"
                             for c in item.get("content", []) if c.get("type") in ("output_text", "text")]
                    if texts:
                        return "\n".join(texts)
                log.info("Grok live search unavailable (%s), falling back to chat", r.status_code)
            body = {"model": self.s.xai_model, "max_tokens": max_tokens, "temperature": 0.2,
                    "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}
            if want_json:
                body["response_format"] = {"type": "json_object"}
            r = httpx.post(f"{base}/chat/completions", headers=headers, json=body, timeout=90)
            r.raise_for_status()
            return r.json()["choices"][0]["message"]["content"]
        except Exception as e:
            self.last_error = f"grok: {e}"
            log.warning("Grok call failed: %s", e)
            return None

    # ---------------- Claude ----------------
    def claude(self, system: str, user: str, max_tokens: int = 16000, web_search: bool = False) -> str | None:
        if not self.has_claude or not self.rl.allow():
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
        txt = self.grok(system, user, want_json=True) if self.has_grok else None
        if txt is None and self.has_claude:
            txt = self.claude(system + "\nRespond with JSON only.", user, max_tokens=8000)
        if txt is None:
            return None
        try:
            return _extract_json(txt)
        except Exception as e:
            self.last_error = f"json parse: {e}"
            return None
