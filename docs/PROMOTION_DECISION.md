# The promotion decision (one page, everything you need to decide)

Read-only summary of the CMM course promotion.  **Nothing has been promoted**
and the live vault has only ever been read.

## What is ready

- **135 candidate proposals** for **135** unique target paths, one proposal per path, **0 competing paths**
- **124 absent targets** (publishing needs no backup) and **11 existing legacy targets**
- **6 existing targets already have a verified backup** (a live-staged copy plus the prepared bytes); **5 are blocked**
- **6 targets are served from the live stage root** (the copy whose base is the live bytes, so the base precondition cannot refuse them)
- every course page is SUPPORTED with 0 omissions (14 decorative-only pages accepted as the plan's noncritical class with the reason recorded)
- the study maps (7) and the practice files (7) are staged next to the notes

## The one open decision

Five existing legacy notes carry a comma-separated `source` scalar.  The shared
reader refuses to guess a split, so the accepted staging adapter refuses those
targets and no verified backup can be prepared for them:

- `01-Notes/Mirror Neurons.md`
- `01-Notes/The Degrees of Freedom Problem.md`
- `01-Notes/The Sequencing and Timing Problem.md`
- `01-Notes/Action Potential.md`
- `01-Notes/Motor Unit.md`

Your options, with their exact consequence:

**A. Apply the prepared patch (recommended).**  One note per topic, nothing
lost, every existing target gets its rollback source:

```
cd ~/Documents/second-brain
git apply /home/iaikansh/Work/SecondBrainPipelineV2/docs/LEGACY_SOURCE_REPAIR.patch
```

`git apply --check` passes for all five files; the patch touches only the
`source` entry and keeps every other frontmatter key, alias and date.  For
four notes the split is written out in full as exact filename labels; for
`Mirror Neurons.md` the raw comma-bearing citation is kept as ONE literal
label, so no split is ever guessed.  After you apply it I prepare the last
five backups and re-run the preview and the audit: 11 of 11 existing targets
prepared, 0 audit problems.

**B. Publish those five topics under a distinct path.**  The legacy notes stay
exactly as they are and the pipeline's merged notes land beside them (for
example `Motor Unit (CMM).md`).  The vault ends up with two notes for each of
those five topics; no live-vault edit is needed and the blocked backups
disappear.

**C. Keep the five out of this promotion.**  The promotion covers the other
targets; those five topics keep only the legacy notes in the vault until a
later pass resolves them.

I will not guess a split of a legacy source scalar, and I will not promote
anything without your explicit approval.

## After the decision

1. The final promotion-ready diff, journal plan and rollback plan are in
   `docs/PROMOTION_READY_PLAN.md` (per-target diffs in the course area's
   `promotion-preview/`).
2. The promotion itself: a separate, explicitly approved action.  It writes
   the vault-side owned-output manifest, records the publication intent and
   can be rolled back atomically to the prepared backups.
3. One smaller decision remains: the vault holds the legacy maps as
   `CMM Lecture N MOC.md` (lectures 0-8) while the accepted route names a
   staged map `CMM - CMM_LN MOC`.  Either the legacy maps are retired (7
   more existing targets, each needing a backup and an approval) or both
   naming schemes stay.

## The facts behind the decision

- audit: 135 candidates, 135 target paths, 11 problems (the course-area copies of the existing targets; their promotion artifact is the live-staged copy)
- the live vault was only READ; its 688 modified/deleted entries are pre-existing (dated 2026-10-13/19)
- the prepared backups live below the stage root, outside the vault
- nothing was pushed, merged, backfilled or installed; no cap was raised

## DECIDED — user approval (22 October 2026)

The user approved **option A** for the five legacy notes and **retirement of the
legacy maps**.  Full record: `docs/PROMOTION_APPROVAL.json`.

- **Option A has been applied** (the operator performed this one live-vault
  write under the approval): `git apply docs/LEGACY_SOURCE_REPAIR.patch` in
  `/home/iaikansh/Documents/second-brain` touched **only** the `source` entry
  of the five files.  `git apply --reverse --check` passes afterwards, which
  proves those five files differ from their pre-patch state by exactly this
  patch; every other frontmatter key, alias and date is intact, the vault's
  dirty-entry count is unchanged at 688 (all pre-existing), HEAD is still
  `8cfb2f9`, and nothing was committed, pushed or promoted.
- **The legacy maps are retired**: the vault's `CMM Lecture N MOC.md` maps
  (lectures 0-8) get a verified backup each and are recorded as retired, so
  the accepted route's `CMM - CMM_LN MOC` names are the only maps.
- **The promotion itself is still NOT approved** — it remains a separate,
  explicitly approved action.

Next authorized steps: prepare the last five verified backups, prepare and
record the seven legacy-map retirements, re-run the preview and the audit
(expect 11 of 11 existing targets prepared, 0 audit problems), keep the
preview current and present the final promotion-ready diff, journal plan and
rollback plan for review.
