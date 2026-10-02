# Software Factory MCP

Hermes MCP tools backed by a durable development automation engine.

The approved implementation plan is in [.omx/plans/software-factory-mcp-implementation-plan-v0.1.md](.omx/plans/software-factory-mcp-implementation-plan-v0.1.md).

## Current implementation

- Seven stdio MCP tools with validated inputs and structured results.
- Authenticated local IPC: Windows Named Pipe for development and Unix socket with peer UID checks for macOS.
- SQLite jobs, immutable plans, tasks, runs, lease generations, idempotency keys, cancellation, and durable events.
- Official Codex CLI adapter, scoped context snapshots, private per-run Git repositories/worktrees, independent registered verification commands, and checksummed/redacted evidence.
- GitHub App client, Draft PR reconciliation after uncertain responses, and CI checks bound to the exact result SHA. Live publication is not yet wired into the execution pipeline.
- Authenticated encrypted backups containing SQLite snapshots, artifacts, and unpushed commits; restore requires an empty destination.
- Hermes configuration insertion that preserves other existing values and comments, with a backup and conflict checks.

This is under active implementation. macOS/container isolation, live PR publication, the remaining recovery cases, Council/parallelism, deployment, incidents, and evaluation gates are not claimed complete. Windows development results do not certify production isolation.

## Local development

```powershell
uv sync --locked --python 3.12
uv run python -m unittest discover -s tests -v
uv run opsctl init --development
uv run factory-engine --config .factory/settings.yaml
```

In another terminal:

```powershell
uv run opsctl doctor
uv run python scripts/smoke_mcp.py --config .factory/settings.yaml --executable .venv/Scripts/factory-mcp.exe
uv run opsctl stop
```

`scripts/create_demo.py` creates a small synthetic regression repository and registers a one-day delegation. It deliberately refuses to overwrite an existing fixture. Restart the engine after registration.

The installed Hermes is tested with its existing custom profile, not a replacement installation. On this host:

```powershell
$env:HERMES_HOME = 'C:\Users\aquap\hermes-cal'
$env:HERMES_RUNTIME_DIR = 'C:\Users\aquap\hermes-cal\tools'
hermes mcp test software_factory
hermes -t software_factory -z 'Call factory_doctor and report its status.'
```

Hermes one-shot mode uses the configured server name `software_factory` for `--toolsets`. A successful tool discovery alone is not proof of a completed coding job; use status and evidence to inspect the actual outcome.

## Backups

```powershell
uv run opsctl backup .factory/backups/snapshot.sfmcp --key-file .factory/private/backup.key
uv run opsctl restore .factory/backups/snapshot.sfmcp .factory/restored-state --key-file .factory/private/backup.key
```

Keep the backup key separately from the encrypted archive. Existing state is never overwritten by restore. Reconnect credentials and projects, inspect the loss window, and reconcile before resuming. Credentials and the IPC key are not included in the backup set.

## Permission profiles

The Codex adapter passes a complete per-run TOML permission table, avoiding dotted CLI keys for path values. Dot-containing paths such as `.factory` otherwise form unintended nested maps in the installed CLI. Worker writes are scoped to its task worktree; the private Git metadata is read-only to model commands, and the controller performs the commit.

The installed Windows sandbox requires root read access. Windows native mode therefore remains explicitly development-only and reports `platform_isolation_verified=false`. The final Mac/container acceptance must prove that controller credentials, database, other tasks, and the host home cannot be accessed by the worker or Hermes. The adapter never requests unrestricted native access.

Current built-in secret scanning covers known credential patterns and all introduced commits. A registered scanner and the publication gate must be added before live remote publishing; built-in rules alone are not presented as exhaustive secret detection.

## Verification

Tests include concurrent duplicate enqueue, CAS/version rejection, stale and expired lease fencing, private Git workspaces, immutable-source verification, bounded subprocess output/timeout, unchanged existing Hermes settings, exact-SHA CI, uncertain PR reconciliation, and encrypted restore of unpushed commits.

The live Hermes acceptance first verified the real engine owner's random ID through its MCP tool, then enqueued real plans. Real coding failures stay visible as BLOCKED/FAILED; tests and documentation do not convert a blocked edit into success.
