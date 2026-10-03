import hashlib
import json
from pathlib import Path
from typing import TypeVar

import yaml
from pydantic import BaseModel, ValidationError

from opsctl.errors import FactoryError
from opsctl.models import ClientSettings, Project, Settings

T = TypeVar("T", bound=BaseModel)


def load_model(path: Path, model: type[T]) -> T:
    try:
        size = path.stat().st_size
    except FileNotFoundError as exc:
        raise FactoryError("INVALID_INPUT", "Configuration file not found") from exc
    if size > 1_000_000:
        raise FactoryError("INVALID_INPUT", "Configuration exceeds 1 MB")
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        return model.model_validate(data)
    except (yaml.YAMLError, ValidationError) as exc:
        # Never include config values or secret-bearing validation input in errors.
        raise FactoryError("INVALID_INPUT", "Configuration does not match its schema") from exc


def digest(model: BaseModel | dict) -> str:
    data = model.model_dump(mode="json") if isinstance(model, BaseModel) else model
    return hashlib.sha256(json.dumps(data, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def settings(path: Path) -> Settings:
    result = load_model(path, Settings)
    base = path.resolve().parent
    result.state_dir = (base / result.state_dir).resolve()
    result.projects = [(base / x).resolve() for x in result.projects]
    if result.socket_path:
        result.socket_path = (base / result.socket_path).resolve()
    if result.backup_dir:
        result.backup_dir = (base / result.backup_dir).resolve()
        result.backup_key_file = (base / result.backup_key_file).resolve()
        if result.backup_key_file.is_relative_to(result.backup_dir):
            raise FactoryError("INVALID_INPUT", "Keep the backup key outside the archive directory")
    return result


def client(path: Path) -> ClientSettings | Settings:
    try:
        result = load_model(path, ClientSettings)
    except FactoryError:
        return settings(path)  # Existing Windows development registrations remain compatible.
    if result.key_file:
        result.key_file = (path.resolve().parent / result.key_file).resolve()
    return result


def projects(config: Settings) -> dict[str, Project]:
    result: dict[str, Project] = {}
    for path in config.projects:
        project = load_model(path, Project)
        project.repository = (path.parent / project.repository).resolve()
        if project.github:
            project.github.private_key_file = (path.parent / project.github.private_key_file).resolve()
        if project.project_id in result:
            raise FactoryError("INVALID_INPUT", "Duplicate project ID")
        result[project.project_id] = project
    return result
