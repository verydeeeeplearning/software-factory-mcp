# Council approvals, identities and parallel work (M3)

## Identities

The engine never takes a caller identity from tool arguments or chat text. On Unix the IPC server reads the peer UID from the socket; `principals` in the engine settings map UIDs and GitHub numeric account IDs to one principal and its roles. The engine's own OS user (and, in Windows development mode, the holder of the pipe key) acts as the settings' `principal`. Unknown UIDs are refused.

```yaml
principals:
  - {principal_id: alice, roles: [engineering], peer_uids: [501], github_ids: [1234567]}
  - {principal_id: bob, roles: [product], peer_uids: [502], github_ids: [7654321], emergency_stop: true}
worker_slots: 2
```

A project's `read_principals` may read status and evidence. `operate_principals`, when set, limits who may plan, start, cancel, resume, request Releases and record feedback. Each running Job is re-authorized with its requesting principal, so removing operate rights stops further work at the next stage. `operator_stop` and `operator_unpause` remain limited to the engine's OS identity. A bound principal with `emergency_stop: true` may call `operator_pause`, which is recorded at once and cancels active runs; it cannot unpause.

Clients registered before M3 through `allowed_peer_uids` keep tool access as the settings' principal but get no operator controls. A Hermes gateway serving several chat users still connects as one OS user. Until Hermes supplies authenticated channel identity, chat users share that single principal and channel-level approval stays unavailable; use GitHub approvals instead.

## Council quorum

`approval_policy` on a project names role slots, for example one `engineering` and one `product` approver, with a version and an expiry. When the plan's risk is in the policy's `risks`, a delegation never bypasses it. Approvers comment `/factory-approve <payload_digest>` or `/factory-reject <payload_digest>` on the plan Issue. Only the latest unexpired decision of each bound person counts, so another person's later comment cannot overwrite it. One person fills at most one slot, even with several roles or GitHub accounts. Any current rejection blocks the plan. An expired policy blocks every start until a new version is registered, and a changed policy changes the configuration digest, so existing plans must be planned again.

## Parallel workers and locks

`worker_slots` (1 to 4) sets how many Runs may execute at once. Each Run records its lock scope when it is claimed: the path patterns it may edit, a project-wide contract lock when its paths touch `contract_paths`, and a resource lock for every `exclusive: true` verification command it will run. The claim skips Jobs whose scope conflicts with an open Run and takes the next independent one. Path overlap is decided conservatively: when two globs might match the same file, the Runs are serialized. Locks belong to Runs of Jobs that are still executing. No new Run is claimed while any unowned open Run is not confirmed stopped; once it is, a Job that was blocked and resumed closes its superseded Run and can be claimed again.

Changes to the base branch after planning still make the next stage fail with `STALE_PLAN`, so parallel Jobs never publish against a base they were not verified on.

## Cross-provider review

When `reviewer` is registered, final verification runs a read-only review by a different provider than the implementer; the configuration is refused if both use the same provider. The reviewer sees the diff and acceptance criteria and returns a verdict with findings. Evidence and the PR body record `approved` or `changes_requested`; with findings the Job's next action becomes `address_review_findings`. The review never replaces the registered tests, and both providers draw on their own subscription limits, which the engine cannot observe and reports as `unknown`.
