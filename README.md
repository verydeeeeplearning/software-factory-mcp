# Software Factory MCP

Hermes MCP tools backed by a durable development automation engine.

The approved implementation plan is in [.omx/plans/software-factory-mcp-implementation-plan-v0.1.md](.omx/plans/software-factory-mcp-implementation-plan-v0.1.md). AI agents working in this repository start from [AGENTS.md](AGENTS.md).

## Current implementation

- Seven stdio MCP tools with validated inputs and structured results.
- Authenticated local IPC: Windows Named Pipe for development and Unix socket with peer UID checks for macOS.
- SQLite jobs, immutable plans, tasks, runs, lease generations, idempotency keys, cancellation, and durable events.
- Official Codex and Claude Code CLI adapters, scoped context snapshots, private per-run Git repositories/worktrees, protected verification files, and checksummed/redacted evidence.
- GitHub plan Issues, authenticated numeric-actor approvals with expiry, controller-only publication, Draft PR reconciliation after uncertain responses, and CI checks bound to the exact result SHA. These remote paths have deterministic tests; live GitHub acceptance remains pending.
- Authenticated encrypted backups containing SQLite snapshots, artifacts, and unpushed commits; restore requires an empty destination.
- Final checkpoint verification reruns all approved acceptance commands at the publication SHA and rejects tracked-file changes during tests. Publication retries reuse saved passing final evidence.
- Hermes configuration insertion that preserves other existing values and comments, with a backup and conflict checks.
- Durable notifications to operator-registered recipients through the existing `hermes send`, with retries and status-cursor fallback.
- `opsctl install`, `uninstall`, `upgrade` and `installation`: idempotent install records, evidence-preserving removal, and upgrades with an encrypted pre-migration archive and automatic rollback of a failed migration.
- M3: OS/GitHub identities mapped to principals and roles, read versus operate rights, Council role quorum, multiple worker slots with path/contract/resource locks, and a read-only cross-provider reviewer.
- M4: Releases separate from Jobs, bound to SHA/artifact/workflow/policy digests, two-role production approval, protected workflow dispatch, bypass detection, observation and one limited rollback. Every environment ships disabled.
- M5: scrubbed, deduplicated Incidents (including failed required CI) and regression-first fixes that must reproduce on the base commit.
- M6: feedback records per worker policy version, holdout replay, operator-approved canary with automatic rollback, explicit activation and an ROI report.

Release, incident and evaluation methods are operator IPC methods (`opsctl call ...`), not additional Hermes tools. macOS/container isolation, live GitHub/PR/release acceptance and Codex live coding are not claimed complete; the Claude adapter has completed a real edit on a synthetic repository only. Windows development results do not certify production isolation.

Work continues at the user's request. See [implementation progress](docs/implementation-progress.md) for runtime handles and remaining work, and the [acceptance record](docs/runbooks/acceptance.md) for the status of each first-release scenario. Deployment to the Mac mini starts from the [handover](docs/handover/macmini-deployment.md).

## Quick start

This path runs the engine on one machine in development mode. The engine refuses to execute coding Runs outside development mode until the macOS/container isolation acceptance is complete, so every current installation uses `--development`.

