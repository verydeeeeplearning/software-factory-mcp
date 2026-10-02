import os
import plistlib
import re
import stat
from pathlib import Path, PurePosixPath
from uuid import uuid4

import yaml

from opsctl.errors import FactoryError
from opsctl.ipc import address, key_path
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
    content = macos_plist(**arguments)
    if path.is_symlink():
        raise FactoryError("CONFIG_CONFLICT", "Service file cannot be a symlink")
    if path.exists():
        if path.read_bytes() != content:
            raise FactoryError("CONFIG_CONFLICT", "Existing service definition differs")
        return {"status": "ALREADY_PREPARED", "service_activated": False}
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as stream:
        stream.write(content)
    if os.name != "nt":
        path.chmod(0o644)
    return {"status": "PREPARED", "path": str(path.resolve()), "service_activated": False}


def macos_plist(executable: str, config_file: str, state_dir: str, engine_user: str,
                engine_group: str, engine_home: str) -> bytes:
    for value in (executable, config_file, state_dir, engine_home):
        if not PurePosixPath(value).is_absolute() or ".." in PurePosixPath(value).parts or any(c in value for c in "\x00\n\r"):
            raise FactoryError("INVALID_INPUT", "launchd paths must be absolute POSIX paths")
    if engine_user == "root" or any(not re.fullmatch(r"[a-z_][a-z0-9_-]{0,31}", value) for value in (engine_user, engine_group)):
        raise FactoryError("INVALID_INPUT", "A dedicated non-root engine user/group is required")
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
