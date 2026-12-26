#!/usr/bin/env bash
# Attach the zero-proxy static ACP Copilot widget into a running Overleaf CE container.
# - ZERO Nginx proxy_pass to any LLM/Agent API.
# - Copies one static JS file into Overleaf's /minjs/ directory and adds a single <script> tag.
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
CONTAINER="${OVERLEAF_CONTAINER:-overleaf}"
ACP_PORT="${BIND_PORT:-8885}"
VERSION_TAG="${EMBED_VERSION:-1}"

JS_SRC="$ROOT_DIR/app/static/overleaf-acp-embed.js"
if [ ! -f "$JS_SRC" ]; then
  echo "Error: $JS_SRC not found" >&2
  exit 1
fi

echo "==> Copying static widget into container '$CONTAINER' (ACP WS port: $ACP_PORT)..."
docker exec "$CONTAINER" mkdir -p /overleaf/services/web/public/minjs
docker cp "$JS_SRC" "$CONTAINER":/overleaf/services/web/public/minjs/overleaf-acp-embed.js

echo "==> Patching Overleaf Nginx static script tag (ZERO proxy_pass)..."
docker exec -e ACP_PORT="$ACP_PORT" -e VERSION_TAG="$VERSION_TAG" "$CONTAINER" bash -c '
set -e
CONF="/etc/nginx/sites-enabled/overleaf.conf"
ORIG="/etc/nginx/overleaf.conf.orig"
if [ ! -f "$ORIG" ]; then
  cp "$CONF" "$ORIG"
fi
python3 - << "PY"
import os
port = os.environ["ACP_PORT"]
ver = os.environ["VERSION_TAG"]
orig = open("/etc/nginx/overleaf.conf.orig").read()
target = "\tlocation / {\n\t\tproxy_pass http://127.0.0.1:4000;"
inject = f"""\tlocation / {{
\t\tproxy_pass http://127.0.0.1:4000;
\t\tproxy_set_header Accept-Encoding "";
\t\tproxy_hide_header Content-Security-Policy;
\t\tsub_filter "</body>" "<script>window.__OVERLEAF_ACP_PORT__={port};</script><script defer src=\\"/minjs/overleaf-acp-embed.js?v={ver}\\"></script></body>";
\t\tsub_filter_once on;"""
assert target in orig, "Could not locate location / block in overleaf.conf"
open("/etc/nginx/sites-enabled/overleaf.conf", "w").write(orig.replace(target, inject, 1))
PY
nginx -t && nginx -s reload
'
echo "==> Done! Open your Overleaf CE project and press Ctrl/Cmd + K (or click AGY ACP)."
