# /// script
# requires-python = ">=3.11"
# dependencies = [
#     "PySide6>=6.7.0",
# ]
# ///

import csv
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QComboBox,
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

DB_PATH = Path(__file__).resolve().parent / "drop_crm.db"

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


class Database:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self._init_db()

    def connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self.connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS products (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    sku TEXT NOT NULL,
                    name TEXT NOT NULL,
                    drop_price REAL NOT NULL DEFAULT 0,
                    sell_price REAL NOT NULL DEFAULT 0,
                    notes TEXT DEFAULT ''
                );

                CREATE TABLE IF NOT EXISTS orders (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at TEXT NOT NULL,
                    product_id INTEGER,
                    product_name TEXT NOT NULL,
                    sku TEXT DEFAULT '',
                    qty INTEGER NOT NULL DEFAULT 1,
                    delivery_type TEXT NOT NULL,
                    status TEXT NOT NULL,
                    ttn TEXT DEFAULT '',
                    drop_order_id TEXT DEFAULT '',
                    client_info TEXT DEFAULT '',
                    drop_price REAL NOT NULL DEFAULT 0,
                    sell_price REAL NOT NULL DEFAULT 0,
                    olx_fee REAL NOT NULL DEFAULT 0,
                    prepayment REAL NOT NULL DEFAULT 0,
                    return_loss REAL NOT NULL DEFAULT 0,
                    net_profit REAL NOT NULL DEFAULT 0,
                    notes TEXT DEFAULT '',
                    FOREIGN KEY(product_id) REFERENCES products(id)
                );

                CREATE TABLE IF NOT EXISTS expenses (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at TEXT NOT NULL,
                    category TEXT NOT NULL,
                    amount REAL NOT NULL DEFAULT 0,
                    description TEXT DEFAULT ''
                );
                """
            )


def calc_olx_fee(sell_price: float, delivery_type: str) -> float:
    """Орієнтовна комісія OLX Доставки (2% + 20 грн). Коригується вручну в формі."""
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
        # Для післяплати: аванс клієнта мінус фактичні витрати на логістику туди-назад
        return round(prepayment - return_loss, 2)

    gross = (sell_price - drop_price) * qty
    return round(gross - olx_fee, 2)


# --- Діалог додавання / редагування товару ---
class ProductDialog(QDialog):
    def __init__(self, parent=None, data: dict | None = None) -> None:
        super().__init__(parent)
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
        self.drop_spin.setValue(data["drop_price"] if data else 0)

        self.sell_spin = QDoubleSpinBox()
        self.sell_spin.setRange(0, 100000)
        self.sell_spin.setDecimals(2)
        self.sell_spin.setSuffix(" грн")
        self.sell_spin.setValue(data["sell_price"] if data else 0)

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
        fee = calc_olx_fee(sell, "OLX Доставка")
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


# --- Діалог додавання / редагування замовлення ---
class OrderDialog(QDialog):
    def __init__(self, parent=None, products: list[sqlite3.Row] = None, data: dict | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Картка замовлення")
        self.setMinimumWidth(500)
        self.products = products or []
        self._is_editing = data is not None

        layout = QVBoxLayout(self)
        form = QFormLayout()

        self.product_combo = QComboBox()
        self.product_combo.addItem("— Ввести товар вручну —", None)
        for p in self.products:
            self.product_combo.addItem(f"[{p['sku']}] {p['name']} ({p['sell_price']:.0f} грн)", dict(p))

        self.sku_edit = QLineEdit(data["sku"] if data else "")
        self.name_edit = QLineEdit(data["product_name"] if data else "")

        self.qty_spin = QDoubleSpinBox()
        self.qty_spin.setRange(1, 100)
        self.qty_spin.setDecimals(0)
        self.qty_spin.setValue(data["qty"] if data else 1)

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
        self.drop_spin.setValue(data["drop_price"] if data else 0)

        self.sell_spin = QDoubleSpinBox()
        self.sell_spin.setRange(0, 100000)
        self.sell_spin.setSuffix(" грн")
        self.sell_spin.setValue(data["sell_price"] if data else 0)

        self.fee_spin = QDoubleSpinBox()
        self.fee_spin.setRange(0, 10000)
        self.fee_spin.setSuffix(" грн")
        self.fee_spin.setValue(data["olx_fee"] if data else 0)

        self.prepay_spin = QDoubleSpinBox()
        self.prepay_spin.setRange(0, 10000)
        self.prepay_spin.setSuffix(" грн")
        self.prepay_spin.setValue(data["prepayment"] if data else 0)

        self.loss_spin = QDoubleSpinBox()
        self.loss_spin.setRange(0, 10000)
        self.loss_spin.setSuffix(" грн")
        self.loss_spin.setValue(data["return_loss"] if data else 0)

        self.notes_edit = QLineEdit(data["notes"] if data else "")

        self.profit_label = QLabel("Розрахунковий чистий результат: 0.00 грн")
        self.profit_label.setStyleSheet("font-size: 13px; font-weight: bold; color: #38bdf8;")

        # Сигнали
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
            idx = self.product_combo.findData(data["product_id"], role=Qt.ItemDataRole.UserRole)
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
            self.sku_edit.setText(prod["sku"])
            self.name_edit.setText(prod["name"])
            self.drop_spin.setValue(prod["drop_price"])
            self.sell_spin.setValue(prod["sell_price"])
            self._on_delivery_or_price_changed()

    def _on_delivery_or_price_changed(self) -> None:
        d_type = self.delivery_combo.currentText()
        total_sell = self.sell_spin.value() * int(self.qty_spin.value())
        self.fee_spin.setValue(calc_olx_fee(total_sell, d_type))
        if d_type == "Післяплата (аванс 150 грн)" and self.prepay_spin.value() == 0:
            self.prepay_spin.setValue(150.0)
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


# --- Діалог додавання витрат ---
class ExpenseDialog(QDialog):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Нова витрата / коригування")
        self.setMinimumWidth(400)

        layout = QVBoxLayout(self)
        form = QFormLayout()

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

        self.amount_spin = QDoubleSpinBox()
        self.amount_spin.setRange(0.01, 100000)
        self.amount_spin.setSuffix(" грн")

        self.desc_edit = QLineEdit()
        self.desc_edit.setPlaceholderText("Коментар (наприклад: за замовлення #12)")

        form.addRow("Категорія:", self.cat_combo)
        form.addRow("Сума:", self.amount_spin)
        form.addRow("Опис:", self.desc_edit)
        layout.addLayout(form)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def get_data(self) -> dict:
        return {
            "category": self.cat_combo.currentText().strip(),
            "amount": self.amount_spin.value(),
            "description": self.desc_edit.text().strip(),
        }


# --- Головне вікно CRM ---
class DropCrmWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.db = Database(DB_PATH)
        self.setWindowTitle(f"OLX + dropt.in.ua CRM  |  БД: {DB_PATH.name}")
        self.resize(1180, 720)
        self.setMinimumSize(960, 600)

        self._apply_dark_theme()
        self._build_ui()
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
            QLineEdit, QComboBox, QDoubleSpinBox {
                background-color: #27272a;
                border: 1px solid #3f3f46;
                border-radius: 4px;
                padding: 5px 8px;
                color: #f4f4f5;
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
            QFrame#KpiCard {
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
        root.setSpacing(12)

        # --- Верхній KPI-дашборд ---
        kpi_bar = QHBoxLayout()
        c1, self.kpi_net_profit = self._make_kpi_card("Чистий прибуток (на руках)", "#4ade80")
        c2, self.kpi_frozen = self._make_kpi_card("Очікується від dropt.in.ua", "#facc15")
        c3, self.kpi_in_transit = self._make_kpi_card("Маржа в дорозі / роботі", "#38bdf8")
        c4, self.kpi_month_turnover = self._make_kpi_card("Оборот за поточний місяць (ліміт ~35к)", "#c084fc")
        c5, self.kpi_buyout_rate = self._make_kpi_card("Відсоток викупу", "#f4f4f5")

        for c in (c1, c2, c3, c4, c5):
            kpi_bar.addWidget(c)
        root.addLayout(kpi_bar)

        # --- Вкладки ---
        self.tabs = QTabWidget()
        root.addWidget(self.tabs, stretch=1)

        self._build_orders_tab()
        self._build_products_tab()
        self._build_expenses_tab()

    # ================= ВКЛАДКА 1: ЗАМОВЛЕННЯ =================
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

        btn_export = QPushButton("Експорт CSV")
        btn_export.clicked.connect(self.export_orders_csv)

        self.status_filter = QComboBox()
        self.status_filter.addItem("Усі статуси")
        self.status_filter.addItems(ORDER_STATUSES)
        self.status_filter.currentTextChanged.connect(self.load_orders)

        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Пошук: ТТН, артикул, товар, клієнт...")
        self.search_edit.setMaximumWidth(260)
        self.search_edit.textChanged.connect(self.load_orders)

        bar.addWidget(btn_new)
        bar.addWidget(btn_edit)
        bar.addWidget(btn_copy_drop)
        bar.addWidget(btn_del)
        bar.addStretch()
        bar.addWidget(self.status_filter)
        bar.addWidget(self.search_edit)
        bar.addWidget(btn_export)
        layout.addLayout(bar)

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

    # ================= ВКЛАДКА 2: КАТАЛОГ ТОВАРІВ =================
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

    # ================= ВКЛАДКА 3: ВИТРАТИ =================
    def _build_expenses_tab(self) -> None:
        tab = QWidget()
        layout = QVBoxLayout(tab)

        bar = QHBoxLayout()
        btn_add = QPushButton("+ Додати витрату")
        btn_add.setObjectName("PrimaryBtn")
        btn_add.clicked.connect(self.add_expense)

        btn_del = QPushButton("Видалити запис")
        btn_del.clicked.connect(self.delete_expense)

        self.total_expenses_lbl = QLabel("Усього додаткових витрат: 0.00 грн")
        self.total_expenses_lbl.setStyleSheet("color: #f87171; font-weight: bold;")

        bar.addWidget(btn_add)
        bar.addWidget(btn_del)
        bar.addStretch()
        bar.addWidget(self.total_expenses_lbl)
        layout.addLayout(bar)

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

        layout.addWidget(self.expenses_table)
        self.tabs.addTab(tab, "3. Витрати та коригування")

    # ================= ЛОГІКА ДАНИХ =================
    def refresh_all(self) -> None:
        self.load_products()
        self.load_orders()
        self.load_expenses()
        self.update_kpis()

    def update_kpis(self) -> None:
        month_prefix = datetime.now().strftime("%Y-%m")
        with self.db.connect() as conn:
            orders = conn.execute("SELECT * FROM orders").fetchall()
            exp_sum = conn.execute("SELECT COALESCE(SUM(amount), 0) FROM expenses").fetchone()[0]

        paid_profit = sum(o["net_profit"] for o in orders if o["status"] == "Закрито (маржу виплачено)")
        return_balance = sum(o["net_profit"] for o in orders if o["status"] == "Повернення / Відмова")
        net_on_hand = paid_profit + return_balance - exp_sum

        frozen = sum(o["net_profit"] for o in orders if o["status"] == "Отримано (чекаємо виплату)")
        in_work = sum(
            o["net_profit"]
            for o in orders
            if o["status"] in ("Нове (очікує ТТН/аванс)", "Передано дропу", "У дорозі")
        )

        month_turnover = sum(
            o["sell_price"] * o["qty"]
            for o in orders
            if o["created_at"].startswith(month_prefix)
            and o["status"] in ("Отримано (чекаємо виплату)", "Закрито (маржу виплачено)")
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
        self.kpi_month_turnover.setText(f"{month_turnover:.0f} грн")
        self.kpi_buyout_rate.setText(f"{buyout_pct:.0f}% ({completed}/{total_finished})")

    # --- CRUD Товари ---
    def load_products(self) -> None:
        with self.db.connect() as conn:
            rows = conn.execute("SELECT * FROM products ORDER BY id DESC").fetchall()

        self.products_table.setRowCount(len(rows))
        for r_idx, row in enumerate(rows):
            fee = calc_olx_fee(row["sell_price"], "OLX Доставка")
            margin = round(row["sell_price"] - row["drop_price"] - fee, 2)
            vals = [
                str(row["id"]),
                row["sku"],
                row["name"],
                f"{row['drop_price']:.2f}",
                f"{row['sell_price']:.2f}",
                f"{margin:+.2f} грн",
                row["notes"],
            ]
            for c_idx, val in enumerate(vals):
                item = QTableWidgetItem(val)
                if c_idx == 5:
                    item.setForeground(QColor("#4ade80" if margin > 0 else "#f87171"))
                self.products_table.setItem(r_idx, c_idx, item)

    def add_product(self) -> None:
        dlg = ProductDialog(self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            d = dlg.get_data()
            with self.db.connect() as conn:
                conn.execute(
                    "INSERT INTO products (sku, name, drop_price, sell_price, notes) VALUES (?, ?, ?, ?, ?)",
                    (d["sku"], d["name"], d["drop_price"], d["sell_price"], d["notes"]),
                )
            self.refresh_all()

    def edit_product(self) -> None:
        row = self.products_table.currentRow()
        if row < 0:
            return
        prod_id = int(self.products_table.item(row, 0).text())
        with self.db.connect() as conn:
            rec = conn.execute("SELECT * FROM products WHERE id = ?", (prod_id,)).fetchone()
        if not rec:
            return
        dlg = ProductDialog(self, dict(rec))
        if dlg.exec() == QDialog.DialogCode.Accepted:
            d = dlg.get_data()
            with self.db.connect() as conn:
                conn.execute(
                    """UPDATE products
                       SET sku=?, name=?, drop_price=?, sell_price=?, notes=?
                       WHERE id=?""",
                    (d["sku"], d["name"], d["drop_price"], d["sell_price"], d["notes"], prod_id),
                )
            self.refresh_all()

    def delete_product(self) -> None:
        row = self.products_table.currentRow()
        if row < 0:
            return
        prod_id = int(self.products_table.item(row, 0).text())
        if QMessageBox.question(self, "Підтвердження", "Видалити товар із каталогу?") == QMessageBox.StandardButton.Yes:
            with self.db.connect() as conn:
                conn.execute("DELETE FROM products WHERE id = ?", (prod_id,))
            self.refresh_all()

    # --- CRUD Замовлення ---
    def load_orders(self) -> None:
        status_f = self.status_filter.currentText()
        search_q = self.search_edit.text().strip().lower()

        query = "SELECT * FROM orders WHERE 1=1"
        params: list = []
        if status_f != "Усі статуси":
            query += " AND status = ?"
            params.append(status_f)
        if search_q:
            query += " AND (LOWER(product_name) LIKE ? OR LOWER(sku) LIKE ? OR LOWER(ttn) LIKE ? OR LOWER(client_info) LIKE ?)"
            like = f"%{search_q}%"
            params.extend([like, like, like, like])
        query += " ORDER BY id DESC"

        with self.db.connect() as conn:
            rows = conn.execute(query, params).fetchall()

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
            vals = [
                str(row["id"]),
                row["created_at"],
                row["sku"],
                row["product_name"],
                str(row["qty"]),
                row["delivery_type"],
                row["status"],
                row["ttn"],
                row["drop_order_id"],
                row["client_info"],
                f"{row['drop_price'] * row['qty']:.0f}",
                f"{row['sell_price'] * row['qty']:.0f}",
                f"{row['olx_fee']:.0f}",
                f"{row['net_profit']:+.2f}",
            ]
            for c_idx, val in enumerate(vals):
                item = QTableWidgetItem(val)
                if c_idx == 6 and row["status"] in status_colors:
                    item.setForeground(QColor(status_colors[row["status"]]))
                elif c_idx == 13:
                    item.setForeground(QColor("#4ade80" if row["net_profit"] >= 0 else "#f87171"))
                    font = QFont()
                    font.setBold(True)
                    item.setFont(font)
                self.orders_table.setItem(r_idx, c_idx, item)

    def add_order(self) -> None:
        with self.db.connect() as conn:
            prods = conn.execute("SELECT * FROM products ORDER BY name").fetchall()
        dlg = OrderDialog(self, prods)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            d = dlg.get_data()
            now_str = datetime.now().strftime("%Y-%m-%d %H:%M")
            with self.db.connect() as conn:
                conn.execute(
                    """INSERT INTO orders (
                        created_at, product_id, product_name, sku, qty, delivery_type,
                        status, ttn, drop_order_id, client_info, drop_price, sell_price,
                        olx_fee, prepayment, return_loss, net_profit, notes
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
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
            self.refresh_all()

    def edit_order(self) -> None:
        row = self.orders_table.currentRow()
        if row < 0:
            return
        order_id = int(self.orders_table.item(row, 0).text())
        with self.db.connect() as conn:
            rec = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
            prods = conn.execute("SELECT * FROM products ORDER BY name").fetchall()
        if not rec:
            return
        dlg = OrderDialog(self, prods, dict(rec))
        if dlg.exec() == QDialog.DialogCode.Accepted:
            d = dlg.get_data()
            with self.db.connect() as conn:
                conn.execute(
                    """UPDATE orders SET
                        product_id=?, product_name=?, sku=?, qty=?, delivery_type=?,
                        status=?, ttn=?, drop_order_id=?, client_info=?, drop_price=?,
                        sell_price=?, olx_fee=?, prepayment=?, return_loss=?, net_profit=?, notes=?
                       WHERE id=?""",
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
            self.refresh_all()

    def delete_order(self) -> None:
        row = self.orders_table.currentRow()
        if row < 0:
            return
        order_id = int(self.orders_table.item(row, 0).text())
        if QMessageBox.question(self, "Підтвердження", f"Видалити замовлення #{order_id}?") == QMessageBox.StandardButton.Yes:
            with self.db.connect() as conn:
                conn.execute("DELETE FROM orders WHERE id = ?", (order_id,))
            self.refresh_all()

    def copy_for_drop(self) -> None:
        row = self.orders_table.currentRow()
        if row < 0:
            QMessageBox.information(self, "Підказка", "Оберіть замовлення у таблиці.")
            return
        order_id = int(self.orders_table.item(row, 0).text())
        with self.db.connect() as conn:
            o = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
        if not o:
            return

        total_sell = o["sell_price"] * o["qty"]
        if o["delivery_type"] == "OLX Доставка":
            pay_info = f"Зовнішня ТТН (OLX Доставка): {o['ttn'] or 'ВКАЗАТИ ТТН'}"
        elif o["delivery_type"] == "Післяплата (аванс 150 грн)":
            cod = max(0.0, total_sell - o["prepayment"])
            pay_info = f"Післяплата (наложка): {cod:.0f} грн (аванс {o['prepayment']:.0f} грн отримано)"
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
        with self.db.connect() as conn:
            rows = conn.execute("SELECT * FROM orders ORDER BY id DESC").fetchall()
        if not rows:
            return
        with open(path, "w", newline="", encoding="utf-8-sig") as f:
            writer = csv.writer(f, delimiter=";")
            writer.writerow(rows[0].keys())
            for r in rows:
                writer.writerow(list(r))
        QMessageBox.information(self, "Експорт", f"Збережено {len(rows)} записів у:\n{path}")

    # --- CRUD Витрати ---
    def load_expenses(self) -> None:
        with self.db.connect() as conn:
            rows = conn.execute("SELECT * FROM expenses ORDER BY id DESC").fetchall()
        self.expenses_table.setRowCount(len(rows))
        total = 0.0
        for r_idx, row in enumerate(rows):
            total += row["amount"]
            vals = [str(row["id"]), row["created_at"], row["category"], f"{row['amount']:.2f} грн", row["description"]]
            for c_idx, val in enumerate(vals):
                self.expenses_table.setItem(r_idx, c_idx, QTableWidgetItem(val))
        self.total_expenses_lbl.setText(f"Усього додаткових витрат: {total:.2f} грн")

    def add_expense(self) -> None:
        dlg = ExpenseDialog(self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            d = dlg.get_data()
            now_str = datetime.now().strftime("%Y-%m-%d %H:%M")
            with self.db.connect() as conn:
                conn.execute(
                    "INSERT INTO expenses (created_at, category, amount, description) VALUES (?, ?, ?, ?)",
                    (now_str, d["category"], d["amount"], d["description"]),
                )
            self.refresh_all()

    def delete_expense(self) -> None:
        row = self.expenses_table.currentRow()
        if row < 0:
            return
        exp_id = int(self.expenses_table.item(row, 0).text())
        if QMessageBox.question(self, "Підтвердження", "Видалити запис про витрату?") == QMessageBox.StandardButton.Yes:
            with self.db.connect() as conn:
                conn.execute("DELETE FROM expenses WHERE id = ?", (exp_id,))
            self.refresh_all()


if __name__ == "__main__":
    app = QApplication(sys.argv)
    window = DropCrmWindow()
    window.show()
    sys.exit(app.exec())
