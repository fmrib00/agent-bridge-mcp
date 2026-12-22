#!/usr/bin/env bash
# dummy agent: a stand-in CLI used by tests and the 5-minute quickstart demo.
# Contract mirrors `hermes chat --query-file <qf> --in <cwd> --format text`:
#   - reads the question from $3 (the file after --query-file)
#   - prints a banner line, the answer, then a separator line
#   - with --resume it appends a counter to <cwd>/.turns to prove resume works
set -euo pipefail

QFILE=""
CWD="."
RESUME=""

prev=""
for arg in "$@"; do
  case "$prev" in
    --query-file) QFILE="$arg" ;;
    --in) CWD="$arg" ;;
    --resume) RESUME="$arg" ;;
  esac
  prev="$arg"
done

Q="$(cat "$QFILE")"
# NOTE: backends whose agents echo the question must strip protocol markers
# from the echo — otherwise an incoming ⟦END⟧ leaks into the reply and the
# server misreads it as the agent's own END (false double-END close).
Q="$(printf '%s' "$Q" | sed 's/⟦CONT⟧/[CONT]/g; s/⟦END⟧/[END]/g')"
N=1
if [ -n "$RESUME" ] && [ -f "$CWD/.turns" ]; then
  N=$(( $(cat "$CWD/.turns") + 1 ))
fi
if [ -n "$RESUME" ]; then
  echo "$N" > "$CWD/.turns"
fi

echo "☤ Dummy"
echo "turn=$N answer-to: $Q"
echo "──────────"
