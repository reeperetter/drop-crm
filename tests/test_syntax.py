"""Мінімальні перевірки, що працюють без PySide6/Flet і без доступу до БД."""

import py_compile
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def _tracked_python_files() -> list[Path]:
    out = subprocess.run(
        ["git", "ls-files", "-z", "--", "*.py"],
        cwd=ROOT,
        check=True,
        capture_output=True,
    ).stdout.decode("utf-8")
    return [ROOT / name for name in out.split("\0") if name]


@pytest.mark.parametrize("path", _tracked_python_files(), ids=lambda p: str(p.relative_to(ROOT)))
def test_python_file_compiles(path: Path) -> None:
    py_compile.compile(str(path), doraise=True)


def test_env_example_has_required_keys() -> None:
    keys = {
        line.split("=", 1)[0].strip()
        for line in (ROOT / ".env.example").read_text(encoding="utf-8").splitlines()
        if "=" in line and not line.lstrip().startswith("#")
    }
    assert {"DATABASE_URL", "PG_SCHEMA"} <= keys


def test_env_example_has_no_real_password() -> None:
    text = (ROOT / ".env.example").read_text(encoding="utf-8")
    assert "YOUR_PASSWORD" in text
