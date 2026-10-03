# Releases: staging, production, observation and rollback

Releases are separate from development Jobs. A Release never changes a Job's status, and a Job's Draft PR or green CI never deploys anything by itself. The gate design and its acceptance requirements are in [the release-gate ADR](../decisions/release-gate.md). Every environment ships disabled.

## Registration

```yaml
release:
  environments:
    - name: staging
      workflow: .github/workflows/deploy.yml
      workflow_ref: main
      approval_policy: {version: 1, expires_at: "2027-01-01T00:00:00Z", rules: [{role: engineering}]}
      health_command: {id: staging-health, argv: [/usr/bin/curl, -fsS, https://staging.example/health], timeout_seconds: 20}
      observation_seconds: 600
    - name: production
      requires: staging
      workflow: .github/workflows/deploy.yml
      approval_policy: {version: 1, expires_at: "2027-01-01T00:00:00Z", rules: [{role: engineering}, {role: product}]}
      health_command: {id: production-health, argv: [/usr/bin/curl, -fsS, https://store.example/health]}
```

Production must name at least two slots in two different roles. Approver GitHub numeric IDs and roles come from `principals` in the engine settings. Set `enabled: true` only after the ADR's acceptance evidence exists; changing the policy changes every new Release digest.

The registered workflow must run on `workflow_dispatch` from the protected `workflow_ref`, use `run-name: deploy ${{ inputs.release_id }}`, verify `inputs.artifact_digest` before deploying `inputs.result_sha`, create the GitHub deployment with payload `{"release_digest": "${{ inputs.release_digest }}"}`, and authenticate to the cloud only through federation restricted to that workflow, ref and environment.

## Requesting and approving

```bash
opsctl call release_request '{"job_id": "JOB-...", "environment": "staging", "artifact_digest": "sha256:<64 hex>", "idempotency_key": "staging-1"}'
opsctl call release_status '{"project_id": "store-os"}'
```

The request requires a succeeded Job whose published SHA has green required CI. Production also requires a successful staging Release of the same SHA and artifact. Only one Release per environment can be in progress. The engine opens a release Issue; approvers comment `/factory-approve <release_digest>` or `/factory-reject <release_digest>` without editing the comment. Decisions expire after the project's `approval_ttl_seconds`, and an unapproved request expires after `request_ttl_seconds`.

## States

`REQUESTED` → `AWAITING_APPROVAL` → `APPROVED` → `DEPLOYING` → `OBSERVING` → `SUCCEEDED`. A rejection ends in `REJECTED`; an unanswered request in `EXPIRED`. Before dispatch the engine observes the decisions again; a revoked quorum returns the Release to `AWAITING_APPROVAL`. The engine records `DEPLOYING` before it calls GitHub, so a lost response is never retried into a second deployment. Before dispatching, the engine also looks for an existing run of this Release (for example after restoring a backup taken before the dispatch) and adopts it instead of dispatching again. If no matching run appears within `dispatch_timeout_seconds`, the Release is quarantined with `DISPATCH_UNCONFIRMED`; a late run could still deploy, so the environment stays blocked until an operator reviews it. Each Release is observed at most every 15 seconds to bound GitHub calls.

A matching run from another workflow file, ref or event, two runs for one Release, or an environment deployment with an unknown digest or SHA after the Release began results in `QUARANTINED` with `BYPASS_DETECTED`. A quarantined Release blocks new Releases for that environment. After investigating, an operator closes it with `opsctl call release_resolve '{"release_id": "REL-...", "note": "..."}'` (engine OS identity or a principal with the `operator` role).

## Observation and rollback

During `OBSERVING` the engine runs the registered health command at each observation, without the engine's credentials; two consecutive failures count as a failed check. A failed deployment run or health check marks the Release `FAILED` and, in the same transaction, creates one pre-authorized rollback Release that redeploys the previous successful Release of the same environment through the same workflow. A rollback never triggers another rollback and never deploys an unreleased commit. If the rollback also fails, the environment needs manual recovery; the engine reports the failure and stops.

Emergency `opsctl pause` prevents new dispatches but does not interrupt a workflow run that GitHub already started.
