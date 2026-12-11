"""Спільна логіка живе в одному файлі, а Android отримує його точну копію (див. tools/sync_shared.py)."""

import ast
import subprocess
import sys
from pathlib import Path

from desktop_crm import crm_logic

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "desktop_crm" / "desktop_crm" / "crm_logic.py"
ANDROID_COPY = ROOT / "android_crm" / "crm_logic.py"


def test_android_copy_is_identical():
    assert ANDROID_COPY.read_bytes() == SOURCE.read_bytes(), "Виконайте: python tools/sync_shared.py"


def test_sync_script_check_passes():
    res = subprocess.run([sys.executable, str(ROOT / "tools" / "sync_shared.py"), "--check"], capture_output=True, text=True)
    assert res.returncode == 0, res.stderr


def test_shared_module_is_standalone():
    """Файл копіюється в android_crm, тому не може залежати від пакета desktop_crm чи GUI-бібліотек."""
    tree = ast.parse(SOURCE.read_text(encoding="utf-8"))
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0, "відносні імпорти заборонені"
            imported.add((node.module or "").split(".")[0])
    assert imported <= {"__future__", "re", "datetime"}, imported


def test_values_stored_in_database_do_not_change():
    """Ці рядки записані в БД у існуючих замовленнях: їх зміна «осиротить» старі записи."""
    assert crm_logic.ORDER_STATUSES == [
        "Нове (очікує ТТН/аванс)",
        "Передано дропу",
        "У дорозі",
        "Отримано (чекаємо виплату)",
        "Закрито (маржу виплачено)",
        "Повернення / Відмова",
    ]
    assert crm_logic.DELIVERY_TYPES == ["OLX Доставка", "Післяплата (аванс 150 грн)", "Повна передоплата"]
    assert crm_logic.PERIOD_MODES == [
        "За весь час",
        "За поточний місяць",
        "За поточний квартал",
        "За поточний рік",
        "За обрані дати",
    ]
