# SecondBrain development supervision — operational record

## Current control — 24 October 2026

Codex remains the primary while the user's Go monthly allowance is below the
safe handoff point. The existing Omarchy collector labels the account `free`
but reports exactly one `720h window`; the user confirmed Go, so the explicit
`codex_usage_profile: go_monthly` accepts only that exact nonweekly window and
uses its absolute `resetsAt`. Weekly windows remain informational. No provider
API is called to infer limits.

The hard ceilings are Codex 92% and Z.ai 95%, with a five-point operation
reservation and two-point reporting margin. New Codex work stops at 85%, leaving
the existing operation's reserved headroom to complete. The supervisor waits
for the owned Codex turn to reach idle and honors its ten-minute lease; after a
verified safe boundary it atomically changes the primary to the saved Pi
session at `~/.local/state/secondbrain-development/pi-primary/orchestrator.jsonl`
(`sb-orchestrator-pi`, provider `zai`, model `glm-5.3`, thinking `high`). It
starts only in a named no-focus HERDR workspace and verifies the exact session,
provider, model, thinking level and checkout before dispatch. After handoff,
only fresh Z.ai usage gates primary and worker work. Concurrent primary/worker
reservations are added before allocation. The old idle Pi workers and the
inactive OpenCode pane were inspected but left untouched; no model call was
made for catalog/auth verification.

Current offline verification: **119 tests pass** across core, integration,
MiniMax compatibility and deferral suites. Focused coverage includes the
Go-window parser, safe handoff threshold/boundary, aggregate reservations, and
Pi primary identity/workspace restoration.
The installed Pi catalog includes `zai/glm-5.3`; non-refreshing auth check
reported ready. Pyright is unavailable in this environment, so no type-check
result is claimed. No real quota was consumed to test cutoffs.

The current accepted project checkpoint remains `0942874`; the author-source
preparation worker is still rejected and awaits its targeted correction. The
active project task remains offline/source-first, with no live-vault write,
provider ingestion or promotion authorized by this controller change.

## Historical control — 23 October 2026

The user explicitly restored Codex as sole primary. Runtime config now selects `primary_backend: codex` and `worker_backend: pi`, using the existing controller/state/service. The former free MiniMax offer was retired; its saved primary is preserved but must not be resumed. A competing OpenCode turn was natively interrupted after verifying its exact session. The extra `secondbrain-monitor-20m` timer was disabled because it could create approval flags; it must not bypass approval or recovery limits.

The documented ten-minute operation lease is restored; longer coding work is registered and carried across bounded checkpoints. The seven controller/native-adapter suites pass **166 offline tests** after the correction. Twelve actual-driver checks pass in a fresh temporary vault and isolated Git repository with network and outside writes denied. No real quota was exhausted for testing. The existing service remains paused during the audit until a verified checkpoint is written, then resumes the named Codex thread. Read the live status and [return audit](ORCHESTRATOR_RETURN_AUDIT.md); entries below describe historical states, not current instructions.

Pending workers and their exact sessions are checkpointed in `~/.local/state/secondbrain-development/codex-return-audit-20261023/handoff.json`. Current quota policy remains Codex92%/Z.ai95% with reservations/reporting margin, fresh existing Omarchy observations and weekly windows informational per user instruction. Gemini remains a separate notes provider; no new ingestion is part of this audit.

## Supervision skill re-pinned; protected route available —21 October2026

The distributed skill (`~/.codex/skills/herdr-quota-supervision`) is re-pinned to the
current accepted commit `886b829` and carries the free-MiniMax primary lane (10 exported
files). The exporter gained `export_bundle.py currency --repo <repository>`: it refuses an
export whose pinned commit is not the repository's accepted HEAD and prints both ids, so
a stale bundle can no longer be installed unnoticed. The reproduction route also
documents the exporter's own test and the portability guard (explicit `--state-dir`/
`--config`, own systemd unit — never the shipped `secondbrain-development.service` hook).
Independently measured: exporter verify `ok`, exporter test **162 tests OK** in its
isolated synthetic Git context, exporter's own test 6 tests OK.

