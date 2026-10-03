# ADR: Release gate enforced by the controller

Status: Accepted for implementation; production remains disabled until the acceptance listed below passes.
Date: 2026-10-03

## Context

Development Jobs end at a verified Draft PR. A Release deploys an exact, already published result to a registered environment. The design requires that production deployment needs two distinct people in two distinct roles, bound to the exact commit, artifact and workflow, and that approvals expire.

GitHub Environment required reviewers do not provide this on their own. A single listed reviewer satisfies the rule, the rule cannot require two different roles, and on private repositories the feature depends on the GitHub plan. The design therefore does not treat a plan upgrade or an Environment setting as proof of a two-role gate. The exact plan of the target organization has not been verified in this environment.

## Decision

1. The engine enforces the gate. A Release record binds `project_id`, environment, `result_sha`, `artifact_digest`, the registered workflow path and ref, and the environment policy version into one `release_digest`. A different SHA, artifact or workflow produces a different digest and needs new approvals.
2. Approvals are `/factory-approve <release_digest>` and `/factory-reject <release_digest>` comments on the release Issue by human GitHub accounts. Numeric actor IDs map to principals and roles only through operator settings. Unedited comments count; each decision expires after the registered TTL. The Council matching fills each role slot with a different person, so one person with two roles or two accounts still counts once. Any current rejection blocks the Release.
3. Production policy must contain at least two slots with at least two different roles. Configuration that weakens this is refused at load time.
4. The engine never deploys directly. After a fresh approval check, it records a durable deployment intent and dispatches one registered `workflow_dispatch` workflow on its protected ref, passing the Release ID, SHA, artifact digest and Release digest. The workflow must authenticate to the cloud through OIDC/Workload Identity Federation whose subject is restricted to that workflow, ref and environment, and it must verify the artifact digest before deploying.
5. The engine accepts only a completed run of that workflow file on that ref whose title contains the Release ID. It rejects deployments in the environment that it did not request (a different SHA or a missing Release digest) as `BYPASS_DETECTED`.
6. After deployment the engine runs the registered read-only health command for the observation window. On failure it requests one limited rollback to the previous successful Release of the same environment, whose digest was already approved. Rollback never targets an unreleased commit and never repeats.
7. Production is enabled only by setting `enabled: true` on that environment after the acceptance evidence exists. Until then requests fail with `ENVIRONMENT_DISABLED`, and `factory_doctor` reports `production_deployment_enabled: false`.

## GitHub App permissions

Release operations use a separate token request with Issues write, Actions write (only for `workflow_dispatch`), Deployments read, Checks read and Contents read. The App receives no Workflows (file) write, Administration or production secret access and is not a branch-protection bypass actor. Cloud credentials live only in the protected workflow's federation trust, never in the engine.

## Acceptance required before enabling production

All of the following must be demonstrated on the real repository and recorded as evidence. Until then this ADR's production gate is `BLOCKED`, not passed.

- One approver only, the same person in two roles, an expired approval, a different SHA, a different artifact digest and an edited approval comment are each refused.
- A manual deployment or a run from another workflow or ref is detected as a bypass.
- The federation trust rejects tokens from other workflows, refs and pull-request events.
- The health failure path rolls back to the previous successful Release exactly once.

## Consequences

Deployment depends on GitHub availability and the engine's polling; delays are reported as pending, never as success. Development Jobs and Releases keep separate records, so a failed Release does not change the Job's status. Organizations that later obtain verified multi-reviewer Environment protection can add it as an additional layer without removing the controller gate.
