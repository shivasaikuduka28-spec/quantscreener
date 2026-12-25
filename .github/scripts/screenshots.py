"""CI helper: screenshot the dashboard while it runs on live data (called by
api_smoke.py when SCREENSHOT_DIR is set and Playwright is installed)."""
from __future__ import annotations

import os
import time


def take(base: str, password: str, out: str) -> list[str]:
    from playwright.sync_api import sync_playwright

    os.makedirs(out, exist_ok=True)
    shots = []
    with sync_playwright() as pw:
        b = pw.chromium.launch()
        ctx = b.new_context(viewport={"width": 1400, "height": 1000}, device_scale_factor=2,
                            http_credentials={"username": "admin", "password": password})
        page = ctx.new_page()
        for mid in ("IN", "US"):
            page.goto(f"{base}/?market={mid}", wait_until="networkidle")
            time.sleep(4)  # charts and tables fill in
            for view, name in (("nifty", "forecast"), ("options", "options"), ("picks", "picks"), ("portfolio", "portfolio"),
                               ("followup", "followup"), ("swing", "swing"), ("screener", "screener"), ("news", "news"), ("backtests", "backtests")):
                if view in ("options", "picks", "portfolio", "swing") and mid != "IN":
                    continue
                page.click(f'.tab[data-view="{view}"]')
                time.sleep(3)
                path = os.path.join(out, f"{mid}-{name}.png")
                page.screenshot(path=path, full_page=True)
                shots.append(path)
        b.close()
    return shots
