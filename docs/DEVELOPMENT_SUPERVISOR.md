# SecondBrain development supervision — operational record

The deterministic supervisor is installed and its quota/crash behavior has been verified with offline process tests and native service/HERDR checks. The canonical project plan remains `UPGRADE_PLAN.md`; current milestones and worker identities are in runtime status. Production V2 ingestion is not implemented.

Current development checkpoint (20 October 2026): H0 source audit is complete with exceptions. The first guarded Gemini H1 authoring request for EML physical21/22 returned one note/two authored practice items,4445input+5641output=10086tokens and stop. Source review is PARTIAL; see `H1_EML_ASSESSMENT.json` and canonical plan. No H2 or production promotion. The older installation observations below describe their recorded time. The isolated H1 ledger/cache prevents duplicate generation; two actual replay checks made zero sends. A discovered key-count persistence bug was repaired offline;80 request/count tests pass. Scheduler verification remains65tests. Pi/Z.ai is still the coding lane, Gemini the notes lane.

Latest CMM checkpoint (20 October, 09:20 UTC): the single guarded visual request returned503 without notes/usage; its full20,480-token/$0.039936 liability remains. Offline client diagnostics now omit arbitrary body/header echoes;89 request/count/diagnostic tests pass. `H1_CMM_RECOVERY_GRANT.json` permits at most one separately reserved recovery after exact preflight, counting all old liabilities within65,536tokens/$0.15. No additional notes call occurred during diagnostics. A second unsuccessful/unknown CMM result stops CMM generation under this grant. See canonical plan and runtime primary-review/handoff for exact next safe operation.

CMM recovery update (20 October,09:28UTC): one permitted recovery returned200/stop,5332input+5201output=10533tokens; actual cache replay made zero sends. Both originals reviewed:14PASS/9PARTIAL/5FAIL, overallPARTIAL; offline derivative repair next. Aggregate including original unknown liability41099tokens/$0.08792625. No further CMM notes call allocated. First503 raw receipt contains JSONarray/high-demand error; earlier nullJSON summary corrected without altering raw evidence.

Live quota resumption and repair (20 October, 12:47 UTC): the service waited from 09:29:54, made no model dispatch while waiting, and automatically resumed this saved Codex thread at 12:40:49 after fresh Codex recovery. Z.ai remained healthy without waiting for its later reset. Runtime evidence is `live-codex-quota-resumption-11ed.json`. The CMM offline derivative is reviewed with primary corrections; raw Gemini PARTIAL status and all liabilities remain. Schema/source-ID checks and eleven raw-artifact hashes pass. Next is original-question H1 preflight, not production promotion.

## Authority and scope

User request of 20 October 2026 authorizes a deterministic background supervisor, bounded HERDR/Z.ai implementation work, reviewable local commits on `v2`, and continuation of the canonical plan. A later reply explicitly authorizes named-session/pane HERDR control from outside a managed pane. This overrides the context restriction in the installed `herdr --skill` (the complete version read is saved at `~/.local/state/secondbrain-development/HERDR_SKILL.md`). The focused pane is never an implicit target.

The latest quota policy is **92% Codex / 95% Z.ai**, with operation reservations and reporting-delay headroom. The user's later cloud authorization permits reasonable bounded H1/H2 ingestion decisions, aiming at or below V1 usage. It does not authorize live-vault writes/promotion, legacy backfill, a merge or push, evidence deletion, changes to the frozen legacy checkout, or unapproved dependency/model/runtime installation. V1 token/spend totals are unknown; three historical escalation requests for the six-page sample do not establish token parity.

## Installed inputs and interfaces

