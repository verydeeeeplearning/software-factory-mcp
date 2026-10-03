import hashlib
import json
import os
import plistlib
import re
import sqlite3
import stat
import time
from contextlib import closing
from pathlib import Path, PurePosixPath
from uuid import uuid4

import yaml

from opsctl import __version__, state
from opsctl.errors import FactoryError
from opsctl.ipc import EngineLock, address, key_path
from opsctl.models import ClientSettings, Settings


def _profile(path: Path, source_bytes: bytes | None = None):
    if path.is_symlink() or path.stat().st_size > 1_000_000:
        raise FactoryError("CONFIG_CONFLICT", "Hermes profile must be a regular bounded file")
    original = source_bytes if source_bytes is not None else path.read_bytes()
    source = original.decode("utf-8-sig")
    try:
        data = yaml.safe_load(source)
    except yaml.YAMLError as exc:
        raise FactoryError("CONFIG_CONFLICT", "Hermes profile is not valid YAML") from exc
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise FactoryError("CONFIG_CONFLICT", "Hermes profile must be a mapping")
    servers = data.get("mcp_servers") or {}
    if not isinstance(servers, dict):
        raise FactoryError("CONFIG_CONFLICT", "Hermes MCP configuration must be a mapping")
    return original, source, data, servers


def _entry_block(source: str, replacement: str) -> str:
    root = yaml.compose(source, Loader=yaml.SafeLoader)
    sections = [value for key, value in root.value if key.value == "mcp_servers"]
    if len(sections) != 1 or not isinstance(sections[0], yaml.MappingNode) or sections[0].flow_style:
        raise FactoryError("CONFIG_CONFLICT", "MCP block has an unsupported inline or duplicate form")
    entries = [(key, value) for key, value in sections[0].value if key.value == "software_factory"]
    if len(entries) != 1:
        raise FactoryError("CONFIG_CONFLICT", "Factory entry is duplicated or unavailable")
    key, value = entries[0]
    if (not isinstance(value, yaml.MappingNode) or key.start_mark.column != 2
            or value.start_mark.index < key.end_mark.index or value.flow_style):
        raise FactoryError("CONFIG_CONFLICT", "Factory entry uses an unsupported alias or inline form")
    lines = source.splitlines(keepends=True)
    start = sum(map(len, lines[:key.start_mark.line]))
    end = len(source) if value.end_mark.index == len(source) else sum(map(len, lines[:value.end_mark.line]))
    comments = "".join(line for line in source[start:end].splitlines(keepends=True) if line.lstrip().startswith("#"))
    return source[:start] + replacement + comments + source[end:]


def _write_profile(path: Path, original: bytes, updated: str, expected: dict, status: str) -> dict:
    try:
        if yaml.safe_load(updated) != expected:
            raise FactoryError("CONFIG_CONFLICT", "Edit would alter other configuration values")
    except yaml.YAMLError as exc:
        raise FactoryError("CONFIG_CONFLICT", "Edit would break YAML references") from exc
    if path.read_bytes() != original:
        raise FactoryError("CONFIG_CONFLICT", "Hermes profile changed during the edit")
    backup = path.with_name(path.name + f".before-factory-{uuid4().hex[:8]}")
    backup.write_bytes(original)
    temporary = path.with_name(path.name + f".factory-{uuid4().hex}.tmp")
    try:
        temporary.write_bytes(updated.encode("utf-8"))
        if os.name != "nt":
            temporary.chmod(stat.S_IMODE(path.stat().st_mode))
            backup.chmod(0o600)
        if path.read_bytes() != original:
            raise FactoryError("CONFIG_CONFLICT", "Hermes profile changed before replacement")
        temporary.replace(path)
    finally:
        if temporary.exists():
            temporary.unlink()
    return {"status": status, "backup": str(backup), "other_settings_preserved": True}