Requirements: Python 3.12, [uv](https://docs.astral.sh/uv/), Git, and the worker CLI you register (Codex CLI or Claude Code), already signed in with its own subscription.

### 1. Install the package

```bash
uv tool install git+https://github.com/verydeeeeplearning/software-factory-mcp.git
```

This installs four commands: `opsctl` (operator CLI), `factory-engine` (the durable engine), `factory-mcp` (the stdio MCP adapter) and `factory-bridge` (the HTTP bridge used behind the ACP gateway, see step 5). The repository is private, so the installing machine's Git needs read access. Upgrade later with `uv tool upgrade software-factory-mcp`, after reading [upgrade operations](docs/runbooks/install-upgrade-uninstall.md).

### 2. Create the engine settings

`opsctl` reads `.factory/settings.yaml` in the current directory unless `--config` is given. Keep one fixed location and pass it to every command:

```bash
opsctl --config "$HOME/.software-factory/settings.yaml" init --development
```

Engine state (database, artifacts, private worktrees) is created in `state/` next to the settings file.

### 3. Register a project

Create a project file, for example `$HOME/.software-factory/my-app.yaml`. Relative paths in it resolve from the file's directory.

```yaml
schema_version: "1"
project_id: my-app
repository: C:/src/my-app           # local Git checkout with a committed base branch
base_branch: main
allowed_paths: ["src/**", "tests/**"]
read_principals: [local-operator]   # the principal written by init
delegations:                        # lets this principal start plans without a GitHub approval
  - principal: local-operator
    allowed_paths: ["src/**", "tests/**"]
    expires_at: "2026-12-31T00:00:00Z"
test_commands:                      # registered acceptance commands, run as argv without a shell
  - {id: unit, argv: [python, -m, pytest, -q], timeout_seconds: 600}
worker: {provider: claude, executable: claude}   # or {provider: codex, executable: codex}
autonomy: {level: 0, human_merge_required: false} # optional; level 0 ends at a verified Draft PR
```

Every registered project can be targeted by `project_id`. `autonomy` records how far automation may go for that repository; only level 0 is accepted until a separate decision defines higher levels. Set `human_merge_required: true` when the repository's own rules reserve merging for people.

```bash
opsctl --config "$HOME/.software-factory/settings.yaml" register "$HOME/.software-factory/my-app.yaml"
```

Without a `github` section, a verified result stays as a local checkpoint and the Job ends `SUCCEEDED` with `review_evidence`. Plan Issues, GitHub approvals and Draft PRs need a GitHub App; see [GitHub App and test repository](docs/runbooks/github-app-setup.md) for creating one and [approval and publication operations](docs/runbooks/approval-and-publication.md) for how it is used.

### 4. Start the engine

Run the engine in its own terminal and keep it running. After registering a project, apply it without a restart:

```bash
opsctl --config "$HOME/.software-factory/settings.yaml" reload
```

Reload validates every project file first and keeps the current set if any file is invalid. It refuses to remove a project that still has unfinished Jobs, and reports `restart_required` when settings other than the project list changed.

```bash
factory-engine --config "$HOME/.software-factory/settings.yaml"
```

From another terminal, check that it answers:

```bash
opsctl --config "$HOME/.software-factory/settings.yaml" doctor --project my-app
```

A development engine reports `DEVELOPMENT` with the isolation blocker; a missing worker sign-in or project problem appears in the same report.

### 5. Connect an MCP client

The MCP adapter only forwards tool calls to the running engine. It never opens the database.

For Hermes, register the server in the profile. This writes a connection-only `client.yaml` next to the settings and adds a `software_factory` entry while preserving the rest of the profile:

```bash
opsctl --config "$HOME/.software-factory/settings.yaml" hermes-register --profile "$HOME/.hermes/config.yaml"
```

For Claude Code or another stdio MCP client, start `factory-mcp` with an absolute path to `client.yaml` (or, in Windows development mode, to the settings file itself):

```bash
claude mcp add software-factory -- factory-mcp --config /absolute/path/.software-factory/settings.yaml
```

The equivalent `mcpServers` entry is:

```json
{"mcpServers": {"software-factory": {"command": "factory-mcp",
  "args": ["--config", "/absolute/path/.software-factory/settings.yaml"]}}}
```

For production use behind the ACP gateway, run the HTTP bridge instead of registering the stdio server in a client. It serves the same seven tools over Streamable HTTP, accepts only requests carrying the gateway's origin token as `Authorization: Bearer`, refuses wildcard bind addresses, and forwards calls to the engine over the local IPC:

```bash
factory-bridge --config /absolute/path/client.yaml --token-file /absolute/path/origin.token --host 127.0.0.1 --port 8765
```

The token file must hold at least 32 characters and, on Unix, be readable by its owner only. Add `--allowed-host` for the Host header the gateway uses. See the [ACP integration decision](docs/decisions/acp-integration.md) and the [ACP integration runbook](docs/runbooks/acp-integration.md) for identities, token rotation and the launchd install.

### 6. Use it

Ask the agent to call the tools in this order:

1. `factory_doctor`: confirm the engine identity and blockers.
2. `factory_plan`: create an immutable plan for `my-app` from an objective.
3. `factory_start`: start the returned plan (the delegation above authorizes it).
4. `factory_status` and `factory_evidence`: follow progress and read verified evidence.
5. `factory_cancel` or `factory_resume` when needed.

Stop the engine with `opsctl --config "$HOME/.software-factory/settings.yaml" stop`. Queued work survives a restart. Release, incident and evaluation methods are operator commands (`opsctl call ...`), described in the runbooks under [docs/runbooks](docs/runbooks).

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

`opsctl pause` persists an emergency dispatch pause and cancels active runs. It survives an engine restart. `opsctl unpause` permits queued work to dispatch again; it does not revive cancelled work.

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

Keep the backup key outside the archive directory. Existing state is never overwritten by restore. Restore persistently pauses dispatch and reports the snapshot/loss window and incomplete Runs. Reconnect credentials and projects, compare remote results, then explicitly unpause. Credentials and the IPC key are not included in the backup set.

After creating and separately safeguarding the key, register both `backup_dir` and `backup_key_file` in the engine settings. The engine then takes hourly encrypted snapshots in the background, retains its unchanged recorded archives for seven days, and exposes backup health through doctor. Failed snapshots never trigger retention. See [backup and restore operations](docs/runbooks/backup-and-restore.md).

## Permission profiles

The Codex adapter passes a complete per-run TOML permission table, avoiding dotted CLI keys for path values. Dot-containing paths such as `.factory` otherwise form unintended nested maps in the installed CLI. Worker writes are scoped to its task worktree; the private Git metadata is read-only to model commands, and the controller performs the commit.

The installed Windows sandbox requires root read access. Windows native mode therefore remains explicitly development-only and reports `platform_isolation_verified=false`. The final Mac/container acceptance must prove that controller credentials, database, other tasks, and the host home cannot be accessed by the worker or Hermes. The adapter never requests unrestricted native access.

Current built-in secret scanning covers known credential patterns and all introduced commits. Remote publishing requires a registered `publication_scanner`; built-in rules alone are not presented as exhaustive secret detection. The controller creates a separate trusted publication clone and obtains a scoped GitHub App token only after scanning and authorization checks.

See [approval and publication operations](docs/runbooks/approval-and-publication.md). Publication retries reuse verified task checkpoints and preserve task attempt counts. CI observations are stored separately from terminal Job state, so pending CI is never reported as green.

## Verification

The latest suite ran 136 checks: 134 passed and two Unix-only tests (shutdown, token file permissions) were skipped on Windows. It kills the actual native observer/engine process, reconnects the original coding/verifier Run, and executes a distinct final verification stage. It also covers later-task regressions, checkout mutation, lost remote responses, backup scheduling/retention and paused restore. Remote state and model output in these fixtures are explicit test doubles; live coding/PR acceptance remains unverified.

Coding and verification use per-stage controller supervisors with persistent results. [Supervisor and restart operations](docs/runbooks/supervision-and-restart.md) describe receipt validation, lease fencing, and unconfirmed-resource blockers.

The live Hermes acceptance first verified the real engine owner's random ID through its MCP tool, then enqueued real plans. Real coding failures stay visible as BLOCKED/FAILED; tests and documentation do not convert a blocked edit into success.

The latest live Hermes smoke discovered seven tools and invoked doctor and status; its returned engine identity matched a separate IPC query. Actual Codex editing remains blocked by a Windows patch permission/path rejection, despite a successful scoped sandbox write probe. Claude subscription authentication succeeds, but inference is paused by the account's weekly limit. No coding success or live Draft PR is claimed.
