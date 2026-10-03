# First-release acceptance record (S01–S20)

Date: 2026-10-03. Environment: Windows 11 development host, Python 3.12.10, package 0.1.0 (schema 8), Hermes v0.21.5 custom profile, Codex CLI 0.157.1, Claude Code 2.1.278. The target Mac mini, GitHub App and test repository have not been connected yet; that acceptance runs last, as the operator directed.

Status meanings: `PASS (dev)` means the behaviour passed on this Windows development host with real processes, real Git and the local Hermes, but has not been accepted on the target Mac. `PASS (tests)` means deterministic tests with explicit test doubles for remote services or models. `BLOCKED` names the missing condition. No scenario is claimed as accepted for production.

| ID | Scenario | Status | Evidence |
|---|---|---|---|
| S01 | Install into an existing profile, discover seven tools, doctor | PASS (dev) | `hermes mcp test` discovered 7 tools; Hermes doctor/status matched independent IPC (`.factory/hermes-m3m6-smoke.json`); profile edits preserve other values and comments (`test_install`). Mac launchd install pending. |
| S02 | Subscription-only route, credential-free preflight | PARTIAL | Claude reports `authMethod=claude.ai`; worker environments refuse API-key variables (`FORBIDDEN_ROUTE`). Hermes provider route was recorded earlier; Mac route pending. |
| S03 | Durable commit before response; p95 enqueue | PARTIAL | Concurrent enqueue/idempotency tests. The 5-second p95 has not been measured on the target. |
| S04 | Small bug → plan → fix → Draft PR → CI green | PARTIAL | Real Claude edit with controller commit, scope check, secret scan and independent test passed on a synthetic repository (`.factory/live-coding-claude.json`). Codex edits are rejected by its patch policy (`.factory/live-coding-diagnosis.json`). Draft PR and CI are BLOCKED until the test repository and GitHub App exist. |
| S05 | Hermes/adapter exit while running | PASS (dev) | Native engine/observer kill tests reconnect the same Run. |
| S06 | Duplicate starts and PRs | PASS (tests) | Idempotency, one-Job-per-plan and PR marker tests. |
| S07 | Lost PR creation response | PASS (tests) | Lost push/PR responses reconciled without reposting; live GitHub BLOCKED. |
| S08 | Cancel in every state | PASS (dev) | Cancel-before-launch, cleanup confirmation and pause tests. Container/port cleanup on the Mac pending. |
| S09 | Engine crash windows | PARTIAL | Supervisor reconnection, checkpoint resume and publication-ledger tests; the full crash-point matrix on the Mac is pending. |
| S10 | Stale lease result | PASS (tests) | Expired lease cannot publish; generation fencing. |
| S11 | Snapshot during writes, restore to empty location | PASS (dev) | Encrypted backup/restore of the real local state; real upgrade 3→8 with a pre-upgrade archive restored to identical counts (`.factory/upgrade-local-acceptance.json`). Off-host RPO/RTO pending. |
| S12 | Worker access to forbidden resources | BLOCKED | Requires the Mac dedicated account/container; Windows native mode is development-only and reports `platform_isolation_verified=false`. |
| S13 | Hermes bypassing the engine | BLOCKED | Requires separate OS users on the Mac; Unix peer-UID checks are unit-tested only. |
| S14 | Forged input, approvals, paths | PASS (tests) | Schema, approval-binding, Council, artifact-path and identity-mapping tests. |
| S15 | Quota, auth, timeout, no progress, retry exhaustion | PASS (tests) | Classification without failover or attempt reset, timeout/output-flood, retry-exhaustion tests. |
| S16 | Fake success, forbidden path, history secret, other-SHA CI | PASS (tests) | Evidence, scanner, exact-SHA CI tests. |
| S17 | Registered recipients, delivery failure, fallback | PASS (tests) | Delivery through a recorded `hermes send` stand-in; a real message is not sent until the operator approves a target. |
| S18 | Reinstall, conflicts, failed upgrade, uninstall | PASS (dev) | Lifecycle tests including migration rollback; real local upgrade. Mac launchd pending. |
| S19 | Token expiry and GitHub errors | PASS (tests) | Mocked HTTP 401 refresh, 403/429 classification; live GitHub BLOCKED. |
| S20 | Unbounded output, partial JSON | PASS (tests) | Real process output-flood and timeout tests. |

