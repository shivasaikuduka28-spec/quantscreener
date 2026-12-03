"""Notification channels. Configure any subset in .env; each is best-effort and
a failure on one channel never blocks the others.

* ntfy   : free push notifications to your phone (install the ntfy app and
           subscribe to your NTFY_TOPIC). Easiest way to get alerts on mobile.
* telegram: create a bot with @BotFather, put the token + your chat id in .env.
* email  : any SMTP server (Gmail needs an app password).
* webhook: POSTs JSON (works with Slack/Discord incoming webhooks).
* browser: always on; the dashboard shows desktop notifications via SSE.
"""
from __future__ import annotations

import asyncio
import logging
import smtplib
from email.message import EmailMessage

import httpx

log = logging.getLogger(__name__)


class Notifier:
    def __init__(self, settings):
        self.s = settings
        self._subscribers: set[asyncio.Queue] = set()
        self._loop: asyncio.AbstractEventLoop | None = None

    # in-app (SSE) subscribers -----------------------------------------
    def bind_loop(self, loop: asyncio.AbstractEventLoop):
        self._loop = loop

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=100)
        self._subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue):
        self._subscribers.discard(q)

    def broadcast(self, event: str, data: dict):
        if not self._loop:
            return
        for q in list(self._subscribers):
            try:
                self._loop.call_soon_threadsafe(q.put_nowait, {"event": event, "data": data})
            except Exception:
                pass

    @property
    def channels(self) -> list[str]:
        ch = ["browser"]
        if self.s.ntfy_topic:
            ch.append("ntfy")
        if self.s.telegram_bot_token and self.s.telegram_chat_id:
            ch.append("telegram")
        if self.s.smtp_host and self.s.alert_email_to:
            ch.append("email")
        if self.s.webhook_url:
            ch.append("webhook")
        return ch

    # push --------------------------------------------------------------
    def send(self, title: str, body: str, priority: str = "default", tags: list[str] | None = None,
             payload: dict | None = None) -> list[str]:
        delivered = ["browser"]
        self.broadcast("alert", {"title": title, "body": body, "priority": priority, "payload": payload or {}})
        if self.s.ntfy_topic:
            try:
                r = httpx.post(f"{self.s.ntfy_server.rstrip('/')}/{self.s.ntfy_topic}", content=body.encode(),
                               headers={"Title": title.encode("ascii", "ignore").decode(), "Priority": priority,
                                        "Tags": ",".join(tags or [])}, timeout=10)
                r.raise_for_status()
                delivered.append("ntfy")
            except Exception as e:
                log.warning("ntfy failed: %s", e)
        if self.s.telegram_bot_token and self.s.telegram_chat_id:
            try:
                r = httpx.post(f"https://api.telegram.org/bot{self.s.telegram_bot_token}/sendMessage",
                               json={"chat_id": self.s.telegram_chat_id, "text": f"*{title}*\n{body}",
                                     "parse_mode": "Markdown", "disable_web_page_preview": True}, timeout=10)
                r.raise_for_status()
                delivered.append("telegram")
            except Exception as e:
                log.warning("telegram failed: %s", e)
        if self.s.smtp_host and self.s.alert_email_to:
            try:
                msg = EmailMessage()
                msg["Subject"] = f"[QuantScreener] {title}"
                msg["From"] = self.s.smtp_user or "quantscreener@localhost"
                msg["To"] = self.s.alert_email_to
                msg.set_content(body)
                with smtplib.SMTP(self.s.smtp_host, self.s.smtp_port, timeout=15) as smtp:
                    smtp.starttls()
                    if self.s.smtp_user:
                        smtp.login(self.s.smtp_user, self.s.smtp_password)
                    smtp.send_message(msg)
                delivered.append("email")
            except Exception as e:
                log.warning("email failed: %s", e)
        if self.s.webhook_url:
            try:
                httpx.post(self.s.webhook_url, json={"text": f"{title}\n{body}", "title": title, "body": body,
                                                     "payload": payload or {}}, timeout=10).raise_for_status()
                delivered.append("webhook")
            except Exception as e:
                log.warning("webhook failed: %s", e)
        return delivered
