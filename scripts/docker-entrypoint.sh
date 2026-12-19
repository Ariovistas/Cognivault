#!/bin/sh
# Container start: optionally seed the demo library once, then serve on all interfaces.
set -e
if [ "${COGNIVAULT_SEED_DEMO:-0}" = "1" ] && [ ! -f "$COGNIVAULT_DATA/cognivault.db" ]; then
  cognivault demo --skip-eval
fi
exec cognivault serve --host 0.0.0.0 --port 8000 "$@"
