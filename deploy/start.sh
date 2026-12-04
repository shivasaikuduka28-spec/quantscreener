#!/usr/bin/env bash
# One-command start on macOS / Linux, without Docker:
#   ./deploy/start.sh            # dashboard on http://localhost:8000
#   ./deploy/start.sh --tunnel   # plus a public https URL via Cloudflare (needs `cloudflared`)
set -euo pipefail
cd "$(dirname "$0")/.."
PY=${PYTHON:-python3}
"$PY" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' 2>/dev/null || {
  echo "Python 3.11+ is needed (pandas 3). If you have one, run: PYTHON=python3.12 ./deploy/start.sh"; exit 1; }
if [ ! -d .venv ]; then
  "$PY" -m venv .venv
fi
. .venv/bin/activate
pip install -q --upgrade pip
pip install -q -r requirements.txt
if [ ! -f .env ]; then
  cp .env.example .env
  pw=$(python -c "import secrets; print(secrets.token_urlsafe(12))")
  sed -i.bak "s/^APP_PASSWORD=.*/APP_PASSWORD=$pw/" .env && rm -f .env.bak
  echo "Created .env with login admin / $pw  (change it in .env)"
fi
if [ "${1:-}" = "--tunnel" ]; then
  command -v cloudflared >/dev/null || { echo "Install cloudflared first: https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/downloads/"; exit 1; }
  python -m quantscreener serve &
  APP=$!
  trap 'kill $APP' EXIT
  echo "Starting tunnel; your public URL is the https://...trycloudflare.com line below."
  cloudflared tunnel --no-autoupdate --url http://localhost:8000
else
  exec python -m quantscreener serve
fi
