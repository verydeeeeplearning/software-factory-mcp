# Notifications

Every Job state change is written to the durable outbox in the same transaction as the change. `factory_status` returns events after a cursor together with each event's delivery records, so polling remains the fallback when no recipient is registered or delivery fails.

Recipients are registered only in the engine settings by the operator. Tools, plans and model output cannot add or redirect a recipient. Each recipient is bound to one principal and to projects that principal can read; the engine refuses to start otherwise. Events of other principals or projects are never sent to it.

```yaml
notifications:
  - recipient_id: operator-telegram
    principal: local-operator
    project_ids: [demo]
    executable: /opt/hermes/bin/hermes
    target: telegram
    hermes_home: /Users/hermes/.hermes
```

Delivery uses the existing `hermes send --to <target> --file - --quiet` command, which reuses the Hermes gateway's own platform credentials. The engine passes only the platform variables needed to locate that profile. The message contains the event ID, Job ID, status and a redacted summary, never artifact contents, plan bodies or links.

By default only terminal and operator-relevant states are sent: `SUCCEEDED`, `FAILED`, `BLOCKED`, `QUARANTINED`, `QUOTA_PAUSED`, `CANCELLED` and `RETRY_WAIT`. A newly registered recipient starts after the current outbox position and does not receive history.

A failed delivery retries with exponential backoff (30 seconds doubling, at most 1 hour) until `max_attempts`, then stays `FAILED`. Exit code 2 from Hermes is a usage/configuration error and fails immediately. Delivery state is stored separately from Job state, so a notification failure never changes, requeues or reruns a Job. If Hermes delivered a message but its response was lost, the next attempt can repeat it; the repeated `event_id` identifies the duplicate. `factory_doctor` reports delivered, pending and failed counts per recipient and only the platform name of its target.
