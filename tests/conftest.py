import sys
from pathlib import Path

# Пакет desktop_crm лежить у підкаталозі desktop_crm/ (розкладка src-типу).
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "desktop_crm"))
