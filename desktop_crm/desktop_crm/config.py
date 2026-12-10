"""Збереження налаштувань (підключення до БД і тарифи) без залежності від Qt.

Пріоритет підключення: налаштування, збережені в застосунку  >  змінні DATABASE_URL / PG_SCHEMA (.env).
Файл налаштувань лежить у профілі користувача, а не в репозиторії чи поруч з .exe.
"""

from __future__ import annotations

import json
import math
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


@dataclass(frozen=True)
class Tariffs:
    """Тарифи, що впливають на розрахунок маржі. Типові значення відповідають поточним умовам OLX."""

    olx_fee_percent: float = 2.0  # % від суми продажу (OLX Доставка)
    olx_fee_fixed: float = 20.0  # фіксована частина комісії, грн
    prepayment: float = 150.0  # аванс за замовчуванням для післяплати, грн
    monthly_limit: float = 35000.0  # орієнтир місячного обороту, грн (0 = без ліміту)


DEFAULT_TARIFFS = Tariffs()
_TARIFF_MAX = {
    "olx_fee_percent": 100.0,
    "olx_fee_fixed": 1_000_000.0,
    "prepayment": 1_000_000.0,
    "monthly_limit": 1_000_000_000.0,
}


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


def _read_raw() -> dict:
    """Читає файл налаштувань; для відсутнього, пошкодженого чи некоректного файлу повертає {}."""
    try:
        data = json.loads(config_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_raw(data: dict) -> Path:
    """Записує файл атомарно; на POSIX він доступний лише власнику (0600)."""
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(data, ensure_ascii=False, indent=2)
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(payload)
    os.replace(tmp, path)
    return path


def load_settings() -> DbSettings:
    env_dsn = normalize_dsn(os.getenv("DATABASE_URL"))
    env_schema = sanitize_schema(os.getenv("PG_SCHEMA", DEFAULT_SCHEMA))
    data = _read_raw()
    dsn = normalize_dsn(str(data.get("dsn") or "")) or env_dsn
    schema = sanitize_schema(str(data.get("schema") or env_schema))
    return DbSettings(dsn, schema)


def save_settings(dsn: str, schema: str) -> Path:
    """Зберігає підключення, не чіпаючи інших розділів файлу (наприклад, тарифів)."""
    data = _read_raw()
    data["dsn"] = normalize_dsn(dsn)
    data["schema"] = sanitize_schema(schema)
    return _write_raw(data)


def _valid_tariff(value: object, name: str, default: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return default
    v = float(value)
    if not math.isfinite(v) or v < 0 or v > _TARIFF_MAX[name]:
        return default
    return v


def sanitize_tariffs(t: Tariffs) -> Tariffs:
    d = DEFAULT_TARIFFS
    return Tariffs(
        olx_fee_percent=_valid_tariff(t.olx_fee_percent, "olx_fee_percent", d.olx_fee_percent),
        olx_fee_fixed=_valid_tariff(t.olx_fee_fixed, "olx_fee_fixed", d.olx_fee_fixed),
        prepayment=_valid_tariff(t.prepayment, "prepayment", d.prepayment),
        monthly_limit=_valid_tariff(t.monthly_limit, "monthly_limit", d.monthly_limit),
    )


def load_tariffs() -> Tariffs:
    raw = _read_raw().get("tariffs")
    if not isinstance(raw, dict):
        return DEFAULT_TARIFFS
    d = DEFAULT_TARIFFS
    return Tariffs(
        olx_fee_percent=_valid_tariff(raw.get("olx_fee_percent"), "olx_fee_percent", d.olx_fee_percent),
        olx_fee_fixed=_valid_tariff(raw.get("olx_fee_fixed"), "olx_fee_fixed", d.olx_fee_fixed),
        prepayment=_valid_tariff(raw.get("prepayment"), "prepayment", d.prepayment),
        monthly_limit=_valid_tariff(raw.get("monthly_limit"), "monthly_limit", d.monthly_limit),
    )


def save_tariffs(tariffs: Tariffs) -> Path:
    """Зберігає тарифи, не чіпаючи підключення до БД."""
    t = sanitize_tariffs(tariffs)
    data = _read_raw()
    data["tariffs"] = {
        "olx_fee_percent": t.olx_fee_percent,
        "olx_fee_fixed": t.olx_fee_fixed,
        "prepayment": t.prepayment,
        "monthly_limit": t.monthly_limit,
    }
    return _write_raw(data)
