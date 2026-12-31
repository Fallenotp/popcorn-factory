#!/bin/bash
set -euo pipefail
: "${POPCORN_HOME:?Set the private Door directory}"
: "${GIT_SSH_COMMAND:?Set the project SSH command}"
: "${POPCORN_CHROME_SOCKET:?Set the browser socket}"
export HOME="$POPCORN_HOME" GIT_SSH_COMMAND POPCORN_CHROME_SOCKET
export RELEASE="${POPCORN_RELEASE:-$HOME/factory}" PYTHON="${PYTHON:-/usr/bin/python3}"
export PATH="$RELEASE/bin:/usr/local/bin:/usr/bin:/bin:$HOME/.local/bin"
cd /
exec "$PYTHON" -B "$RELEASE/bot/kit/popcorn_door.py" --home "$HOME" "$@"
