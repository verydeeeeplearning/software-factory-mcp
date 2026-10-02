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
- Implemented controller-only GitHub App client and mock-transport tests for response loss reconciliation and result-SHA-bound CI.
- Implemented streaming authenticated encryption, consistent DB snapshots, commit bundles, checksummed artifacts, and guarded restore.
- Package wheel build includes its SQL migration. The latest complete test run has 17 passing tests, including Windows Job Object cleanup of surviving children and encrypted restoration of unpushed commits.

## Current live acceptance

Synthetic project `demo` is registered only for the development fixture. Existing coding failures are retained, including read-only/outside-project denial and an invalid dotted permission override. The adapter now uses a complete TOML table and explicit workspace roots, verified through the installed CLI's non-inference debug command. Codex rollout metadata confirms workspace-write policy and explicit write entries for the task worktree, yet the patch tool still rejects both correct absolute and relative paths as outside the project. The coding path is NOT verified. The current next change explicitly trusts only the controller-created per-run checkout; test it through a new immutable plan rather than resetting attempts on the two existing exhausted jobs.

Live local Hermes evidence: doctor returned the real engine owner's random ID; plan enqueue returned a durable job ID; a plan with scoped context reached SUCCEEDED; start and resume returned QUEUED; code-edit denial correctly reached BLOCKED. None of these is evidence of a completed code edit or Draft PR.

The latest engine is running as a plain Python module in exec session 36204, with no active worker as of this record. Revalidate this handle/process and database before continuing. Stop it before rebuilding executable entrypoints on Windows. The registered MCP executable points to `.venv/Scripts/factory-mcp.exe`, with config `.factory/settings.yaml`. Runtime profile overrides for local Hermes remain the explicit HERMES_HOME and HERMES_RUNTIME_DIR shown in README.

## Remaining implementation

- Finish local live coding acceptance, process-tree cleanup, complete restart/retry/quota checks, and durable emergency stop.
- Wire plan approval/shared records, trusted publication clone, registered secret scanner, branch push, Draft PR, and CI polling into the job pipeline.
- Finish install/upgrade/uninstall and macOS/container files and enforcement.
- Implement M3 identity/Council/conflicts/parallel workers and cross-model review.
- Implement M4 release approval gates, digest/expiry enforcement, rollback/observation.
- Implement M5 incident ingest/reproduction/regression-first PR.
- Implement M6 feedback/holdout/canary/rollback and ROI evidence.
- Run complete scenario coverage and final actual Mac, GitHub App, repository, deployment, and credential-boundary acceptance.

No goal completion, production release, existing repository push, account purchase, or customer-data connection has been claimed or performed.
