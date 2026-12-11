"""Синхронізація спільної логіки: desktop_crm/desktop_crm/crm_logic.py -> android_crm/crm_logic.py.

  python tools/sync_shared.py          # скопіювати
  python tools/sync_shared.py --check  # лише перевірити (код виходу 1, якщо копії різні)
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "desktop_crm" / "desktop_crm" / "crm_logic.py"
TARGETS = [ROOT / "android_crm" / "crm_logic.py"]


def main(argv: list[str]) -> int:
    check_only = "--check" in argv
    source = SOURCE.read_bytes()
    drift = [t for t in TARGETS if not t.is_file() or t.read_bytes() != source]

    if check_only:
        for t in drift:
            print(f"ПОМИЛКА: {t.relative_to(ROOT)} відрізняється від {SOURCE.relative_to(ROOT)}", file=sys.stderr)
        if drift:
            print("Виконайте: python tools/sync_shared.py", file=sys.stderr)
            return 1
        print("Спільна логіка синхронізована.")
        return 0

    for t in drift:
        t.write_bytes(source)
        print(f"оновлено {t.relative_to(ROOT)}")
    if not drift:
        print("Усе вже синхронізовано.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