def merge_mcp_config(path: Path, entry: dict, *, source_bytes: bytes | None = None,
                     expected_entry: dict | None = None) -> dict:
    """Edit only our owned YAML block; preserve all other configuration values."""
    original, source, data, servers = _profile(path, source_bytes)
    existing = servers.get("software_factory")
    if existing is not None:
        if existing == entry:
            return {"status": "ALREADY_REGISTERED"}
        if existing != expected_entry:
            raise FactoryError("CONFIG_CONFLICT", "Existing software_factory registration differs; review it first")
    block = yaml.safe_dump({"software_factory": entry}, sort_keys=False, allow_unicode=True)
    block = "".join("  " + line + "\n" for line in block.splitlines())
    match = re.search(r"(?m)^mcp_servers:[ \t]*(?:#[^\n]*)?\r?\n", source)
    if existing is not None:
        updated = _entry_block(source, block)
    elif match:
        updated = source[:match.end()] + block + source[match.end():]
    elif "mcp_servers" not in data:
        updated = source.rstrip() + "\n\nmcp_servers:\n" + block
    else:
        raise FactoryError("CONFIG_CONFLICT", "Inline or anchored MCP configuration requires a reviewed edit")
    expected = {**data, "mcp_servers": {**servers, "software_factory": entry}}
    return _write_profile(path, original, updated, expected, "UPDATED" if existing is not None else "REGISTERED")


def remove_mcp_config(path: Path, expected_entry: dict) -> dict:
    original, source, data, servers = _profile(path)
    if "software_factory" not in servers:
        return {"status": "ALREADY_REMOVED"}
    if servers["software_factory"] != expected_entry:
        raise FactoryError("CONFIG_CONFLICT", "Factory entry changed; it was not removed")
    remaining = {key: value for key, value in servers.items() if key != "software_factory"}
    updated = _entry_block(source, "" if remaining else "  {}\n")
    return _write_profile(path, original, updated, {**data, "mcp_servers": remaining}, "REMOVED")


def write_client_config(config: Settings, path: Path) -> ClientSettings:
    endpoint, family = address(config)
    if family == "AF_UNIX" and path.resolve().is_relative_to(config.state_dir.resolve()):
        raise FactoryError("INVALID_INPUT", "Client settings must be outside private engine state")
    data = ClientSettings(transport="pipe" if family == "AF_PIPE" else "unix", endpoint=endpoint,
                          key_file=key_path(config) if family == "AF_PIPE" else None)
    content = yaml.safe_dump(data.model_dump(mode="json", exclude_none=True), sort_keys=False)
    if path.is_symlink():
        raise FactoryError("CONFIG_CONFLICT", "Client settings cannot be a symlink")
    if path.exists():
        if path.read_text(encoding="utf-8") != content:
            raise FactoryError("CONFIG_CONFLICT", "Existing client connection differs")
        return data
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644 if family == "AF_UNIX" else 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        stream.write(content)
    if family == "AF_UNIX":
        path.chmod(0o644)
    return data


def register_hermes(config_file: Path, profile: Path, executable: Path, client_file: Path) -> dict:
    from opsctl.config import settings
    if not executable.is_file():
        raise FactoryError("NOT_FOUND", "Installed factory-mcp executable is unavailable")
    write_client_config(settings(config_file), client_file)
    result = merge_mcp_config(profile, mcp_entry(executable, client_file),
                              expected_entry=mcp_entry(executable, config_file))
    return {**result, "client_config": str(client_file.resolve()), "engine_state_preserved": True}


def unregister_hermes(config_file: Path, profile: Path, executable: Path, client_file: Path) -> dict:
    try:
        result = remove_mcp_config(profile, mcp_entry(executable, client_file))
    except FactoryError as exc:
        if exc.code != "CONFIG_CONFLICT":
            raise
        result = remove_mcp_config(profile, mcp_entry(executable, config_file))
    return {**result, "engine_state_preserved": True, "client_config_preserved": True}


def write_macos_plist(path: Path, **arguments) -> dict:
    return _write_service_file(path, macos_plist(**arguments))


def _check_service_file(path: Path, content: bytes) -> bool:
    """Return True when the identical definition is already in place; raise on any conflict."""
    if path.is_symlink():
        raise FactoryError("CONFIG_CONFLICT", "Service file cannot be a symlink")
    if not path.exists():
        return False
    if path.read_bytes() != content:
        raise FactoryError("CONFIG_CONFLICT", "Existing service definition differs")
    return True


