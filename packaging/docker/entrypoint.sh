#!/bin/sh
# Container start: bind the UI on all interfaces (the daemon refuses that without an auth token), then run the
# daemon in the foreground. Set TQ_AUTH_TOKEN (a long random string) in the container environment.
set -eu
if [ -z "${TQ_AUTH_TOKEN:-}" ]; then
  echo "TQ_AUTH_TOKEN is not set. The web UI listens on all interfaces here, so a token is required." >&2
  exit 2
fi
tq config set "auth_token=${TQ_AUTH_TOKEN}"
tq config set bind_host=0.0.0.0
exec python -m tqdaemon.daemon
