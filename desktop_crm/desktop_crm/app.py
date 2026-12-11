import csv
import sys
from datetime import date, datetime
from pathlib import Path

import psycopg
from dotenv import load_dotenv
from psycopg.rows import dict_row
from PySide6.QtCore import QDate, Qt
from PySide6.QtGui import QColor, QFont, QIcon
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDateEdit,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from desktop_crm.crm_logic import (
    DELIVERY_TYPES,
    ORDER_STATUSES,
    PERIOD_MODES,
    calc_order_profit,
    in_bounds,
    matches_query,
    parse_record_date,
    period_bounds,
)
from desktop_crm.crm_logic import calc_olx_fee as _calc_olx_fee
from desktop_crm.config import (
    DEFAULT_SCHEMA,
    DEFAULT_TARIFFS,
    Tariffs,
    config_path,
    is_valid_schema,
    load_settings,
    load_tariffs,
    normalize_dsn,
    save_settings,
    save_tariffs,
)


def _resolve_runtime_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent.parent


RUNTIME_DIR = _resolve_runtime_dir()
for env_candidate in (RUNTIME_DIR / ".env", Path.cwd() / ".env"):
    if env_candidate.is_file():
        load_dotenv(env_candidate, override=False)
        break


def _resolve_icon_path() -> Path | None:
    candidates = [
        RUNTIME_DIR / "assets" / "icon.png",
        RUNTIME_DIR / "assets" / "icon.ico",
        Path(__file__).resolve().parent.parent.parent / "assets" / "icon.png",
        Path(__file__).resolve().parent.parent.parent / "assets" / "icon.ico",
    ]
    if getattr(sys, "_MEIPASS", None):
        meipass = Path(sys._MEIPASS)
        candidates.extend([meipass / "assets" / "icon.png", meipass / "assets" / "icon.ico"])
    for c in candidates:
        if c.is_file():
            return c
    return None


class Database:
    def __init__(self, dsn: str, schema: str = DEFAULT_SCHEMA) -> None:
        self.dsn = dsn
        self.schema = schema
        self._init_db()

    def connect(self) -> psycopg.Connection:
        conn = psycopg.connect(self.dsn, row_factory=dict_row, connect_timeout=10)
        with conn.cursor() as cur:
            cur.execute(f"SET search_path TO {self.schema}, public;")
        return conn

    def _init_db(self) -> None:
        with psycopg.connect(self.dsn, row_factory=dict_row, connect_timeout=10) as conn:
            with conn.cursor() as cur:
                cur.execute(f"CREATE SCHEMA IF NOT EXISTS {self.schema};")
                cur.execute(f"SET search_path TO {self.schema};")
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

    def fetch_snapshot(self) -> tuple[list[dict], list[dict], list[dict]]:
        with self.connect() as conn:
            with conn.cursor() as cur:
                cur.execute(f"SELECT * FROM {self.schema}.products ORDER BY id DESC")
                products = [dict(r) for r in cur.fetchall()]
                cur.execute(f"SELECT * FROM {self.schema}.orders ORDER BY id DESC")
                orders = [dict(r) for r in cur.fetchall()]
                cur.execute(f"SELECT * FROM {self.schema}.expenses ORDER BY id DESC")
                expenses = [dict(r) for r in cur.fetchall()]
        return products, orders, expenses


def calc_olx_fee(sell_price: float, delivery_type: str, tariffs: Tariffs | None = None) -> float:
    t = tariffs or DEFAULT_TARIFFS
    return _calc_olx_fee(sell_price, delivery_type, t.olx_fee_percent, t.olx_fee_fixed)


class ProductDialog(QDialog):
    def __init__(self, parent=None, data: dict | None = None, tariffs: Tariffs | None = None) -> None:
        super().__init__(parent)
        self.tariffs = tariffs or DEFAULT_TARIFFS
        self.setWindowTitle("Товар у каталозі")
        self.setMinimumWidth(420)

        layout = QVBoxLayout(self)
        form = QFormLayout()

        self.sku_edit = QLineEdit(data["sku"] if data else "")
        self.sku_edit.setPlaceholderText("Напр.: 59408")
        self.name_edit = QLineEdit(data["name"] if data else "")
        self.name_edit.setPlaceholderText("Напр.: Нічник-проектор DT-1619")

        self.drop_spin = QDoubleSpinBox()
        self.drop_spin.setRange(0, 100000)
        self.drop_spin.setDecimals(2)
        self.drop_spin.setSuffix(" грн")
        self.drop_spin.setValue(float(data["drop_price"]) if data else 0.0)

        self.sell_spin = QDoubleSpinBox()
        self.sell_spin.setRange(0, 100000)
        self.sell_spin.setDecimals(2)
        self.sell_spin.setSuffix(" грн")
        self.sell_spin.setValue(float(data["sell_price"]) if data else 0.0)

        self.notes_edit = QLineEdit(data["notes"] if data else "")
        self.notes_edit.setPlaceholderText("Колір, нюанси пакування, посилання...")

        self.margin_preview = QLabel("Очікувана маржа (OLX Доставка): 0.00 грн")
        self.margin_preview.setStyleSheet("color: #4ade80; font-weight: bold;")

        self.drop_spin.valueChanged.connect(self._update_preview)
        self.sell_spin.valueChanged.connect(self._update_preview)

        form.addRow("Артикул (dropt.in.ua):", self.sku_edit)
        form.addRow("Назва товару:", self.name_edit)
        form.addRow("Ціна закупки (дроп):", self.drop_spin)
        form.addRow("Ціна продажу (OLX):", self.sell_spin)
        form.addRow("Примітка:", self.notes_edit)
        layout.addLayout(form)
        layout.addWidget(self.margin_preview)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.validate_and_accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        self._update_preview()

    def _update_preview(self) -> None:
        sell = self.sell_spin.value()
        drop = self.drop_spin.value()
        fee = calc_olx_fee(sell, "OLX Доставка", self.tariffs)
        net = round(sell - drop - fee, 2)
        self.margin_preview.setText(f"Чиста маржа з OLX Доставкою (~{fee:.0f} грн комісія): {net:.2f} грн")

    def validate_and_accept(self) -> None:
        if not self.name_edit.text().strip():
            QMessageBox.warning(self, "Помилка", "Вкажіть назву товару.")
            return
        self.accept()

    def get_data(self) -> dict:
        return {
            "sku": self.sku_edit.text().strip(),
            "name": self.name_edit.text().strip(),
            "drop_price": self.drop_spin.value(),
            "sell_price": self.sell_spin.value(),
            "notes": self.notes_edit.text().strip(),
        }


