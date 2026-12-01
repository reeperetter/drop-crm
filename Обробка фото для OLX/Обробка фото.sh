#!/usr/bin/env bash
set -euo pipefail

# Визначаємо директорію, де лежить сам .sh скрипт (працює з будь-якого CWD)
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
PY_SCRIPT="$SCRIPT_DIR/olx_photo_prep.py"

# Додаємо стандартні шляхи uv для запуску з GUI (Dolphin / Double Commander / ярлики)
export PATH="$HOME/.local/bin:$HOME/.cargo/bin:$PATH"

if ! command -v uv >/dev/null 2>&1; then
    echo "Помилка: uv не знайдено в PATH." >&2
    exit 1
fi

if [[ ! -f "$PY_SCRIPT" ]]; then
    echo "Помилка: файл $PY_SCRIPT не знайдено." >&2
    exit 1
fi

exec uv run "$PY_SCRIPT" "$@"
