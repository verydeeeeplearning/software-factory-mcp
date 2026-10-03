import argparse
import json
import logging
import os
import sys
from pathlib import Path

import yaml

from opsctl import __version__
from opsctl import config as configuration
from opsctl.engine import Engine
from opsctl.errors import FactoryError
from opsctl.ipc import call
from opsctl.models import Project


def initialize(path: Path, development: bool) -> dict:
    if path.exists():
        raise FactoryError("CONFIG_EXISTS", "Configuration already exists; it was not changed")
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {"schema_version": "1", "state_dir": "state", "principal": "local-operator",
            "projects": [], "development": development, "poll_seconds": 0.5}
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    if os.name != "nt":
        path.chmod(0o600)
    return {"status": "CREATED", "config": str(path.resolve())}


def register(path: Path, project_file: Path) -> dict:
    configuration.load_model(project_file, Project)
    config = configuration.settings(path)
    if project_file.resolve() in config.projects:
        return {"status": "ALREADY_REGISTERED"}
    config.projects.append(project_file.resolve())
    # Validate all files before changing the installation's registered-project set.
    configuration.projects(config)
    backup = path.with_suffix(path.suffix + ".before-register")
    if not backup.exists():
        backup.write_bytes(path.read_bytes())
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(yaml.safe_dump(config.model_dump(mode="json"), sort_keys=False), encoding="utf-8")
    temporary.replace(path)
    return {"status": "REGISTERED", "project_file": str(project_file.resolve()),
            "next_action": "Run opsctl reload, or restart the engine, to apply the updated project set"}


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description="Software Factory engine control")
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_argument("--config", type=Path, default=Path(".factory/settings.yaml"))
    commands = parser.add_subparsers(dest="command", required=True)
    init = commands.add_parser("init")
    init.add_argument("--development", action="store_true")
    commands.add_parser("engine")
    doctor = commands.add_parser("doctor")
    doctor.add_argument("--project")
    registered = commands.add_parser("register")
    registered.add_argument("project_file", type=Path)
    commands.add_parser("stop")
    commands.add_parser("reload")
    commands.add_parser("pause")
    commands.add_parser("unpause")
    for name in ("hermes-register", "hermes-unregister"):
        command = commands.add_parser(name)
        command.add_argument("--profile", type=Path, required=True)
        command.add_argument("--mcp-executable", type=Path,
                             default=Path(sys.executable).parent / ("factory-mcp.exe" if os.name == "nt" else "factory-mcp"))
        command.add_argument("--client-config", type=Path)
    for name in ("install", "uninstall"):
        command = commands.add_parser(name)
        command.add_argument("--profile", type=Path, help="Hermes profile; omit when clients reach the engine through the ACP bridge")
        command.add_argument("--mcp-executable", type=Path,
                             default=Path(sys.executable).parent / ("factory-mcp.exe" if os.name == "nt" else "factory-mcp"))
        command.add_argument("--client-config", type=Path)
        if name == "install":
            for option in ("service-file", "engine-executable", "service-settings", "service-state", "user", "group", "home"):
                command.add_argument("--" + option)
            for option in ("bridge-file", "bridge-executable", "bridge-token-file", "bridge-host",
                           "bridge-user", "bridge-group", "bridge-home"):
                command.add_argument("--" + option)
            command.add_argument("--bridge-port", type=int, default=8765)
            command.add_argument("--bridge-allowed-host", action="append", default=[])
    upgraded = commands.add_parser("upgrade")
    upgraded.add_argument("--key-file", type=Path)
    upgraded.add_argument("--backup-dir", type=Path)
    commands.add_parser("installation")
    service = commands.add_parser("macos-plist")
    service.add_argument("destination", type=Path)
    service.add_argument("--executable", required=True)
    service.add_argument("--settings", required=True)
    service.add_argument("--state", required=True)
    service.add_argument("--user", required=True)
    service.add_argument("--group", required=True)
    service.add_argument("--home", required=True)
    backup = commands.add_parser("backup")
    backup.add_argument("destination", type=Path)
    backup.add_argument("--key-file", type=Path, required=True)
    restore = commands.add_parser("restore")
    restore.add_argument("source", type=Path)
    restore.add_argument("destination", type=Path)
    restore.add_argument("--key-file", type=Path, required=True)
    query = commands.add_parser("call")
    query.add_argument("method")
    query.add_argument("arguments", help="JSON arguments")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.WARNING, format="%(asctime)s %(levelname)s %(message)s")
    try:
        if args.command == "init":
            result = initialize(args.config, args.development)
        elif args.command == "register":
            result = register(args.config, args.project_file)
        elif args.command == "restore":
            from opsctl.recovery import restore_backup
            result = restore_backup(args.source, args.destination, args.key_file)
        elif args.command in {"hermes-register", "hermes-unregister"}:
            from opsctl.install import register_hermes, unregister_hermes
            action = register_hermes if args.command == "hermes-register" else unregister_hermes
            result = action(args.config, args.profile, args.mcp_executable,
                            args.client_config or args.config.with_name("client.yaml"))
        elif args.command in {"install", "uninstall"}:
            from opsctl import install
            client_file = args.client_config or args.config.with_name("client.yaml")
            if args.command == "uninstall":
                result = install.uninstall(args.config, args.profile, args.mcp_executable, client_file)
            else:
                service = None
                if args.service_file:
                    service = dict(destination=Path(args.service_file), executable=args.engine_executable,
                                   config_file=args.service_settings, state_dir=args.service_state,
                                   engine_user=args.user, engine_group=args.group, engine_home=args.home)
                    if any(value is None for value in service.values()):
                        raise FactoryError("INVALID_INPUT", "Service installation requires every service option")
                bridge = None
                stray = [args.bridge_executable, args.bridge_token_file, args.bridge_host, args.bridge_user,
                         args.bridge_group, args.bridge_home, *args.bridge_allowed_host]
                if args.bridge_file:
                    bridge = dict(destination=Path(args.bridge_file), executable=args.bridge_executable,
                                  config_file=str(client_file.resolve()), token_file=args.bridge_token_file,
                                  host=args.bridge_host, port=args.bridge_port,
                                  user=args.bridge_user, group=args.bridge_group, home=args.bridge_home,
                                  allowed_hosts=args.bridge_allowed_host)
                    if any(value is None for value in bridge.values()):
                        raise FactoryError("INVALID_INPUT", "Bridge installation requires every bridge option")
                elif any(value is not None for value in stray):
                    raise FactoryError("INVALID_INPUT", "Bridge options require --bridge-file")
                result = install.install(args.config, args.profile, args.mcp_executable, client_file,
                                         service=service, bridge=bridge)
        elif args.command == "upgrade":
            from opsctl.install import upgrade
            result = upgrade(args.config, backup_key_file=args.key_file, backup_dir=args.backup_dir)
        elif args.command == "installation":
            from opsctl.install import installation_status
            result = installation_status(args.config)
        elif args.command == "macos-plist":
            from opsctl.install import write_macos_plist
            result = write_macos_plist(args.destination, executable=args.executable, config_file=args.settings,
                                       state_dir=args.state, engine_user=args.user, engine_group=args.group, engine_home=args.home)
        else:
            config = (configuration.settings(args.config) if args.command in {"engine", "backup"}
                      else configuration.client(args.config))
            if args.command == "engine":
                Engine(config, config_path=args.config.resolve()).run()
                return
            if args.command == "doctor":
                try:
                    result = call(config, "factory_doctor", {"project_id": args.project})
                except FactoryError as exc:
                    if exc.code != "ENGINE_UNAVAILABLE" or not hasattr(config, "state_dir"):
                        raise
                    from opsctl.install import installation_status
                    # Operators can still distinguish a stopped engine from a removed installation.
                    result = {**exc.result(), "installation": installation_status(args.config)}
            elif args.command == "backup":
                from opsctl.recovery import create_backup
                from opsctl.state import Store
                result = create_backup(Store(config.state_dir / "state.db"), config.state_dir,
                                       args.destination, args.key_file)
            elif args.command == "stop":
                result = call(config, "operator_stop", {})
            elif args.command == "reload":
                result = call(config, "operator_reload_projects", {})
            elif args.command in {"pause", "unpause"}:
                result = call(config, "operator_" + args.command, {})
            else:
                result = call(config, args.method, json.loads(args.arguments))
        print(json.dumps(result, ensure_ascii=False, indent=2))
        if result.get("status") == "ERROR":
            raise SystemExit(1)
    except FactoryError as exc:
        print(json.dumps(exc.result(), ensure_ascii=False), file=sys.stderr)
        raise SystemExit(1)
    except (OSError, ValueError):
        print(json.dumps(FactoryError("INVALID_INPUT", "Configuration or input is invalid").result()), file=sys.stderr)
        raise SystemExit(1)


def engine_main() -> None:
    parser = argparse.ArgumentParser(description="Persistent Software Factory engine")
    parser.add_argument("--config", type=Path, required=True)
    args = parser.parse_args()
    main(["--config", str(args.config), "engine"])


if __name__ == "__main__":
    main()
