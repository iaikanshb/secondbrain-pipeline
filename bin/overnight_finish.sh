#!/bin/bash
# Overnight finisher: wait for main run -> arbitrate flagged pages ->
# requeue everything for re-filing under final code (per-note flags) ->
# verify -> write morning report.
set -u
cd /home/iaikansh/secondbrain-pipeline
PY=.venv/bin/python
LOG=/tmp/backfill_final.log
report=/home/iaikansh/Documents/second-brain/MORNING_REPORT.md

log() { echo "[$(date +%H:%M:%S)] $*" >> "$LOG"; }

# 1. wait for main run to finish (36/36) or stall
for i in $(seq 1 180); do   # up to 6h
    n=$($PY -c "import json;print(len(json.load(open('backfill/done.json'))))")
    [ "$n" -ge 36 ] && break
    active=$(systemctl --user is-active backfill.service)
    if [ "$active" != "active" ]; then
        log "daemon inactive with $n/36 -- restarting"
        systemctl --user restart backfill.service
    fi
    sleep 120
done
log "main run phase done: $n/36"

# 2. arbitrate disagreement pages in caches (updates caches, lists requeue)
SECONDBRAIN_VAULT=/home/iaikansh/Documents/second-brain PYTHONPATH=. \
    $PY bin/repair_disagreements.py >> "$LOG" 2>&1

# 3. requeue everything: caches kept, all docs re-FILED under final code
$PY -c "open('backfill/done.json','w').write('{}')"
systemctl --user restart backfill.service
log "refile pass started"

# 4. wait for the refile pass
for i in $(seq 1 180); do   # up to 6h
    n=$($PY -c "import json;print(len(json.load(open('backfill/done.json'))))")
    [ "$n" -ge 36 ] && break
    active=$(systemctl --user is-active backfill.service)
    if [ "$active" != "active" ]; then
        log "daemon inactive during refile with $n/36 -- restarting"
        systemctl --user restart backfill.service
    fi
    sleep 120
done
log "refile pass done: $n/36"

# 5. final integrity sweep -> morning report
SECONDBRAIN_VAULT=/home/iaikansh/Documents/second-brain $PY - <<'EOF' > "$report" 2>>/tmp/backfill_final.log
import os, re, glob
vault = os.environ["SECONDBRAIN_VAULT"]
notes = glob.glob(os.path.join(vault, "01-Notes", "*.md"))
st = {"clean": 0, "review-needed": 0, "other": 0}
flagged = []
for p in notes:
    t = open(p, encoding="utf-8").read()
    m = re.search(r"^status:\s*(.+)$", t, re.M)
    s = (m.group(1).strip() if m else "missing")
    if s == "clean": st["clean"] += 1
    elif "review-needed" in s:
        st["review-needed"] += 1
        flagged.append(os.path.basename(p) + " :: " +
                       (re.search(r"\[!review\][^\n]*", t).group(0)[:160] if "[!review]" in t else s))
    else: st["other"] += 1
practice = len(glob.glob(os.path.join(vault, "04-Practice", "*.md")))
mocs = len(glob.glob(os.path.join(vault, "05-MOCs", "*.md")))
print("# Morning report\n")
print(f"## Status sweep\n- notes: {len(notes)} total -> {st['clean']} clean, "
      f"{st['review-needed']} review-needed, {st['other']} other\n"
      f"- practice docs: {practice}, MOCs: {mocs}\n")
print("## Flagged notes (per-note attribution -- each cites only its own pages)\n")
for f in flagged: print(f"- {f}")
EOF
log "morning report written"