class OrderDialog(QDialog):
    def __init__(
        self,
        parent=None,
        products: list[dict] | None = None,
        data: dict | None = None,
        tariffs: Tariffs | None = None,
    ) -> None:
        super().__init__(parent)
        self.tariffs = tariffs or DEFAULT_TARIFFS
        self.setWindowTitle("Картка замовлення")
        self.setMinimumWidth(500)
        self.products = products or []

        layout = QVBoxLayout(self)
        form = QFormLayout()

        self.product_combo = QComboBox()
        self.product_combo.addItem("— Ввести товар вручну —", None)
        for p in self.products:
            self.product_combo.addItem(f"[{p['sku']}] {p['name']} ({float(p['sell_price']):.0f} грн)", dict(p))

        self.sku_edit = QLineEdit(data["sku"] if data else "")
        self.name_edit = QLineEdit(data["product_name"] if data else "")

        self.qty_spin = QDoubleSpinBox()
        self.qty_spin.setRange(1, 100)
        self.qty_spin.setDecimals(0)
        self.qty_spin.setValue(float(data["qty"]) if data else 1.0)

        self.delivery_combo = QComboBox()
        self.delivery_combo.addItems(DELIVERY_TYPES)
        if data and data["delivery_type"] in DELIVERY_TYPES:
            self.delivery_combo.setCurrentText(data["delivery_type"])

        self.status_combo = QComboBox()
        self.status_combo.addItems(ORDER_STATUSES)
        if data and data["status"] in ORDER_STATUSES:
            self.status_combo.setCurrentText(data["status"])

        self.ttn_edit = QLineEdit(data["ttn"] if data else "")
        self.ttn_edit.setPlaceholderText("20450000000000")

        self.drop_order_edit = QLineEdit(data["drop_order_id"] if data else "")
        self.drop_order_edit.setPlaceholderText("Номер замовлення на dropt.in.ua")

        self.client_edit = QLineEdit(data["client_info"] if data else "")
        self.client_edit.setPlaceholderText("ПІБ, телефон, місто/відділення НП")

        self.drop_spin = QDoubleSpinBox()
        self.drop_spin.setRange(0, 100000)
        self.drop_spin.setSuffix(" грн")
        self.drop_spin.setValue(float(data["drop_price"]) if data else 0.0)

        self.sell_spin = QDoubleSpinBox()
        self.sell_spin.setRange(0, 100000)
        self.sell_spin.setSuffix(" грн")
        self.sell_spin.setValue(float(data["sell_price"]) if data else 0.0)

        self.fee_spin = QDoubleSpinBox()
        self.fee_spin.setRange(0, 10000)
        self.fee_spin.setSuffix(" грн")
        self.fee_spin.setValue(float(data["olx_fee"]) if data else 0.0)

        self.prepay_spin = QDoubleSpinBox()
        self.prepay_spin.setRange(0, 10000)
        self.prepay_spin.setSuffix(" грн")
        self.prepay_spin.setValue(float(data["prepayment"]) if data else 0.0)

        self.loss_spin = QDoubleSpinBox()
        self.loss_spin.setRange(0, 10000)
        self.loss_spin.setSuffix(" грн")
        self.loss_spin.setValue(float(data["return_loss"]) if data else 0.0)

        self.notes_edit = QLineEdit(data["notes"] if data else "")

        self.profit_label = QLabel("Розрахунковий чистий результат: 0.00 грн")
        self.profit_label.setStyleSheet("font-size: 13px; font-weight: bold; color: #38bdf8;")

        self.product_combo.currentIndexChanged.connect(self._on_product_selected)
        self.delivery_combo.currentTextChanged.connect(self._on_delivery_or_price_changed)
        self.sell_spin.valueChanged.connect(self._on_delivery_or_price_changed)
        self.qty_spin.valueChanged.connect(self._on_delivery_or_price_changed)

        for w in (self.drop_spin, self.sell_spin, self.fee_spin, self.prepay_spin, self.loss_spin, self.qty_spin):
            w.valueChanged.connect(self._recalc_profit)
        self.status_combo.currentTextChanged.connect(self._recalc_profit)
        self.delivery_combo.currentTextChanged.connect(self._recalc_profit)

        form.addRow("Шаблон з каталогу:", self.product_combo)
        form.addRow("Артикул дропа:", self.sku_edit)
        form.addRow("Назва товару:", self.name_edit)
        form.addRow("Кількість:", self.qty_spin)
        form.addRow("Тип угоди:", self.delivery_combo)
        form.addRow("Статус:", self.status_combo)
        form.addRow("ТТН (Нова/Укрпошта):", self.ttn_edit)
        form.addRow("№ замовлення дропа:", self.drop_order_edit)
        form.addRow("Дані отримувача:", self.client_edit)
        form.addRow("Ціна закупки (1 шт):", self.drop_spin)
        form.addRow("Ціна продажу (1 шт):", self.sell_spin)
        form.addRow("Комісія OLX:", self.fee_spin)
        form.addRow("Аванс від клієнта:", self.prepay_spin)
        form.addRow("Втрати на доставці (при відмові):", self.loss_spin)
        form.addRow("Примітка:", self.notes_edit)

        layout.addLayout(form)
        layout.addWidget(self.profit_label)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.validate_and_accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        if data and data.get("product_id"):
            for i in range(self.product_combo.count()):
                item_data = self.product_combo.itemData(i)
                if isinstance(item_data, dict) and item_data.get("id") == data["product_id"]:
                    self.product_combo.blockSignals(True)
                    self.product_combo.setCurrentIndex(i)
                    self.product_combo.blockSignals(False)
                    break

        self._recalc_profit()

    def _on_product_selected(self) -> None:
        prod = self.product_combo.currentData()
        if isinstance(prod, dict):
            self.sku_edit.setText(str(prod["sku"]))
            self.name_edit.setText(str(prod["name"]))
            self.drop_spin.setValue(float(prod["drop_price"]))
            self.sell_spin.setValue(float(prod["sell_price"]))
            self._on_delivery_or_price_changed()

    def _on_delivery_or_price_changed(self) -> None:
        d_type = self.delivery_combo.currentText()
        total_sell = self.sell_spin.value() * int(self.qty_spin.value())
        self.fee_spin.setValue(calc_olx_fee(total_sell, d_type, self.tariffs))
        if d_type == "Післяплата (аванс 150 грн)" and self.prepay_spin.value() == 0:
            self.prepay_spin.setValue(self.tariffs.prepayment)
        elif d_type == "OLX Доставка":
            self.prepay_spin.setValue(0.0)
        self._recalc_profit()

    def _recalc_profit(self) -> None:
        net = calc_order_profit(
            status=self.status_combo.currentText(),
            delivery_type=self.delivery_combo.currentText(),
            qty=int(self.qty_spin.value()),
            drop_price=self.drop_spin.value(),
            sell_price=self.sell_spin.value(),
            olx_fee=self.fee_spin.value(),
            prepayment=self.prepay_spin.value(),
            return_loss=self.loss_spin.value(),
        )
        color = "#4ade80" if net >= 0 else "#f87171"
        self.profit_label.setStyleSheet(f"font-size: 13px; font-weight: bold; color: {color};")
        self.profit_label.setText(f"Чистий фінансовий результат по угоді: {net:+.2f} грн")

    def validate_and_accept(self) -> None:
        if not self.name_edit.text().strip():
            QMessageBox.warning(self, "Помилка", "Вкажіть назву товару.")
            return
        self.accept()

    def get_data(self) -> dict:
        prod = self.product_combo.currentData()
        qty = int(self.qty_spin.value())
        status = self.status_combo.currentText()
        d_type = self.delivery_combo.currentText()
        net = calc_order_profit(
            status=status,
            delivery_type=d_type,
            qty=qty,
            drop_price=self.drop_spin.value(),
            sell_price=self.sell_spin.value(),
            olx_fee=self.fee_spin.value(),
            prepayment=self.prepay_spin.value(),
            return_loss=self.loss_spin.value(),
        )
        return {
            "product_id": prod["id"] if isinstance(prod, dict) else None,
            "sku": self.sku_edit.text().strip(),
            "product_name": self.name_edit.text().strip(),
            "qty": qty,
            "delivery_type": d_type,
            "status": status,
            "ttn": self.ttn_edit.text().strip(),
            "drop_order_id": self.drop_order_edit.text().strip(),
            "client_info": self.client_edit.text().strip(),
            "drop_price": self.drop_spin.value(),
            "sell_price": self.sell_spin.value(),
            "olx_fee": self.fee_spin.value(),
            "prepayment": self.prepay_spin.value(),
            "return_loss": self.loss_spin.value(),
            "net_profit": net,
            "notes": self.notes_edit.text().strip(),
        }


