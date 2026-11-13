# Second Brain Pipeline V2 — Continuity Kit

Created 20 October 2026 for starting a fresh ChatGPT conversation and fresh Pi/HERDR coding agent. It is a static snapshot, not an automated synchronization channel.

1. **UPGRADE_PLAN.md** — living v0.2.3 authoritative future plan (requirements, status dashboard, gates, change log). Keep this as one living file.
2. **HANDOFF_STATE.md** — raw last-agent handoff. Git/repo state is reported and requires local verification.
3. **NEW_CHAT_START_HERE.md** — paste the supplied starter paragraph into a new ChatGPT chat and attach files.
4. **NEW_AGENT_TASK.md** — paste into a new Pi/HERDR instance after ensuring the old one stopped; it starts read-only and completes the outstanding source-fidelity audit without inference.
5. **BENCHMARK_REPORT_LATEST.md** — last user-shared benchmark report: only two original pages checked post-hoc; source-identity warning.
6. **LOCAL_VLM_DETAILED_REPORT.md** — earlier original six-page two-model benchmark, additional measured technical detail.
7. **ARCHITECTURE_LEGACY_COPY.md** — historical legacy-pipeline reference; confirm against current checkout.

Do NOT confuse V2 prototype with completed production migration. The next model-selection gate is H0 source-content verification, not JSON acceptance alone. H1/H2 cloud experiments require user approval.

### Start a new chat
- Use **New chat**.
- Upload `NEW_CHAT_START_HERE.md`, `UPGRADE_PLAN.md`, `HANDOFF_STATE.md`, and `BENCHMARK_REPORT_LATEST.md` from this kit, or upload the zip with these files if supported by the client.
- Paste the starter text in NEW_CHAT_START_HERE.md (section "First user message to paste").
- In a fresh Pi/HERDR agent, provide NEW_AGENT_TASK.md plus access to the actual repo, and verify the old agent process is stopped so they do not edit concurrently.
