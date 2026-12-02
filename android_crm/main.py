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
CONFIG_FILE = BASE_DIR / "aiven_config.json"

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
]


def normalize_dsn(raw_url: str) -> str:
    url = raw_url.strip()
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://") :]
    return url


def sanitize_schema(raw_schema: str) -> str:
    s = (raw_schema or "drop_crm").strip()
    return s if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", s) else "drop_crm"


def _load_saved_config() -> tuple[str, str]:
    default_dsn = os.getenv("DATABASE_URL", "")
    default_schema = os.getenv("PG_SCHEMA", "drop_crm")
    if CONFIG_FILE.is_file():
        try:
            data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
            return (
                str(data.get("dsn") or default_dsn).strip(),
                sanitize_schema(str(data.get("schema") or default_schema)),
            )
        except Exception:
            pass
    return default_dsn.strip(), sanitize_schema(default_schema)


def _save_config(dsn: str, schema: str) -> None:
    CONFIG_FILE.write_text(
        json.dumps(
            {"dsn": dsn.strip(), "schema": sanitize_schema(schema)},
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )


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


def in_period(created_at: str, mode: str) -> bool:
    if mode == "За весь час":
        return True
    rec_d = parse_record_date(created_at)
    if rec_d is None:
        return False
    today = date.today()
    if mode == "За поточний місяць":
        start = date(today.year, today.month, 1)
    elif mode == "За поточний квартал":
        q_month = ((today.month - 1) // 3) * 3 + 1
        start = date(today.year, q_month, 1)
    elif mode == "За поточний рік":
        start = date(today.year, 1, 1)
    else:
        return True
    return start <= rec_d <= today


def _rows_to_dicts(cursor) -> list[dict]:
    if not cursor.description:
        return []
    cols = [col[0] for col in cursor.description]
    return [dict(zip(cols, row)) for row in cursor.fetchall()]


class PgClient:
    def __init__(self, dsn: str, schema: str = "drop_crm") -> None:
        self.dsn = normalize_dsn(dsn)
        self.schema = sanitize_schema(schema)

    def _connect_raw(self):
        parsed = urlparse(self.dsn)
        if not parsed.hostname:
            raise ValueError("Некоректний DATABASE_URL: відсутній хост")

        query = parse_qs(parsed.query)
        ssl_mode = (query.get("sslmode", [""])[0] or "").lower()
        use_ssl = ssl_mode in ("require", "verify-ca", "verify-full", "prefer", "allow") or (
            "aivencloud.com" in parsed.hostname
        )
        ssl_ctx = None
        if use_ssl:
            ssl_ctx = ssl.create_default_context()
            ssl_ctx.check_hostname = False
            ssl_ctx.verify_mode = ssl.CERT_NONE

        return pg8000.dbapi.connect(
            user=unquote(parsed.username or ""),
            password=unquote(parsed.password or ""),
            host=parsed.hostname,
            port=parsed.port or 5432,
            database=(parsed.path or "/defaultdb").lstrip("/") or "defaultdb",
            ssl_context=ssl_ctx,
            timeout=15,
        )

    def connect(self):
        conn = self._connect_raw()
        cur = conn.cursor()
        try:
            cur.execute(f"CREATE SCHEMA IF NOT EXISTS {self.schema};")
            cur.execute(f"SET search_path TO {self.schema}, public;")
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
        finally:
            cur.close()
        return conn

    def fetch_all(self) -> tuple[list[dict], list[dict], list[dict]]:
        conn = self.connect()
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
        conn = self.connect()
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

    def update_order_status(self, order_id: int, new_status: str, ttn: str) -> None:
        conn = self.connect()
        cur = conn.cursor()
        try:
            cur.execute(f"SELECT * FROM {self.schema}.orders WHERE id = %s", (order_id,))
            rows = _rows_to_dicts(cur)
            if not rows:
                return
            row = rows[0]
            net = calc_order_profit(
                status=new_status,
                delivery_type=row["delivery_type"],
                qty=int(row["qty"]),
                drop_price=float(row["drop_price"]),
                sell_price=float(row["sell_price"]),
                olx_fee=float(row["olx_fee"]),
                prepayment=float(row["prepayment"]),
                return_loss=float(row["return_loss"]),
            )
            cur.execute(
                f"UPDATE {self.schema}.orders SET status = %s, ttn = %s, net_profit = %s WHERE id = %s",
                (new_status, ttn.strip(), net, order_id),
            )
            conn.commit()
        finally:
            cur.close()
            conn.close()

    def insert_product(self, d: dict) -> None:
        conn = self.connect()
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

    def insert_expense(self, d: dict) -> None:
        conn = self.connect()
        cur = conn.cursor()
        try:
            cur.execute(
                f"INSERT INTO {self.schema}.expenses (created_at, category, amount, description) VALUES (%s, %s, %s, %s)",
                (
                    datetime.now().strftime("%Y-%m-%d %H:%M"),
                    d["category"],
                    d["amount"],
                    d["description"],
                ),
            )
            conn.commit()
        finally:
            cur.close()
            conn.close()

    def update_expense(self, exp_id: int, category: str, amount: float, description: str) -> None:
        conn = self.connect()
        cur = conn.cursor()
        try:
            cur.execute(
                f"UPDATE {self.schema}.expenses SET category = %s, amount = %s, description = %s WHERE id = %s",
                (category, amount, description, exp_id),
            )
            conn.commit()
        finally:
            cur.close()
            conn.close()


def _kpi_box(title: str, value_ctrl: ft.Text) -> ft.Container:
    return ft.Container(
        expand=True,
        height=72,
        padding=ft.padding.symmetric(horizontal=10, vertical=8),
        bgcolor=ft.Colors.GREY_900,
        border=ft.border.all(1, ft.Colors.GREY_800),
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
    page.title = "Drop CRM (OLX + Aiven)"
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

    client: PgClient | None = None
    if saved_dsn.strip():
        client = PgClient(saved_dsn, saved_schema)

    orders_cache: list[dict] = []
    products_cache: list[dict] = []
    expenses_cache: list[dict] = []
    current_tab = 0
    current_period = "За весь час"

    status_banner = ft.Text(
        "БД: не налаштовано (перейдіть у вкладку Aiven)",
        size=11,
        color=ft.Colors.GREY_400,
    )

    def notify(msg: str, is_error: bool = False) -> None:
        status_banner.value = msg
        status_banner.color = ft.Colors.RED_400 if is_error else ft.Colors.GREEN_400
        page.update()

    kpi_profit = ft.Text("+0.00 грн", size=15, weight=ft.FontWeight.BOLD, color=ft.Colors.GREEN_400, max_lines=1)
    kpi_frozen = ft.Text("0.00 грн", size=15, weight=ft.FontWeight.BOLD, color=ft.Colors.AMBER_400, max_lines=1)
    kpi_in_work = ft.Text("0.00 грн", size=15, weight=ft.FontWeight.BOLD, color=ft.Colors.CYAN_300, max_lines=1)
    kpi_turnover = ft.Text("0 грн", size=15, weight=ft.FontWeight.BOLD, color=ft.Colors.PURPLE_300, max_lines=1)
    kpi_buyout = ft.Text("100%", size=15, weight=ft.FontWeight.BOLD, color=ft.Colors.GREY_200, max_lines=1)

    content_col = ft.Column(spacing=10, expand=True)

    def recalc_kpis() -> None:
        f_orders = [o for o in orders_cache if in_period(str(o.get("created_at", "")), current_period)]
        f_expenses = [e for e in expenses_cache if in_period(str(e.get("created_at", "")), current_period)]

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

    def open_status_dialog(order: dict) -> None:
        dd_status = ft.Dropdown(
            label="Статус замовлення",
            value=order.get("status", ORDER_STATUSES[0]),
            options=[ft.dropdown.Option(s) for s in ORDER_STATUSES],
        )
        tf_ttn = ft.TextField(label="ТТН", value=str(order.get("ttn", "")))

        def save_st(_):
            if not client:
                return
            try:
                client.update_order_status(int(order["id"]), dd_status.value, tf_ttn.value or "")
                dlg.open = False
                page.update()
                refresh_data()
                notify("Статус оновлено")
            except Exception as ex:
                notify(f"Помилка: {ex}", is_error=True)

        dlg = ft.AlertDialog(
            title=ft.Text(f"Замовлення #{order['id']}"),
            content=ft.Column([dd_status, tf_ttn], tight=True, spacing=10),
            actions=[
                ft.TextButton("Скасувати", on_click=lambda _: setattr(dlg, "open", False) or page.update()),
                ft.FilledButton("Зберегти", on_click=save_st),
            ],
        )
        page.dialog = dlg
        dlg.open = True
        page.update()

    def copy_drop_text(o: dict) -> None:
        total_sell = float(o.get("sell_price", 0)) * int(o.get("qty", 1))
        prepay = float(o.get("prepayment", 0))
        if o.get("delivery_type") == "OLX Доставка":
            pay_line = f"Зовнішня ТТН (OLX Доставка): {o.get('ttn') or 'ВКАЗАТИ ТТН'}"
        elif o.get("delivery_type") == "Післяплата (аванс 150 грн)":
            cod = max(0.0, total_sell - prepay)
            pay_line = f"Післяплата: {cod:.0f} грн (аванс {prepay:.0f} грн)"
        else:
            pay_line = "Повна оплата"

        txt = (
            f"Замовлення для відправки (dropt.in.ua):\n"
            f"• Товар: [{o.get('sku', '')}] {o.get('product_name', '')} — {o.get('qty', 1)} шт.\n"
            f"• Оплата/ТТН: {pay_line}\n"
            f"• Отримувач: {o.get('client_info') or '—'}\n"
            f"• Примітка: {o.get('notes') or 'Перевірити комплектність'}"
        )
        page.set_clipboard(txt)
        notify("Заявку для dropt.in.ua скопійовано")

    def open_new_order_dialog() -> None:
        prod_options = [ft.dropdown.Option("manual", "— Ввести вручну —")]
        prod_map = {}
        for p in products_cache:
            key = str(p["id"])
            prod_map[key] = p
            prod_options.append(ft.dropdown.Option(key, f"[{p['sku']}] {p['name']} ({float(p['sell_price']):.0f} грн)"))

        dd_prod = ft.Dropdown(label="Товар з каталогу", value="manual", options=prod_options)
        tf_sku = ft.TextField(label="Артикул дропа")
        tf_name = ft.TextField(label="Назва товару")
        tf_qty = ft.TextField(label="Кількість", value="1", keyboard_type=ft.KeyboardType.NUMBER)
        dd_deliv = ft.Dropdown(
            label="Тип угоди",
            value=DELIVERY_TYPES[0],
            options=[ft.dropdown.Option(d) for d in DELIVERY_TYPES],
        )
        tf_drop = ft.TextField(label="Ціна закупки", value="0", keyboard_type=ft.KeyboardType.NUMBER)
        tf_sell = ft.TextField(label="Ціна продажу", value="0", keyboard_type=ft.KeyboardType.NUMBER)
        tf_ttn = ft.TextField(label="ТТН")
        tf_client = ft.TextField(label="Отримувач (ПІБ, тел, відділення)")

        def on_prod_change(_):
            p = prod_map.get(dd_prod.value)
            if p:
                tf_sku.value = str(p.get("sku", ""))
                tf_name.value = str(p.get("name", ""))
                tf_drop.value = str(p.get("drop_price", 0))
                tf_sell.value = str(p.get("sell_price", 0))
                page.update()

        dd_prod.on_change = on_prod_change

        def save_ord(_):
            if not client:
                notify("Спочатку вкажіть DATABASE_URL у налаштуваннях", is_error=True)
                return
            if not (tf_name.value or "").strip():
                notify("Вкажіть назву товару", is_error=True)
                return
            try:
                qty = max(1, int(float(tf_qty.value or 1)))
                drop_p = float(tf_drop.value or 0)
                sell_p = float(tf_sell.value or 0)
                d_type = dd_deliv.value or DELIVERY_TYPES[0]
                fee = calc_olx_fee(sell_p * qty, d_type)
                prepay = 150.0 if d_type == "Післяплата (аванс 150 грн)" else 0.0
                status = ORDER_STATUSES[0]
                net = calc_order_profit(status, d_type, qty, drop_p, sell_p, fee, prepay, 0.0)
                prod_id = int(dd_prod.value) if dd_prod.value in prod_map else None

                client.insert_order(
                    {
                        "product_id": prod_id,
                        "sku": (tf_sku.value or "").strip(),
                        "product_name": (tf_name.value or "").strip(),
                        "qty": qty,
                        "delivery_type": d_type,
                        "status": status,
                        "ttn": (tf_ttn.value or "").strip(),
                        "drop_order_id": "",
                        "client_info": (tf_client.value or "").strip(),
                        "drop_price": drop_p,
                        "sell_price": sell_p,
                        "olx_fee": fee,
                        "prepayment": prepay,
                        "return_loss": 0.0,
                        "net_profit": net,
                        "notes": "",
                    }
                )
                dlg.open = False
                page.update()
                refresh_data()
                notify("Замовлення додано")
            except Exception as ex:
                notify(f"Помилка: {ex}", is_error=True)

        dlg = ft.AlertDialog(
            title=ft.Text("Нове замовлення"),
            content=ft.Column(
                [dd_prod, tf_sku, tf_name, tf_qty, dd_deliv, tf_drop, tf_sell, tf_ttn, tf_client],
                tight=True,
                scroll=ft.ScrollMode.AUTO,
                height=420,
                spacing=8,
            ),
            actions=[
                ft.TextButton("Скасувати", on_click=lambda _: setattr(dlg, "open", False) or page.update()),
                ft.FilledButton("Зберегти", on_click=save_ord),
            ],
        )
        page.dialog = dlg
        dlg.open = True
        page.update()

    def open_new_product_dialog() -> None:
        tf_sku = ft.TextField(label="Артикул dropt.in.ua")
        tf_name = ft.TextField(label="Назва товару")
        tf_drop = ft.TextField(label="Ціна закупки (грн)", keyboard_type=ft.KeyboardType.NUMBER)
        tf_sell = ft.TextField(label="Ціна продажу OLX (грн)", keyboard_type=ft.KeyboardType.NUMBER)
        tf_notes = ft.TextField(label="Примітка")

        def save_p(_):
            if not client:
                return
            if not (tf_name.value or "").strip():
                notify("Вкажіть назву", is_error=True)
                return
            try:
                client.insert_product(
                    {
                        "sku": (tf_sku.value or "").strip(),
                        "name": (tf_name.value or "").strip(),
                        "drop_price": float(tf_drop.value or 0),
                        "sell_price": float(tf_sell.value or 0),
                        "notes": (tf_notes.value or "").strip(),
                    }
                )
                dlg.open = False
                page.update()
                refresh_data()
                notify("Товар додано")
            except Exception as ex:
                notify(f"Помилка: {ex}", is_error=True)

        dlg = ft.AlertDialog(
            title=ft.Text("Новий товар"),
            content=ft.Column([tf_sku, tf_name, tf_drop, tf_sell, tf_notes], tight=True, spacing=8),
            actions=[
                ft.TextButton("Скасувати", on_click=lambda _: setattr(dlg, "open", False) or page.update()),
                ft.FilledButton("Зберегти", on_click=save_p),
            ],
        )
        page.dialog = dlg
        dlg.open = True
        page.update()

    def open_expense_dialog(existing: dict | None = None) -> None:
        tf_cat = ft.TextField(
            label="Категорія",
            value=str(existing.get("category", "Реклама / Підняття OLX")) if existing else "Реклама / Підняття OLX",
        )
        tf_amt = ft.TextField(
            label="Сума (грн)",
            value=str(existing.get("amount", "")) if existing else "",
            keyboard_type=ft.KeyboardType.NUMBER,
        )
        tf_desc = ft.TextField(
            label="Опис",
            value=str(existing.get("description", "")) if existing else "",
        )

        def save_e(_):
            if not client:
                return
            try:
                amt = float(tf_amt.value or 0)
                if amt <= 0:
                    notify("Вкажіть суму більше 0", is_error=True)
                    return
                if existing:
                    client.update_expense(
                        int(existing["id"]),
                        (tf_cat.value or "").strip(),
                        amt,
                        (tf_desc.value or "").strip(),
                    )
                else:
                    client.insert_expense(
                        {
                            "category": (tf_cat.value or "").strip(),
                            "amount": amt,
                            "description": (tf_desc.value or "").strip(),
                        }
                    )
                dlg.open = False
                page.update()
                refresh_data()
                notify("Витрату збережено")
            except Exception as ex:
                notify(f"Помилка: {ex}", is_error=True)

        dlg = ft.AlertDialog(
            title=ft.Text("Редагувати витрату" if existing else "Нова витрата"),
            content=ft.Column([tf_cat, tf_amt, tf_desc], tight=True, spacing=8),
            actions=[
                ft.TextButton("Скасувати", on_click=lambda _: setattr(dlg, "open", False) or page.update()),
                ft.FilledButton("Зберегти", on_click=save_e),
            ],
        )
        page.dialog = dlg
        dlg.open = True
        page.update()

    def render_tab() -> None:
        content_col.controls.clear()

        if current_tab == 0:
            content_col.controls.append(
                ft.Row([ft.FilledButton("+ Нове замовлення", on_click=lambda _: open_new_order_dialog())])
            )
            if not orders_cache:
                content_col.controls.append(ft.Text("Замовлень поки немає.", size=12, color=ft.Colors.GREY_400))
            for o in orders_cache:
                net = float(o.get("net_profit", 0))
                title_txt = ft.Text(
                    f"#{o['id']} [{o.get('sku', '')}] {o.get('product_name', '')}",
                    weight=ft.FontWeight.BOLD,
                    expand=True,
                )
                sum_txt = ft.Text(
                    f"{net:+.2f} грн",
                    color=ft.Colors.GREEN_400 if net >= 0 else ft.Colors.RED_400,
                    weight=ft.FontWeight.BOLD,
                    max_lines=1,
                )
                card = ft.Card(
                    content=ft.Container(
                        padding=10,
                        content=ft.Column(
                            [
                                ft.Row(
                                    [title_txt, sum_txt],
                                    alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                                    vertical_alignment=ft.CrossAxisAlignment.START,
                                    spacing=8,
                                ),
                                ft.Text(
                                    f"Статус: {o.get('status', '')} | {o.get('delivery_type', '')}",
                                    size=12,
                                    color=ft.Colors.GREY_300,
                                ),
                                ft.Text(
                                    f"ТТН: {o.get('ttn') or '—'} | {o.get('client_info') or '—'}",
                                    size=12,
                                    color=ft.Colors.GREY_400,
                                ),
                                ft.Row(
                                    [
                                        ft.OutlinedButton("Статус / ТТН", on_click=lambda _, item=o: open_status_dialog(item)),
                                        ft.OutlinedButton("Копіювати дропу", on_click=lambda _, item=o: copy_drop_text(item)),
                                    ],
                                    spacing=8,
                                    wrap=True,
                                ),
                            ],
                            spacing=4,
                        ),
                    )
                )
                content_col.controls.append(card)

        elif current_tab == 1:
            content_col.controls.append(
                ft.Row([ft.FilledButton("+ Додати товар", on_click=lambda _: open_new_product_dialog())])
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
                                        f"Дроп: {drop:.0f} грн | OLX: {sell:.0f} грн | Маржа: {margin:+.2f} грн",
                                        size=12,
                                    ),
                                ],
                                spacing=4,
                            ),
                        )
                    )
                )

        elif current_tab == 2:
            content_col.controls.append(
                ft.Row([ft.FilledButton("+ Додати витрату", on_click=lambda _: open_expense_dialog(None))])
            )
            if not expenses_cache:
                content_col.controls.append(ft.Text("Витрат поки немає.", size=12, color=ft.Colors.GREY_400))
            for e in expenses_cache:
                content_col.controls.append(
                    ft.Card(
                        content=ft.Container(
                            padding=10,
                            content=ft.Row(
                                [
                                    ft.Column(
                                        [
                                            ft.Text(
                                                f"{e.get('category', '')} — {float(e.get('amount', 0)):.2f} грн",
                                                weight=ft.FontWeight.BOLD,
                                            ),
                                            ft.Text(
                                                f"{e.get('created_at', '')} | {e.get('description', '')}",
                                                size=12,
                                                color=ft.Colors.GREY_400,
                                            ),
                                        ],
                                        spacing=2,
                                        expand=True,
                                    ),
                                    ft.IconButton(icon=ft.Icons.EDIT, on_click=lambda _, item=e: open_expense_dialog(item)),
                                ],
                                alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                            ),
                        )
                    )
                )

        elif current_tab == 3:
            tf_dsn = ft.TextField(
                label="Aiven DATABASE_URL",
                value=saved_dsn,
                password=True,
                can_reveal_password=True,
            )
            tf_sch = ft.TextField(label="Схема PostgreSQL", value=saved_schema)

            def save_cfg(_):
                nonlocal client, saved_dsn, saved_schema
                saved_dsn = (tf_dsn.value or "").strip()
                saved_schema = sanitize_schema(tf_sch.value or "drop_crm")
                _save_config(saved_dsn, saved_schema)
                if saved_dsn:
                    client = PgClient(saved_dsn, saved_schema)
                    refresh_data()

            content_col.controls.extend([tf_dsn, tf_sch, ft.FilledButton("Зберегти та підключити", on_click=save_cfg)])

        page.update()

    def refresh_data() -> None:
        nonlocal orders_cache, products_cache, expenses_cache
        if not client:
            recalc_kpis()
            render_tab()
            notify("Вкажіть DATABASE_URL на вкладці Aiven", is_error=True)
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
            notify(f"Помилка Aiven: {ex}", is_error=True)

    dd_period = ft.Dropdown(
        value=current_period,
        options=[ft.dropdown.Option(m) for m in PERIOD_MODES],
        width=175,
    )

    def on_period_change(e):
        nonlocal current_period
        current_period = e.control.value or "За весь час"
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
            ft.NavigationBarDestination(icon=ft.Icons.SETTINGS, label="Aiven"),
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