The driver (`backfill/backfill.py`) now offers `--protected-stage <absolute dir>`: the
same transcription, classification and preparation as the legacy route, but every produced
document becomes a staged proposal with a read-only ownership snapshot per target. That
path writes nothing to the live vault (no note/practice/MOC write, no Git, no flashcards,
no `done.json`, no source re-index); the stage root must already be initialized and the
**legacy live route stays the default**. 8 new offline tests; changed-file Pyright is
clean. See `docs/PHASE0_PROTECTED_ROUTE_ACCEPTANCE.json` and the canonical plan.

## Free MiniMax primary lane —21 October2026

The primary role is executed by the **existing** deterministic controller, not by a second
framework. `dev_supervisor.py` has one additive primary backend (`primary_backend:
"opencode"`): the saved native session `ses_ea1b32f09ffekEYL0AbeDCzO77`, agent
`sb-orchestrator`, exact free route `opencode/minimax-m3.1-flash-free#high`, HERDR pane
`default/w6:pC` (named `sb-primary`). No second daemon, no usage tracker, no new state
store: the same `state.json`, receipts, locks, `log.jsonl` and ownership records are used.

**Identity is checked twice, read-only.** The pane's own idle flag is unreliable (the
installed Mini UI reports no lifecycle hooks), so the controller verifies the *exact
foreground argv* — one `--session`, one `--model …#high`, one `--agent sb-orchestrator`,
the expected working directory — and then validates the native session/agent/model through
the shared OpenCode service, including **zero input/output/cache prices**. A different
occupant, a wrong variant or agent, a changed price, or a **running native turn** all
fail closed; the controller never dispatches into a turn that is already running.

**Free allowance handling (primary and the single optional worker).** A verified
`provider status 429` becomes an **absolute persisted deadline**
`max(observed_at + 18000s, native retry_at)`. Nothing is sent before that deadline. At the
deadline exactly **one** bounded continuation of the *same* saved session is sent; a
still-limited lane waits another five hours. Manual pause/stop and approval gates prevent
every dispatch. Quota exhaustion never produces a permanent shutdown and never has a paid
fallback; other native failures keep the bounded 600/1200/2400 ladder and the
three-attempt human-review ceiling. The free allowance and its reset stay **unknown** —
the controller never invents a percentage or a reset time.

**Codex dispatch is durably removed**, not merely paused: `codex_uuid` is gone from the
configuration, so no Codex identity exists to dispatch to, on any quota reset. The
Codex-era state was preserved (`previous-codex-state-20261021.json`), not deleted.

Controls are unchanged and cover the new lane:

```bash
python dev_supervisor.py status    # state, op, primary_limit, worker_cooldown
python dev_supervisor.py pause     # durable pause; interrupt only owned work
python dev_supervisor.py stop      # durable stop; daemon exits
python dev_supervisor.py start     # clear manual flags and start/resume service
```

**Verification.** 17 new offline mocked tests plus the unchanged suites: 145 existing
(74 core, 15 alternate backend, 6 deferral, 6 idle lease, 42 native adapter, 2
process-level) — all green with zero provider quota consumed. The native identity was
verified read-only against the live session. Changed-file Pyright keeps only the two
pre-existing controller diagnostics. No real provider refusal, reboot or process crash
was forced. This is development tooling: it accepts **no** Phase 0 gate and **no** product
feature.

## Immediate primary transfer —21 October2026

User explicitly requests immediate takeover by `opencode/minimax-m3.1-flash-free#high`, superseding the95percentweekly trigger. Old Codex automatic dispatch is durably stopped; original controller state/config/queue and exact worker evidence remain preserved in private `handover-immediate/`. New native session/agent/model/high/free catalog checks passed; the fresh `sb-orchestrator` primary profile has128steps, inherited canonical-plan/review/localcommit authority and unchanged real approval boundaries. Native frontend launch/actual activity must be verified in the private handoff before claiming active takeover. New deterministic primary continuation/crash/backoff support is still the first task, not yet a verified feature. No automatic return to Codex on reset.


## Reproducible skill baseline —21 October2026

The existing `~/.codex/skills/herdr-quota-supervision/` now contains a concise entrypoint, installed-workflow/reproduction references, a stdlib committed-allowlist exporter and a self-contained source/test snapshot under `assets/supervisor/`. Its manifest pins canonical commit `2d8e49ffd00112889ddf6d2ad9c73223b72890f2`; source changes remain maintained in this repository. Distribution is not a second running supervisor. Credentials, runtime/account/usage state, personal session history, vault/raw benchmark data and the unaccepted wakeup preview are excluded; test UUIDs are synthetic.