- HERDR 0.9.1: named session `default`; existing worker `w6:p1`, Pi session `01a154d6-e017-7652-a02a-b0965506a630`; primary Codex frontend `w6:p9`, thread `01a15627-5077-76e3-9c53-311e2dc27374`. These are initial discovered identities, not permission to control a replacement occupant. The Codex identity was missing from HERDR metadata; after matching the actual rollout UUID and frontend, it was explicitly reported through the documented `pane report-agent-session` command for durable restoration.
- Codex CLI 0.163.0 supports `exec resume <UUID>` and `resume <UUID>`. Never use `--last`. The existing frontend and this orchestrator are the same conversation, not two independent controllers. [Official noninteractive documentation](https://learn.chatgpt.com/docs/non-interactive-mode) describes saved-session continuation; installed CLI help is the authority for local flags.
- Pi defaults to provider `zai`, model `glm-5.3-flash`; `pi auth check --provider zai --model glm-5.3-flash --json --no-refresh` reported `ready`, API-key authentication. HERDR Pi v9/Codex v8 integrations are installed/current. The Pi-resolved credential was compared in memory with the widget collector credential: they match (no credential printed). The repo pipeline currently has no configured Z.ai key. Authentication readiness is not a billing guarantee for Python ingestion. [Z.ai supported-tool documentation](https://docs.z.ai/devpack/tool/others) lists Pi and distinguishes the Coding Plan endpoint from the general API; do not assume the existing general-API client draws from the coding subscription.
- Existing widget: `~/.config/omarchy/plugins/iaikansh.agents/{Main,Panel}.qml`. It reads `~/.local/state/omarchy/agents/usage/{codex,zai}.json`. Collectors are `~/omarchy/bin/omarchy-agent-usage-{codex,zai}`; updater is `omarchy-agent-usage-update --limits-only codex zai`. No second tracker or UI scraping.
- Codex collector uses installed app-server `account/rateLimits/read`; Z.ai collector uses its existing account-monitor quota GET. Both fetch fresh limits on each limits-only invocation; cached local token/history statistics are separate and cannot authorize inference. `updatedAt` timestamps the collection, `percent` is a consumed **fraction** (0.69 means 69%), and `resetsAt` is an absolute UTC ISO timestamp. Codex currently has a 5h and weekly window; Z.ai currently has a 5h session and weekly window. Every returned account/spend window also constrains operation. Do not infer a common reset period.
- The widget normally refreshes every 15 minutes, which is insufficient for active quota supervision. The supervisor must invoke the existing cheap collectors when needed and validate their result. The updater can autoswitch registered Codex accounts; no such registry was present during discovery. A later account-identity change needs validation before continuation.

## Durable records

Runtime state lives under `~/.local/state/secondbrain-development/`, outside source/benchmark evidence. `bootstrap.json` records the authorization, initial Git/session identities, worker assignment and exact next safe operation. `h0-review.json` holds full source/render hashes and targeted raw checks from `backfill/review_h0.py`. `implementation-task.md` preserves the worker specification. Runtime provider observations may contain account metadata and stay local.

The active repository began this session at `v2` / `bf03d83`, clean, with one worktree; `backfill` and remotes unchanged. The legacy service was disabled/inactive. The frozen checkout has a pre-existing modified `backfill/OCR_HANDOFF.md`; it is untouched. `benchmark/` contains approximately 32 MiB of preserved untracked evidence.

## Verification and current work

No real quota-exhaustion exercise is authorized or needed. All cutoff/reset/crash simulations use temporary fake usage states and fake transport. Real usage is consumed by the coding/review turns themselves. At initial installation, no H1/H2 cloud ingestion had occurred; the current H1 increment is recorded above.

H0 worker delivery `bf03d83` was independently reviewed: the two principal critical findings and separate failed/successful T1 attempts are confirmed. The recorded held-out page timings average 12.314 seconds, with whole-process elapsed time still unknown. A complete per-item evidence supplement remains before full H0 acceptance; see the reviewer appendix in `H0_GEMMA_SOURCE_FIDELITY_AUDIT.md`.

Offline HERDR integration smoke test: created a separate named `secondbrain-supervisor-smoke` session with one shell, verified an explicit pane command, confirmed a duplicate server start is rejected, stopped/restarted the test server and verified its saved workspace/cwd restored. Agent inventory remained empty, so no models were started. The test session is stopped; the user's `default` server/agents were not stopped. Evidence is in local `integration-evidence.json`.

Implementation and verification details follow. The local runtime record also captures the live service and agent status; pane IDs are rediscovered by saved conversation identity.

The reusable local Codex skill is `~/.codex/skills/herdr-quota-supervision/SKILL.md`. It points to this maintained implementation rather than keeping a second code copy, and preserves the two-Pi-worker policy and project-scoped authorization boundaries.


## Supervisor implementation and controls

`dev_supervisor.py` uses Python's standard library, the existing collectors and explicit HERDR CLI targets. It has no model client. Installed user service: `~/.config/systemd/user/secondbrain-development.service` (source `ops/secondbrain-development.service`). Enabled at the user's default target: it returns after login/reboot once the user manager and network/provider services are available. It cannot run while the machine is powered off or suspended. An observed execution gap forces fresh quota collection before continuation.

From the active repository:

```bash
python dev_supervisor.py status    # task, sessions, last checkpoint, blockers
python dev_supervisor.py quota     # current freshness, every window, next resets
python dev_supervisor.py pause     # durable pause; interrupt only owned work
python dev_supervisor.py stop      # durable stop; daemon exits
python dev_supervisor.py start     # clear manual flags and start/resume service
```

`resume` is an alias for `start`. Stop/pause survive a process restart and reboot. A quota wait resumes automatically, without a new user prompt or any model call to decide readiness. Manual pause, stop and approval gates are separate from quota waits. The `approve.flag` mechanism is for an explicitly authorized human approval, never a quota reset or automatic resume.

For a task that receives verified Gemini rate-limit responses, an accepted checkpoint may include `--defer-until UNIX_SECONDS`. The next operation retains that absolute deadline across daemon crashes and enters `WAITING_FOR_TASK_RETRY`. The deterministic loop waits until the deadline and fresh Codex/Z.ai readings permit dispatch; it also preserves manual pause/stop and approval boundaries. The checkpoint only schedules the next review: the notes request guard must independently retain its key cycle, minimum 600-second cooldown, request identity and ambiguous-result protection. This is a task deadline, not another provider usage tracker. Pi/Z.ai workers handle implementation; Gemini handles note generation and assessment.

The monitor polls local state every 30 seconds and refreshes the existing collectors about every two minutes during active work. Known long waits/manual pause use a bounded interval up to 15 minutes, shortened at reported limiting-window resets. Freshness is at most 180 seconds before new inference. Resume requests trigger a fresh collection. Network/collector failures back off up to 15 minutes; stale, missing, invalid and disappearing windows fail closed. Z.ai was observed returning `currentValue=0`, `remaining=usage=2000`, `percentage=0`, and `nextResetTime=null` immediately after its short-window reset. The existing collector represents that specific inactive `Session (5h)` state as fresh zero usage and `resetsAt=""`; it is accepted without inventing a reset date. Nonzero usage with an empty reset, an absent field, other windows and stale zero records still fail closed. A low measured utilization plus fresh reset information is required; advancing the clock is never proof of reset.

The user hard ceilings are 92% Codex / 95% Z.ai. Initial operation reservation is five percentage points per provider, with two points for reporting lag: new operations require every window at or below **85% Codex / 88% Z.ai**. Recovery hysteresis is 82% / 85% for the provider that actually constrained allocation; healthy providers need no additional reset. Reservations remain held until a fresh post-completion observation and settling interval. These percentage reservations are conservative operational estimates, not a provider-guaranteed conversion from tokens to credits. Other unowned account consumers and provider reporting delays can affect the observed total; the supervisor controls only its registered work.

`run.lock` prevents a second daemon. `state.lock` serializes short mutations. `state.json` is written through fsync + atomic replacement; `log.jsonl` records transitions and failures. Operation intent is persisted before HERDR submission. Per-attempt receipts are immutable; their actual file hashes and commit existence are verified before acceptance. A completed operation is never replayed. Evidence changes, missing output, timeouts or ambiguous delivery lead to a separate bounded recovery review, not resubmission of the original task. Recovery/restoration retries are bounded (three); unsuccessful recovery requires intervention.

Codex continuation uses its saved thread UUID. HERDR restoration uses its supported headless server and native agent start/resume commands in verified shell panes, with explicit session identity checks. A separately owned transient systemd unit can restore HERDR after it disappears; stopping the monitor does not kill the user's existing default server. A busy/unknown/wrong thread is never a dispatch target. An approval UI is recorded for review and is never answered automatically.

The orchestrator defaults to one Pi worker; the user authorizes up to two for independent files. An additional worker needs its own five-point Z.ai reservation. It assigns work using the `delegate` CLI, which checks quota and records goal, scope, base commit, prompt hash, pane and saved Pi session before submission. It records accepted/rejected worker evidence through `worker-review`. Registered active workers are reattached or restored from the saved Pi conversation, and recovery requests explicitly require inspection of existing results before continuing missing work. Workers may not accept their own results. Only reviewed evidence advances the canonical plan.

For logs and service health:

```bash
systemctl --user status secondbrain-development.service
journalctl --user -u secondbrain-development.service -n 30 --no-pager
tail -n 30 ~/.local/state/secondbrain-development/log.jsonl
```

A blocked promotion/push/install or unresolved approval stays blocked across quota resets. No automatic legacy backfill, merge, vault promotion or push is configured. A broken Git operation is preserved for inspection, never repaired by deleting locks or resetting the tree.

## Observed verification

- Live quota-state recovery observed20Oct during CMM preflight: at08:53:28UTC stale/disappearing Z.ai short-window reset data caused WAITING_FOR_ZAI and interruption of registered work; fresh usable readings triggered RECOVERING08:55, then saved Codex operation attempt2 at08:57:01. The same Pi task recovered existing files and returned done; primary did not repeat its prompt or a notes call. Codex was healthy (66% short,10% weekly) and did not wait for its12:40 reset. Monitor wake logic used no LLM to decide readiness. This was a real rolling reset, not forced exhaustion or a process-crash test. Runtime evidence: `h1-cmm-live-recovery-51c2.json`.

- Task deferral extension: **65 tests pass** across `test_dev_supervisor`, `test_supervisor_integration` and `test_supervisor_deferral` (59 baseline plus six new checks). New checks include the full600-second fake-clock boundary and an actual daemon SIGKILL/restart followed by a timed fake-HERDR continuation. The latter uses a32-second deadline to include the existing30-second post-completion settling period; no LLM or provider call performs the wake-up.

- 57 core offline tests pass (`python test_dev_supervisor.py`), including native-adapter fixtures for the actual HERDR session-object shape, provider-specific cutoffs, both/staggered resets, weekly exhaustion, stale/missing/malformed data, receipt tampering, successful replay, manual flags, approval gates, two-worker reservations and exact saved-session restoration.
- Actual adapter read correctly recognizes the current Codex UUID and refuses dispatch while it is working.
- After fresh real short-window resets (weekly windows still binding), the active monitor automatically submitted its first saved-thread continuation, `op-6d1625298c5f` attempt 1. The resumed orchestrator received that exact prompt and registered the existing Pi conversation for one bounded offline H0 task through `delegate`. This is useful authorized development, not an exercise to exhaust quota. Final artifact acceptance is recorded separately in receipts and worker-review evidence.
- Actual systemd daemon started **paused**. Second-daemon lock refusal and status access while running were verified. Its main process was killed deliberately; systemd restarted it after 30 seconds with the same operation ID, zero attempts and the durable PAUSED flag intact. No model task was dispatched. Evidence: local `runtime-tests.json` and the service journal.
- The supervisor's actual HERDR restoration path successfully started the isolated shell-only test session in its own systemd unit. The session contained zero agents and was stopped afterward. No user/default HERDR server was stopped.
- Two process-level tests pass (`python test_supervisor_integration.py`, about 36 seconds). They launch the actual supervisor daemon with temporary real Git repositories, fake HERDR executables and fake widget records. Recovery of both providers triggers exactly one prompt automatically, a SIGKILL/restart does not duplicate it, the next queued operation advances, manual controls work, and malformed/changed receipts are rejected. Neither provider is called by these tests.
- Pyright reports zero errors/warnings for the three supervisor/test modules. Its repository configuration notes that `.venv` is absent; these modules use only the installed Python standard library. Existing benchmark checks use `.venv-bench`.

| Required scenario | Verification |
|---|---|
| Codex cutoff first | Core `test_codex_cutoff_waits`; native fixture interrupts and resumes with a distinct recovery review |
| Z.ai cutoff first | Core `test_zai_cutoff_waits_then_staggered_reset_dispatches` |
| Both at cutoff | Core `test_both_cutoff_waits_for_both`; process test records zero prompts |
| Different recovery times | Core/state-machine and process tests recover Codex first, remain waiting for Z.ai |
| Weekly exhausted after short reset | Core `test_weekly_still_blocks_dispatch_after_short_reset` |
| Stale/unavailable usage | Schema tests and `test_stale_usage_interrupts_owned_operation_once` |
| Monitor crash while paused | Actual installed systemd unit SIGKILL/restart, durable operation/PAUSED flag retained |
| Worker/process crash | Native fixtures restore exact Codex UUID and saved Pi path, then continue only missing work |
| Encounter successful operation again | Idempotent receipt/replay checks and process SIGKILL/restart: no duplicate submission |
| Approval gate | Sticky blocked receipt; explicit approval creates a new operation without replaying the blocked receipt |
| Manual pause/stop | Core and subprocess tests, including a worker inherited by a pending operation |
| Genuine fresh quota recovery | Actual daemon process receives fresh low fake measurements and automatically dispatches through the fake transport; no LLM performs wake-up logic |

The fixtures prove deterministic behavior without spending subscription allowance. Native tests prove installed HERDR command/schema compatibility, shell-only server restoration and systemd restart/locking. A physical reboot, forced real-provider exhaustion and a real Codex/Pi process crash were deliberately not performed; exact saved-agent restart is covered by native-command fixtures rather than a disruptive live-agent crash. Percentage reservations cannot guarantee a particular provider debit for an unusually large turn. Keep milestones short and inspect reporting behavior; unrelated account consumers remain outside this service's ownership.

At installation completion, the existing Pi conversation is idle and the controlled Codex frontend is finishing the setup review. Automatic dispatch waits for that frontend's idle boundary; the durable next operation is H0's six tuning pages, with no new pipeline inference. Subsequent status and outcomes are recorded in runtime `state.json`, receipts and `log.jsonl`.
