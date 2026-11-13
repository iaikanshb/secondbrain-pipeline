# Promotion-ready plan (READ-ONLY) - CMM course

Generated from the course area's `promotion-preview.json`,
`prepared-backups.json` and `promotion-audit.json`.  **Nothing was promoted:**
the live vault was only READ (the one live-vault write of this workstream
was the operator's approved source repair, recorded in
`docs/PROMOTION_APPROVAL.json`).

## The numbers

- candidate proposals: **135** for **135** unique target paths - one proposal per path, **0 competing paths**
- absent targets (publication needs no backup): **124**
- existing legacy targets (a verified backup AND the approval decision): **11**
- existing targets with a live-staged copy and a verified backup: **11 of 11**
- targets still blocked: **0**
- audit problems: **0**
- retired legacy maps with a verified backup: **7**
- merged topic notes: **28**  |  VOID proposals: **6**  |  superseded by a repair: **11**

## What is NOT done

- no promotion was performed and none is authorized by this workstream
- no page carries an open material omission: 171 course pages are SUPPORTED and 14 are accepted as the plan's noncritical class (the reason is recorded for each)
- the 6 proposals for the pages recorded as carrying no teachable content are VOID and are excluded from any promotion (the stage keeps them as evidence)
- every target path carries exactly one proposal
- the promotion itself is still NOT approved: publishing any target stays
  a separate, explicitly approved action

## The existing targets (each with a verified backup)

- `01-Notes/The Perceptual-Motor Integration Problem.md` - live-staged copy + verified backup (sha256 `9a3d621c0453d0ec...`, 2130 bytes)
- `01-Notes/Mirror Neurons.md` - live-staged copy + verified backup (sha256 `1e63fe62897a97bc...`, 1508 bytes)
- `01-Notes/The Degrees of Freedom Problem.md` - live-staged copy + verified backup (sha256 `354ae038f92a2e05...`, 1587 bytes)
- `01-Notes/Nervous and Muscular System.md` - live-staged copy + verified backup (sha256 `a4024b0e53efa86f...`, 2477 bytes)
- `01-Notes/The Sequencing and Timing Problem.md` - live-staged copy + verified backup (sha256 `dcafb51daeae3e8f...`, 1322 bytes)
- `01-Notes/Action Potential.md` - live-staged copy + verified backup (sha256 `256a305c9e2aab23...`, 1445 bytes)
- `01-Notes/Motor Unit.md` - live-staged copy + verified backup (sha256 `0aa1913a4e382805...`, 1279 bytes)
- `04-Practice/CMM L2 Practice.md` - live-staged copy + verified backup (sha256 `4cc0e3e51abeb6da...`, 1115 bytes)
- `04-Practice/CMM L5 Practice.md` - live-staged copy + verified backup (sha256 `a139ea726bd32523...`, 1079 bytes)
- `04-Practice/CMM L4 Practice.md` - live-staged copy + verified backup (sha256 `f59a797c64aee0a3...`, 1221 bytes)
- `04-Practice/CMM L3 Practice.md` - live-staged copy + verified backup (sha256 `d09c740d98df8973...`, 1081 bytes)

## The retired legacy maps

The user decided to retire the vault's legacy lecture maps so the accepted
route's `CMM - CMM_LN MOC` names are the only maps.  Each retired target has
a verified backup of its exact current bytes, so the retirement is
reversible; the removal itself is a planned, separately approved action.

- `05-MOCs/CMM Lecture 2 MOC.md` - retired, backup verified (sha256 `b13b3135e37dd3e6...`, 735 bytes, proposal `CMM-retire-dc9b81b9-000`)
- `05-MOCs/CMM Lecture 3 MOC.md` - retired, backup verified (sha256 `9dfdb3c756e43c0f...`, 921 bytes, proposal `CMM-retire-573b75ca-000`)
- `05-MOCs/CMM Lecture 4 MOC.md` - retired, backup verified (sha256 `590c7bb2100e8f65...`, 698 bytes, proposal `CMM-retire-1b1242b4-000`)
- `05-MOCs/CMM Lecture 5 MOC.md` - retired, backup verified (sha256 `dd8a4c82a23839a4...`, 591 bytes, proposal `CMM-retire-d8875cd4-000`)
- `05-MOCs/CMM Lecture 6 MOC.md` - retired, backup verified (sha256 `2b4305f5e4552660...`, 658 bytes, proposal `CMM-retire-3ad76e95-000`)
- `05-MOCs/CMM Lecture 7 MOC.md` - retired, backup verified (sha256 `7b30ec86977e0f19...`, 686 bytes, proposal `CMM-retire-ca15ea6c-000`)
- `05-MOCs/CMM Lecture 8 MOC.md` - retired, backup verified (sha256 `82e862bdb968dd16...`, 635 bytes, proposal `CMM-retire-ab9476eb-000`)

## The study maps and the practice files

- 7 study maps (one per lecture, `CMM - CMM_LN MOC`), built deterministically
  from the staged notes; 7 practice files (`CMM L2 - L8 Practice`), likewise.
- 4 of the practice files land on an existing legacy practice file, so they
  are existing targets and carry a verified backup like the notes.

## Journal plan (what a promotion would record)

- on promotion: one immutable publication intent, the published manifest and the vault-side owned-output manifest per target, written by the accepted publish/rollback primitives
- inside the vault: `<vault>/.secondbrain/ (owned-outputs.json)`
- outside the vault: `/home/iaikansh/.local/state/secondbrain-development/whole-course/stage/publications`

## Rollback plan

- source: the verified backup preparation of each target (the prepared backup.md and its manifest)
- mechanism: rollback_existing restores the prepared backup atomically (a fresh file, fsync, rename) and never overwrites a file that was edited after the promotion
- git convention: a `pre-visual-<course>` tag before the promotion; the tag is created by an explicit, approved step
- verification after a rollback: the restored bytes must equal the recorded backup hash and the owned-output manifest must release the claim

## The diff

- `/home/iaikansh/.local/state/secondbrain-development/whole-course/promotion-preview/promotion-preview.md` - the modified targets
- `/home/iaikansh/.local/state/secondbrain-development/whole-course/promotion-preview/promotion-preview.json` - every target, with its diff

The decision that opened this work is in `docs/PROMOTION_DECISION.md`; the
approval that resolved it is in `docs/PROMOTION_APPROVAL.json`.
