#!/usr/bin/env bash
set -euo pipefail

# Визначаємо директорію, де лежить сам .sh скрипт (працює з будь-якого CWD)
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
APP_DIR="$SCRIPT_DIR/desktop_crm"

# Додаємо стандартні шляхи uv для запуску з GUI (Dolphin / Double Commander / ярлики)
export PATH="$HOME/.local/bin:$HOME/.cargo/bin:$PATH"

if ! command -v uv >/dev/null 2>&1; then
    echo "Помилка: uv не знайдено в PATH." >&2
    exit 1
fi

if [[ ! -d "$APP_DIR" ]]; then
    echo "Помилка: каталог $APP_DIR не знайдено." >&2
    exit 1
fi

# Працюємо з кореня репозиторію, щоб .env (поруч зі скриптом) завжди знаходився
cd "$SCRIPT_DIR"
exec uv run --project "$APP_DIR" python -m desktop_crm "$@"