class ExpenseDialog(QDialog):
    def __init__(self, parent=None, data: dict | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Редагування витрати" if data else "Нова витрата / коригування")
        self.setMinimumWidth(420)

        layout = QVBoxLayout(self)
        form = QFormLayout()

        default_dt = data["created_at"] if data else datetime.now().strftime("%Y-%m-%d %H:%M")
        self.date_edit = QLineEdit(str(default_dt))
        self.date_edit.setPlaceholderText("РРРР-ММ-ДД ГГ:ХХ")

        self.cat_combo = QComboBox()
        self.cat_combo.setEditable(True)
        self.cat_combo.addItems(
            [
                "Реклама / Підняття OLX",
                "Компенсація клієнту (пересорт/брак)",
                "Доставка / Повернення",
                "Пакування / Інше",
            ]
        )
        if data and data.get("category"):
            self.cat_combo.setCurrentText(str(data["category"]))

        self.amount_spin = QDoubleSpinBox()
        self.amount_spin.setRange(0.01, 100000)
        self.amount_spin.setDecimals(2)
        self.amount_spin.setSuffix(" грн")
        if data and data.get("amount") is not None:
            self.amount_spin.setValue(float(data["amount"]))

        self.desc_edit = QLineEdit(str(data["description"]) if data else "")
        self.desc_edit.setPlaceholderText("Коментар (наприклад: за замовлення #12)")

        form.addRow("Дата та час:", self.date_edit)
        form.addRow("Категорія:", self.cat_combo)
        form.addRow("Сума:", self.amount_spin)
        form.addRow("Опис:", self.desc_edit)
        layout.addLayout(form)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.validate_and_accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def validate_and_accept(self) -> None:
        dt_str = self.date_edit.text().strip()
        if parse_record_date(dt_str) is None:
            QMessageBox.warning(self, "Помилка", "Вкажіть коректну дату у форматі РРРР-ММ-ДД ГГ:ХХ.")
            return
        if not self.cat_combo.currentText().strip():
            QMessageBox.warning(self, "Помилка", "Вкажіть категорію витрат.")
            return
        self.accept()

    def get_data(self) -> dict:
        return {
            "created_at": self.date_edit.text().strip(),
            "category": self.cat_combo.currentText().strip(),
            "amount": self.amount_spin.value(),
            "description": self.desc_edit.text().strip(),
        }


class SettingsDialog(QDialog):
    """Налаштування: підключення до PostgreSQL (як вкладка «БД» в Android) і тарифи."""

    def __init__(
        self,
        parent=None,
        dsn: str = "",
        schema: str = DEFAULT_SCHEMA,
        tariffs: Tariffs | None = None,
        require_connect: bool = False,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Налаштування")
        self.setMinimumWidth(600)
        self.database: Database | None = None
        self.tariffs: Tariffs = tariffs or DEFAULT_TARIFFS
        self._initial_conn = (normalize_dsn(dsn), schema.strip() or DEFAULT_SCHEMA)
        self._require_connect = require_connect

        layout = QVBoxLayout(self)
        tabs = QTabWidget()
        layout.addWidget(tabs)

        # --- вкладка «База даних»
        db_tab = QWidget()
        db_layout = QVBoxLayout(db_tab)
        form = QFormLayout()

        self.dsn_edit = QLineEdit(dsn)
        self.dsn_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.dsn_edit.setPlaceholderText("postgresql://user:password@host:port/dbname?sslmode=require")
        form.addRow("DATABASE_URL (Aiven / Neon / інше):", self.dsn_edit)

        self.show_chk = QCheckBox("Показати рядок підключення")
        self.show_chk.toggled.connect(
            lambda on: self.dsn_edit.setEchoMode(QLineEdit.EchoMode.Normal if on else QLineEdit.EchoMode.Password)
        )
        form.addRow("", self.show_chk)

        self.schema_edit = QLineEdit(schema)
        form.addRow("Схема PostgreSQL:", self.schema_edit)
        db_layout.addLayout(form)

        hint = QLabel(
            "Налаштування зберігаються лише на цьому комп'ютері:\n"
            f"{config_path()}\n"
            "Вони мають пріоритет над файлом .env."
        )
        hint.setStyleSheet("color: #a1a1aa; font-size: 12px;")
        hint.setWordWrap(True)
        db_layout.addWidget(hint)
        db_layout.addStretch()
        tabs.addTab(db_tab, "База даних")

        # --- вкладка «Тарифи»
        t_tab = QWidget()
        t_layout = QVBoxLayout(t_tab)
        t_form = QFormLayout()

        self.fee_percent_spin = self._make_spin(0.0, 100.0, 2, " %", self.tariffs.olx_fee_percent)
        self.fee_fixed_spin = self._make_spin(0.0, 1_000_000.0, 2, " грн", self.tariffs.olx_fee_fixed)
        self.prepay_spin = self._make_spin(0.0, 1_000_000.0, 2, " грн", self.tariffs.prepayment)
        self.limit_spin = self._make_spin(0.0, 1_000_000_000.0, 0, " грн", self.tariffs.monthly_limit)
        self.limit_spin.setSpecialValueText("без ліміту")

        t_form.addRow("Комісія OLX Доставки, % від суми:", self.fee_percent_spin)
        t_form.addRow("Комісія OLX Доставки, фіксована частина:", self.fee_fixed_spin)
        t_form.addRow("Аванс за замовчуванням (післяплата):", self.prepay_spin)
        t_form.addRow("Орієнтир місячного обороту:", self.limit_spin)
        t_layout.addLayout(t_form)

        reset_btn = QPushButton("Скинути до типових")
        reset_btn.clicked.connect(self._reset_tariffs)
        t_layout.addWidget(reset_btn, alignment=Qt.AlignmentFlag.AlignLeft)

        t_hint = QLabel(
            "Нові значення діють для нових замовлень і для розрахунку маржі в каталозі. "
            "Вже збережені замовлення не перераховуються.\n"
            "Назва типу доставки «Післяплата (аванс 150 грн)» не змінюється, щоб не ламати старі записи, "
            "змінюється лише сума авансу, що підставляється автоматично."
        )
        t_hint.setStyleSheet("color: #a1a1aa; font-size: 12px;")
        t_hint.setWordWrap(True)
        t_layout.addWidget(t_hint)
        t_layout.addStretch()
        tabs.addTab(t_tab, "Тарифи")

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Save).setText("Зберегти")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Скасувати")
        buttons.accepted.connect(self.validate_and_accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    @staticmethod
    def _make_spin(lo: float, hi: float, decimals: int, suffix: str, value: float) -> QDoubleSpinBox:
        spin = QDoubleSpinBox()
        spin.setRange(lo, hi)
        spin.setDecimals(decimals)
        spin.setSuffix(suffix)
        spin.setValue(value)
        return spin

    def _reset_tariffs(self) -> None:
        d = DEFAULT_TARIFFS
        self.fee_percent_spin.setValue(d.olx_fee_percent)
        self.fee_fixed_spin.setValue(d.olx_fee_fixed)
        self.prepay_spin.setValue(d.prepayment)
        self.limit_spin.setValue(d.monthly_limit)

    def _read_tariffs(self) -> Tariffs:
        return Tariffs(
            olx_fee_percent=self.fee_percent_spin.value(),
            olx_fee_fixed=self.fee_fixed_spin.value(),
            prepayment=self.prepay_spin.value(),
            monthly_limit=self.limit_spin.value(),
        )

    def validate_and_accept(self) -> None:
        dsn = normalize_dsn(self.dsn_edit.text())
        schema = self.schema_edit.text().strip() or DEFAULT_SCHEMA
        if not dsn:
            QMessageBox.warning(self, "Помилка", "Вкажіть DATABASE_URL.")
            return
        if not is_valid_schema(schema):
            QMessageBox.warning(
                self, "Помилка", "Назва схеми може містити лише латинські літери, цифри та «_» і не може починатися з цифри."
            )
            return

        # Підключення перевіряємо лише якщо воно змінилось (або це перший запуск):
        # зміна тарифів не повинна залежати від доступності БД.
        connection_changed = self._require_connect or (dsn, schema) != self._initial_conn
        db: Database | None = None
        if connection_changed:
            QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
            try:
                db = Database(dsn=dsn, schema=schema)
            except Exception as exc:
                QApplication.restoreOverrideCursor()
                QMessageBox.critical(self, "Не вдалося підключитися до бази даних", str(exc))
                return
            QApplication.restoreOverrideCursor()

        tariffs = self._read_tariffs()
        try:
            if connection_changed:
                save_settings(dsn, schema)
            save_tariffs(tariffs)
        except OSError as exc:
            QMessageBox.warning(
                self,
                "Налаштування не збережено",
                f"Зберегти налаштування на диск не вдалося:\n{exc}\n\nУ цьому сеансі вони діятимуть.",
            )
        self.tariffs = tariffs
        self.database = db
        self.accept()


class DropCrmWindow(QMainWindow):
    def __init__(self, db: Database, tariffs: Tariffs | None = None) -> None:
        super().__init__()
        self.db = db
        self.tariffs = tariffs or load_tariffs()
        self.all_orders: list[dict] = []
        self.all_expenses: list[dict] = []
        self.all_products: list[dict] = []

        self._update_title()
        self.resize(1200, 740)
        self.setMinimumSize(980, 620)

        self._apply_dark_theme()
        icon_path = _resolve_icon_path()
        if icon_path:
            icon = QIcon(str(icon_path))
            self.setWindowIcon(icon)
            if QApplication.instance():
                QApplication.instance().setWindowIcon(icon)

        self._build_ui()
        self.refresh_all()

    def _turnover_title(self) -> str:
        limit = self.tariffs.monthly_limit
        if limit <= 0:
            return "Оборот за період"
        return f"Оборот за період (ліміт ~{limit / 1000:g}к/міс)"

    def _update_title(self) -> None:
        self.setWindowTitle(f"Drop CRM  |  PostgreSQL ({self.db.schema})")

    def open_settings(self) -> None:
        dlg = SettingsDialog(self, dsn=self.db.dsn, schema=self.db.schema, tariffs=self.tariffs)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        self.tariffs = dlg.tariffs
        self.kpi_turnover_title.setText(self._turnover_title())
        self.render_products_table()
        if dlg.database is not None:
            self.db = dlg.database
            self._update_title()
            self.refresh_all()

    def _apply_dark_theme(self) -> None:
        self.setStyleSheet(
            """
            QMainWindow, QWidget {
                background-color: #18181b;
                color: #f4f4f5;
                font-size: 13px;
            }
            QTabWidget::pane {
                border: 1px solid #27272a;
                border-radius: 6px;
                background-color: #18181b;
            }
            QTabBar::tab {
                background-color: #27272a;
                color: #a1a1aa;
                padding: 8px 18px;
                margin-right: 4px;
                border-top-left-radius: 6px;
                border-top-right-radius: 6px;
            }
            QTabBar::tab:selected {
                background-color: #3f3f46;
                color: #ffffff;
                font-weight: bold;
            }
            QPushButton {
                background-color: #27272a;
                border: 1px solid #3f3f46;
                border-radius: 5px;
                padding: 6px 14px;
                color: #f4f4f5;
            }
            QPushButton:hover {
                background-color: #3f3f46;
            }
            QPushButton#PrimaryBtn {
                background-color: #7c3aed;
                border: 1px solid #8b5cf6;
                font-weight: bold;
            }
            QPushButton#PrimaryBtn:hover {
                background-color: #6d28d9;
            }
            QLineEdit, QComboBox, QDoubleSpinBox, QDateEdit {
                background-color: #27272a;
                border: 1px solid #3f3f46;
                border-radius: 4px;
                padding: 5px 8px;
                color: #f4f4f5;
            }
            QDateEdit:disabled {
                color: #71717a;
                background-color: #1f1f23;
            }
            QTableWidget {
                background-color: #1f1f23;
                alternate-background-color: #242429;
                gridline-color: #2e2e34;
                border: 1px solid #27272a;
                selection-background-color: #4c1d95;
            }
            QHeaderView::section {
                background-color: #27272a;
                color: #d4d4d8;
                padding: 6px;
                border: none;
                border-right: 1px solid #3f3f46;
                font-weight: bold;
            }
            QFrame#KpiCard, QFrame#FilterPanel {
                background-color: #222226;
                border: 1px solid #323238;
                border-radius: 8px;
            }
            """
        )

    def _make_kpi_card(self, title: str, accent: str) -> tuple[QFrame, QLabel]:
        card = QFrame()
        card.setObjectName("KpiCard")
        v = QVBoxLayout(card)
        v.setContentsMargins(14, 10, 14, 10)
        lbl_title = QLabel(title)
        lbl_title.setObjectName("KpiTitle")
        lbl_title.setStyleSheet("color: #a1a1aa; font-size: 12px;")
        lbl_val = QLabel("0.00 грн")
        lbl_val.setStyleSheet(f"color: {accent}; font-size: 20px; font-weight: bold;")
        v.addWidget(lbl_title)
        v.addWidget(lbl_val)
        return card, lbl_val

    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(14, 14, 14, 14)
        root.setSpacing(10)

        period_frame = QFrame()
        period_frame.setObjectName("FilterPanel")
        period_bar = QHBoxLayout(period_frame)
        period_bar.setContentsMargins(12, 8, 12, 8)

        lbl_p = QLabel("Період дашборду:")
        lbl_p.setStyleSheet("font-weight: bold; color: #e4e4e7;")

        self.period_combo = QComboBox()
        self.period_combo.addItems(PERIOD_MODES)
        self.period_combo.setMinimumWidth(190)

        today_q = QDate.currentDate()
        first_day_q = QDate(today_q.year(), today_q.month(), 1)

        self.date_from_edit = QDateEdit(first_day_q)
        self.date_from_edit.setCalendarPopup(True)
        self.date_from_edit.setDisplayFormat("yyyy-MM-dd")
        self.date_from_edit.setEnabled(False)

        self.date_to_edit = QDateEdit(today_q)
        self.date_to_edit.setCalendarPopup(True)
        self.date_to_edit.setDisplayFormat("yyyy-MM-dd")
        self.date_to_edit.setEnabled(False)

        self.period_hint_lbl = QLabel("")
        self.period_hint_lbl.setStyleSheet("color: #a1a1aa; font-size: 12px;")

        self.period_combo.currentTextChanged.connect(self._on_period_mode_changed)
        self.date_from_edit.dateChanged.connect(self.update_kpis)
        self.date_to_edit.dateChanged.connect(self.update_kpis)

        period_bar.addWidget(lbl_p)
        period_bar.addWidget(self.period_combo)
        period_bar.addSpacing(10)
        period_bar.addWidget(QLabel("Від:"))
        period_bar.addWidget(self.date_from_edit)
        period_bar.addWidget(QLabel("До:"))
        period_bar.addWidget(self.date_to_edit)
        period_bar.addSpacing(12)
        period_bar.addWidget(self.period_hint_lbl)
        period_bar.addStretch()

        self.settings_btn = QPushButton("⚙ Налаштування БД")
        self.settings_btn.clicked.connect(self.open_settings)
        period_bar.addWidget(self.settings_btn)

        root.addWidget(period_frame)

        kpi_bar = QHBoxLayout()
        c1, self.kpi_net_profit = self._make_kpi_card("Чистий прибуток (за період)", "#4ade80")
        c2, self.kpi_frozen = self._make_kpi_card("Очікується від dropt.in.ua", "#facc15")
        c3, self.kpi_in_transit = self._make_kpi_card("Маржа в дорозі / роботі", "#38bdf8")
        c4, self.kpi_turnover = self._make_kpi_card(self._turnover_title(), "#c084fc")
        self.kpi_turnover_title = c4.findChild(QLabel, "KpiTitle")
        c5, self.kpi_buyout_rate = self._make_kpi_card("Відсоток викупу", "#f4f4f5")

        for c in (c1, c2, c3, c4, c5):
            kpi_bar.addWidget(c)
        root.addLayout(kpi_bar)

        self.tabs = QTabWidget()
        root.addWidget(self.tabs, stretch=1)

        self._build_orders_tab()
        self._build_products_tab()
        self._build_expenses_tab()

    def _on_period_mode_changed(self, mode: str) -> None:
        is_custom = mode == "За обрані дати"
        self.date_from_edit.setEnabled(is_custom)
        self.date_to_edit.setEnabled(is_custom)
        self.update_kpis()

    def _get_period_bounds(self) -> tuple[date | None, date | None, str]:
        return period_bounds(
            self.period_combo.currentText(),
            self.date_from_edit.date().toPython(),
            self.date_to_edit.date().toPython(),
        )

    def _in_period(self, created_at: str, start: date | None, end: date | None) -> bool:
        return in_bounds(created_at, start, end)

    def _build_orders_tab(self) -> None:
        tab = QWidget()
        layout = QVBoxLayout(tab)

        bar = QHBoxLayout()
        btn_new = QPushButton("+ Нове замовлення")
        btn_new.setObjectName("PrimaryBtn")
        btn_new.clicked.connect(self.add_order)

        btn_edit = QPushButton("Редагувати / Змінити статус")
        btn_edit.clicked.connect(self.edit_order)

        btn_copy_drop = QPushButton("Скопіювати заявку для dropt.in.ua")
        btn_copy_drop.clicked.connect(self.copy_for_drop)

        btn_del = QPushButton("Видалити")
        btn_del.clicked.connect(self.delete_order)

        btn_refresh = QPushButton("Оновити з хмари")
        btn_refresh.clicked.connect(self.refresh_all)

        btn_export = QPushButton("Експорт CSV")
        btn_export.clicked.connect(self.export_orders_csv)

        bar.addWidget(btn_new)
        bar.addWidget(btn_edit)
        bar.addWidget(btn_copy_drop)
        bar.addWidget(btn_del)
        bar.addWidget(btn_refresh)
        bar.addStretch()
        bar.addWidget(btn_export)
        layout.addLayout(bar)

        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Пошук: ТТН, телефон, артикул, товар, клієнт, № дроп, примітка...")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.setMinimumWidth(320)
        self.search_edit.textChanged.connect(self.render_orders_table)

        self.status_filter = QComboBox()
        self.status_filter.addItem("Усі статуси")
        self.status_filter.addItems(ORDER_STATUSES)
        self.status_filter.currentTextChanged.connect(self.render_orders_table)

        self.delivery_filter = QComboBox()
        self.delivery_filter.addItem("Усі типи угод")
        self.delivery_filter.addItems(DELIVERY_TYPES)
        self.delivery_filter.currentTextChanged.connect(self.render_orders_table)

        btn_reset_filters = QPushButton("Скинути фільтри")
        btn_reset_filters.clicked.connect(self.reset_order_filters)

        self.orders_count_lbl = QLabel("")
        self.orders_count_lbl.setStyleSheet("color: #a1a1aa;")

        filter_bar = QHBoxLayout()
        filter_bar.addWidget(self.search_edit, 1)
        filter_bar.addWidget(self.status_filter)
        filter_bar.addWidget(self.delivery_filter)
        filter_bar.addWidget(btn_reset_filters)
        filter_bar.addWidget(self.orders_count_lbl)
        layout.addLayout(filter_bar)

        cols = [
            "ID",
            "Дата",
            "Арт.",
            "Товар",
            "К-сть",
            "Тип угоди",
            "Статус",
            "ТТН",
            "№ Дроп",
            "Отримувач",
            "Закупка",
            "Продаж",
            "Комісія OLX",
            "Чистий результат",
        ]
        self.orders_table = QTableWidget(0, len(cols))
        self.orders_table.setHorizontalHeaderLabels(cols)
        self.orders_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.orders_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.orders_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.orders_table.setAlternatingRowColors(True)
        self.orders_table.verticalHeader().setVisible(False)
        self.orders_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.orders_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.orders_table.doubleClicked.connect(self.edit_order)

        layout.addWidget(self.orders_table)
        self.tabs.addTab(tab, "1. Замовлення та продажі")

    def _build_products_tab(self) -> None:
        tab = QWidget()
        layout = QVBoxLayout(tab)

        bar = QHBoxLayout()
        btn_add = QPushButton("+ Додати товар у каталог")
        btn_add.setObjectName("PrimaryBtn")
        btn_add.clicked.connect(self.add_product)

        btn_edit = QPushButton("Редагувати")
        btn_edit.clicked.connect(self.edit_product)

        btn_del = QPushButton("Видалити")
        btn_del.clicked.connect(self.delete_product)

        bar.addWidget(btn_add)
        bar.addWidget(btn_edit)
        bar.addWidget(btn_del)
        bar.addStretch()
        layout.addLayout(bar)

        self.product_search_edit = QLineEdit()
        self.product_search_edit.setPlaceholderText("Пошук: артикул, назва, примітка...")
        self.product_search_edit.setClearButtonEnabled(True)
        self.product_search_edit.setMinimumWidth(320)
        self.product_search_edit.textChanged.connect(self.render_products_table)

        self.products_count_lbl = QLabel("")
        self.products_count_lbl.setStyleSheet("color: #a1a1aa;")

        product_filter_bar = QHBoxLayout()
        product_filter_bar.addWidget(self.product_search_edit, 1)
        product_filter_bar.addWidget(self.products_count_lbl)
        layout.addLayout(product_filter_bar)

        cols = ["ID", "Артикул (dropt)", "Назва товару", "Ціна дропа", "Ціна OLX", "Чиста маржа (OLX Дост.)", "Примітка"]
        self.products_table = QTableWidget(0, len(cols))
        self.products_table.setHorizontalHeaderLabels(cols)
        self.products_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.products_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.products_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.products_table.setAlternatingRowColors(True)
        self.products_table.verticalHeader().setVisible(False)
        self.products_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.products_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.products_table.doubleClicked.connect(self.edit_product)

        layout.addWidget(self.products_table)
        self.tabs.addTab(tab, "2. Каталог товарів")

    def _build_expenses_tab(self) -> None:
        tab = QWidget()
        layout = QVBoxLayout(tab)

        bar = QHBoxLayout()
        btn_add = QPushButton("+ Додати витрату")
        btn_add.setObjectName("PrimaryBtn")
        btn_add.clicked.connect(self.add_expense)

        btn_edit = QPushButton("Редагувати")
        btn_edit.clicked.connect(self.edit_expense)

        btn_del = QPushButton("Видалити запис")
        btn_del.clicked.connect(self.delete_expense)

        self.total_expenses_lbl = QLabel("Витрати: 0.00 грн")
        self.total_expenses_lbl.setStyleSheet("color: #f87171; font-weight: bold;")

        bar.addWidget(btn_add)
        bar.addWidget(btn_edit)
        bar.addWidget(btn_del)
        bar.addStretch()
        bar.addWidget(self.total_expenses_lbl)
        layout.addLayout(bar)

        self.expense_search_edit = QLineEdit()
        self.expense_search_edit.setPlaceholderText("Пошук: категорія, коментар, дата, сума...")
        self.expense_search_edit.setClearButtonEnabled(True)
        self.expense_search_edit.setMinimumWidth(320)
        self.expense_search_edit.textChanged.connect(self.render_expenses_table)

        self.expenses_count_lbl = QLabel("")
        self.expenses_count_lbl.setStyleSheet("color: #a1a1aa;")

        expense_filter_bar = QHBoxLayout()
        expense_filter_bar.addWidget(self.expense_search_edit, 1)
        expense_filter_bar.addWidget(self.expenses_count_lbl)
        layout.addLayout(expense_filter_bar)

        cols = ["ID", "Дата", "Категорія витрат", "Сума", "Коментар"]
        self.expenses_table = QTableWidget(0, len(cols))
        self.expenses_table.setHorizontalHeaderLabels(cols)
        self.expenses_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.expenses_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.expenses_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.expenses_table.setAlternatingRowColors(True)
        self.expenses_table.verticalHeader().setVisible(False)
        self.expenses_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.expenses_table.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        self.expenses_table.doubleClicked.connect(self.edit_expense)

        layout.addWidget(self.expenses_table)
        self.tabs.addTab(tab, "3. Витрати та коригування")

    def _show_db_error(self, action: str, exc: Exception) -> None:
        QMessageBox.critical(self, "Помилка бази даних Aiven", f"Не вдалося виконати дію ({action}):\n\n{exc}")

    def refresh_all(self) -> None:
        try:
            self.all_products, self.all_orders, self.all_expenses = self.db.fetch_snapshot()
            self.render_products_table()
            self.render_orders_table()
            self.render_expenses_table()
            self.update_kpis()
        except Exception as exc:
            self._show_db_error("оновлення даних", exc)

    def update_kpis(self) -> None:
        start_d, end_d, label_text = self._get_period_bounds()
        self.period_hint_lbl.setText(label_text)

        orders = [o for o in self.all_orders if self._in_period(str(o["created_at"]), start_d, end_d)]
        expenses = [e for e in self.all_expenses if self._in_period(str(e["created_at"]), start_d, end_d)]

        exp_period_sum = sum(float(e["amount"]) for e in expenses)
        exp_all_sum = sum(float(e["amount"]) for e in self.all_expenses)

        paid_profit = sum(float(o["net_profit"]) for o in orders if o["status"] == "Закрито (маржу виплачено)")
        return_balance = sum(float(o["net_profit"]) for o in orders if o["status"] == "Повернення / Відмова")
        net_on_hand = paid_profit + return_balance - exp_period_sum

        frozen = sum(float(o["net_profit"]) for o in orders if o["status"] == "Отримано (чекаємо виплату)")
        in_work = sum(
            float(o["net_profit"])
            for o in orders
            if o["status"] in ("Нове (очікує ТТН/аванс)", "Передано дропу", "У дорозі")
        )

        turnover = sum(
            float(o["sell_price"]) * int(o["qty"])
            for o in orders
            if o["status"] in ("Отримано (чекаємо виплату)", "Закрито (маржу виплачено)")
        )

        completed = sum(
            1 for o in orders if o["status"] in ("Отримано (чекаємо виплату)", "Закрито (маржу виплачено)")
        )
        returned = sum(1 for o in orders if o["status"] == "Повернення / Відмова")
        total_finished = completed + returned
        buyout_pct = (completed / total_finished * 100.0) if total_finished > 0 else 100.0

        self.kpi_net_profit.setText(f"{net_on_hand:+.2f} грн")
        self.kpi_frozen.setText(f"{frozen:.2f} грн")
        self.kpi_in_transit.setText(f"{in_work:.2f} грн")
        self.kpi_turnover.setText(f"{turnover:.0f} грн")
        self.kpi_buyout_rate.setText(f"{buyout_pct:.0f}% ({completed}/{total_finished})")

        if start_d is None:
            self.total_expenses_lbl.setText(f"Витрати за весь час: {exp_all_sum:.2f} грн")
        else:
            self.total_expenses_lbl.setText(
                f"Витрати за обраний період: {exp_period_sum:.2f} грн  |  За весь час: {exp_all_sum:.2f} грн"
            )

    def render_products_table(self) -> None:
        rows = [
            p
            for p in self.all_products
            if matches_query(self.product_search_edit.text(), p.get("id"), p.get("sku"), p.get("name"), p.get("notes"))
        ]
        self.products_count_lbl.setText(f"Показано {len(rows)} з {len(self.all_products)}")
        self.products_table.setRowCount(len(rows))
        for r_idx, row in enumerate(rows):
            sell_p = float(row["sell_price"])
            drop_p = float(row["drop_price"])
            fee = calc_olx_fee(sell_p, "OLX Доставка", self.tariffs)
            margin = round(sell_p - drop_p - fee, 2)
            vals = [
                str(row["id"]),
                row["sku"],
                row["name"],
                f"{drop_p:.2f}",
                f"{sell_p:.2f}",
                f"{margin:+.2f} грн",
                row["notes"],
            ]
            for c_idx, val in enumerate(vals):
                item = QTableWidgetItem(val)
                if c_idx == 5:
                    item.setForeground(QColor("#4ade80" if margin > 0 else "#f87171"))
                self.products_table.setItem(r_idx, c_idx, item)

    def add_product(self) -> None:
        dlg = ProductDialog(self, tariffs=self.tariffs)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            d = dlg.get_data()
            try:
                with self.db.connect() as conn:
                    with conn.cursor() as cur:
                        cur.execute(
                            f"INSERT INTO {self.db.schema}.products (sku, name, drop_price, sell_price, notes) VALUES (%s, %s, %s, %s, %s)",
                            (d["sku"], d["name"], d["drop_price"], d["sell_price"], d["notes"]),
                        )
                    conn.commit()
                self.refresh_all()
            except Exception as exc:
                self._show_db_error("додавання товару", exc)

    def edit_product(self) -> None:
        row = self.products_table.currentRow()
        if row < 0:
            return
        prod_id = int(self.products_table.item(row, 0).text())
        rec = next((p for p in self.all_products if int(p["id"]) == prod_id), None)
        if not rec:
            return
        dlg = ProductDialog(self, rec, tariffs=self.tariffs)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            d = dlg.get_data()
            try:
                with self.db.connect() as conn:
                    with conn.cursor() as cur:
                        cur.execute(
                            f"""UPDATE {self.db.schema}.products
                               SET sku=%s, name=%s, drop_price=%s, sell_price=%s, notes=%s
                               WHERE id=%s""",
                            (d["sku"], d["name"], d["drop_price"], d["sell_price"], d["notes"], prod_id),
                        )
                    conn.commit()
                self.refresh_all()
            except Exception as exc:
                self._show_db_error("редагування товару", exc)

    def delete_product(self) -> None:
        row = self.products_table.currentRow()
        if row < 0:
            return
        prod_id = int(self.products_table.item(row, 0).text())
        if QMessageBox.question(self, "Підтвердження", "Видалити товар із каталогу?") == QMessageBox.StandardButton.Yes:
            try:
                with self.db.connect() as conn:
                    with conn.cursor() as cur:
                        cur.execute(f"DELETE FROM {self.db.schema}.products WHERE id = %s", (prod_id,))
                    conn.commit()
                self.refresh_all()
            except Exception as exc:
                self._show_db_error("видалення товару", exc)

    def reset_order_filters(self) -> None:
        for w in (self.search_edit, self.status_filter, self.delivery_filter):
            w.blockSignals(True)
        self.search_edit.clear()
        self.status_filter.setCurrentIndex(0)
        self.delivery_filter.setCurrentIndex(0)
        for w in (self.search_edit, self.status_filter, self.delivery_filter):
            w.blockSignals(False)
        self.render_orders_table()

    def render_orders_table(self) -> None:
        status_f = self.status_filter.currentText()
        delivery_f = self.delivery_filter.currentText()
        search_q = self.search_edit.text()

        rows = []
        for o in self.all_orders:
            if status_f != "Усі статуси" and o["status"] != status_f:
                continue
            if delivery_f != "Усі типи угод" and o["delivery_type"] != delivery_f:
                continue
            if not matches_query(
                search_q,
                o.get("id"),
                o.get("product_name"),
                o.get("sku"),
                o.get("ttn"),
                o.get("client_info"),
                o.get("drop_order_id"),
                o.get("notes"),
            ):
                continue
            rows.append(o)

        self.orders_count_lbl.setText(f"Показано {len(rows)} з {len(self.all_orders)}")
        self.orders_table.setRowCount(len(rows))
        status_colors = {
            "Нове (очікує ТТН/аванс)": "#38bdf8",
            "Передано дропу": "#a78bfa",
            "У дорозі": "#60a5fa",
            "Отримано (чекаємо виплату)": "#facc15",
            "Закрито (маржу виплачено)": "#4ade80",
            "Повернення / Відмова": "#f87171",
        }

        for r_idx, row in enumerate(rows):
            qty = int(row["qty"])
            drop_p = float(row["drop_price"])
            sell_p = float(row["sell_price"])
            fee_p = float(row["olx_fee"])
            net_p = float(row["net_profit"])

            vals = [
                str(row["id"]),
                str(row["created_at"]),
                str(row["sku"]),
                str(row["product_name"]),
                str(qty),
                str(row["delivery_type"]),
                str(row["status"]),
                str(row["ttn"]),
                str(row["drop_order_id"]),
                str(row["client_info"]),
                f"{drop_p * qty:.0f}",
                f"{sell_p * qty:.0f}",
                f"{fee_p:.0f}",
                f"{net_p:+.2f}",
            ]
            for c_idx, val in enumerate(vals):
                item = QTableWidgetItem(val)
                if c_idx == 6 and row["status"] in status_colors:
                    item.setForeground(QColor(status_colors[row["status"]]))
                elif c_idx == 13:
                    item.setForeground(QColor("#4ade80" if net_p >= 0 else "#f87171"))
                    font = QFont()
                    font.setBold(True)
                    item.setFont(font)
                self.orders_table.setItem(r_idx, c_idx, item)

    def add_order(self) -> None:
        prods = sorted(self.all_products, key=lambda p: str(p.get("name", "")))
        dlg = OrderDialog(self, prods, tariffs=self.tariffs)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            d = dlg.get_data()
            now_str = datetime.now().strftime("%Y-%m-%d %H:%M")
            try:
                with self.db.connect() as conn:
                    with conn.cursor() as cur:
                        cur.execute(
                            f"""INSERT INTO {self.db.schema}.orders (
                                created_at, product_id, product_name, sku, qty, delivery_type,
                                status, ttn, drop_order_id, client_info, drop_price, sell_price,
                                olx_fee, prepayment, return_loss, net_profit, notes
                            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                            (
                                now_str,
                                d["product_id"],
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
                self.refresh_all()
            except Exception as exc:
                self._show_db_error("створення замовлення", exc)

    def edit_order(self) -> None:
        row = self.orders_table.currentRow()
        if row < 0:
            return
        order_id = int(self.orders_table.item(row, 0).text())
        rec = next((o for o in self.all_orders if int(o["id"]) == order_id), None)
        if not rec:
            return
        prods = sorted(self.all_products, key=lambda p: str(p.get("name", "")))
        dlg = OrderDialog(self, prods, rec, tariffs=self.tariffs)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            d = dlg.get_data()
            try:
                with self.db.connect() as conn:
                    with conn.cursor() as cur:
                        cur.execute(
                            f"""UPDATE {self.db.schema}.orders SET
                                product_id=%s, product_name=%s, sku=%s, qty=%s, delivery_type=%s,
                                status=%s, ttn=%s, drop_order_id=%s, client_info=%s, drop_price=%s,
                                sell_price=%s, olx_fee=%s, prepayment=%s, return_loss=%s, net_profit=%s, notes=%s
                               WHERE id=%s""",
                            (
                                d["product_id"],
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
                self.refresh_all()
            except Exception as exc:
                self._show_db_error("оновлення замовлення", exc)

    def delete_order(self) -> None:
        row = self.orders_table.currentRow()
        if row < 0:
            return
        order_id = int(self.orders_table.item(row, 0).text())
        if QMessageBox.question(self, "Підтвердження", f"Видалити замовлення #{order_id}?") == QMessageBox.StandardButton.Yes:
            try:
                with self.db.connect() as conn:
                    with conn.cursor() as cur:
                        cur.execute(f"DELETE FROM {self.db.schema}.orders WHERE id = %s", (order_id,))
                    conn.commit()
                self.refresh_all()
            except Exception as exc:
                self._show_db_error("видалення замовлення", exc)

    def copy_for_drop(self) -> None:
        row = self.orders_table.currentRow()
        if row < 0:
            QMessageBox.information(self, "Підказка", "Оберіть замовлення у таблиці.")
            return
        order_id = int(self.orders_table.item(row, 0).text())
        o = next((item for item in self.all_orders if int(item["id"]) == order_id), None)
        if not o:
            return

        total_sell = float(o["sell_price"]) * int(o["qty"])
        prepay = float(o["prepayment"])
        if o["delivery_type"] == "OLX Доставка":
            pay_info = f"Зовнішня ТТН (OLX Доставка): {o['ttn'] or 'ВКАЗАТИ ТТН'}"
        elif o["delivery_type"] == "Післяплата (аванс 150 грн)":
            cod = max(0.0, total_sell - prepay)
            pay_info = f"Післяплата (наложка): {cod:.0f} грн (аванс {prepay:.0f} грн отримано)"
        else:
            pay_info = "Повна оплата (без післяплати)"

        text = (
            f"Замовлення для відправки (dropt.in.ua):\n"
            f"• Товар: [{o['sku']}] {o['product_name']} — {o['qty']} шт.\n"
            f"• Оплата/ТТН: {pay_info}\n"
            f"• Отримувач: {o['client_info'] or '—'}\n"
            f"• Примітка: {o['notes'] or 'Перевірити комплектність перед відправкою'}"
        )
        QApplication.clipboard().setText(text)
        QMessageBox.information(self, "Скопійовано", f"Дані замовлення #{order_id} скопійовано в буфер обміну:\n\n{text}")

    def export_orders_csv(self) -> None:
        path, _ = QFileDialog.getSaveFileName(self, "Зберегти CSV", "drop_orders_export.csv", "CSV Files (*.csv)")
        if not path:
            return
        if not self.all_orders:
            return
        headers = list(self.all_orders[0].keys())
        with open(path, "w", newline="", encoding="utf-8-sig") as f:
            writer = csv.writer(f, delimiter=";")
            writer.writerow(headers)
            for r in self.all_orders:
                writer.writerow([r[h] for h in headers])
        QMessageBox.information(self, "Експорт", f"Збережено {len(self.all_orders)} записів у:\n{path}")

    def render_expenses_table(self) -> None:
        query = self.expense_search_edit.text()
        rows = [
            e
            for e in self.all_expenses
            if matches_query(
                query,
                e.get("id"),
                e.get("created_at"),
                e.get("category"),
                f"{float(e['amount']):.2f}",
                e.get("description"),
            )
        ]
        count_text = f"Показано {len(rows)} з {len(self.all_expenses)}"
        if query.strip():
            count_text += f" · на суму {sum(float(e['amount']) for e in rows):.2f} грн"
        self.expenses_count_lbl.setText(count_text)

        self.expenses_table.setRowCount(len(rows))
        for r_idx, row in enumerate(rows):
            amt = float(row["amount"])
            vals = [str(row["id"]), str(row["created_at"]), str(row["category"]), f"{amt:.2f} грн", str(row["description"])]
            for c_idx, val in enumerate(vals):
                self.expenses_table.setItem(r_idx, c_idx, QTableWidgetItem(val))

    def add_expense(self) -> None:
        dlg = ExpenseDialog(self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            d = dlg.get_data()
            try:
                with self.db.connect() as conn:
                    with conn.cursor() as cur:
                        cur.execute(
                            f"INSERT INTO {self.db.schema}.expenses (created_at, category, amount, description) VALUES (%s, %s, %s, %s)",
                            (d["created_at"], d["category"], d["amount"], d["description"]),
                        )
                    conn.commit()
                self.refresh_all()
            except Exception as exc:
                self._show_db_error("додавання витрати", exc)

    def edit_expense(self) -> None:
        row = self.expenses_table.currentRow()
        if row < 0:
            return
        exp_id = int(self.expenses_table.item(row, 0).text())
        rec = next((e for e in self.all_expenses if int(e["id"]) == exp_id), None)
        if not rec:
            return
        dlg = ExpenseDialog(self, rec)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            d = dlg.get_data()
            try:
                with self.db.connect() as conn:
                    with conn.cursor() as cur:
                        cur.execute(
                            f"""UPDATE {self.db.schema}.expenses
                               SET created_at=%s, category=%s, amount=%s, description=%s
                               WHERE id=%s""",
                            (d["created_at"], d["category"], d["amount"], d["description"], exp_id),
                        )
                    conn.commit()
                self.refresh_all()
            except Exception as exc:
                self._show_db_error("редагування витрати", exc)

    def delete_expense(self) -> None:
        row = self.expenses_table.currentRow()
        if row < 0:
            return
        exp_id = int(self.expenses_table.item(row, 0).text())
        if QMessageBox.question(self, "Підтвердження", "Видалити запис про витрату?") == QMessageBox.StandardButton.Yes:
            try:
                with self.db.connect() as conn:
                    with conn.cursor() as cur:
                        cur.execute(f"DELETE FROM {self.db.schema}.expenses WHERE id = %s", (exp_id,))
                    conn.commit()
                self.refresh_all()
            except Exception as exc:
                self._show_db_error("видалення витрати", exc)


def main() -> int:
    app = QApplication(sys.argv)
    icon_path = _resolve_icon_path()
    if icon_path:
        app.setWindowIcon(QIcon(str(icon_path)))

    settings = load_settings()
    db: Database | None = None
    if settings.dsn:
        try:
            db = Database(dsn=settings.dsn, schema=settings.schema)
        except Exception as exc:
            QMessageBox.critical(
                None,
                "Помилка підключення до бази даних",
                f"{exc}\n\nПеревірте налаштування підключення у наступному вікні.",
            )

    tariffs: Tariffs | None = None
    if db is None:
        dlg = SettingsDialog(
            None, dsn=settings.dsn, schema=settings.schema, tariffs=load_tariffs(), require_connect=True
        )
        if dlg.exec() != QDialog.DialogCode.Accepted or dlg.database is None:
            return 1
        db = dlg.database
        tariffs = dlg.tariffs

    window = DropCrmWindow(db, tariffs)
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
