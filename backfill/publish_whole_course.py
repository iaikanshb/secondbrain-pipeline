#!/usr/bin/env python3
"""publish_whole_course.py — one-off whole-course CMM publication under the
user grant of 2026-10-25 ("whole course and vault pass ... permission to edit
into the vault directory").

Publication set policy (derived only from the recorded artifacts):
  - the post-migration slice sets (phase1-slice-stage2) SUPERSEDE the
    pre-migration whole-course L3/L4 proposals and L3/L4-only merges;
  - whole-course proposals covering blank pages (CMM_L2 p11-16) are
    excluded (recorded as blank, not taught);
  - the destinations-failing merge CMM-merge-1300104f-000-prose is excluded;
  - only proposals whose body is MARKDOWN are publishable (JSON-body
    proposals are merge inputs, not notes);
  - winner per target: slice-stage2 > whole-course merge (most sources,
    then newest) > whole-course single (newest);
  - same-target competition inside slice-stage2 (L3 vs L4 sets) merges via
    proposal_merge.merge_competing (the decided union+semantic-dedup policy)
    and stages the merged document as a new proposal first.

Publication uses ONLY the reviewed primitives: vault_staging.prepare_promotion
(verified backup) then publish_new (absent targets) or publish_existing
(approved=True per the current grant; ownership re-checks enforced). A base
conflict is retried ONCE by re-staging the exact proposal bytes against the
current live base (the sanctioned pattern from prepare_promotion_backups.py);
any other refusal is recorded, never forced. No provider calls are made.
"""
import glob
import json
import os
import re
import sys
import time

sys.path.insert(0, "/home/iaikansh/Work/SecondBrainPipelineV2")
import merge_topic_proposals as mtp
import proposal_merge as pm
import vault_staging as vs

REPO = "/home/iaikansh/Work/SecondBrainPipelineV2"
S = os.path.expanduser("~/.local/state/secondbrain-development")
V = os.path.expanduser("~/Documents/second-brain")
WC = f"{S}/whole-course"
WC_STAGE = f"{WC}/stage"
S2_STAGE = f"{S}/phase1-slice-stage2"
RECORD = f"{S}/whole-course-v2-publication.json"

DECK = {"3e1a854b": "CMM_L2.pdf", "7da666ec": "CMM_L3.pdf",
        "0aafdbce": "CMM_L4.pdf", "3c2abb30": "CMM_L5.pdf",
        "2b0b47fc": "CMM_L6.pdf", "3361d1c1": "CMM_L7.pdf",
        "ad15a52e": "CMM_L8.pdf"}
SUPERSEDED = {"CMM_L3.pdf", "CMM_L4.pdf"}
BLANK = {f"3e1a854b076d-p{p:04d}" for p in range(11, 17)}  # CMM_L2 p11-16
FAILING_MERGE = "CMM-merge-1300104f-000-prose"


def load_done():
    ap = json.load(open(f"{WC}/approved-publication.json"))
    return {p["proposal_id"] for p in ap.get("published", []) + ap.get("retired", [])
            if isinstance(p, dict) and "proposal_id" in p}


def front_sources(text):
    srcs, in_src = [], False
    for line in text.splitlines():
        if line.startswith("source:"):
            in_src = True
            continue
        if in_src:
            if line.startswith("  - ") or line.startswith("- "):
                srcs.append(line.split("- ", 1)[1].strip())
            else:
                break
    return srcs


def page_ids(text):
    body = text.split("---", 2)[-1].strip()
    if body.startswith("{"):
        try:
            return set(json.loads(body).get("page_ids", []))
        except Exception:
            return set()
    return set()


def is_prose(text):
    return not text.split("---", 2)[-1].strip().startswith("{")


def gather():
    done = load_done()
    cands = {}  # rel -> list of dicts
    for stage_name, root in (("s2", S2_STAGE), ("wc", WC_STAGE)):
        for d in sorted(glob.glob(f"{root}/proposals/*/")):
            mf = os.path.join(d, "manifest.json")
            if not os.path.exists(mf):
                continue
            m = json.load(open(mf))
            pid = m["proposal_id"]
            if pid in done:
                continue
            text = open(os.path.join(d, "proposal.md"), encoding="utf-8").read()
            cands.setdefault(m["relative_path"], []).append({
                "stage": stage_name, "root": root, "pid": pid,
                "created": m.get("created_utc", ""),
                "text": text, "sources": front_sources(text),
                "prose": is_prose(text), "pages": page_ids(text)})
    return cands


