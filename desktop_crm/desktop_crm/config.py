"""Збереження налаштувань підключення до БД (без залежності від Qt).

Пріоритет: налаштування, збережені в застосунку  >  змінні DATABASE_URL / PG_SCHEMA (.env).
Файл налаштувань лежить у профілі користувача, а не в репозиторії чи поруч з .exe.
"""

from __future__ import annotations

import json
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path

DEFAULT_SCHEMA = "drop_crm"
CONFIG_FILENAME = "db_config.json"


@dataclass(frozen=True)
class DbSettings:
    dsn: str
    schema: str


def normalize_dsn(raw: str | None) -> str:
    url = (raw or "").strip()
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://") :]
    return url


def is_valid_schema(raw: str | None) -> bool:
    return re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", (raw or "").strip()) is not None


def sanitize_schema(raw: str | None) -> str:
    s = (raw or DEFAULT_SCHEMA).strip()
    return s if is_valid_schema(s) else DEFAULT_SCHEMA


def config_dir() -> Path:
    override = os.getenv("DROP_CRM_CONFIG_DIR", "").strip()
    if override:
        return Path(override)
    if sys.platform == "win32":
        base = os.getenv("APPDATA") or str(Path.home() / "AppData" / "Roaming")
        return Path(base) / "DropCRM"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "DropCRM"
    base = os.getenv("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "drop-crm"


def config_path() -> Path:
    return config_dir() / CONFIG_FILENAME


def load_settings() -> DbSettings:
    env_dsn = normalize_dsn(os.getenv("DATABASE_URL"))
    env_schema = sanitize_schema(os.getenv("PG_SCHEMA", DEFAULT_SCHEMA))

    path = config_path()
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = None
        if isinstance(data, dict):
            dsn = normalize_dsn(str(data.get("dsn") or "")) or env_dsn
            schema = sanitize_schema(str(data.get("schema") or env_schema))
            return DbSettings(dsn, schema)
    return DbSettings(env_dsn, env_schema)


def save_settings(dsn: str, schema: str) -> Path:
    """Зберігає налаштування атомарно; на POSIX файл доступний лише власнику (0600)."""
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(
        {"dsn": normalize_dsn(dsn), "schema": sanitize_schema(schema)},
        ensure_ascii=False,
        indent=2,
    )
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(payload)
    os.replace(tmp, path)
    return path
