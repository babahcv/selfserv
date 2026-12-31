#!/usr/bin/env bash
set -euo pipefail

COUNT="${1:-4}"
HOST="${2:-1.1.1.1}"

echo "Тека дії: ${SELFSERVICE_ACTION_DIR:-$(pwd)}"
ping -c "$COUNT" "$HOST"
