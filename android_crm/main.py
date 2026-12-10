import json
import os
import re
import ssl
from datetime import date, datetime
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

import flet as ft
import pg8000.dbapi
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")


def _resolve_config_dir() -> Path:
    for env_key in ("FLET_APP_STORAGE_DATA", "FLET_APP_STORAGE_TEMP"):
        val = os.getenv(env_key, "").strip()
        if val:
            p = Path(val)
            p.mkdir(parents=True, exist_ok=True)
            return p
    return BASE_DIR


CONFIG_DIR = _resolve_config_dir()
CONFIG_FILE = CONFIG_DIR / "db_config.json"
LEGACY_CONFIG_FILE = BASE_DIR / "aiven_config.json"

ORDER_STATUSES = [
    "Нове (очікує ТТН/аванс)",
    "Передано дропу",
    "У дорозі",
    "Отримано (чекаємо виплату)",
    "Закрито (маржу виплачено)",
    "Повернення / Відмова",
]

DELIVERY_TYPES = [
    "OLX Доставка",
    "Післяплата (аванс 150 грн)",
    "Повна передоплата",
]

PERIOD_MODES = [
    "За весь час",
    "За поточний місяць",
    "За поточний квартал",
    "За поточний рік",
    "За обрані дати",
]


def normalize_dsn(raw_url: str) -> str:
    url = (raw_url or "").strip()
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://") :]
    return url


def sanitize_schema(raw_schema: str) -> str:
    s = (raw_schema or "drop_crm").strip()
    return s if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", s) else "drop_crm"


def _load_saved_config() -> tuple[str, str]:
    default_dsn = os.getenv("DATABASE_URL", "")
    default_schema = os.getenv("PG_SCHEMA", "drop_crm")
    for cfg_path in (CONFIG_FILE, LEGACY_CONFIG_FILE):
        if cfg_path.is_file():
            try:
                data = json.loads(cfg_path.read_text(encoding="utf-8"))
                return (
                    normalize_dsn(str(data.get("dsn") or default_dsn)),
                    sanitize_schema(str(data.get("schema") or default_schema)),
                )
            except Exception:
                pass
    return normalize_dsn(default_dsn), sanitize_schema(default_schema)