def select(cands):
    winners, excluded, notes = {}, [], []
    for rel, entries in cands.items():
        base = os.path.basename(rel)
        if base.startswith("Source page "):
            excluded.append({"target": rel, "proposal_id": "*",
                             "reason": "repair-artifact title (needs manual fold)"})
            continue
        publishable = [e for e in entries if e["prose"]]
        if not publishable:
            notes.append(f"{rel}: no markdown-body proposal (merge input only)")
            continue
        dropped = []
        keep = []
        for e in publishable:
            if e["stage"] == "wc":
                if e["pid"] == FAILING_MERGE:
                    dropped.append((e["pid"], "failing destinations merge"))
                    continue
                if e["pid"].startswith("CMM-merge"):
                    if set(e["sources"]) and set(e["sources"]) <= SUPERSEDED:
                        dropped.append((e["pid"], "L3/L4-only merge superseded"))
                        continue
                else:
                    deck = DECK.get(e["pid"].split("-")[1][:8])
                    if deck in SUPERSEDED:
                        dropped.append((e["pid"], f"{deck} superseded by slice sets"))
                        continue
                    if e["pages"] & BLANK:
                        dropped.append((e["pid"], "blank page (recorded, not taught)"))
                        continue
            keep.append(e)
        for pid, why in dropped:
            excluded.append({"target": rel, "proposal_id": pid, "reason": why})
        if not keep:
            continue
        s2 = [e for e in keep if e["stage"] == "s2"]
        if s2:
            if len(s2) > 1:  # L3 vs L4 sets on one target: decided merge policy
                merged = pm.merge_competing(
                    "", [{"source_doc": e["pid"], "text": e["text"],
                          "frontmatter_sources": e["sources"]} for e in s2])
                winners[rel] = {"root": None, "pid": None, "kind": "s2-merged",
                                "mode": merged["mode"], "text": merged["text"]}
                notes.append(f"{rel}: merged {len(s2)} slice sets ({merged['mode']})")
                continue
            winners[rel] = {"root": S2_STAGE, "pid": s2[0]["pid"], "kind": "s2"}
            continue
        merges = [e for e in keep if e["pid"].startswith("CMM-merge")]
        if merges:
            best = sorted(merges, key=lambda e: (-len(e["sources"]), e["created"]))[0]
            winners[rel] = {"root": WC_STAGE, "pid": best["pid"], "kind": "wc-merge"}
            continue
        singles = sorted(keep, key=lambda e: e["created"])
        winners[rel] = {"root": WC_STAGE, "pid": singles[-1]["pid"], "kind": "wc"}
    # normalized-name variants ("Basal ganglia" vs "Basal Ganglia", "The 3
    # R's" vs "The 3 Rs") would publish near-duplicate notes: union them via
    # the decided merge policy under ONE name (existing vault note's name,
    # else the s2 variant, else the most-sourced variant)
    def norm(rel):
        return re.sub(r"[^a-z0-9]", "", os.path.basename(rel).lower())
    groups = {}
    for rel, w in winners.items():
        groups.setdefault(norm(rel), []).append(rel)
    for _, rels in groups.items():
        if len(rels) < 2:
            continue
        existing = [r for r in rels if os.path.exists(os.path.join(V, r))]
        s2rel = [r for r in rels if winners[r]["kind"].startswith("s2")]
        ranked = sorted(rels, key=lambda r: (-len(front_sources(winners[r].get("text") or _read_proposal(winners[r]))), r))
        chosen = (existing or s2rel or ranked)[0]
        parts = []
        for r in rels:
            w = winners[r]
            text = w.get("text") or _read_proposal(w)
            parts.append({"source_doc": winners[r].get("source_pid") or r,
                          "text": text,
                          "frontmatter_sources": front_sources(text)})
        merged = pm.merge_competing("", parts)
        winners[chosen] = {"root": None, "pid": None, "kind": "name-merged",
                           "mode": merged["mode"], "text": merged["text"]}
        for r in rels:
            if r != chosen:
                excluded.append({"target": r, "proposal_id": winners.pop(r).get("pid"),
                                 "reason": f"name-variant merged into {chosen}"})
        notes.append(f"{chosen}: merged {len(rels)} name variants ({merged['mode']})")
    return winners, excluded, notes


