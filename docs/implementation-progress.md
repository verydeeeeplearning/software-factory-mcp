# Implementation progress

Date: 2026-10-02. Goal remains active: implement the full approved plan. This file records evidence, not completion claims.

## User steering

- Develop before connecting the Mac mini; final Mac connection and acceptance happen last.
- Use the currently installed local Hermes Agent for tests.
- Continue independent implementation while final environment integration remains pending.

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
- Package wheel builds successfully and contains all three migrations. The latest complete test run has 28 passing tests, including concurrent schema initialization, Windows Job Object cleanup, publication/approval boundaries, checkpoint recovery, and encrypted restoration of unpushed commits. Schema version 3 has explicit migrations and pre-upgrade snapshots.

## Current live acceptance

Synthetic projects `demo` and `demo-claude` are registered only for development fixtures. Existing coding failures are retained, including read-only/outside-project denial and an invalid dotted permission override. The adapter now uses a complete TOML table, explicit workspace roots, and trust only for the controller-created checkout. Codex rollout metadata confirms workspace-write policy and explicit write entries for the task worktree. A non-inference scoped sandbox command successfully wrote and removed a sentinel file. Nevertheless, actual model patch calls rejected correct absolute/relative paths, including in a separate plain repository. The cause is not proven, and successful coding is NOT verified. Claude's real inference returned a weekly-limit error; no limit bypass or billing change was attempted. Do not reset exhausted attempts.

Live local Hermes evidence: doctor returned the real engine owner's random ID; plan enqueue returned a durable job ID; a plan with scoped context reached SUCCEEDED; start and resume returned QUEUED; code-edit denial correctly reached BLOCKED. None of these is evidence of a completed code edit or Draft PR.

The latest live Hermes smokes discovered seven tools and called doctor/status. Returned engine identities matched separate IPC queries; evidence is saved locally in `.factory/hermes-shared-records-smoke.json` and `.factory/hermes-restart-pause-smoke.json`. The second smoke observed a new engine owner and `dispatch_paused=true` after an actual service restart. Dispatch was then unpaused. Current engine session: 25082, running the current source, with no active job at the checkpoint. Revalidate the handle before reuse. The registered MCP executable points to `.venv/Scripts/factory-mcp.exe`, with config `.factory/settings.yaml`. Every pre-existing Hermes setting was compared with its original backup and remains unchanged. Runtime profile overrides remain the explicit HERMES_HOME and HERMES_RUNTIME_DIR shown in README.

## Remaining implementation

- Finish local live coding acceptance, surviving-process reconciliation, complete restart/quota scenarios, and operational acceptance of emergency pause/retry behavior.
- Run actual GitHub App approval, scanner, branch push, Draft PR, and CI acceptance after the testing repository is supplied. Pipeline source wiring and deterministic checks exist; live acceptance does not.
- Finish install/upgrade/uninstall and macOS/container files and enforcement.
- Implement M3 identity/Council/conflicts/parallel workers and cross-model review.
- Implement M4 release approval gates, digest/expiry enforcement, rollback/observation.
- Implement M5 incident ingest/reproduction/regression-first PR.
- Implement M6 feedback/holdout/canary/rollback and ROI evidence.
- Run complete scenario coverage and final actual Mac, GitHub App, repository, deployment, and credential-boundary acceptance.

No goal completion, production release, existing repository push, account purchase, or customer-data connection has been claimed or performed.
