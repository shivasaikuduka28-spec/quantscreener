"""CI helper: attach a Markdown report to the commit as a check run, so it can be
read through the GitHub API (and in the commit's Checks tab)."""
from __future__ import annotations

import json
import os
import sys
import urllib.request

text = open(sys.argv[1], encoding="utf-8").read()
NAME = os.environ.get("CHECK_NAME") or "Live data report"
LIMIT = 60000  # GitHub's cap per output field is 65,535 bytes; leave room for multi-byte characters
parts = [text[i:i + LIMIT] for i in range(0, max(len(text), 1), LIMIT)][:12]
for n, i in enumerate(range(0, len(parts), 2)):  # two fields per check run, as many runs as it takes
    output = {"title": NAME, "summary": parts[i]}
    if i + 1 < len(parts):
        output["text"] = parts[i + 1]
    body = {"name": NAME if n == 0 else f"{NAME} (part {n + 1})", "head_sha": os.environ["GITHUB_SHA"], "status": "completed",
            "conclusion": "neutral", "output": output}
    req = urllib.request.Request(
        f"https://api.github.com/repos/{os.environ['GITHUB_REPOSITORY']}/check-runs",
        data=json.dumps(body).encode(), method="POST",
        headers={"Authorization": f"Bearer {os.environ['GH_TOKEN']}", "Accept": "application/vnd.github+json",
                 "X-GitHub-Api-Version": "2022-11-28"})
    with urllib.request.urlopen(req, timeout=30) as r:
        print(r.status, json.load(r).get("html_url"))
