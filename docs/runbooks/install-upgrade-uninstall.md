# Install, upgrade and uninstall

All three commands act only on objects this package owns. The engine database, artifacts, private workspaces, backups and client connection file are preserved by every command. Existing Hermes settings, comments and other MCP servers are compared semantically before and after each profile edit, and a byte backup of the profile is written next to it.

## Install

```bash
opsctl --config /opt/factory/settings.yaml install --profile ~hermes/.hermes/config.yaml \
  --service-file /Library/LaunchDaemons/com.software-factory.engine.plist \
  --engine-executable /opt/factory/bin/factory-engine --service-settings /opt/factory/settings.yaml \
  --service-state /var/db/software-factory --user agentops --group agentops --home /Users/agentops
```

Install writes the connection-only client file, registers `software_factory` in the Hermes profile, prepares a non-root launchd definition and records `installation.json` in the engine state directory. Re-running the same command reports `ALREADY_REGISTERED` and `ALREADY_PREPARED` and changes nothing. A different existing `software_factory` entry or service file is a `CONFIG_CONFLICT`; review it instead of overwriting it. The service is prepared, not loaded: load it as an administrator with `launchctl bootstrap`, then run `opsctl doctor`.

## Upgrade

Stop the engine first (`opsctl stop`). Then install the new package and run:

```bash
opsctl --config /opt/factory/settings.yaml upgrade --key-file /secure/backup.key --backup-dir /secure/backups
```

When a backup key is registered in settings, the command uses it without the options. The upgrade refuses to run while an engine holds the state lock. Before migrating it writes an encrypted `pre-upgrade-v<N>-*.sfmcp` archive containing the unmigrated database, artifacts and unpushed checkpoint commits, plus a local `state.db.before-v<N+1>` snapshot. If any migration step fails, the command copies that snapshot back, reports `rolled_back: true` and leaves the old package usable. A database newer than the package is refused with `SCHEMA_MISMATCH`: downgrade by restoring the pre-upgrade archive with the older package, never by running the older package against a migrated database.

## Uninstall

```bash
opsctl stop
opsctl --config /opt/factory/settings.yaml uninstall --profile ~hermes/.hermes/config.yaml
```

Uninstall removes only the recorded `software_factory` Hermes entry and the service file it prepared. A service file whose bytes changed after install is reported as `PRESERVED_CHANGED` and left in place. Unload a loaded launchd job before removing its file. Deleting the preserved state is a separate, explicit operator decision.

## Diagnosing a missing engine

`opsctl doctor` falls back to a local inspection when IPC is unavailable and the operator can read the engine settings. `installation.status` distinguishes `ENGINE_STOPPED` (installed, not running), `REMOVED` (uninstalled, state preserved), `NOT_INSTALLED` and `ENGINE_RUNNING_OR_UNRESPONSIVE` (the state lock is held but IPC does not answer). `opsctl installation` prints the same report directly. The MCP client cannot read engine state, so Hermes only sees `ENGINE_UNAVAILABLE`.