def _write_service_file(path: Path, content: bytes) -> dict:
    if _check_service_file(path, content):
        return {"status": "ALREADY_PREPARED", "service_activated": False}
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as stream:
        stream.write(content)
    if os.name != "nt":
        path.chmod(0o644)
    return {"status": "PREPARED", "path": str(path.resolve()), "service_activated": False}


def _check_launchd_identity(paths: tuple[str, ...], user: str, group: str) -> None:
    for value in paths:
        if not PurePosixPath(value).is_absolute() or ".." in PurePosixPath(value).parts or any(c in value for c in "\x00\n\r"):
            raise FactoryError("INVALID_INPUT", "launchd paths must be absolute POSIX paths")
    if user == "root" or any(not re.fullmatch(r"[a-z_][a-z0-9_-]{0,31}", value) for value in (user, group)):
        raise FactoryError("INVALID_INPUT", "A dedicated non-root service user/group is required")


def bridge_plist(executable: str, config_file: str, token_file: str, host: str, port: int, user: str,
                 group: str, home: str, allowed_hosts: list[str] | None = None) -> bytes:
    from opsctl.bridge import check_bind_host
    _check_launchd_identity((executable, config_file, token_file, home), user, group)
    check_bind_host(host)
    if type(port) is not int or not 0 < port < 65536:
        raise FactoryError("INVALID_INPUT", "The bridge port must be between 1 and 65535")
    arguments = [executable, "--config", config_file, "--token-file", token_file, "--host", host, "--port", str(port)]
    for value in allowed_hosts or []:
        arguments += ["--allowed-host", value]
    return plistlib.dumps({"Label": "com.software-factory.bridge", "UserName": user, "GroupName": group,
        "ProgramArguments": arguments, "WorkingDirectory": home,
        "RunAtLoad": True, "KeepAlive": {"SuccessfulExit": False}, "ThrottleInterval": 10,
        "ProcessType": "Background", "Umask": 0o077, "ExitTimeOut": 30,
        "EnvironmentVariables": {"HOME": home, "PATH": "/usr/bin:/bin:/usr/sbin:/sbin"},
        "StandardOutPath": home + "/bridge.stdout.log", "StandardErrorPath": home + "/bridge.stderr.log"})


def macos_plist(executable: str, config_file: str, state_dir: str, engine_user: str,
                engine_group: str, engine_home: str) -> bytes:
    _check_launchd_identity((executable, config_file, state_dir, engine_home), engine_user, engine_group)
    return plistlib.dumps({"Label": "com.software-factory.engine", "UserName": engine_user, "GroupName": engine_group,
        "ProgramArguments": [executable, "--config", config_file], "WorkingDirectory": state_dir,
        "RunAtLoad": True, "KeepAlive": {"SuccessfulExit": False}, "ThrottleInterval": 10,
        "ProcessType": "Background", "Umask": 0o077, "ExitTimeOut": 30,
        "EnvironmentVariables": {"HOME": engine_home,
            "PATH": str(PurePosixPath(executable).parent) + ":/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"},
        "StandardOutPath": state_dir + "/engine.stdout.log", "StandardErrorPath": state_dir + "/engine.stderr.log"})


def mcp_entry(executable: Path, config: Path) -> dict:
    return {"command": str(executable.resolve()), "args": ["--config", str(config.resolve())],
            "timeout": 30, "tools": {"include": [
                "factory_doctor", "factory_plan", "factory_start", "factory_status",
                "factory_evidence", "factory_cancel", "factory_resume"]}}


RECORD = "installation.json"


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _record(state_dir: Path) -> dict | None:
    path = state_dir / RECORD
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() and not path.is_symlink() else None


def _save_record(state_dir: Path, record: dict) -> None:
    state_dir.mkdir(parents=True, exist_ok=True)
    temporary = state_dir / f"{RECORD}.{uuid4().hex}.tmp"
    temporary.write_text(json.dumps(record, indent=2, sort_keys=True), encoding="utf-8")
    temporary.replace(state_dir / RECORD)


def _update_record(state_dir: Path, changes: dict) -> None:
    _save_record(state_dir, {**(_record(state_dir) or {}), **changes})


