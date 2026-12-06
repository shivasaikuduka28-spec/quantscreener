"""CI helper: attach the dashboard screenshots to the commit as check runs
(base64 JPEG in chunks), so they can be fetched through the GitHub API from
places that cannot download workflow artifacts."""
from __future__ import annotations

import base64
import glob
import io
import json
import os
import sys
import urllib.request

from PIL import Image

CHUNK = 64000


def post(name: str, summary: str, text: str = "") -> None:
    out = {"title": name, "summary": summary}
    if text:
        out["text"] = text
    body = {"name": name, "head_sha": os.environ["GITHUB_SHA"], "status": "completed",
            "conclusion": "neutral", "output": out}
    req = urllib.request.Request(
        f"https://api.github.com/repos/{os.environ['GITHUB_REPOSITORY']}/check-runs",
        data=json.dumps(body).encode(), method="POST",
        headers={"Authorization": f"Bearer {os.environ['GH_TOKEN']}", "Accept": "application/vnd.github+json",
                 "X-GitHub-Api-Version": "2022-11-28"})
    with urllib.request.urlopen(req, timeout=30) as r:
        r.read()


for path in sorted(glob.glob(os.path.join(sys.argv[1], "*.png"))):
    im = Image.open(path).convert("RGB")
    if im.width > 1600:
        im = im.resize((1600, round(im.height * 1600 / im.width)), Image.LANCZOS)
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=80, optimize=True)
    data = base64.b64encode(buf.getvalue()).decode()
    parts = [data[i:i + 2 * CHUNK] for i in range(0, len(data), 2 * CHUNK)]
    stem = os.path.splitext(os.path.basename(path))[0]
    for i, p in enumerate(parts, 1):
        post(f"screenshot {stem} {i}/{len(parts)}", p[:CHUNK], p[CHUNK:])
    print(f"{stem}: {len(buf.getvalue()) // 1024} KB in {len(parts)} check runs")
