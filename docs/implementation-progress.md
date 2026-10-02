# Implementation progress

Date: 2026-10-03 (Asia/Seoul). Work continues at the user's request. The full approved plan remains the objective. This file records evidence, not completion claims.

## User steering

- Develop before connecting the Mac mini; final Mac connection and acceptance happen last.
- Use the currently installed local Hermes Agent for tests.
- Continue independent implementation while final environment integration remains pending.
- Latest instruction: continue implementation from the saved checkpoint.

## Resumed progress

- Implemented hourly encrypted snapshots in a background task, with a persisted schedule/health record and seven-day retention of recorded, unchanged archives. The scheduler requires a separately registered existing key; failed backups do not prune prior sets.
- Restore now persistently pauses dispatch and records conservative snapshot/loss timestamps plus incomplete Runs. Uncheckpointed edits and supervisor receipts remain explicitly excluded; cross-host reconciliation and actual off-host RPO/RTO acceptance remain pending.
- Complete suite: 46 tests, 45 passed and 1 Unix-only skip; current wheel build passed. The native restart fixture now also runs scheduled backup and verifies its archive checksum.
- Backed up the actual local state and restored it to a separate empty directory: all Job/Plan/Task/operation/artifact counts matched and restored dispatch stayed paused. Seven actual artifacts were included; there are no successful live coding checkpoints to bundle. Deterministic fixtures verify an unpushed commit separately. Evidence: `.factory/backup-local-acceptance.json`.
- Registered backup paths in local development engine settings after preserving their original bytes and making the backup. Existing Hermes called doctor/status; engine identity, BACKED_UP status, one-hour interval and seven-day retention matched independent IPC. Existing Hermes settings still match their original backup after excluding our managed MCP entry. Evidence: `.factory/hermes-backup-smoke.json`.
- Current development engine session: 58414, native PID 29628. Prior session 47801/PID 9924 stopped through IPC and exited with code 0 before restart. Revalidate handles before reuse.
- Next: remaining service/upgrade acceptance, notification delivery, M3–M6 source implementation and live coding/remote acceptance. Mac connection stays last.

- Added final verification of every approved acceptance/task command at the final checkpoint SHA, before local success or PR publication. Passing final evidence is durable and reused after publication retries.
- Verification and publication scanning reject a changed HEAD or tracked checkout. Final evidence includes all task evidence, acceptance criteria and exact-SHA test results; PR descriptions now include objective, changed paths, validation and known limits.
- Reconnection after a Task checkpoint resumes remaining tasks rather than entering publication early. Added actual-command regressions for a later Task breaking an earlier criterion and a test rewriting the committed file.
- Latest complete suite for this checkpoint: 43 tests, 42 passed and 1 Unix-only skip. Native restart tests still reuse the original coding/verifier Run and execute the distinct final verification stage.

- Added durable push/PR intents using the existing operation ledger. Authenticated branch/PR observations are retained even after cancellation or lease change, without rewriting a terminal Job.
- A lost push response is checked against the remote SHA; a matching branch is reused and a changed branch is rejected. Pending PR results are reconciled read-only, including for cancelled Jobs. No retry or cancellation deletes branches/PRs.
- PR creation rechecks cancellation/authorization after remote reads and token refresh, immediately before POST. Changed project validation policy cannot silently redefine an older Job's CI requirements.
- Publication scanning now uses the durable stage supervisor under the finalization Run. Restart can reuse a completed scan and reconstruct remote results through the ledger.
- Latest complete suite: 40 tests, 39 passed and 1 Unix-only test skipped on Windows. New response-loss/cancellation cases use mock remote state; live GitHub acceptance remains pending.
- Latest wheel build passed. Existing local Hermes called doctor/status through `.factory/client.yaml`; returned owner/native PID/job status matched IPC. Evidence: `.factory/hermes-publication-ledger-smoke.json`.
- Current development engine session: 47801, native PID 9924. Prior session 50335 and PID 17520 were confirmed unavailable before starting this engine. Revalidate handles before reuse.

- Added a separate controller supervisor for coding and verification stages. Its bounded result, cancellation marker, request digest, and OS process birth identity survive engine death.
- Engine restart reconnects validated receipts using the same Run and attempt, increases the lease generation, and fences the old owner. Incomplete receipts or unconfirmed cleanup block resume/dispatch rather than starting another worker.
- Real Windows process tests killed the native observer/engine PID, verified the supervisor survived, and completed the same Run. A pipeline fixture reused its test-only worker result and actual verification result; coding/verification counters remained one. This is not proof of real model coding success.
- Added a supervisor-owned Windows Job Object before child creation, trusted bootstrap working directory, cancellation-before-new-work guards, and Unix process-group cleanup. Darwin birth-time code follows the public OS structure but remains untested on the actual Mac.
- Supervisor checkpoint suite: 38 tests, 37 passed and 1 Unix-only test skipped on Windows. Wheel build passed and contains the supervisor and all three migrations.
- Actual existing Hermes called doctor through `.factory/client.yaml`; returned owner and native PID matched independent IPC. Evidence: `.factory/hermes-supervisor-smoke.json`.
- The supervisor smoke used engine session 50335 / PID 17520; that process is no longer current.
- The preceding checkpoint left backup/retention and service lifecycle acceptance for follow-up; backup scheduling/retention is now implemented as recorded above.

## Earlier paused checkpoint