Actual standalone reproduction initially exposed16 Git-context setup errors. The corrected test command copies the verified bundle into a disposable Git checkout with explicit fixture identity and isolated config/hooks. **144 exported offline tests pass**, plus **5 exporter integrity tests** (including its own synthetic Git test), and skill validation passes. Hashes and exact logs are in private `skill-reproduction-verification-8555.json`. No provider inference, active runtime change or service installation occurred during those checks. Independent skill forward evaluation remains pending; do not claim the full requested packaging milestone accepted yet. The snapshot documents current limits: weekly usage is informational and alternate-primary takeover is not implemented.

The private completion-wait preview remains unaccepted. The installed OpenCode cursor echoes caller state; it is not a native completion sequence. A repair must bind the actual registered prompt identity to native final-message metadata and preserve real quota/deadline/manual/approval gates before deployment. No preview source is in the distributed baseline.

## Active coding backend — 21 October 2026

Latest project checkpoint (`op-bfe6bc7c6f54`): the preserved Pi adapter was reviewed and rejected, then repaired through the registered OpenCode worker and primary completion. The explicit staged adapter now passes186unique tests plus124subtests and four-file Pyright. Both task identities and rejected/accepted evidence remain durable; no worker is still assigned that repair. Continue with protected writer integration, preserving original rollout gates. See `docs/PHASE0_MARKDOWN_STAGING_ACCEPTANCE.json`.

The user reported Z.ai weekly exhaustion. New coding assignments now use **OpenCode `opencode/minimax-m3.1-flash-free`**, through the existing HERDR session and deterministic service. Pi conversations and the completed unreviewed Markdown adapter remain preserved; no Pi inference is allocated or restored while this backend is selected. Codex remains the reviewer; Gemini remains the separate notes client. No model/runtime/dependency was installed.

Installed OpenCode2.1.1 already has a shared native service. The repository agent `.opencode/agents/sb-worker.md` pins the exact free model, denies nested agents/web tools and caps each assignment at12modelsteps. Only one OpenCode worker is permitted initially, within the existing overall two-worker ceiling. Named session/pane ownership is checked against the exact foreground `--session` argument and native session metadata: this installed Mini UI does not report reliable lifecycle/session hooks to the older HERDR plugin. Never trust its apparent HERDR idle state alone. Native `session.active` and projected assistant/idle metadata determine actual readiness.

`opencode_worker.py` uses only the installed authenticated `opencode api` CLI. Before allocation/recovery it checks saved session ID, project directory, agent, step cap, model/provider, availability and every advertised input/output/cache price. Missing or nonzero prices fail closed; there is no paid fallback. `session.message.list` metadata supplies structured429/errors and `retry.at` (epoch milliseconds, converted to seconds). Reasoning, text, tool outputs, error bodies and credentials are excluded from monitoring output. The session-log endpoint only exposed an opaque sync marker on this installation, so it is not used or presented as an event history/cursor.

The free allowance/reset schedule is **unpublished and unknown**. Zero catalog prices and local token statistics do not establish remaining quota. The controller therefore makes no percentage/reservation claim for this lane. It permits one bounded worker, observes native retry/error state, checkpoints before interrupting, waits at least600seconds (then1200/2400seconds on successive failures), and honors any later native retry timestamp. The persistent `opencode_circuit` holds the exact deadline/reason/count across daemon restarts. `WAITING_FOR_WORKER` defers new orchestration work; deterministic monitoring can resume the saved worker at the deadline without an LLM wake-up decision. A retry is a bounded recovery attempt, not proof of a quota reset. Three failed attempts or the8minute operation deadline return partial results for Codex review; no endless native retry loop is allowed. Unknown native state blocks new work and is re-observed safely.

Codex still uses the existing fresh Omarchy record and92% hard cutoff,5percentage-point reservation and2point lag margin. The selected OpenCode lane does not wait for Z.ai or its reset. Native availability is revalidated before delegation. Manual pause/stop, approval gates, singleton locks, immutable receipts and exact saved-session recovery remain binding. Shared OpenCode services and unrelated user sessions are never stopped or restarted.

