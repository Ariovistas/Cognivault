#!/usr/bin/env bash
# Seed the demo library into a fresh folder, run the checks a reviewer would run, then serve it.
# Usage: scripts/demo.sh [data-folder]
set -euo pipefail
DATA="${1:-.cognivault-demo}"
export COGNIVAULT_DATA="$DATA"

cognivault demo --reset
echo
echo "== Ask with citations"
cognivault ask --as demo-owner "What is supervised learning?"
echo
echo "== Two handbooks disagree"
cognivault ask --as demo-owner "How much is the final exam worth?"
echo
echo "== Not in the library"
cognivault ask --as demo-owner "What is the capital of France?"
echo
echo "== Health check"
cognivault doctor
echo
echo "Open http://localhost:8000 and sign in as demo-owner, demo-editor or demo-viewer (password: demo-password-not-secret)."
exec cognivault serve