def _schema(database: Path) -> int | None:
    if not database.is_file():
        return None
    with closing(sqlite3.connect(f"file:{database.as_posix()}?mode=ro", uri=True)) as db:
        return db.execute("PRAGMA user_version").fetchone()[0]


def _engine_stopped(state_dir: Path) -> bool:
    if not (state_dir / "engine.lock").exists():
        return True
    try:
        with EngineLock(state_dir / "engine.lock"):
            return True
    except FactoryError as exc:
        if exc.code != "ENGINE_ALREADY_RUNNING":
            raise
        return False


def install(config_file: Path, profile: Path | None, executable: Path, client_file: Path, *,
            service: dict | None = None, bridge: dict | None = None) -> dict:
    """Idempotent: re-running with the same inputs reports existing registrations without rewriting them.

    Without a Hermes profile only the client connection file is written; the ACP gateway reaches the
    engine through the bridge service instead of a Hermes MCP entry.
    """
    from opsctl.config import settings
    config = settings(config_file)
    if not (profile or service or bridge):
        raise FactoryError("INVALID_INPUT", "Nothing to install: give a Hermes profile, an engine service or a bridge")
    if bridge and service and bridge["user"] == service["engine_user"]:
        raise FactoryError("INVALID_INPUT", "The bridge needs its own OS user so the engine can bind it to a principal")
    service_file = Path(service["destination"]) if service else None
    bridge_file = Path(bridge["destination"]) if bridge else None
    # Build both definitions first so an invalid one changes nothing.
    service_content = macos_plist(**{k: v for k, v in service.items() if k != "destination"}) if service else None
    bridge_content = bridge_plist(**{k: v for k, v in bridge.items() if k != "destination"}) if bridge else None
    for path, content in ((service_file, service_content), (bridge_file, bridge_content)):
        if path:
            _check_service_file(path, content)
    previous = _record(config.state_dir) or {}
    if profile:
        profile_record = str(profile.resolve())
        hermes = register_hermes(config_file, profile, executable, client_file)
    else:
        profile_record = None
        if previous.get("status") == "INSTALLED" and previous.get("hermes_profile"):
            profile_record = previous["hermes_profile"]  # Keep tracking an entry an earlier install registered.
        write_client_config(config, client_file)
        hermes = None
    service_result = _write_service_file(service_file, service_content) if service else None
    bridge_result = _write_service_file(bridge_file, bridge_content) if bridge else None
    record = {"status": "INSTALLED", "package_version": __version__, "package_schema": state.SCHEMA_VERSION,
              "installed_at": time.time(), "hermes_profile": profile_record,
              "mcp_executable": str(executable.resolve()), "client_config": str(client_file.resolve()),
              "service_file": str(service_file.resolve()) if service_file else None,
              "service_sha256": _sha256(service_file) if service_file else None,
              "bridge_file": str(bridge_file.resolve()) if bridge_file else None,
              "bridge_sha256": _sha256(bridge_file) if bridge_file else None}
    _save_record(config.state_dir, record)
    return {"status": "INSTALLED", "hermes": hermes, "service": service_result, "bridge": bridge_result,
            "engine_state_preserved": True,
            "next_action": "Load the prepared services as their users, then run opsctl doctor"}


def _remove_owned(path_value: str | None, digest: str | None) -> dict | None:
    """Delete a file install wrote, unless it is gone or someone changed it since."""
    if not path_value:
        return None
    path = Path(path_value)
    if not path.exists():
        return {"status": "ALREADY_REMOVED"}
    if path.is_symlink() or _sha256(path) != digest:
        return {"status": "PRESERVED_CHANGED", "path": str(path)}
    path.unlink()
    return {"status": "REMOVED", "path": str(path)}


