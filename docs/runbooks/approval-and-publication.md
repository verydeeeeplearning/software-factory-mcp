# Approval and publication

Implementation is in development. Remote paths have deterministic tests; live GitHub acceptance and Mac isolation remain pending.

## Project registration

Register the local source repository, exact GitHub `allowed_remote`, base branch, allowed paths, protected `read_only_paths`, verification commands, GitHub App IDs/key-file reference, required check names, and `publication_scanner`. The GitHub owner/repository must match the allowed remote. Keep App keys outside worker workspaces.

`publication_scanner.argv` accepts `{repository}`, `{base_sha}`, and `{result_sha}` substitutions. Register a real scanner that checks all introduced commits. A missing scanner, nonzero exit, timeout, scope violation, or changed base prevents publishing. Test-only commands are not production secret scanners.

## Plan approval

The controller shares a generated plan as an Issue with its immutable plan ID, version, base SHA, manifest, and digest. Open questions must be resolved through a new plan.

A valid low-risk delegation permits work within its registered scope and wall-time budget. Otherwise a registered `github.plan_approver_ids` user approves on that Issue with:

```text
/factory-approve <payload_digest>
```

The controller checks GitHub's numeric user ID, user type, exact shared plan body, digest, unedited comment timestamps, and `approval_ttl_seconds`. Changed/closed Issues, changed comments, other actors, bots, expired approvals, and changed configuration/base do not authorize execution. Delete/edit an approval comment to revoke it. Multi-person role quorums remain M3 work.

Approval observations poll every 30 seconds for at most the 100 most recent unstarted shared plans. Start/resume use a recent authenticated observation to enqueue quickly; execution and external publication recheck GitHub. If approval has not been observed, status includes the plan Issue. When more than 100 plans await approval, polling must be expanded before supporting that workload.

## Verification and publication

The coding worker receives no App write token. The controller protects registered verification files, commits and checks scope/history, runs registered verification commands, and saves checksummed evidence and a checkpoint atomically.

After all tasks succeed, a separate Run verifies a trusted publication clone, runs the registered scanner, checks the remote base and current authorization, and pushes only a SHA-derived `factory/` branch. The token is supplied via a private askpass environment, never a Git URL, command argument, or repository config.

Draft PR creation reconciles the automation marker and exact head SHA after uncertain responses. Bounded retries reuse the checkpoint and do not rerun successful coding tasks or reset their attempt counters. Exhaustion is terminal. No main push or automatic merge/deployment is provided.

Before push/PR writes the controller persists an operation intent. Push response loss triggers an authenticated branch-SHA read; matching results are reused and changed automation branches are not overwritten. PR creation checks current authorization/cancellation after reads and token refresh, immediately before POST.

The engine reconciles pending operations every 30 seconds through read-only GitHub calls. It can record a branch or PR after the Job was cancelled, without changing the cancelled Job's version/status. `factory_status.external_operations` shows pending/observed results. Cancellation does not delete existing remote objects. A recovered PR initially has unknown CI until its result SHA is observed; changed validation configuration cannot silently make old CI green.

Job success records the verified local result/Draft PR. CI follows separately and can be `pending`, `green`, `failed`, or `unknown`. Only successful registered checks on the exact result SHA are green; skipped checks and another commit's results cannot pass. CI updates do not rewrite a terminal Job.

## Operator controls

`opsctl pause` persists a dispatch pause and cancels active runs. `opsctl unpause` allows queued dispatch again. `opsctl stop` terminates the service. Cancelled work is not automatically revived. Inspect evidence before resuming blocked work; quota/auth failures do not authorize changing billing or bypassing account limits.

API evidence: [GitHub issue comments](https://docs.github.com/en/rest/issues/comments?apiVersion=2026-03-10), [GitHub pull requests](https://docs.github.com/en/rest/pulls/pulls?apiVersion=2026-03-10). These sources describe remote API fields; our negative tests establish the local approval and publication policy.