- Saved connection-only MCP client settings and CLI registration/removal, preserving existing Hermes settings and evidence. Existing Hermes now uses `.factory/client.yaml`; it successfully discovered seven tools after the change.
- Unix IPC uses OS peer identity without giving the client an engine-state key. Only the engine's OS identity may invoke operator controls. Windows remains authenticated Named Pipe development mode.
- Added a generated non-root macOS launchd definition at `deploy/macos/com.software-factory.engine.plist`. It was parsed/checked on Windows, not installed or activated on a Mac.
- Added cooperative Unix shutdown and cancellation-before-launch guards, plus bounded SQLite WAL startup contention handling.
- Latest complete suite: 35 tests, 34 passed and 1 Unix-only shutdown test skipped on Windows. The latest source has not received a new wheel build after these edits.
- The local test engine in session 25082 was stopped through IPC and its process exited with code 0. No live engine or coding worker from that session remains.
- Resume from installation/service acceptance and surviving-process reconciliation. Actual coding, GitHub, macOS/container isolation, M3–M6 and full acceptance still remain as listed below. Do not reset exhausted runs or represent this checkpoint as a completed product.

## Verified progress

- Created Python package, locked dependencies, local Git repository, three entrypoints, and a read-only CI workflow.
- Implemented validated contracts, project policy, SQLite state, persistent job enqueue, idempotency, immutable plans, task checkpoints, CAS, fencing, events, and evidence.
- Implemented authenticated Named Pipe development transport and Unix transport/peer checks; Unix/macOS acceptance remains pending.
- Implemented Codex execution, context snapshots, scoped permission profiles, private Git workspaces, independent test execution, cancellation/timeout, and redaction.
- Restored Hermes's recorded runtime through its package manager using a supported short runtime path, without updating its checkout or replacing the profile.
- Registered `software_factory` in the existing profile. The original settings were backed up and semantic equality of every pre-existing value was checked.
- Actual `hermes mcp test software_factory` discovered all seven tools.
- Actual Hermes via `openai-codex` invoked `factory_doctor` and returned the exact engine owner's random ID and version. This independently proves a real tool call rather than a fabricated response.
- Actual Hermes enqueued real Codex planning jobs. The latest plan used verified scoped repository context and passed the plan schema.
- Connected GitHub plan Issues, authenticated single-operator approval observations, a controller-owned publication clone, registered scanner, branch push, Draft PR reconciliation, and exact-SHA CI observation to the engine. Remote acceptance is deterministic/mocked, not a live repository claim.
- Approval comments are bound to numeric actor IDs, the exact shared plan body and digest, unedited timestamps, and expiry. Cached observations permit fast enqueue; execution and publication recheck current approval.
- Added durable emergency pause, per-stage bounded retries, atomic verified checkpoints, and recovery without repeating successful coding tasks.
- Protected registered read-only verification files and enforced execution of all acceptance-criterion commands. Credential-bearing plans are quarantined before saving or sharing.
- Added the official Claude adapter using its existing subscription authentication. The live account is authenticated but inference is paused by its weekly limit.
- Implemented streaming authenticated encryption, consistent DB snapshots, commit bundles, checksummed artifacts, and guarded restore.
- Current wheel build succeeded and contains the supervisor and all three migrations. The current suite has 45 passing tests and one Unix-only skip. Schema version 3 has explicit migrations and pre-upgrade snapshots; external intents and backup runtime records reuse existing tables.

## Current live acceptance

Synthetic projects `demo` and `demo-claude` are registered only for development fixtures. Existing coding failures are retained, including read-only/outside-project denial and an invalid dotted permission override. The adapter now uses a complete TOML table, explicit workspace roots, and trust only for the controller-created checkout. Codex rollout metadata confirms workspace-write policy and explicit write entries for the task worktree. A non-inference scoped sandbox command successfully wrote and removed a sentinel file. Nevertheless, actual model patch calls rejected correct absolute/relative paths, including in a separate plain repository. The cause is not proven, and successful coding is NOT verified. Claude's real inference returned a weekly-limit error; no limit bypass or billing change was attempted. Do not reset exhausted attempts.

Live local Hermes evidence: doctor returned the real engine owner's random ID; plan enqueue returned a durable job ID; a plan with scoped context reached SUCCEEDED; start and resume returned QUEUED; code-edit denial correctly reached BLOCKED. None of these is evidence of a completed code edit or Draft PR.

Earlier live Hermes smokes called doctor/status and returned engine identities matching separate IPC queries; evidence remains in `.factory/hermes-shared-records-smoke.json` and `.factory/hermes-restart-pause-smoke.json`. The registered MCP executable points to `.venv/Scripts/factory-mcp.exe`, now with connection-only config `.factory/client.yaml`. Every pre-existing Hermes setting was compared with its original backup and remains unchanged. Engine session 25082 is stopped (exit code 0). Runtime profile overrides remain the explicit HERMES_HOME and HERMES_RUNTIME_DIR shown in README.

## Remaining implementation

- Finish local live coding acceptance, remaining publication/process crash windows, complete restart/quota scenarios, and actual macOS/container acceptance of supervisor/identity/cleanup behavior.
- Run actual GitHub App approval, scanner, branch push, Draft PR, and CI acceptance after the testing repository is supplied. Pipeline source wiring and deterministic checks exist; live acceptance does not.
- Finish install/upgrade/uninstall and macOS/container files and enforcement.
- Implement M3 identity/Council/conflicts/parallel workers and cross-model review.
- Implement M4 release approval gates, digest/expiry enforcement, rollback/observation.
- Implement M5 incident ingest/reproduction/regression-first PR.
- Implement M6 feedback/holdout/canary/rollback and ROI evidence.
- Run complete scenario coverage and final actual Mac, GitHub App, repository, deployment, and credential-boundary acceptance.

No goal completion, production release, existing repository push, account purchase, or customer-data connection has been claimed or performed.