def uninstall(config_file: Path, profile: Path | None, executable: Path, client_file: Path) -> dict:
    """Remove only what install created; database, artifacts, backups and Git results stay in place."""
    from opsctl.config import settings
    config = settings(config_file)
    config.state_dir.mkdir(parents=True, exist_ok=True)
    with EngineLock(config.state_dir / "engine.lock"):
        record = _record(config.state_dir) or {}
        recorded = Path(record["hermes_profile"]) if record.get("hermes_profile") else None
        if not profile and recorded and not recorded.exists():
            hermes = {"status": "ALREADY_REMOVED"}
        else:
            profile = profile or recorded
            hermes = unregister_hermes(config_file, profile, executable, client_file) if profile else None
        service = _remove_owned(record.get("service_file"), record.get("service_sha256"))
        bridge = _remove_owned(record.get("bridge_file"), record.get("bridge_sha256"))
        _save_record(config.state_dir, {**record, "status": "REMOVED", "removed_at": time.time()})
    return {"status": "REMOVED", "hermes": hermes, "service": service, "bridge": bridge, "state_preserved": True,
            "preserved": ["state.db", "artifacts", "workspaces", "backups", "client configuration"],
            "next_action": "Unload any loaded launchd job; delete preserved state only by a separate explicit decision"}


def installation_status(config_file: Path) -> dict:
    """Operator-side diagnosis when the engine does not answer IPC: stopped, removed or never installed."""
    from opsctl.config import settings
    config = settings(config_file)
    record = _record(config.state_dir)
    database = config.state_dir / "state.db"
    if not _engine_stopped(config.state_dir):
        status = "ENGINE_RUNNING_OR_UNRESPONSIVE"
    elif record is None:
        status = "NOT_INSTALLED"
    else:
        status = "REMOVED" if record["status"] == "REMOVED" else "ENGINE_STOPPED"
    return {"status": status, "state_preserved": database.is_file(), "database_schema": _schema(database),
            "package_schema": state.SCHEMA_VERSION, "package_version": __version__, "record": record}


def upgrade(config_file: Path, *, backup_key_file: Path | None = None, backup_dir: Path | None = None) -> dict:
    """Back up, migrate, and restore the exact pre-migration snapshot if any migration step fails."""
    from opsctl import recovery
    from opsctl.config import settings
    config = settings(config_file)
    key = backup_key_file or config.backup_key_file
    directory = backup_dir or config.backup_dir
    database = config.state_dir / "state.db"
    config.state_dir.mkdir(parents=True, exist_ok=True)
    with EngineLock(config.state_dir / "engine.lock"):
        current = _schema(database)
        if current is None:
            raise FactoryError("NOT_FOUND", "No engine database exists to upgrade")
        if current > state.SCHEMA_VERSION:
            raise FactoryError("SCHEMA_MISMATCH", "Database is newer than this package; restore its pre-migration "
                               "snapshot with the package that created it instead of downgrading")
        if current == state.SCHEMA_VERSION:
            return {"status": "ALREADY_CURRENT", "schema": current, "package_version": __version__}
        backup = None
        if key:
            if directory is None:
                raise FactoryError("INVALID_INPUT", "A backup directory is required with the backup key")
            backup = recovery.create_backup(database, config.state_dir,
                directory / f"pre-upgrade-v{current}-{uuid4().hex}.sfmcp", key)
        snapshot = database.with_name(database.name + f".before-v{current + 1}")
        if snapshot.exists():
            snapshot.replace(snapshot.with_name(f"{snapshot.name}.{int(time.time())}-{uuid4().hex[:8]}"))
        with closing(sqlite3.connect(database, timeout=5)) as source, closing(sqlite3.connect(snapshot)) as target:
            source.backup(target)
        try:
            state.Store(database)
        except Exception as exc:
            with closing(sqlite3.connect(snapshot)) as source, closing(sqlite3.connect(database, timeout=5)) as target:
                source.backup(target)
            failure = {"status": "FAILED", "error_code": getattr(exc, "code", "MIGRATION_FAILED"),
                       "from_schema": current, "rolled_back": _schema(database) == current,
                       "backup": backup, "snapshot": str(snapshot)}
            _update_record(config.state_dir, {"last_upgrade": failure})
            return failure
        result = {"status": "UPGRADED", "from_schema": current, "to_schema": _schema(database),
                  "package_version": __version__, "backup": backup, "snapshot": str(snapshot), "upgraded_at": time.time()}
        _update_record(config.state_dir, {"package_version": __version__, "package_schema": state.SCHEMA_VERSION,
                                          "last_upgrade": result})
        return result
