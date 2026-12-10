# Drop CRM

CRM для обліку дроп-замовлень (OLX + dropt.in.ua) з базою PostgreSQL (Aiven). Складається з трьох частин:

| Каталог | Що це |
|---|---|
| `desktop_crm/` | Десктопний застосунок (PySide6): замовлення та продажі, каталог товарів, витрати та коригування, експорт у CSV |
| `android_crm/` | Android-застосунок (Flet + pg8000) з тими самими замовленнями, статусами та типами доставки |
| `Обробка фото для OLX/` | Невеликий GUI-інструмент для підготовки фото до оголошень OLX (jpg, jpeg, png, webp) |

## Налаштування підключення до БД

**Десктоп:** при першому запуску відкриється вікно «Налаштування бази даних». Вставте `DATABASE_URL`, за потреби змініть схему та натисніть «Зберегти та підключити». Застосунок спочатку перевіряє підключення і лише потім зберігає налаштування. Змінити їх пізніше можна кнопкою **⚙ Налаштування БД** у верхній панелі, без перезапуску.

Налаштування лежать у профілі користувача, поза репозиторієм, а на Linux і macOS файл доступний лише власнику:

| ОС | Файл |
|---|---|
| Windows | `%APPDATA%\DropCRM\db_config.json` |
| Linux | `~/.config/drop-crm/db_config.json` |
| macOS | `~/Library/Application Support/DropCRM/db_config.json` |

**Android:** вкладка «БД» у застосунку.

**Через `.env` (необов'язково):** скопіюйте `.env.example` у `.env` у корені репозиторію та заповніть. Налаштування, збережені в застосунку, мають пріоритет над `.env`.

```env
DATABASE_URL=postgresql://avnadmin:YOUR_PASSWORD@YOUR_HOST.aivencloud.com:PORT/defaultdb?sslmode=require
PG_SCHEMA=drop_crm
```

- `DATABASE_URL` — рядок підключення до PostgreSQL.
- `PG_SCHEMA` — схема, в якій застосунок створює таблиці `products`, `orders`, `expenses` (за замовчуванням `drop_crm`).
- `PG_SSL_VERIFY=false` — необов'язково, лише для Android: вимикає перевірку TLS-сертифіката сервера БД.

Файли `.env`, `db_config.json` та `aiven_config.json` містять секрети й додані в `.gitignore`. Не комітьте їх.

## Запуск десктопного застосунку

Потрібен [uv](https://docs.astral.sh/uv/). З кореня репозиторію:

```bash
uv run --project desktop_crm python -m desktop_crm
```

У Linux можна скористатися скриптом `Облік замовлень.sh`, він працює з будь-якої директорії.

## Збірка (GitHub Actions)

Збірки запускаються вручну: вкладка **Actions → Run workflow**.

- **Build Desktop App (Windows)**: `.exe` у zip-архіві
- **Build Desktop App (Linux)**: tar.gz із папкою застосунку
- **Build Android APK**: `.apk` як артефакт запуску

Для десктопних збірок можна вказати мітку версії (літери, цифри, `.`, `_`, `-`). Значення за замовчуванням — `dev`.

## Розробка

```bash
pip install ruff pytest
ruff check .
pytest -q
```

Те саме виконує воркфлоу **CI** на кожен push у `main` та кожен pull request.
