#!/usr/bin/env bash
set -euo pipefail

if [[ $# -lt 1 ]]; then
  printf 'Usage: %s "your request"\n' "$0"
  exit 1
fi

REQUEST="$*"

ROUTER_OUTPUT="$(opencode run --agent router "$REQUEST")"

TARGET_AGENT="$(python3 -c 'import re,sys; s=sys.stdin.read(); s=re.sub(r"\x1b\[[0-9;]*m", "", s); m=re.search(r"Use agent:\s*([a-zA-Z0-9_-]+)", s); print(m.group(1) if m else "")' <<< "$ROUTER_OUTPUT")"

if [[ -z "$TARGET_AGENT" ]]; then
  printf 'Router did not return a valid target agent.\n\n'
  printf '%s\n' "$ROUTER_OUTPUT"
  exit 2
fi

printf 'Router selected: %s\n' "$TARGET_AGENT"
opencode run --agent "$TARGET_AGENT" "$REQUEST"