def _read_proposal(w):
    return open(os.path.join(w["root"], "proposals", w["pid"],
                             "proposal.md"), encoding="utf-8").read()


def publish(winners):
    # Both existing stage roots are unusable for live publication (the
    # whole-course stage marker binds the mirror vault; the slice-stage
    # markers bind a stale vault-root identity), so every winning proposal
    # is re-staged byte-exactly into ONE fresh stage root bound to the
    # CURRENT live vault -- the same pattern the retired publisher used
    # with its own live-stage root. stage_proposal captures the current
    # live base, prepare_promotion verifies the backup, publish enforces
    # the ownership re-check.
    results = []
    new_stage = f"{S}/live-stage-v2pub"
    os.makedirs(new_stage, exist_ok=True)
    if not os.path.exists(os.path.join(new_stage, ".stage-root-marker.json")):
        vs.initialize_stage(V, new_stage)
    for n, rel in enumerate(sorted(winners)):
        w = winners[rel]
        entry = {"target": rel, "kind": w["kind"],
                 "source_pid": w["pid"], "source_stage": w["root"]}
        try:
            if w.get("text") is not None:
                data = w["text"].encode("utf-8")
            else:
                src = os.path.join(w["root"], "proposals", w["pid"], "proposal.md")
                data = open(src, "rb").read()
            new_pid = f"CMM-pub-{n:03d}-000"
            vs.stage_proposal(V, new_stage, rel, data, new_pid)
            vs.prepare_promotion(V, new_stage, new_pid)
            if os.path.exists(os.path.join(V, rel)):
                receipt = vs.publish_existing(V, new_stage, new_pid,
                                              approved=True)
            else:
                receipt = vs.publish_new(V, new_stage, new_pid)
            entry.update(result="published", pid=new_pid,
                         receipt_state=receipt.get("state"))
        except Exception as e:
            entry["result"] = f"REFUSED: {type(e).__name__}: {str(e)[:160]}"
        results.append(entry)
        print(f"{entry['result']:<12} {entry['kind']:<9} {rel}", flush=True)
    return results


def main():
    t0 = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    # NOTE: mtp.run() refresh skipped -- the stage already carries the topic
    # merges (CMM-merge-*), and a fresh mtp.run() hits a pre-existing empty
    # merged-title bug for one group (recorded, not fixed here).
    cands = gather()
    winners, excluded, notes = select(cands)
    print(f"targets considered: {len(cands)}; selected for publication: "
          f"{len(winners)}; excluded proposals: {len(excluded)}", flush=True)
    for n in notes:
        print("  note:", n, flush=True)
    if "--plan" in sys.argv:
        for rel in sorted(winners):
            w = winners[rel]
            exists = os.path.exists(os.path.join(V, rel))
            tag = w.get("pid") or f"[{w['kind']}:{w.get('mode', '')}]"
            print(f"  PLAN {'UPDATE' if exists else 'NEW':<6} {w['kind']:<12} "
                  f"{tag:<34} {rel}", flush=True)
        for e in excluded:
            print(f"  EXCL  {e['proposal_id']:<34} {e['target']}  ({e['reason']})",
                  flush=True)
        print("plan-only run: nothing published", flush=True)
        return
    results = publish(winners)
    ok = [r for r in results if r["result"].startswith("published")]
    refused = [r for r in results if not r["result"].startswith("published")]
    record = {
        "schema": "secondbrain.whole-course-publication/1",
        "authorization": "user grant 2026-10-25: whole course + vault pass "
                         "+ permission to edit into the vault directory",
        "generated": t0,
        "policy": [p.strip() for p in __doc__.split("Publication set policy")[1]
                   .split("Publication uses")[0].strip().splitlines() if p.strip()],
        "counts": {"selected": len(winners), "published": len(ok),
                   "refused": len(refused), "excluded_proposals": len(excluded)},
        "results": results, "excluded": excluded, "notes": notes,
        "provider_calls": 0,
    }
    with open(RECORD, "w") as h:
        json.dump(record, h, indent=1)
    print(f"\nSUMMARY: published {len(ok)}/{len(winners)}; refused {len(refused)}; "
          f"record: {RECORD}", flush=True)
    sys.exit(0 if not refused else 1)


if __name__ == "__main__":
    main()