def _save_config(dsn: str, schema: str) -> None:
    CONFIG_FILE.write_text(
        json.dumps(
            {"dsn": normalize_dsn(dsn), "schema": sanitize_schema(schema)},
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )


def format_db_error(exc: Exception) -> str:
    raw = str(exc)
    if "42501" in raw or "permission denied" in raw.lower():
        return f"Недостатньо прав у ролі БД (42501). Перевірте роль/власника бази та права на схему. Деталі: {raw}"
    if "CERTIFICATE_VERIFY_FAILED" in raw or "certificate verify failed" in raw.lower():
        return (
            "Не вдалося перевірити TLS-сертифікат сервера БД. Для БД зі власним центром сертифікації "
            "додайте sslrootcert=<шлях до .pem> у DATABASE_URL; лише для тестів перевірку можна "
            f"вимкнути змінною PG_SSL_VERIFY=false. Деталі: {raw}"
        )
    return f"Помилка БД: {raw}"


def calc_olx_fee(sell_price: float, delivery_type: str) -> float:
    if delivery_type == "OLX Доставка" and sell_price > 0:
        return round(sell_price * 0.02 + 20.0, 2)
    return 0.0


def calc_order_profit(
    status: str,
    delivery_type: str,
    qty: int,
    drop_price: float,
    sell_price: float,
    olx_fee: float,
    prepayment: float,
    return_loss: float,
) -> float:
    if status == "Повернення / Відмова":
        if delivery_type == "OLX Доставка":
            return 0.0
        return round(prepayment - return_loss, 2)
    return round((sell_price - drop_price) * qty - olx_fee, 2)


def parse_record_date(created_at: str) -> date | None:
    raw = str(created_at or "").strip()
    if len(raw) >= 10:
        try:
            return datetime.strptime(raw[:10], "%Y-%m-%d").date()
        except ValueError:
            return None
    return None


def parse_filter_date(raw_val: str) -> date | None:
    s = (raw_val or "").strip()
    if not s:
        return None
    try:
        return datetime.strptime(s[:10], "%Y-%m-%d").date()
    except ValueError:
        return None


def in_period(created_at: str, mode: str, custom_from: date | None = None, custom_to: date | None = None) -> bool:
    if mode == "За весь час":
        return True
    rec_d = parse_record_date(created_at)
    if rec_d is None:
        return False
    today = date.today()
    if mode == "За поточний місяць":
        start, end = date(today.year, today.month, 1), today
    elif mode == "За поточний квартал":
        q_month = ((today.month - 1) // 3) * 3 + 1
        start, end = date(today.year, q_month, 1), today
    elif mode == "За поточний рік":
        start, end = date(today.year, 1, 1), today
    elif mode == "За обрані дати":
        start = custom_from or date(today.year, today.month, 1)
        end = custom_to or today
        if start > end:
            start, end = end, start
    else:
        return True
    return start <= rec_d <= end


def _rows_to_dicts(cursor) -> list[dict]:
    if not cursor.description:
        return []
    cols = [col[0] for col in cursor.description]
    return [dict(zip(cols, row)) for row in cursor.fetchall()]


def _to_float(val, default: float = 0.0) -> float:
    try:
        return float(str(val).replace(",", ".").strip())
    except Exception:
        return default


def _to_int(val, default: int = 1) -> int:
    try:
        return int(float(str(val).replace(",", ".").strip()))
    except Exception:
        return default


def _build_ssl_context(query: dict[str, list[str]]) -> ssl.SSLContext:
    """TLS-контекст для підключення до БД з перевіркою сертифіката сервера.

    Порядок вибору довірених сертифікатів:
      1. sslrootcert=<шлях> у DATABASE_URL (власний CA, наприклад Aiven);
      2. пакет certifi (Neon та більшість хмарних БД із публічними сертифікатами);
      3. системне сховище Python.

    Перевірку можна свідомо вимкнути змінною середовища PG_SSL_VERIFY=false.
    """
    if os.getenv("PG_SSL_VERIFY", "true").strip().lower() in ("0", "false", "no", "off"):
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        return ctx

    root_cert = (query.get("sslrootcert", [""])[0] or "").strip()
    if root_cert:
        cert_path = Path(root_cert).expanduser()
        if not cert_path.is_absolute():
            cert_path = BASE_DIR / cert_path
        if not cert_path.is_file():
            raise ValueError(f"Файл сертифіката sslrootcert не знайдено: {cert_path}")
        return ssl.create_default_context(cafile=str(cert_path))

    try:
        import certifi

        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        return ssl.create_default_context()


class PgClient:
    def __init__(self, dsn: str, schema: str = "drop_crm") -> None:
        self.dsn = normalize_dsn(dsn)
        self.schema = sanitize_schema(schema)
        self._schema_initialized = False

    def _open_conn(self):
        parsed = urlparse(self.dsn)
        if not parsed.hostname:
            raise ValueError("Некоректний DATABASE_URL: відсутній хост")

        query = parse_qs(parsed.query)
        ssl_mode = (query.get("sslmode", [""])[0] or "").lower()
        host_l = parsed.hostname.lower()
        if ssl_mode == "disable":
            use_ssl = False
        elif ssl_mode in ("require", "verify-ca", "verify-full", "prefer", "allow"):
            use_ssl = True
        else:
            use_ssl = ("aivencloud.com" in host_l) or ("neon.tech" in host_l)

        ssl_ctx = _build_ssl_context(query) if use_ssl else None

        db_name = (parsed.path or "/postgres").lstrip("/") or "postgres"

        return pg8000.dbapi.connect(
            user=unquote(parsed.username or ""),
            password=unquote(parsed.password or ""),
            host=parsed.hostname,
            port=parsed.port or 5432,
            database=db_name,
            ssl_context=ssl_ctx,
            timeout=15,
        )

    def ensure_schema(self) -> None:
        if self._schema_initialized:
            return
        conn = self._open_conn()
        cur = conn.cursor()
        try:
            cur.execute(f"CREATE SCHEMA IF NOT EXISTS {self.schema};")
            cur.execute(
                f"""
                CREATE TABLE IF NOT EXISTS {self.schema}.products (
                    id SERIAL PRIMARY KEY,
                    sku TEXT NOT NULL DEFAULT '',
                    name TEXT NOT NULL,
                    drop_price DOUBLE PRECISION NOT NULL DEFAULT 0,
                    sell_price DOUBLE PRECISION NOT NULL DEFAULT 0,
                    notes TEXT NOT NULL DEFAULT ''
                );
                CREATE TABLE IF NOT EXISTS {self.schema}.orders (
                    id SERIAL PRIMARY KEY,
                    created_at TEXT NOT NULL,
                    product_id INTEGER REFERENCES {self.schema}.products(id) ON DELETE SET NULL,
                    product_name TEXT NOT NULL,
                    sku TEXT NOT NULL DEFAULT '',
                    qty INTEGER NOT NULL DEFAULT 1,
                    delivery_type TEXT NOT NULL,
                    status TEXT NOT NULL,
                    ttn TEXT NOT NULL DEFAULT '',
                    drop_order_id TEXT NOT NULL DEFAULT '',
                    client_info TEXT NOT NULL DEFAULT '',
                    drop_price DOUBLE PRECISION NOT NULL DEFAULT 0,
                    sell_price DOUBLE PRECISION NOT NULL DEFAULT 0,
                    olx_fee DOUBLE PRECISION NOT NULL DEFAULT 0,
                    prepayment DOUBLE PRECISION NOT NULL DEFAULT 0,
                    return_loss DOUBLE PRECISION NOT NULL DEFAULT 0,
                    net_profit DOUBLE PRECISION NOT NULL DEFAULT 0,
                    notes TEXT NOT NULL DEFAULT ''
                );
                CREATE TABLE IF NOT EXISTS {self.schema}.expenses (
                    id SERIAL PRIMARY KEY,
                    created_at TEXT NOT NULL,
                    category TEXT NOT NULL,
                    amount DOUBLE PRECISION NOT NULL DEFAULT 0,
                    description TEXT NOT NULL DEFAULT ''
                );
                """
            )
            conn.commit()
            self._schema_initialized = True
        finally:
            cur.close()
            conn.close()

    def fetch_all(self) -> tuple[list[dict], list[dict], list[dict]]:
        self.ensure_schema()
        conn = self._open_conn()
        cur = conn.cursor()
        try:
            cur.execute(f"SELECT * FROM {self.schema}.orders ORDER BY id DESC")
            orders = _rows_to_dicts(cur)
            cur.execute(f"SELECT * FROM {self.schema}.products ORDER BY id DESC")
            products = _rows_to_dicts(cur)
            cur.execute(f"SELECT * FROM {self.schema}.expenses ORDER BY id DESC")
            expenses = _rows_to_dicts(cur)
        finally:
            cur.close()
            conn.close()
        return orders, products, expenses

    def insert_order(self, d: dict) -> None:
        self.ensure_schema()
        conn = self._open_conn()
        cur = conn.cursor()
        try:
            cur.execute(
                f"""INSERT INTO {self.schema}.orders (
                    created_at, product_id, product_name, sku, qty, delivery_type,
                    status, ttn, drop_order_id, client_info, drop_price, sell_price,
                    olx_fee, prepayment, return_loss, net_profit, notes
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                (
                    datetime.now().strftime("%Y-%m-%d %H:%M"),
                    d.get("product_id"),
                    d["product_name"],
                    d["sku"],
                    d["qty"],
                    d["delivery_type"],
                    d["status"],
                    d["ttn"],
                    d["drop_order_id"],
                    d["client_info"],
                    d["drop_price"],
                    d["sell_price"],
                    d["olx_fee"],
                    d["prepayment"],
                    d["return_loss"],
                    d["net_profit"],
                    d["notes"],
                ),
            )
            conn.commit()
        finally:
            cur.close()
            conn.close()

    def update_order(self, order_id: int, d: dict) -> None:
        self.ensure_schema()
        conn = self._open_conn()
        cur = conn.cursor()
        try:
            cur.execute(
                f"""UPDATE {self.schema}.orders SET
                    product_id=%s, product_name=%s, sku=%s, qty=%s, delivery_type=%s,
                    status=%s, ttn=%s, drop_order_id=%s, client_info=%s, drop_price=%s,
                    sell_price=%s, olx_fee=%s, prepayment=%s, return_loss=%s, net_profit=%s, notes=%s
                    WHERE id=%s""",
                (
                    d.get("product_id"),
                    d["product_name"],
                    d["sku"],
                    d["qty"],
                    d["delivery_type"],
                    d["status"],
                    d["ttn"],
                    d["drop_order_id"],
                    d["client_info"],
                    d["drop_price"],
                    d["sell_price"],
                    d["olx_fee"],
                    d["prepayment"],
                    d["return_loss"],
                    d["net_profit"],
                    d["notes"],
                    order_id,
                ),
            )
            conn.commit()
        finally:
            cur.close()
            conn.close()

    def delete_order(self, order_id: int) -> None:
        self.ensure_schema()
        conn = self._open_conn()
        cur = conn.cursor()
        try:
            cur.execute(f"DELETE FROM {self.schema}.orders WHERE id = %s", (order_id,))
            conn.commit()
        finally:
            cur.close()
            conn.close()

    def insert_product(self, d: dict) -> None:
        self.ensure_schema()
        conn = self._open_conn()
        cur = conn.cursor()
        try:
            cur.execute(
                f"INSERT INTO {self.schema}.products (sku, name, drop_price, sell_price, notes) VALUES (%s, %s, %s, %s, %s)",
                (d["sku"], d["name"], d["drop_price"], d["sell_price"], d["notes"]),
            )
            conn.commit()
        finally:
            cur.close()
            conn.close()

    def update_product(self, prod_id: int, d: dict) -> None:
        self.ensure_schema()
        conn = self._open_conn()
        cur = conn.cursor()
        try:
            cur.execute(
                f"UPDATE {self.schema}.products SET sku=%s, name=%s, drop_price=%s, sell_price=%s, notes=%s WHERE id=%s",
                (d["sku"], d["name"], d["drop_price"], d["sell_price"], d["notes"], prod_id),
            )
            conn.commit()
        finally:
            cur.close()
            conn.close()

    def delete_product(self, prod_id: int) -> None:
        self.ensure_schema()
        conn = self._open_conn()
        cur = conn.cursor()
        try:
            cur.execute(f"DELETE FROM {self.schema}.products WHERE id = %s", (prod_id,))
            conn.commit()
        finally:
            cur.close()
            conn.close()

    def insert_expense(self, d: dict) -> None:
        self.ensure_schema()
        conn = self._open_conn()
        cur = conn.cursor()
        try:
            cur.execute(
                f"INSERT INTO {self.schema}.expenses (created_at, category, amount, description) VALUES (%s, %s, %s, %s)",
                (
                    d.get("created_at") or datetime.now().strftime("%Y-%m-%d %H:%M"),
                    d["category"],
                    d["amount"],
                    d["description"],
                ),
            )
            conn.commit()
        finally:
            cur.close()
            conn.close()

    def update_expense(self, exp_id: int, d: dict) -> None:
        self.ensure_schema()
        conn = self._open_conn()
        cur = conn.cursor()
        try:
            cur.execute(
                f"UPDATE {self.schema}.expenses SET created_at=%s, category=%s, amount=%s, description=%s WHERE id=%s",
                (d["created_at"], d["category"], d["amount"], d["description"], exp_id),
            )
            conn.commit()
        finally:
            cur.close()
            conn.close()

    def delete_expense(self, exp_id: int) -> None:
        self.ensure_schema()
        conn = self._open_conn()
        cur = conn.cursor()
        try:
            cur.execute(f"DELETE FROM {self.schema}.expenses WHERE id = %s", (exp_id,))
            conn.commit()
        finally:
            cur.close()
            conn.close()


def _kpi_box(title: str, value_ctrl: ft.Text) -> ft.Container:
    return ft.Container(
        expand=True,
        height=72,
        padding=8,
        bgcolor=ft.Colors.GREY_900,
        border_radius=8,
        content=ft.Column(
            [
                ft.Text(title, size=11, color=ft.Colors.GREY_400, max_lines=1, overflow=ft.TextOverflow.ELLIPSIS),
                value_ctrl,
            ],
            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
            spacing=2,
        ),
    )


def main(page: ft.Page) -> None:
    page.title = "Drop CRM (OLX + PostgreSQL)"
    page.theme_mode = ft.ThemeMode.DARK
    page.padding = 12
    page.scroll = ft.ScrollMode.AUTO

    for icon_candidate in (
        BASE_DIR / "assets" / "icon.png",
        BASE_DIR.parent / "assets" / "icon.png",
    ):
        if icon_candidate.is_file():
            page.window.icon = str(icon_candidate)
            break

    saved_dsn, saved_schema = _load_saved_config()
    client: PgClient | None = PgClient(saved_dsn, saved_schema) if saved_dsn.strip() else None

    orders_cache: list[dict] = []
    products_cache: list[dict] = []
    expenses_cache: list[dict] = []

    current_tab = 0
    current_period = "За весь час"
    today_obj = date.today()
    custom_from_str = date(today_obj.year, today_obj.month, 1).isoformat()
    custom_to_str = today_obj.isoformat()
    status_filter = "Усі статуси"
    search_query = ""

    status_banner = ft.Text(
        "БД: не налаштовано (перейдіть у вкладку БД)",
        size=11,
        color=ft.Colors.GREY_400,
    )

    def notify(msg: str, is_error: bool = False) -> None:
        status_banner.value = msg
        status_banner.color = ft.Colors.RED_400 if is_error else ft.Colors.GREEN_400
        page.update()

    def close_dialog(dlg: ft.AlertDialog) -> None:
        try:
            if hasattr(page, "pop_dialog"):
                page.pop_dialog()
                page.update()
                return
        except Exception:
            pass
        dlg.open = False
        if dlg in page.overlay:
            page.overlay.remove(dlg)
        page.update()

    def show_dialog(dlg: ft.AlertDialog) -> None:
        try:
            if hasattr(page, "show_dialog"):
                page.show_dialog(dlg)
                page.update()
                return
        except Exception:
            pass
        if dlg not in page.overlay:
            page.overlay.append(dlg)
        dlg.open = True
        page.update()

    kpi_profit = ft.Text("+0.00 грн", size=14, weight=ft.FontWeight.BOLD, color=ft.Colors.GREEN_400, max_lines=1)
    kpi_frozen = ft.Text("0.00 грн", size=14, weight=ft.FontWeight.BOLD, color=ft.Colors.AMBER_400, max_lines=1)
    kpi_in_work = ft.Text("0.00 грн", size=14, weight=ft.FontWeight.BOLD, color=ft.Colors.CYAN_300, max_lines=1)
    kpi_turnover = ft.Text("0 грн", size=14, weight=ft.FontWeight.BOLD, color=ft.Colors.PURPLE_300, max_lines=1)
    kpi_buyout = ft.Text("100% (0/0)", size=14, weight=ft.FontWeight.BOLD, color=ft.Colors.GREY_200, max_lines=1)

    custom_dates_row = ft.Row(visible=False, spacing=8)
    content_col = ft.Column(spacing=10, expand=True)

    def recalc_kpis() -> None:
        d_from = parse_filter_date(custom_from_str)
        d_to = parse_filter_date(custom_to_str)

        f_orders = [
            o for o in orders_cache if in_period(str(o.get("created_at", "")), current_period, d_from, d_to)
        ]
        f_expenses = [
            e for e in expenses_cache if in_period(str(e.get("created_at", "")), current_period, d_from, d_to)
        ]

        exp_sum = sum(float(e.get("amount", 0)) for e in f_expenses)
        paid = sum(float(o.get("net_profit", 0)) for o in f_orders if o.get("status") == "Закрито (маржу виплачено)")
        ret = sum(float(o.get("net_profit", 0)) for o in f_orders if o.get("status") == "Повернення / Відмова")
        net_hand = paid + ret - exp_sum

        frozen = sum(float(o.get("net_profit", 0)) for o in f_orders if o.get("status") == "Отримано (чекаємо виплату)")
        in_work = sum(
            float(o.get("net_profit", 0))
            for o in f_orders
            if o.get("status") in ("Нове (очікує ТТН/аванс)", "Передано дропу", "У дорозі")
        )
        turnover = sum(
            float(o.get("sell_price", 0)) * int(o.get("qty", 1))
            for o in f_orders
            if o.get("status") in ("Отримано (чекаємо виплату)", "Закрито (маржу виплачено)")
        )

        completed = sum(
            1 for o in f_orders if o.get("status") in ("Отримано (чекаємо виплату)", "Закрито (маржу виплачено)")
        )
        returned = sum(1 for o in f_orders if o.get("status") == "Повернення / Відмова")
        total_finished = completed + returned
        buyout_pct = (completed / total_finished * 100.0) if total_finished > 0 else 100.0

        kpi_profit.value = f"{net_hand:+.2f} грн"
        kpi_profit.color = ft.Colors.GREEN_400 if net_hand >= 0 else ft.Colors.RED_400
        kpi_frozen.value = f"{frozen:.2f} грн"
        kpi_in_work.value = f"{in_work:.2f} грн"
        kpi_turnover.value = f"{turnover:.0f} грн"
        kpi_buyout.value = f"{buyout_pct:.0f}% ({completed}/{total_finished})"

    def format_drop_text(o: dict) -> str:
        total_sell = float(o.get("sell_price", 0)) * int(o.get("qty", 1))
        prepay = float(o.get("prepayment", 0))
        if o.get("delivery_type") == "OLX Доставка":
            pay_line = f"Зовнішня ТТН (OLX Доставка): {o.get('ttn') or 'ВКАЗАТИ ТТН'}"
        elif o.get("delivery_type") == "Післяплата (аванс 150 грн)":
            cod = max(0.0, total_sell - prepay)
            pay_line = f"Післяплата (наложка): {cod:.0f} грн (аванс {prepay:.0f} грн отримано)"
        else:
            pay_line = "Повна оплата (без післяплати)"

        return (
            f"Замовлення для відправки (dropt.in.ua):\n"
            f"• Товар: [{o.get('sku', '')}] {o.get('product_name', '')} — {o.get('qty', 1)} шт.\n"
            f"• Оплата/ТТН: {pay_line}\n"
            f"• Отримувач: {o.get('client_info') or '—'}\n"
            f"• Примітка: {o.get('notes') or 'Перевірити комплектність перед відправкою'}"
        )

    def open_drop_copy_dialog(o: dict) -> None:
        txt = format_drop_text(o)
        copied = False
        try:
            clip = getattr(page, "clipboard", None)
            if clip is not None and hasattr(clip, "set"):
                clip.set(txt)
                copied = True
        except Exception:
            copied = False

        tf_box = ft.TextField(value=txt, multiline=True, min_rows=6, max_rows=10, read_only=True)
        dlg = ft.AlertDialog(
            title=ft.Text(f"Заявка дропу #{o['id']}"),
            content=ft.Column(
                [
                    ft.Text(
                        "Скопійовано у буфер обміну." if copied else "Виділіть текст нижче та скопіюйте:",
                        size=12,
                        color=ft.Colors.GREEN_400 if copied else ft.Colors.AMBER_400,
                    ),
                    tf_box,
                ],
                tight=True,
                spacing=8,
            ),
            actions=[ft.FilledButton("Закрити", on_click=lambda _, d=None: close_dialog(dlg))],
        )
        show_dialog(dlg)

    def open_order_form(existing: dict | None = None) -> None:
        prod_options = [ft.dropdown.Option("manual", "— Ввести вручну —")]
        prod_map: dict[str, dict] = {}
        for p in products_cache:
            key = str(p["id"])
            prod_map[key] = p
            prod_options.append(ft.dropdown.Option(key, f"[{p['sku']}] {p['name']} ({float(p['sell_price']):.0f} грн)"))

        init_prod_key = "manual"
        if existing and existing.get("product_id") is not None and str(existing["product_id"]) in prod_map:
            init_prod_key = str(existing["product_id"])

        dd_prod = ft.Dropdown(label="Шаблон з каталогу", value=init_prod_key, options=prod_options)
        tf_sku = ft.TextField(label="Артикул дропа", value=str(existing.get("sku", "")) if existing else "")
        tf_name = ft.TextField(label="Назва товару", value=str(existing.get("product_name", "")) if existing else "")
        tf_qty = ft.TextField(
            label="Кількість",
            value=str(existing.get("qty", 1)) if existing else "1",
            keyboard_type=ft.KeyboardType.NUMBER,
        )
        dd_deliv = ft.Dropdown(
            label="Тип угоди",
            value=str(existing.get("delivery_type", DELIVERY_TYPES[0])) if existing else DELIVERY_TYPES[0],
            options=[ft.dropdown.Option(d) for d in DELIVERY_TYPES],
        )
        dd_status = ft.Dropdown(
            label="Статус",
            value=str(existing.get("status", ORDER_STATUSES[0])) if existing else ORDER_STATUSES[0],
            options=[ft.dropdown.Option(s) for s in ORDER_STATUSES],
        )
        tf_ttn = ft.TextField(label="ТТН (Нова/Укрпошта)", value=str(existing.get("ttn", "")) if existing else "")
        tf_drop_id = ft.TextField(
            label="№ замовлення дропа",
            value=str(existing.get("drop_order_id", "")) if existing else "",
        )
        tf_client = ft.TextField(
            label="Дані отримувача",
            value=str(existing.get("client_info", "")) if existing else "",
        )
        tf_drop_p = ft.TextField(
            label="Ціна закупки (1 шт)",
            value=str(existing.get("drop_price", 0)) if existing else "0",
            keyboard_type=ft.KeyboardType.NUMBER,
        )
        tf_sell_p = ft.TextField(
            label="Ціна продажу (1 шт)",
            value=str(existing.get("sell_price", 0)) if existing else "0",
            keyboard_type=ft.KeyboardType.NUMBER,
        )
        tf_fee = ft.TextField(
            label="Комісія OLX",
            value=str(existing.get("olx_fee", 0)) if existing else "0",
            keyboard_type=ft.KeyboardType.NUMBER,
        )
        tf_prepay = ft.TextField(
            label="Аванс від клієнта",
            value=str(existing.get("prepayment", 0)) if existing else "0",
            keyboard_type=ft.KeyboardType.NUMBER,
        )
        tf_loss = ft.TextField(
            label="Втрати на доставці (при відмові)",
            value=str(existing.get("return_loss", 0)) if existing else "0",
            keyboard_type=ft.KeyboardType.NUMBER,
        )
        tf_notes = ft.TextField(label="Примітка", value=str(existing.get("notes", "")) if existing else "")

        profit_preview = ft.Text("Чистий результат: +0.00 грн", weight=ft.FontWeight.BOLD, color=ft.Colors.CYAN_300)

        def recompute_preview(_=None) -> None:
            qty = max(1, _to_int(tf_qty.value, 1))
            net = calc_order_profit(
                status=dd_status.value or ORDER_STATUSES[0],
                delivery_type=dd_deliv.value or DELIVERY_TYPES[0],
                qty=qty,
                drop_price=_to_float(tf_drop_p.value, 0.0),
                sell_price=_to_float(tf_sell_p.value, 0.0),
                olx_fee=_to_float(tf_fee.value, 0.0),
                prepayment=_to_float(tf_prepay.value, 0.0),
                return_loss=_to_float(tf_loss.value, 0.0),
            )
            profit_preview.value = f"Чистий результат по угоді: {net:+.2f} грн"
            profit_preview.color = ft.Colors.GREEN_400 if net >= 0 else ft.Colors.RED_400
            page.update()

        def on_prod_change(_):
            p = prod_map.get(dd_prod.value or "")
            if p:
                tf_sku.value = str(p.get("sku", ""))
                tf_name.value = str(p.get("name", ""))
                tf_drop_p.value = str(p.get("drop_price", 0))
                tf_sell_p.value = str(p.get("sell_price", 0))
                qty = max(1, _to_int(tf_qty.value, 1))
                tf_fee.value = str(calc_olx_fee(_to_float(tf_sell_p.value, 0.0) * qty, dd_deliv.value or DELIVERY_TYPES[0]))
            recompute_preview()

        def on_deliv_or_price_change(_):
            d_type = dd_deliv.value or DELIVERY_TYPES[0]
            qty = max(1, _to_int(tf_qty.value, 1))
            total_sell = _to_float(tf_sell_p.value, 0.0) * qty
            tf_fee.value = str(calc_olx_fee(total_sell, d_type))
            if d_type == "Післяплата (аванс 150 грн)" and _to_float(tf_prepay.value, 0.0) == 0.0:
                tf_prepay.value = "150"
            elif d_type == "OLX Доставка":
                tf_prepay.value = "0"
            recompute_preview()

        dd_prod.on_change = on_prod_change
        dd_deliv.on_change = on_deliv_or_price_change
        tf_sell_p.on_change = on_deliv_or_price_change
        tf_qty.on_change = on_deliv_or_price_change
        dd_status.on_change = recompute_preview
        tf_drop_p.on_change = recompute_preview
        tf_fee.on_change = recompute_preview
        tf_prepay.on_change = recompute_preview
        tf_loss.on_change = recompute_preview

        def save_ord(_):
            if not client:
                notify("Спочатку вкажіть DATABASE_URL у налаштуваннях БД", is_error=True)
                return
            name_val = (tf_name.value or "").strip()
            if not name_val:
                notify("Вкажіть назву товару", is_error=True)
                return
            try:
                qty = max(1, _to_int(tf_qty.value, 1))
                d_type = dd_deliv.value or DELIVERY_TYPES[0]
                status = dd_status.value or ORDER_STATUSES[0]
                drop_p = _to_float(tf_drop_p.value, 0.0)
                sell_p = _to_float(tf_sell_p.value, 0.0)
                fee_p = _to_float(tf_fee.value, 0.0)
                prepay_p = _to_float(tf_prepay.value, 0.0)
                loss_p = _to_float(tf_loss.value, 0.0)
                net_p = calc_order_profit(status, d_type, qty, drop_p, sell_p, fee_p, prepay_p, loss_p)
                prod_id = int(dd_prod.value) if (dd_prod.value in prod_map) else None

                payload = {
                    "product_id": prod_id,
                    "sku": (tf_sku.value or "").strip(),
                    "product_name": name_val,
                    "qty": qty,
                    "delivery_type": d_type,
                    "status": status,
                    "ttn": (tf_ttn.value or "").strip(),
                    "drop_order_id": (tf_drop_id.value or "").strip(),
                    "client_info": (tf_client.value or "").strip(),
                    "drop_price": drop_p,
                    "sell_price": sell_p,
                    "olx_fee": fee_p,
                    "prepayment": prepay_p,
                    "return_loss": loss_p,
                    "net_profit": net_p,
                    "notes": (tf_notes.value or "").strip(),
                }
                if existing:
                    client.update_order(int(existing["id"]), payload)
                else:
                    client.insert_order(payload)
                close_dialog(dlg)
                refresh_data()
                notify("Замовлення збережено")
            except Exception as ex:
                notify(format_db_error(ex), is_error=True)

        recompute_preview()
        dlg = ft.AlertDialog(
            title=ft.Text(f"Редагування замовлення #{existing['id']}" if existing else "Нове замовлення"),
            content=ft.Column(
                [
                    dd_prod,
                    tf_sku,
                    tf_name,
                    tf_qty,
                    dd_deliv,
                    dd_status,
                    tf_ttn,
                    tf_drop_id,
                    tf_client,
                    tf_drop_p,
                    tf_sell_p,
                    tf_fee,
                    tf_prepay,
                    tf_loss,
                    tf_notes,
                    profit_preview,
                ],
                tight=True,
                scroll=ft.ScrollMode.AUTO,
                height=440,
                spacing=8,
            ),
            actions=[
                ft.TextButton("Скасувати", on_click=lambda _: close_dialog(dlg)),
                ft.FilledButton("Зберегти", on_click=save_ord),
            ],
        )
        show_dialog(dlg)

    def confirm_delete_order(order_id: int) -> None:
        def do_del(_):
            close_dialog(dlg)
            if client:
                try:
                    client.delete_order(order_id)
                    refresh_data()
                    notify(f"Замовлення #{order_id} видалено")
                except Exception as ex:
                    notify(format_db_error(ex), is_error=True)

        dlg = ft.AlertDialog(
            title=ft.Text("Підтвердження"),
            content=ft.Text(f"Видалити замовлення #{order_id}?"),
            actions=[
                ft.TextButton("Скасувати", on_click=lambda _: close_dialog(dlg)),
                ft.FilledButton("Видалити", bgcolor=ft.Colors.RED_700, on_click=do_del),
            ],
        )
        show_dialog(dlg)

    def open_product_form(existing: dict | None = None) -> None:
        tf_sku = ft.TextField(label="Артикул (dropt.in.ua)", value=str(existing.get("sku", "")) if existing else "")
        tf_name = ft.TextField(label="Назва товару", value=str(existing.get("name", "")) if existing else "")
        tf_drop = ft.TextField(
            label="Ціна закупки (дроп)",
            value=str(existing.get("drop_price", 0)) if existing else "0",
            keyboard_type=ft.KeyboardType.NUMBER,
        )
        tf_sell = ft.TextField(
            label="Ціна продажу (OLX)",
            value=str(existing.get("sell_price", 0)) if existing else "0",
            keyboard_type=ft.KeyboardType.NUMBER,
        )
        tf_notes = ft.TextField(label="Примітка", value=str(existing.get("notes", "")) if existing else "")

        def save_p(_):
            if not client:
                notify("Спочатку вкажіть DATABASE_URL у налаштуваннях БД", is_error=True)
                return
            name_val = (tf_name.value or "").strip()
            if not name_val:
                notify("Вкажіть назву товару", is_error=True)
                return
            try:
                payload = {
                    "sku": (tf_sku.value or "").strip(),
                    "name": name_val,
                    "drop_price": _to_float(tf_drop.value, 0.0),
                    "sell_price": _to_float(tf_sell.value, 0.0),
                    "notes": (tf_notes.value or "").strip(),
                }
                if existing:
                    client.update_product(int(existing["id"]), payload)
                else:
                    client.insert_product(payload)
                close_dialog(dlg)
                refresh_data()
                notify("Товар збережено")
            except Exception as ex:
                notify(format_db_error(ex), is_error=True)

        dlg = ft.AlertDialog(
            title=ft.Text("Редагування товару" if existing else "Новий товар у каталозі"),
            content=ft.Column([tf_sku, tf_name, tf_drop, tf_sell, tf_notes], tight=True, spacing=8),
            actions=[
                ft.TextButton("Скасувати", on_click=lambda _: close_dialog(dlg)),
                ft.FilledButton("Зберегти", on_click=save_p),
            ],
        )
        show_dialog(dlg)

    def confirm_delete_product(prod_id: int) -> None:
        def do_del(_):
            close_dialog(dlg)
            if client:
                try:
                    client.delete_product(prod_id)
                    refresh_data()
                    notify("Товар видалено")
                except Exception as ex:
                    notify(format_db_error(ex), is_error=True)

        dlg = ft.AlertDialog(
            title=ft.Text("Підтвердження"),
            content=ft.Text("Видалити товар із каталогу?"),
            actions=[
                ft.TextButton("Скасувати", on_click=lambda _: close_dialog(dlg)),
                ft.FilledButton("Видалити", bgcolor=ft.Colors.RED_700, on_click=do_del),
            ],
        )
        show_dialog(dlg)

    def open_expense_form(existing: dict | None = None) -> None:
        tf_dt = ft.TextField(
            label="Дата та час (РРРР-ММ-ДД ГГ:ХХ)",
            value=str(existing.get("created_at", "")) if existing else datetime.now().strftime("%Y-%m-%d %H:%M"),
        )
        tf_cat = ft.TextField(
            label="Категорія витрат",
            value=str(existing.get("category", "Реклама / Підняття OLX")) if existing else "Реклама / Підняття OLX",
        )
        tf_amt = ft.TextField(
            label="Сума (грн)",
            value=str(existing.get("amount", "")) if existing else "",
            keyboard_type=ft.KeyboardType.NUMBER,
        )
        tf_desc = ft.TextField(
            label="Коментар / опис",
            value=str(existing.get("description", "")) if existing else "",
        )

        def save_e(_):
            if not client:
                notify("Спочатку вкажіть DATABASE_URL у налаштуваннях БД", is_error=True)
                return
            dt_val = (tf_dt.value or "").strip()
            if parse_record_date(dt_val) is None:
                notify("Вкажіть коректну дату у форматі РРРР-ММ-ДД ГГ:ХХ", is_error=True)
                return
            cat_val = (tf_cat.value or "").strip()
            if not cat_val:
                notify("Вкажіть категорію витрат", is_error=True)
                return
            amt_val = _to_float(tf_amt.value, 0.0)
            if amt_val <= 0:
                notify("Вкажіть суму більше 0", is_error=True)
                return
            try:
                payload = {
                    "created_at": dt_val,
                    "category": cat_val,
                    "amount": amt_val,
                    "description": (tf_desc.value or "").strip(),
                }
                if existing:
                    client.update_expense(int(existing["id"]), payload)
                else:
                    client.insert_expense(payload)
                close_dialog(dlg)
                refresh_data()
                notify("Витрату збережено")
            except Exception as ex:
                notify(format_db_error(ex), is_error=True)

        dlg = ft.AlertDialog(
            title=ft.Text("Редагування витрати" if existing else "Нова витрата / коригування"),
            content=ft.Column([tf_dt, tf_cat, tf_amt, tf_desc], tight=True, spacing=8),
            actions=[
                ft.TextButton("Скасувати", on_click=lambda _: close_dialog(dlg)),
                ft.FilledButton("Зберегти", on_click=save_e),
            ],
        )
        show_dialog(dlg)

    def confirm_delete_expense(exp_id: int) -> None:
        def do_del(_):
            close_dialog(dlg)
            if client:
                try:
                    client.delete_expense(exp_id)
                    refresh_data()
                    notify("Витрату видалено")
                except Exception as ex:
                    notify(format_db_error(ex), is_error=True)

        dlg = ft.AlertDialog(
            title=ft.Text("Підтвердження"),
            content=ft.Text("Видалити запис про витрату?"),
            actions=[
                ft.TextButton("Скасувати", on_click=lambda _: close_dialog(dlg)),
                ft.FilledButton("Видалити", bgcolor=ft.Colors.RED_700, on_click=do_del),
            ],
        )
        show_dialog(dlg)

    def filtered_orders() -> list[dict]:
        q = search_query.strip().lower()
        res = []
        for o in orders_cache:
            if status_filter != "Усі статуси" and o.get("status") != status_filter:
                continue
            if q:
                hay = " ".join(
                    [
                        str(o.get("product_name", "")),
                        str(o.get("sku", "")),
                        str(o.get("ttn", "")),
                        str(o.get("client_info", "")),
                        str(o.get("drop_order_id", "")),
                    ]
                ).lower()
                if q not in hay:
                    continue
            res.append(o)
        return res

    def render_tab() -> None:
        content_col.controls.clear()

        if current_tab == 0:
            dd_st = ft.Dropdown(
                label="Статус",
                value=status_filter,
                options=[ft.dropdown.Option("Усі статуси")] + [ft.dropdown.Option(s) for s in ORDER_STATUSES],
                expand=True,
            )
            tf_search = ft.TextField(
                label="Пошук (ТТН, арт., товар, клієнт)",
                value=search_query,
                expand=True,
            )

            def on_st_change(e):
                nonlocal status_filter
                status_filter = e.control.value or "Усі статуси"
                render_tab()

            def on_search_change(e):
                nonlocal search_query
                search_query = e.control.value or ""
                render_tab()

            dd_st.on_change = on_st_change
            tf_search.on_change = on_search_change

            content_col.controls.extend(
                [
                    ft.Row([ft.FilledButton("+ Нове замовлення", on_click=lambda _: open_order_form(None))]),
                    ft.Row([dd_st, tf_search], spacing=8),
                ]
            )

            vis_orders = filtered_orders()
            if not vis_orders:
                content_col.controls.append(ft.Text("Замовлень за фільтром немає.", size=12, color=ft.Colors.GREY_400))

            for o in vis_orders:
                net = float(o.get("net_profit", 0))
                qty = int(o.get("qty", 1))
                drop_total = float(o.get("drop_price", 0)) * qty
                sell_total = float(o.get("sell_price", 0)) * qty
                fee_total = float(o.get("olx_fee", 0))

                content_col.controls.append(
                    ft.Card(
                        content=ft.Container(
                            padding=10,
                            content=ft.Column(
                                [
                                    ft.Row(
                                        [
                                            ft.Text(
                                                f"#{o['id']} [{o.get('sku', '')}] {o.get('product_name', '')} ×{qty}",
                                                weight=ft.FontWeight.BOLD,
                                                expand=True,
                                            ),
                                            ft.Text(
                                                f"{net:+.2f} грн",
                                                color=ft.Colors.GREEN_400 if net >= 0 else ft.Colors.RED_400,
                                                weight=ft.FontWeight.BOLD,
                                                max_lines=1,
                                            ),
                                        ],
                                        alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                                        vertical_alignment=ft.CrossAxisAlignment.START,
                                        spacing=8,
                                    ),
                                    ft.Text(
                                        f"Дата: {o.get('created_at', '')} | {o.get('status', '')}",
                                        size=12,
                                        color=ft.Colors.GREY_300,
                                    ),
                                    ft.Text(
                                        f"Тип: {o.get('delivery_type', '')} | Закуп: {drop_total:.0f} | Продаж: {sell_total:.0f} | Комісія: {fee_total:.0f}",
                                        size=12,
                                        color=ft.Colors.GREY_300,
                                    ),
                                    ft.Text(
                                        f"ТТН: {o.get('ttn') or '—'} | № дроп: {o.get('drop_order_id') or '—'}",
                                        size=12,
                                        color=ft.Colors.GREY_400,
                                    ),
                                    ft.Text(
                                        f"Отримувач: {o.get('client_info') or '—'}",
                                        size=12,
                                        color=ft.Colors.GREY_400,
                                    ),
                                    ft.Row(
                                        [
                                            ft.OutlinedButton("Редагувати", on_click=lambda _, item=o: open_order_form(item)),
                                            ft.OutlinedButton("Заявка дропу", on_click=lambda _, item=o: open_drop_copy_dialog(item)),
                                            ft.OutlinedButton("Видалити", on_click=lambda _, oid=int(o["id"]): confirm_delete_order(oid)),
                                        ],
                                        spacing=6,
                                        wrap=True,
                                    ),
                                ],
                                spacing=4,
                            ),
                        )
                    )
                )

        elif current_tab == 1:
            content_col.controls.append(
                ft.Row([ft.FilledButton("+ Додати товар у каталог", on_click=lambda _: open_product_form(None))])
            )
            if not products_cache:
                content_col.controls.append(ft.Text("Каталог порожній.", size=12, color=ft.Colors.GREY_400))
            for p in products_cache:
                sell = float(p.get("sell_price", 0))
                drop = float(p.get("drop_price", 0))
                margin = round(sell - drop - calc_olx_fee(sell, "OLX Доставка"), 2)
                content_col.controls.append(
                    ft.Card(
                        content=ft.Container(
                            padding=10,
                            content=ft.Column(
                                [
                                    ft.Text(f"[{p.get('sku', '')}] {p.get('name', '')}", weight=ft.FontWeight.BOLD),
                                    ft.Text(
                                        f"Закупка: {drop:.2f} грн | Продаж OLX: {sell:.2f} грн | Маржа: {margin:+.2f} грн",
                                        size=12,
                                        color=ft.Colors.GREEN_400 if margin > 0 else ft.Colors.RED_400,
                                    ),
                                    ft.Text(f"Примітка: {p.get('notes') or '—'}", size=12, color=ft.Colors.GREY_400),
                                    ft.Row(
                                        [
                                            ft.OutlinedButton("Редагувати", on_click=lambda _, item=p: open_product_form(item)),
                                            ft.OutlinedButton("Видалити", on_click=lambda _, pid=int(p["id"]): confirm_delete_product(pid)),
                                        ],
                                        spacing=6,
                                        wrap=True,
                                    ),
                                ],
                                spacing=4,
                            ),
                        )
                    )
                )

        elif current_tab == 2:
            exp_total = sum(float(e.get("amount", 0)) for e in expenses_cache)
            content_col.controls.append(
                ft.Row(
                    [
                        ft.FilledButton("+ Додати витрату", on_click=lambda _: open_expense_form(None)),
                        ft.Text(f"Усього витрат: {exp_total:.2f} грн", size=12, weight=ft.FontWeight.BOLD, color=ft.Colors.RED_400),
                    ],
                    alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                    wrap=True,
                )
            )
            if not expenses_cache:
                content_col.controls.append(ft.Text("Витрат поки немає.", size=12, color=ft.Colors.GREY_400))
            for e in expenses_cache:
                content_col.controls.append(
                    ft.Card(
                        content=ft.Container(
                            padding=10,
                            content=ft.Column(
                                [
                                    ft.Row(
                                        [
                                            ft.Text(str(e.get("category", "")), weight=ft.FontWeight.BOLD, expand=True),
                                            ft.Text(f"{float(e.get('amount', 0)):.2f} грн", weight=ft.FontWeight.BOLD, color=ft.Colors.RED_400),
                                        ],
                                        alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                                    ),
                                    ft.Text(f"{e.get('created_at', '')} | {e.get('description') or '—'}", size=12, color=ft.Colors.GREY_400),
                                    ft.Row(
                                        [
                                            ft.OutlinedButton("Редагувати", on_click=lambda _, item=e: open_expense_form(item)),
                                            ft.OutlinedButton("Видалити", on_click=lambda _, eid=int(e["id"]): confirm_delete_expense(eid)),
                                        ],
                                        spacing=6,
                                        wrap=True,
                                    ),
                                ],
                                spacing=4,
                            ),
                        )
                    )
                )

        elif current_tab == 3:
            tf_dsn = ft.TextField(
                label="PostgreSQL DATABASE_URL (Neon / Aiven / інше)",
                value=saved_dsn,
                password=True,
                can_reveal_password=True,
            )
            tf_sch = ft.TextField(label="Схема PostgreSQL", value=saved_schema)

            def save_cfg(_):
                nonlocal client, saved_dsn, saved_schema
                saved_dsn = normalize_dsn(tf_dsn.value or "")
                saved_schema = sanitize_schema(tf_sch.value or "drop_crm")
                _save_config(saved_dsn, saved_schema)
                if saved_dsn:
                    client = PgClient(saved_dsn, saved_schema)
                    refresh_data()
                else:
                    client = None
                    notify("Вкажіть DATABASE_URL", is_error=True)

            content_col.controls.extend([tf_dsn, tf_sch, ft.FilledButton("Зберегти та підключити", on_click=save_cfg)])

        page.update()

    def refresh_data() -> None:
        nonlocal orders_cache, products_cache, expenses_cache
        if not client:
            recalc_kpis()
            render_tab()
            notify("Вкажіть DATABASE_URL на вкладці БД", is_error=True)
            return
        try:
            orders_cache, products_cache, expenses_cache = client.fetch_all()
            recalc_kpis()
            render_tab()
            notify(
                f"БД ({client.schema}): замовлень {len(orders_cache)}, товарів {len(products_cache)}, витрат {len(expenses_cache)}",
                is_error=False,
            )
        except Exception as ex:
            recalc_kpis()
            render_tab()
            notify(format_db_error(ex), is_error=True)

    dd_period = ft.Dropdown(
        value=current_period,
        options=[ft.dropdown.Option(m) for m in PERIOD_MODES],
        width=175,
    )

    tf_from = ft.TextField(label="Від (РРРР-ММ-ДД)", value=custom_from_str, expand=True)
    tf_to = ft.TextField(label="До (РРРР-ММ-ДД)", value=custom_to_str, expand=True)

    def on_custom_dates_change(_=None):
        nonlocal custom_from_str, custom_to_str
        custom_from_str = (tf_from.value or "").strip()
        custom_to_str = (tf_to.value or "").strip()
        recalc_kpis()
        page.update()

    tf_from.on_change = on_custom_dates_change
    tf_to.on_change = on_custom_dates_change
    custom_dates_row.controls.extend([tf_from, tf_to])

    def on_period_change(e):
        nonlocal current_period
        current_period = e.control.value or "За весь час"
        custom_dates_row.visible = current_period == "За обрані дати"
        recalc_kpis()
        page.update()

    dd_period.on_change = on_period_change

    def on_nav_change(e):
        nonlocal current_tab
        current_tab = e.control.selected_index
        render_tab()

    page.navigation_bar = ft.NavigationBar(
        selected_index=0,
        on_change=on_nav_change,
        destinations=[
            ft.NavigationBarDestination(icon=ft.Icons.SHOPPING_BAG, label="Замовлення"),
            ft.NavigationBarDestination(icon=ft.Icons.INVENTORY_2, label="Каталог"),
            ft.NavigationBarDestination(icon=ft.Icons.PAYMENTS, label="Витрати"),
            ft.NavigationBarDestination(icon=ft.Icons.STORAGE, label="БД"),
        ],
    )

    page.add(
        ft.Row(
            [
                ft.Text("Drop CRM", size=20, weight=ft.FontWeight.BOLD),
                ft.Row([dd_period, ft.IconButton(icon=ft.Icons.REFRESH, on_click=lambda _: refresh_data())], spacing=4),
            ],
            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
        ),
        custom_dates_row,
        status_banner,
        ft.Row(
            [
                _kpi_box("Прибуток", kpi_profit),
                _kpi_box("Очікується", kpi_frozen),
                _kpi_box("В роботі", kpi_in_work),
            ],
            spacing=8,
        ),
        ft.Row(
            [
                _kpi_box("Оборот", kpi_turnover),
                _kpi_box("Викуп", kpi_buyout),
            ],
            spacing=8,
        ),
        content_col,
    )

    refresh_data()


if __name__ == "__main__":
    ft.run(main)
