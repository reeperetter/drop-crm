"""Спільна бізнес-логіка Drop CRM (десктоп і Android). Лише стандартна бібліотека, без Qt/Flet/БД.

ЄДИНЕ ДЖЕРЕЛО: desktop_crm/desktop_crm/crm_logic.py.
Копія для Android лежить в android_crm/crm_logic.py (flet збирає застосунок лише з папки android_crm).
Після будь-яких змін у цьому файлі виконайте:  python tools/sync_shared.py
Перевірка, що копії збігаються:               python tools/sync_shared.py --check
Файл має імпортуватись без залежностей від пакета (жодних відносних імпортів).
"""

from __future__ import annotations

import re
from datetime import date, datetime

# ---------------------------------------------------------------- довідники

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

DEFAULT_SCHEMA = "drop_crm"
DEFAULT_OLX_FEE_PERCENT = 2.0
DEFAULT_OLX_FEE_FIXED = 20.0

# ---------------------------------------------------------------- підключення до БД


def normalize_dsn(raw: str | None) -> str:
    url = (raw or "").strip()
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://") :]
    return url


def is_valid_schema(raw: str | None) -> bool:
    return re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", (raw or "").strip()) is not None


def sanitize_schema(raw: str | None) -> str:
    s = (raw or DEFAULT_SCHEMA).strip()
    return s if is_valid_schema(s) else DEFAULT_SCHEMA


# ---------------------------------------------------------------- гроші


def calc_olx_fee(
    sell_price: float,
    delivery_type: str,
    fee_percent: float = DEFAULT_OLX_FEE_PERCENT,
    fee_fixed: float = DEFAULT_OLX_FEE_FIXED,
) -> float:
    """Комісія OLX Доставки: відсоток від суми + фіксована частина. Для інших типів доставки 0."""
    if delivery_type == "OLX Доставка" and sell_price > 0:
        return round(sell_price * (fee_percent / 100.0) + fee_fixed, 2)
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


# ---------------------------------------------------------------- дати та періоди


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


def period_bounds(
    mode: str,
    custom_from: date | None = None,
    custom_to: date | None = None,
    today: date | None = None,
) -> tuple[date | None, date | None, str]:
    """Межі періоду (включно) і підпис для інтерфейсу. Для «За весь час» (і невідомого режиму) межі None."""
    today = today or date.today()

    if mode == "За поточний місяць":
        start = date(today.year, today.month, 1)
        return start, today, f"{start.isoformat()} — {today.isoformat()}"

    if mode == "За поточний квартал":
        q_start_month = ((today.month - 1) // 3) * 3 + 1
        start = date(today.year, q_start_month, 1)
        quarter_num = (today.month - 1) // 3 + 1
        return start, today, f"Q{quarter_num} {today.year} ({start.isoformat()} — {today.isoformat()})"

    if mode == "За поточний рік":
        start = date(today.year, 1, 1)
        return start, today, f"{today.year} рік ({start.isoformat()} — {today.isoformat()})"

    if mode == "За обрані дати":
        start = custom_from or date(today.year, today.month, 1)
        end = custom_to or today
        if start > end:
            start, end = end, start
        return start, end, f"{start.isoformat()} — {end.isoformat()}"

    return None, None, "Усі записи за весь час роботи"


def in_bounds(created_at: str, start: date | None, end: date | None) -> bool:
    """Чи потрапляє запис у межі. Без меж (весь час) потрапляють усі записи, навіть із некоректною датою."""
    if start is None or end is None:
        return True
    rec_date = parse_record_date(created_at)
    if rec_date is None:
        return False
    return start <= rec_date <= end


def in_period(
    created_at: str,
    mode: str,
    custom_from: date | None = None,
    custom_to: date | None = None,
    today: date | None = None,
) -> bool:
    start, end, _ = period_bounds(mode, custom_from, custom_to, today)
    return in_bounds(created_at, start, end)


# ---------------------------------------------------------------- пошук

_PHONE_LIKE = re.compile(r"[\d\s+\-().]+")


def matches_query(query: str | None, *fields: object) -> bool:
    """Пошук без урахування регістру.

    - Кілька слів: кожне має зустрітися в будь-якому з полів («чорний iphone» знайде «iPhone 13, чорний»).
    - Запит з 3+ цифр без літер (телефон, ТТН) шукається ще й без пробілів та розділювачів:
      «050 123 45 67» знайде «+38 (050) 123-45-67», а «20450012» знайде ТТН «2045 0012 3456 7890».
      Цифри порівнюються в межах одного поля, щоб сусідні поля не склеювались у хибний збіг.
    """
    q = (query or "").strip().lower()
    if not q:
        return True
    texts = [str(f).lower() for f in fields if f is not None]
    hay = " ".join(texts)

    if _PHONE_LIKE.fullmatch(q):
        q_digits = re.sub(r"\D", "", q)
        if len(q_digits) >= 3:
            return q in hay or any(q_digits in re.sub(r"\D", "", t) for t in texts)

    return all(word in hay for word in q.split())
