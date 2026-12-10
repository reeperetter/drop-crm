import json
import os
import sys

import pytest

from desktop_crm import config


@pytest.fixture
def cfg_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("DROP_CRM_CONFIG_DIR", str(tmp_path))
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("PG_SCHEMA", raising=False)
    return tmp_path


def test_normalize_dsn():
    assert config.normalize_dsn("  postgres://u:p@h:1/db  ") == "postgresql://u:p@h:1/db"
    assert config.normalize_dsn("postgresql://u:p@h:1/db") == "postgresql://u:p@h:1/db"
    assert config.normalize_dsn(None) == ""
    assert config.normalize_dsn("   ") == ""


@pytest.mark.parametrize("schema", ["drop_crm", "_x", "A1_b2"])
def test_valid_schema(schema):
    assert config.is_valid_schema(schema)
    assert config.sanitize_schema(schema) == schema


@pytest.mark.parametrize("schema", ["1abc", "a-b", "a b", "a;drop table x", "", None])
def test_invalid_schema_falls_back_to_default(schema):
    assert not config.is_valid_schema(schema)
    assert config.sanitize_schema(schema) == config.DEFAULT_SCHEMA


def test_no_file_no_env_gives_empty_dsn(cfg_dir):
    s = config.load_settings()
    assert s == config.DbSettings("", config.DEFAULT_SCHEMA)


def test_env_is_used_when_no_saved_file(cfg_dir, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgres://a:b@h:5432/d")
    monkeypatch.setenv("PG_SCHEMA", "myschema")
    assert config.load_settings() == config.DbSettings("postgresql://a:b@h:5432/d", "myschema")


def test_save_then_load_roundtrip_and_priority_over_env(cfg_dir, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://env:env@h/envdb")
    monkeypatch.setenv("PG_SCHEMA", "envschema")
    path = config.save_settings("postgres://u:p@host:6543/db?sslmode=require", "crm2")
    assert path == cfg_dir / config.CONFIG_FILENAME
    assert config.load_settings() == config.DbSettings("postgresql://u:p@host:6543/db?sslmode=require", "crm2")


def test_save_sanitizes_schema(cfg_dir):
    config.save_settings("postgresql://u:p@h/d", "bad-schema!")
    assert json.loads((cfg_dir / config.CONFIG_FILENAME).read_text("utf-8"))["schema"] == config.DEFAULT_SCHEMA


def test_save_leaves_no_tmp_file(cfg_dir):
    config.save_settings("postgresql://u:p@h/d", "s")
    assert sorted(p.name for p in cfg_dir.iterdir()) == [config.CONFIG_FILENAME]


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX-права доступу")
def test_saved_file_is_private(cfg_dir):
    path = config.save_settings("postgresql://u:secret@h/d", "s")
    assert (path.stat().st_mode & 0o777) == 0o600


def test_save_creates_missing_directory(tmp_path, monkeypatch):
    target = tmp_path / "nested" / "dir"
    monkeypatch.setenv("DROP_CRM_CONFIG_DIR", str(target))
    config.save_settings("postgresql://u:p@h/d", "s")
    assert (target / config.CONFIG_FILENAME).is_file()


def test_broken_json_falls_back_to_env(cfg_dir, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://env@h/d")
    (cfg_dir / config.CONFIG_FILENAME).write_text("{не json", encoding="utf-8")
    assert config.load_settings().dsn == "postgresql://env@h/d"


def test_empty_saved_dsn_falls_back_to_env_dsn_but_keeps_saved_schema(cfg_dir, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://env@h/d")
    (cfg_dir / config.CONFIG_FILENAME).write_text(json.dumps({"dsn": "", "schema": "saved"}), encoding="utf-8")
    assert config.load_settings() == config.DbSettings("postgresql://env@h/d", "saved")


def test_non_dict_json_falls_back_to_env(cfg_dir, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://env@h/d")
    (cfg_dir / config.CONFIG_FILENAME).write_text("[1, 2]", encoding="utf-8")
    assert config.load_settings().dsn == "postgresql://env@h/d"


def test_default_dir_is_outside_repo(monkeypatch):
    monkeypatch.delenv("DROP_CRM_CONFIG_DIR", raising=False)
    assert "drop" in str(config.config_dir()).lower()
    assert os.path.isabs(str(config.config_dir()))
