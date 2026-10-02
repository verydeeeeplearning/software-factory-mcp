# Backup and restore

The controller uses SQLite online backup, immutable artifacts/checksums, and Git bundles for verified local checkpoints. Archives use authenticated AES-GCM encryption. The recovery key, IPC key and GitHub/CLI credentials are never included.

Create the first manual backup to initialize a private 32-byte key. Keep a protected recovery copy separately from the machine and archives. Never print the key or put it in a repository. Unix key ownership must match the engine user, with no group/other permissions.

```powershell
uv run opsctl backup .factory/backups/initial.sfmcp --key-file .factory/private/backup.key
```

Enable scheduling by registering both paths in the engine settings; paths are relative to that settings file. Restart the engine after editing its settings.

```yaml
backup_dir: backups
backup_key_file: private/backup.key
```

The key must already exist and stay outside the archive directory. The engine checks the persisted schedule every minute and snapshots at least one hour after the preceding successful snapshot. It runs backup I/O separately from dispatch/lease heartbeats. A failed attempt retries after one minute; it never deletes the previous successful set.

Seven-day retention applies only after a successful new snapshot, to this engine's recorded `factory-<uuid>.sfmcp` archives with unchanged checksums in the configured directory. It preserves the newest archive, redirected paths, changed files and unrelated files. An interrupted archive or one created before ownership was recorded is left for operator review.

`factory_doctor` reports scheduling status, snapshot/completion times and error code. A local archive is not evidence of off-host disaster recovery. Set the final archive destination and key recovery owner before Mac acceptance.

## Restore

```powershell
uv run opsctl restore .factory/backups/initial.sfmcp .factory/restored-state --key-file .factory/private/backup.key
```

Restore authenticates the archive, verifies safe entries/checksums and SQLite integrity, and reconstructs verified checkpoint repositories. It requires an empty destination and preserves the existing installation. It persists `dispatch_paused=true`; running/verifying/cancelling Jobs become blocked.

The returned recovery record and doctor show `possible_loss_after`, the conservative start of the snapshot, and incomplete Runs captured in it. Uncheckpointed edits, uncommitted files and supervisor receipts are not in this set; do not claim they were recovered. State or external actions after that timestamp may require reconciliation even if the archive completed later.

Before unpausing, reconnect trusted project settings and credentials, ensure the original controller is stopped, compare GitHub branch/PR/CI observations, and inspect incomplete Runs and their remaining attempt limits. Preserve uncertain actions for review; do not reset attempts. Operator `opsctl unpause` explicitly releases the dispatch pause; individual blocked Jobs still require their normal resume checks.

Hourly snapshots and seven-day retention are implemented locally. Actual off-host storage, backup-key recovery, measured RPO/RTO, Mac permissions, upgrade/service snapshots and a machine-loss drill remain acceptance work.
