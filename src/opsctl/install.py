import os
import re
import stat
from pathlib import Path
from uuid import uuid4

import yaml

from opsctl.errors import FactoryError


def merge_mcp_config(path: Path, entry: dict, *, source_bytes: bytes | None = None) -> dict:
    """Insert only our YAML block; preserve every other existing configuration value."""
    original = source_bytes if source_bytes is not None else path.read_bytes()
    source = original.decode("utf-8-sig")
    data = yaml.safe_load(source) or {}
    servers = data.get("mcp_servers") or {}
    existing = servers.get("software_factory")
    if existing is not None:
        if existing == entry:
            return {"status": "ALREADY_REGISTERED"}
        raise FactoryError("CONFIG_CONFLICT", "Existing software_factory registration differs; review it first")
    block = yaml.safe_dump({"software_factory": entry}, sort_keys=False, allow_unicode=True)
    block = "".join("  " + line + "\n" for line in block.splitlines())
    match = re.search(r"(?m)^mcp_servers:[ \t]*(?:#[^\n]*)?\r?\n", source)
    if match:
        updated = source[:match.end()] + block + source[match.end():]
    elif "mcp_servers" not in data:
        updated = source.rstrip() + "\n\nmcp_servers:\n" + block
    else:
        raise FactoryError("CONFIG_CONFLICT", "Inline or anchored MCP configuration requires a reviewed edit")
    expected = {**data, "mcp_servers": {**servers, "software_factory": entry}}
    if yaml.safe_load(updated) != expected:
        raise FactoryError("CONFIG_CONFLICT", "Registration would alter other configuration values")
    backup = path.with_name(path.name + f".before-factory-{uuid4().hex[:8]}")
    backup.write_bytes(path.read_bytes())
    temporary = path.with_name(path.name + f".factory-{uuid4().hex}.tmp")
    try:
        temporary.write_text(updated, encoding="utf-8")
        if os.name != "nt":
            temporary.chmod(stat.S_IMODE(path.stat().st_mode))
            backup.chmod(0o600)
        temporary.replace(path)
    finally:
        if temporary.exists():
            temporary.unlink()
    return {"status": "REGISTERED", "backup": str(backup), "other_settings_preserved": True}


def mcp_entry(executable: Path, config: Path) -> dict:
    return {"command": str(executable.resolve()), "args": ["--config", str(config.resolve())],
            "timeout": 30, "tools": {"include": [
                "factory_doctor", "factory_plan", "factory_start", "factory_status",
                "factory_evidence", "factory_cancel", "factory_resume"]}}

