#!/bin/sh
# Run Income Desk with API and Telegram settings read from the macOS Keychain.
# Store the API key with: security add-generic-password -a "$USER" -s OPENAI_API_KEY -w
# Values are never written to files, logs or command arguments.
set -eu
ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
for key in OPENAI_API_KEY TELEGRAM_BOT_TOKEN TELEGRAM_CHAT_ID; do
    eval "current=\${$key:-}"
    [ -z "$current" ] || continue
    if value=$(security find-generic-password -a "$USER" -s "$key" -w 2>/dev/null); then
        export "$key=$value"
    else
        echo "$key: not set and not found in Keychain" >&2
    fi
done
exec "$ROOT/${AGENT_ENTRY:-agent}" "$@"
