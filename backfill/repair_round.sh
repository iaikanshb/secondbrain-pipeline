#!/usr/bin/env bash
# backfill/repair_round.sh - one repair round: re-author the notes the
# assessment does not support, re-assess ONLY the affected pages, and
# re-run the model-free gates.  Writes one log; the receipt files stay in
# the course area (prose-repairs.json, prose-assessment.json, authored-*.json).
# Resumable: every scripted note is recorded in prose-repairs.json as it is
# staged, so an interrupted round can simply be run again.
set -uo pipefail
cd "$(dirname "$0")/.."
PY="$PWD/.venv/bin/python"
AREA="$HOME/.local/state/secondbrain-development/whole-course"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
LOG="logs/repair-round-$STAMP.log"
exec > "$LOG" 2>&1
echo "== repair round $STAMP =="

"$PY" repair_prose_notes.py
rc=$?
if [ $rc -ne 0 ]; then
    echo "REPAIR FAILED rc=$rc"
    exit "$rc"
fi

PAGES="$("$PY" - <<'EOF'
import json, os
path = os.path.expanduser(
    "~/.local/state/secondbrain-development/whole-course/prose-repairs.json")
record = json.load(open(path, encoding="utf-8")) or {}
pages = sorted(page for page, value in record.items()
               if value.get("status") == "repaired")
print(" ".join(pages))
EOF
)"
echo
echo "== refresh-assessing the repaired pages =="
"$PY" assess_prose_notes.py --refresh --limit 400 --only $PAGES

echo
echo "== model-free gates =="
"$PY" verify_authored_contract.py
"$PY" verify_authored_sources.py
"$PY" verify_authored_destinations.py
"$PY" verify_authored_figures.py
"$PY" verify_legacy_metadata_preserved.py
echo
echo "== ROUND COMPLETE: $LOG =="
