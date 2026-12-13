#!/bin/sh
# Entry point: when running as a Home Assistant add-on, options from the HA UI
# (/data/options.json) are translated into environment variables. When running
# as a plain Docker container, plain environment variables are used as-is.
set -e

if [ -f /data/options.json ]; then
    eval "$(python3 - << 'EOF'
import json
import shlex
with open("/data/options.json", encoding="utf-8") as f:
    opts = json.load(f)
for key, env in (("public_url", "PUBLIC_URL"), ("setup_password", "SETUP_PASSWORD"), ("apple_id", "ICLOUD_APPLE_ID")):
    value = str(opts.get(key) or "").strip()
    if value:
        print(f'export {env}={shlex.quote(value)}')
EOF
)"
fi

export ICLOUD_SESSION_DIR="${ICLOUD_SESSION_DIR:-/data/session}"
export DATA_DIR="${DATA_DIR:-/data}"

exec python3 -m app.server