## ACP gateway integration (A01–A08)

Scope: [the ACP integration ADR](../decisions/acp-integration.md) and [runbook](acp-integration.md). The ACP-side registration (T-013) is a draft awaiting approval in the ACP repository, so gateway, ToolGate and Discord scenarios cannot run yet. The chat interface is Discord for several users ([council decision](../acp/council/2026-10-03_discord-multiuser/decision-packet.json)); stage 1 exposes only the three read tools.

| ID | Scenario | Status | Evidence |
|---|---|---|---|
| A01 | Bridge refuses requests without, or with a wrong, origin token | PASS (dev) | `scripts/accept_acp_bridge.py` against a real development engine: missing and wrong token both 401 (`.factory/acp-bridge-acceptance.json`); token absent from evidence and logs (`test_bridge`). |
| A02 | Authenticated HTTP client discovers exactly the seven tools; doctor reaches the engine | PASS (dev) | Same evidence: seven tools, `doctor_status=DEVELOPMENT`. Tool definitions equal the stdio server's (`test_bridge`). |
| A03 | Unexpected Host header, wildcard bind, unsafe token file, slow engine | PASS (tests) | Host 421, wildcard spellings refused by resolution, BOM/whitespace/encoding rules, timed-out queued calls cancelled (`test_bridge`). |
| A04 | Add a repository without restarting the engine | PASS (dev) | `opsctl register` then `opsctl reload` on a running development engine added `second-app`; invalid files and removal of projects with open Jobs refused (`test_projects_reload`). |
| A05 | Bridge launchd install, idempotent rerun, changed-file preservation, uninstall without a Hermes profile | PASS (tests) | `test_install` `BridgeInstallTests`; launchd paths are POSIX-only, so the real install runs on the Mac. |
| A06 | ACP gateway reaches the bridge from the Colima VM; ToolGate records each call | BLOCKED | Needs T-013 in ACP and the measured VM-to-host address on the Mac mini. |
| A07 | Discord DM from a linked person reaches only the read tools; unlinked users get only a linking prompt; `factory_plan` is refused by both ToolGate and the engine (`operate_principals` excludes `acp-gateway`) | BLOCKED | Needs T-013 (Discord connector, account linking) in ACP and ADR-0016. |
| A08 | `factory_start` answers within 5 seconds through the gateway | BLOCKED | Measured on the Mac after A06. Locally, plan and start enqueue and return immediately. |

## Gates

G0 (accounts and compatibility) is partial: the Hermes and Claude routes work locally, while the Codex patch policy is unresolved. G1 (isolation) and G2 (project permissions) are BLOCKED until the Mac, GitHub App and test repository are connected. G3 cannot pass before S04, S12 and S13 pass on the target. G4 (production) stays closed: every Release environment ships disabled until the evidence in the [release-gate ADR](../decisions/release-gate.md) exists.

## Running the remaining acceptance on the Mac

1. Install with `opsctl install` as described in [install, upgrade and uninstall](install-upgrade-uninstall.md), using a dedicated non-root engine user and a separate Hermes user.
2. Repeat `scripts/accept_upgrade.py` and `scripts/accept_live_coding.py` on the Mac, then run S12/S13 by attempting the forbidden reads and writes from the worker and Hermes accounts.
3. Create the GitHub App and register the test repository [factory-sandbox](https://github.com/verydeeeeplearning/factory-sandbox) as described in [GitHub App and test repository](github-app-setup.md), then run S04, S07 and S19 against the real remote and record PR and check-run URLs here.