Use `delegate --op-id ... --pane ... --session-id ses_... --prompt-path ... --goal ...`; the alias `--session-path` remains for Pi compatibility. Only the active dispatched operation can own a new assignment. Intent is persisted before HERDR delivery, ambiguous delivery is not replayed, and `worker-review` still requires actual evidence. Use `status` for `worker_backend`, `worker_cooldown`, disabled provider reasons and pending workers. Start/pause/stop commands are unchanged.

Verified: two real bounded MiniMax assignments (first research-only; second produced the native adapter/tests), exact native saved-session/foreground checks and reported zero cost. Primary corrected malformed-response handling, model-route/cost validation, stale failed-outcome handling and interrupted-turn recovery. **82 existing supervisor tests plus56 alternate-backend tests pass**; the new adapter/tests have zero Pyright errors/warnings. Two pre-existing controller Pyright diagnostics remain on unchanged weekly-display line213. Mocks cover429/native retry deadlines, paused restart, automatic continuation with zero Codex attempts, missing Z.ai state, manual pause, ambiguous delivery, successful replay/racing completion, malformed/paid models, unknown native state and bounded restoration. No real provider was deliberately exhausted; no physical reboot or live OpenCode service crash was performed. The final deployment and worker-review receipts are in private runtime `opencode-preflight/`.

