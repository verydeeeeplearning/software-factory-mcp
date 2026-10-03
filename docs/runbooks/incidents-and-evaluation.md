# Incidents and evaluation-gated improvement (M5, M6)

These operator methods are available over the authenticated local IPC (`opsctl call <method> '<json>'`) to OS-verified principals. They are not Hermes MCP tools.

## Incident intake

```bash
opsctl call incident_ingest '{"project_id": "store-os", "source": "log", "title": "Checkout total wrong", "excerpt": "AssertionError: ..."}'
```

Input containing credential patterns is refused and nothing is stored. Email addresses, card-like numbers, IP addresses and phone numbers are replaced before storage, and the redaction count is reported. The fingerprint uses only the error lines, with paths, numbers and addresses normalized, so repeated failures increase `occurrences` on one Incident. `baseline` shows first and last occurrence and the last-24-hour count. When required CI fails for a published SHA, the engine records a `ci` Incident keyed by the failing check names, without downloading logs.

## Regression-first triage

Register the policy on the project:

```yaml
incidents:
  regression_command_id: regression
  test_paths: ["tests/regression/**"]
```

`incident_triage` creates an ordinary plan Job whose objective asks for a failing regression test first, then the fix. Starting that plan requires the regression command in its acceptance criteria. At final verification the engine checks out the base commit in a separate worktree, applies only the result's added or modified files under `test_paths`, and runs the regression command. It must fail there. If it passes, the Job is `BLOCKED` with `REPRODUCTION_NOT_CONFIRMED` and next action `provide_incident_evidence`; if no test changed, `REGRESSION_TEST_MISSING`. When the reproduction succeeds and every registered command passes on the result, the normal Draft PR path continues. Known limit: any non-zero exit on the base counts as reproduction, so a test that fails for an unrelated reason (for example an import of a helper that only the fix adds) is not distinguished; reviewers should check the reproduction output artifact. Nothing is merged automatically. `incident_status` derives `TRIAGED`, `IN_PROGRESS`, `NEEDS_EVIDENCE` or `FIX_PROPOSED` from the linked Jobs.

## Feedback records

`evaluation_record` links a human fix (changed paths and line count), UI acceptance (accepted, review minutes) or a review finding to a Job and the worker policy version that produced it. Notes are limited to 500 characters and refused if they contain credential patterns. The cross-provider reviewer adds its verdict and finding counts automatically. Worker logs and traces are never copied into these records.

## Policy candidates, holdout replay and canary

A worker policy is a version name, an optional prompt preamble and an optional model. Register holdout cases on the project (`evaluation.holdout`), each with a base SHA, objective, allowed paths and registered test commands.

1. `evaluation_propose` stores an immutable candidate version.
2. `evaluation_replay` queues an `evaluation` Job. For every holdout case it runs the active policy and the candidate in separate worktrees inside one supervised Run and reruns the registered tests. Quota, sign-in and cancellation conditions stop the replay instead of being counted against the candidate.
3. `evaluation_promote` with `action: canary` requires the engine's operator identity or a bound principal with the `operator` role. It is refused if the candidate fails any case the active policy passed, or passes fewer cases.
4. During the canary, new implementation Jobs whose plan ID hashes below `canary_fraction` use the candidate. After `canary_jobs` finished canary Jobs, the engine compares success rates with active-policy Jobs from the same window. A lower rate (beyond `max_regression`) or any quarantined canary Job rolls the candidate back automatically. Without baseline Jobs in the window, only a flawless canary passes.
5. A passed canary becomes active only by a second `evaluation_promote` with `action: activate`.

`evaluation_report` returns, per policy version, Job counts, success rate, rework rate (succeeded Jobs with requested review changes or a recorded human fix), human review minutes, regression escapes (Incidents whose SHAs match a published result) and measured worker wall time. Subscription quota is not observable and is not estimated.