[Official model catalog](https://dev.opencode.ai/v2/docs/console/models) describes this free offer as temporary; revalidate availability/prices rather than assuming it will remain free. [V2 API schema](https://dev.opencode.ai/v2/openapi.json) documents the native session and retry metadata used here.


The deterministic supervisor is installed and its quota/crash behavior has been verified with offline process tests and native service/HERDR checks. The canonical project plan remains `UPGRADE_PLAN.md`; current milestones and worker identities are in runtime status. Production V2 ingestion is not implemented.

Current development checkpoint (20 October 2026): H0 source audit is complete with exceptions. The first guarded Gemini H1 authoring request for EML physical21/22 returned one note/two authored practice items,4445input+5641output=10086tokens and stop. Source review is PARTIAL; see `H1_EML_ASSESSMENT.json` and canonical plan. No H2 or production promotion. The older installation observations below describe their recorded time. The isolated H1 ledger/cache prevents duplicate generation; two actual replay checks made zero sends. A discovered key-count persistence bug was repaired offline;80 request/count tests pass. Scheduler verification remains65tests. Pi/Z.ai is still the coding lane, Gemini the notes lane.

Latest CMM checkpoint (20 October, 09:20 UTC): the single guarded visual request returned503 without notes/usage; its full20,480-token/$0.039936 liability remains. Offline client diagnostics now omit arbitrary body/header echoes;89 request/count/diagnostic tests pass. `H1_CMM_RECOVERY_GRANT.json` permits at most one separately reserved recovery after exact preflight, counting all old liabilities within65,536tokens/$0.15. No additional notes call occurred during diagnostics. A second unsuccessful/unknown CMM result stops CMM generation under this grant. See canonical plan and runtime primary-review/handoff for exact next safe operation.

CMM recovery update (20 October,09:28UTC): one permitted recovery returned200/stop,5332input+5201output=10533tokens; actual cache replay made zero sends. Both originals reviewed:14PASS/9PARTIAL/5FAIL, overallPARTIAL; offline derivative repair next. Aggregate including original unknown liability41099tokens/$0.08792625. No further CMM notes call allocated. First503 raw receipt contains JSONarray/high-demand error; earlier nullJSON summary corrected without altering raw evidence.

Live quota resumption and repair (20 October, 12:47 UTC): the service waited from 09:29:54, made no model dispatch while waiting, and automatically resumed this saved Codex thread at 12:40:49 after fresh Codex recovery. Z.ai remained healthy without waiting for its later reset. Runtime evidence is `live-codex-quota-resumption-11ed.json`. The CMM offline derivative is reviewed with primary corrections; raw Gemini PARTIAL status and all liabilities remain. Schema/source-ID checks and eleven raw-artifact hashes pass. Next is original-question H1 preflight, not production promotion.

Quiz preflight (20 October,12:59UTC): exact two-page original-question prompt/manifest/baseline independently reviewed with primary corrections. One native count returned5939; reserve12288input/8192output/20480total, maxone attempt/$0.05. New isolated Quiz ledger has zero generation attempts. Aggregate including unknown liabilities and proposed reservation61579tokens/$0.12786225 stays within65536/$0.15. No notes generation occurred; next is one separately guarded request.

Quiz transport update (20 October,13:06UTC): exactly one request reached the180s read timeout with no notes/usage; full20,480-token/$0.039936 reservation remains ambiguous. Reopened guard denied another send without changing the ledger. Current total61,579tokens/$0.12786225 includes both unknown CMM and Quiz liabilities. Offline finite timeout recovery review is next; no further endpoint call or raised budget is active. See `H1_QUIZ_FAILURE_REVIEW.json`.

Quiz recovery review (20 October,13:17UTC):93 offline tests and exact dispatcher mocks verify separate(15,300)connect/read timeouts, retained unknown liabilities, restart denial, aggregate/chain caps, replay and deadline denial. Only one designated additional Quiz operation is granted under98304tokens/$0.20; zero live recovery attempts so far. The600s service backoff is not a quota reset. No endpoint called during review.

Quiz recovery update (20 October,13:28UTC): the single designated recovery succeeded200/stop,5939input+5824output=11763tokens ($0.02629425 paid shadow). Both original pages independently reviewed: overallPARTIAL, see `H1_QUIZ_ASSESSMENT.json`. Raw response and candidate preserved; actual guarded cache replay with HTTP forbidden made zero sends. All five ledgers total73342tokens/$0.1541565 including40960unknown original CMM/Quiz tokens, under98304/$0.20. This consumes the Quiz recovery allocation; next is a separate offline derivative, not another Quiz generation. Prepared receipt labels retain the policy-review operation71df; the actual dispatch envelope identifies operation0c46.

Quiz offline repair update (20 October,13:36UTC): saved Pi taskbd19efbc28bfeb65 returned done; actual artifact review found residual defects despite its completion claims. Primary corrections and both-page source review accepted a separate derivative for bounded research only. No notes call;15 pointers and11 preserved raw hashes checked. Next is consolidated H1 decision/H2 preflight. See `H1_QUIZ_REPAIR_REVIEW.json` and canonical plan; raw Gemini quality remainsPARTIAL.

H1 decision/H2 preparation update (20 October,13:44UTC): automatic teaching parity is not established across the three raw PARTIAL candidates; corrected derivatives are bounded research artifacts. Saved Pi task630747f364e3a542 returned done; primary pinned exact H2 CMM11/22 prompt/raw/full-image identity and actual client payload. Mocked actual guard/client proves one mock send and zero-additional-send replay; zero real endpoints. All14 protected prior hashes unchanged. Proposed max1 H2 reservation24576tokens/$0.03072 projects97918/$0.1848765 including all unknown liabilities, under unchanged98304/$0.20. Real native count, fit and durable aggregate dispatch enforcement remain next; no H2 runtime initialized. See `H1_DECISION.json` and `H2_CMM_PREFLIGHT_REVIEW.json`.

H2 count/dispatcher review (20Oct13:54UTC): native count200/7532,9415withmargin fits; zero assessment calls. Pi291e575ace4a16bf exceeded bounded task and its actual partial dispatcher failed primary review. Interrupted, saved stopaborted13:53:45; metadata may lag. Final code/tests preserved outside executable repo paths in runtime rejected-h2-worker-291e-490e/final-aborted. No test success or dispatcher readiness claimed; next repair from saved files, no recount/generation.

Latest quota policy (20Oct, user steering): weekly limits are informational only. The same existing widget is used, but weekly exhaustion, missing/malformed weekly data or weekly reset times no longer gate work. Required short and additional nonweekly windows, freshness,92%Codex/95%Z.ai cutoffs and reserved headroom remain. A registered Z.ai worker with healthy Z.ai usage may finish its already-authorized task while Codex waits; no new orchestration/inference is allocated by that exception. Z.ai exhaustion/unavailable data and manual pause/stop still interrupt the worker. Larger coherent tasks may be delegated before Codex's start ceiling; defaultone/maxtwo with independent scope and reservations. Review actual final evidence, not progress reasoning; never extend work merely to consume allowance. Latest verification:68 offline tests pass (60 core+2 integration+6 deferral), including weekly100%/missing/bad data, persisted-window migration, healthy worker during Codex wait, Z.ai cutoff and manual pause after Codex interruption. Skill validation, compilation and diff checks pass. Runtime evidence: usage-policy-20261020.json. Historical weekly-blocking test records below describe the old policy.

Fresh Pi registration (20Oct14:08UTC): Pi persists a fresh session after its first prompt. Delegate now validates an idle matching fresh session using actual foregroundargv/cwd/provider/model from native HERDR; existing saved sessions keep model-history validation. No invented sessionfile. Firstregistration failure delivered noprompt; one successful registeredtesttask followed.69 supervisor tests pass. Two H2workers remainactive/unreviewed, with nonoverlapping implementation/tests ownership; deferred finalreview14:13UTC avoids progress-reading turns. No count/generation or actualH2runtimeinitialization occurred. Runtime review: h2-native-bootstrap-review-7420.json.

H2 review/allocation update (20Oct14:18UTC): primary review rejected both first H2deliveries after10actualHTTPtesterrors and source inspection. Same two Pi sessions have independent targeted revisions165f090ad50166c8 and0a547c85e4b26115; no generation/runtime init/recount. Allocation now gates a new Z.ai worker only on freshZaiquota/reservations plus activeorchestratorownership/manualcontrols; an existing Codex reservation need not be duplicated. Native-adapter regression proves delegate atCodex90% withhealthyZai; full supervisor/core/integration/deferral suite70passes (62+2+6), no provider calls. New Codex inference retains its own ceiling and saved-thread wake logic.

H2 live assessment update (20Oct17:50UTC): exactly one guarded CMM request completed200/stop with9179tokens/$0.01182525 paid shadow. Raw/cache/intent/response preserved and actual zero-HTTP byte-identical replay verified. Primary review rejected the assessor's falsePASS:0/5 knownFAIL and0/9PARTIAL detected across both originals. Six-ledger aggregate82521/$0.16598175 including40960unknown tokens, below unchanged98304/$0.20. Next is offline assessment-method repair/preflight, not a repeated send or production acceptance. See `H2_CMM_ASSESSOR_REVIEW.json`. Both prior Pi revision tasks are reviewed and idle/done; no active worker task during this dispatch.


H2 contrast preflight (20Oct18:03UTC): Pi8500f647e6ace71d final independently reviewed; incomplete28-unit delivery rejected and primary corrected to49units covering198 candidate scalar/empty-container paths. Exact new prompt/full-image/payload identity pinned, all six ledgers/protected evidence unchanged, no endpoint/count/runtime initialization. Proposed15360/$0.023808 reservation only; count/fit pending. Next one distinct native count, then explicit-profile dispatcher reuse/actualHTTP mocks before separately reserved generation. See `H2_CMM_CONTRAST_REVIEW.json`.

H2 contrast count (20Oct18:06UTC): one non-generating existing-client call returned200/7758; ceil25percent1940 gives9698<=10240. Tightened still-unreserved input11264->10240, total14336/$0.02304, projection96857/$0.18902175 under unchanged98304/$0.20. Zero generation, contrast runtime absent, all prior evidence unchanged. Pi5ccca6646689b076/w6:pB separately registered for offline explicit-profile reuse and actualHTTPmocks in existingdispatcher/testfiles; code remains unreviewed and final review deferred.

H2 worker recovery (20Oct18:21UTC): stale provider records(age188s) triggered fail-closed WAITING_FOR_BOTH and Pi interruption18:16:06; fresh data18:17:36 automatically resumed the SAMEregistered5ccca6646689b076/w6:pB/savedPi path. Nativeworking/recent saved metadata confirm liveness, no final success yet. Parent preserved scope/ownership and protected ledger/raw/count hashes; contrast runtime absent, no endpoint calls. Review deferred18:26UTC, no code acceptance. Evidence h2-profile-stale-usage-recovery-dc30.json. Scheduled review deferrals also useWAITING_FOR_TASK_RETRY; its generic log reason is not evidence of an actual provider429.

H2 profile review (20Oct18:29UTC): Pi5ccca6646689b076 finalstop/nativeidle verified.21workerHTTPchecks passed; primary corrected schema/shadow/policy/missing-ledger gaps and the cross-profile replay fixture, final25HTTPchecks pass. Actual original cache replay with HTTPforbidden made0calls and preserved allprotectedhashes. No contrast runtime/count/generation; acceptedtransport only. Next max1 guardedcontrast call under14336/$0.02304 reservation and unchanged98304/$0.20 aggregate ceiling, reusing7758count. See `H2_CMM_PROFILES_REVIEW.json`.

H2 contrast outcome (21OctIST/20Oct18:33UTC): exactly1guarded200/stop,11423tokens/$0.01956225shadow, all49PASSbut primaryreview found0of5knownFAIL/0of9PARTIAL detected again. Actual replay0HTTP/allhashesunchanged. Sevenledgers93944/$0.185544 incl40960unknown; remaining4360tokens insufficient for another7758input/fullpageassessment. Boundedpilot closed without qualityapproval orcapincrease. Provisionaloffline constraints recorded inH0_H1_H2_DECISION.json; nextPhase0 read-onlyrepo/component reconciliation, no modelroute/livevaultchange. Noactiveworker assigned duringdispatch.

## Authority and scope

User request of 20 October 2026 authorizes a deterministic background supervisor, bounded HERDR/Z.ai implementation work, reviewable local commits on `v2`, and continuation of the canonical plan. A later reply explicitly authorizes named-session/pane HERDR control from outside a managed pane. This overrides the context restriction in the installed `herdr --skill` (the complete version read is saved at `~/.local/state/secondbrain-development/HERDR_SKILL.md`). The focused pane is never an implicit target.

The latest quota policy is **92% Codex / 95% Z.ai**, with operation reservations and reporting-delay headroom. The user's later cloud authorization permits reasonable bounded H1/H2 ingestion decisions, aiming at or below V1 usage. It does not authorize live-vault writes/promotion, legacy backfill, a merge or push, evidence deletion, changes to the frozen legacy checkout, or unapproved dependency/model/runtime installation. V1 token/spend totals are unknown; three historical escalation requests for the six-page sample do not establish token parity.

## Installed inputs and interfaces

- HERDR 0.9.1: named session `default`; existing worker `w6:p1`, Pi session `01a154d6-e017-7652-a02a-b0965506a630`; primary Codex frontend `w6:p9`, thread `01a15627-5077-76e3-9c53-311e2dc27374`. These are initial discovered identities, not permission to control a replacement occupant. The Codex identity was missing from HERDR metadata; after matching the actual rollout UUID and frontend, it was explicitly reported through the documented `pane report-agent-session` command for durable restoration.
- Codex CLI 0.163.0 supports `exec resume <UUID>` and `resume <UUID>`. Never use `--last`. The existing frontend and this orchestrator are the same conversation, not two independent controllers. [Official noninteractive documentation](https://learn.chatgpt.com/docs/non-interactive-mode) describes saved-session continuation; installed CLI help is the authority for local flags.
- Pi defaults to provider `zai`, model `glm-5.3-flash`; `pi auth check --provider zai --model glm-5.3-flash --json --no-refresh` reported `ready`, API-key authentication. HERDR Pi v9/Codex v8 integrations are installed/current. The Pi-resolved credential was compared in memory with the widget collector credential: they match (no credential printed). The repo pipeline currently has no configured Z.ai key. Authentication readiness is not a billing guarantee for Python ingestion. [Z.ai supported-tool documentation](https://docs.z.ai/devpack/tool/others) lists Pi and distinguishes the Coding Plan endpoint from the general API; do not assume the existing general-API client draws from the coding subscription.
- Existing widget: `~/.config/omarchy/plugins/iaikansh.agents/{Main,Panel}.qml`. It reads `~/.local/state/omarchy/agents/usage/{codex,zai}.json`. Collectors are `~/omarchy/bin/omarchy-agent-usage-{codex,zai}`; updater is `omarchy-agent-usage-update --limits-only codex zai`. No second tracker or UI scraping.
- Codex collector uses installed app-server `account/rateLimits/read`; Z.ai collector uses its existing account-monitor quota GET. Both fetch fresh limits on each limits-only invocation; cached local token/history statistics are separate and cannot authorize inference. `updatedAt` timestamps the collection, `percent` is a consumed **fraction** (0.69 means 69%), and `resetsAt` is an absolute UTC ISO timestamp. Codex currently has a 5h and weekly window; Z.ai currently has a 5h session and weekly window. Weekly windows are informational only under the latest user policy; short and other account/spend windows constrain operation. Do not infer a common reset period.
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

The user hard ceilings are 92% Codex / 95% Z.ai. Weekly observations do not gate allocation, pause, recovery, reset scheduling or missing-window checks; short and other nonweekly windows still do. Initial operation reservation is five percentage points per provider, with two points for reporting lag: new operations require every window at or below **85% Codex / 88% Z.ai**. Recovery hysteresis is 82% / 85% for the provider that actually constrained allocation; healthy providers need no additional reset. Reservations remain held until a fresh post-completion observation and settling interval. These percentage reservations are conservative operational estimates, not a provider-guaranteed conversion from tokens to credits. Other unowned account consumers and provider reporting delays can affect the observed total; the supervisor controls only its registered work.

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
| Weekly exhausted after short reset | Latest policy: informational only; `test_weekly_does_not_block_dispatch_after_short_reset` proves dispatch continues |
| Stale/unavailable usage | Schema tests and `test_stale_usage_interrupts_owned_operation_once` |
| Monitor crash while paused | Actual installed systemd unit SIGKILL/restart, durable operation/PAUSED flag retained |
| Worker/process crash | Native fixtures restore exact Codex UUID and saved Pi path, then continue only missing work |
| Encounter successful operation again | Idempotent receipt/replay checks and process SIGKILL/restart: no duplicate submission |
| Approval gate | Sticky blocked receipt; explicit approval creates a new operation without replaying the blocked receipt |
| Manual pause/stop | Core and subprocess tests, including a worker inherited by a pending operation |
| Genuine fresh quota recovery | Actual daemon process receives fresh low fake measurements and automatically dispatches through the fake transport; no LLM performs wake-up logic |

The fixtures prove deterministic behavior without spending subscription allowance. Native tests prove installed HERDR command/schema compatibility, shell-only server restoration and systemd restart/locking. A physical reboot, forced real-provider exhaustion and a real Codex/Pi process crash were deliberately not performed; exact saved-agent restart is covered by native-command fixtures rather than a disruptive live-agent crash. Percentage reservations cannot guarantee a particular provider debit for an unusually large turn. Keep milestones short and inspect reporting behavior; unrelated account consumers remain outside this service's ownership.

At installation completion, the existing Pi conversation is idle and the controlled Codex frontend is finishing the setup review. Automatic dispatch waits for that frontend's idle boundary; the durable next operation is H0's six tuning pages, with no new pipeline inference. Subsequent status and outcomes are recorded in runtime `state.json`, receipts and `log.jsonl`.


Worker-recovery correction (21 October, operation d3c0): registered Z.ai restore/resume now uses its own verified headroom even when Codex cannot start another operation. Z.ai-induced pauses retain recovery hysteresis and per-worker aggregate reservations. Collector cadence remains about120s while unfinished registered workers need supervision during quota/task waits; manual pause, approval and no-worker waits retain the900s cadence. Actual fake-clock tests include a45s collector duration, usage age below180s, bounded failure backoff, and real tick stale interruption/exactly-once recovery without another Codex prompt. Maintained suite82passes;8 existing changed-file Pyright diagnostics remain unchanged. Worker report test counts were independently corrected; absence of its claimed cadence tests was repaired by primary review. Deployment is separately evidenced by private `supervisor-deploy-d3c0.json` after checkpoint/idle; absent a successful record, reload is pending. No physical reboot or forced real quota exhaustion was performed.


Actual quota continuation (21 October, op-f231): deterministic service held the queued review while Codex was87percent, with Z.ai56percent. Both assigned Pi tasks finished during the Codex wait (03:04 and03:11UTC). Fresh widget readings showed Codex0percent and Z.ai still56percent; exact pending operation dispatched03:42:17UTC without another provider reset or an LLM wake-up decision. No forced allowance exhaustion or service restart. Private evidence: quota-recovery-f231.json.


Review-lease correction (21 October, operation8566): HERDR can return a synthetic `unreported-` prompt ID while its idle flag remains stale during an active Codex review. Such dispatched operations now retain their full600-second checkpoint lease before idle recovery, instead of30seconds. A valid receipt is accepted immediately; manual/quota/stale/approval gates and normal reported-ID recovery remain unchanged. Six new offline lease/restart/deadline/receipt/manual/cutoff checks plus the maintained suites pass144tests. New test Pyright is clean; two pre-existing controller weekly-display diagnostics remain unchanged. Owned monitor main-only restart loaded the fix while preserving worker/state; unitRestartSec30s and new PID841731 verified. Actual current operation retained attempt1 beyond the former early-retry boundary. See private controller-lease-acceptance.json/deploy/full-final logs.
