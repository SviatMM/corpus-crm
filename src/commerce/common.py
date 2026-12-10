"""Спільні утиліти домену комерції CRM: Decimal, дати UTC, RBAC, форматери й LTV."""

import logging
import re
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from db import money_float
from service import CrmError

logger = logging.getLogger("corpus_crm.commerce")
_TWO_DP = Decimal("0.01")
_HUNDRED = Decimal("100")
_MAX_DEAL_AMOUNT = Decimal("9999999999.99")
_PIPELINE_DEFAULT_LOCK_KEY = 8102001

_UK_TRANSLIT: dict[str, str] = {
    "а": "a",
    "б": "b",
    "в": "v",
    "г": "h",
    "ґ": "g",
    "д": "d",
    "е": "e",
    "є": "ye",
    "ж": "zh",
    "з": "z",
    "и": "y",
    "і": "i",
    "ї": "yi",
    "й": "y",
    "к": "k",
    "л": "l",
    "м": "m",
    "н": "n",
    "о": "o",
    "п": "p",
    "р": "r",
    "с": "s",
    "т": "t",
    "у": "u",
    "ф": "f",
    "х": "kh",
    "ц": "ts",
    "ч": "ch",
    "ш": "sh",
    "щ": "shch",
    "ь": "",
    "ю": "yu",
    "я": "ya",
    "ё": "yo",
    "э": "e",
    "ы": "y",
    "ъ": "",
}


def _ensure_utc(value: datetime | None) -> datetime | None:
    """Нормалізувати naive/aware datetime до timezone-aware UTC."""
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def calculate_deal_item_total(
    unit_price: Decimal,
    quantity: int,
    discount_percent: Decimal = Decimal("0.00"),
) -> Decimal:
    """Порахувати line_total позиції угоди строго в Decimal під chk_crm_deal_items."""
    # 1. Нормалізуємо ціну та знижку в Decimal (жодних float і NaN/Infinity)
    try:
        raw_price = Decimal(str(unit_price))
        raw_discount = Decimal(str(discount_percent))
    except (InvalidOperation, ValueError) as exc:
        raise CrmError("Некоректні числові реквізити позиції угоди", 400) from exc
    if not raw_price.is_finite() or not raw_discount.is_finite():
        raise CrmError("Ціна та знижка мають бути скінченними числами", 400)

    price = raw_price.quantize(_TWO_DP, rounding=ROUND_HALF_UP)
    discount = raw_discount.quantize(_TWO_DP, rounding=ROUND_HALF_UP)
    if price <= Decimal("0.00"):
        raise CrmError("Ціна позиції має бути більшою за 0", 400)
    if quantity < 1 or quantity > 500:
        raise CrmError("Кількість позиції має бути від 1 до 500", 400)
    if discount < Decimal("0.00") or discount > _HUNDRED:
        raise CrmError("Знижка має бути в межах від 0% до 100%", 400)

    # 2. Відтворюємо формулу ROUND(unit_price * quantity * (1 - discount / 100.0), 2)
    multiplier = Decimal("1") - (discount / _HUNDRED)
    total = (price * Decimal(quantity) * multiplier).quantize(
        _TWO_DP, rounding=ROUND_HALF_UP
    )
    if total > _MAX_DEAL_AMOUNT:
        raise CrmError("Сума позиції перевищує максимально допустиме значення", 400)
    return max(Decimal("0.00"), total)


def normalize_tag_slug(raw_tag: str) -> str:
    """Перетворити назву тегу (включно з кирилицею) на валідний slug chk_crm_tags."""
    # 1. Транслітеруємо українські/кириличні символи у латиницю
    lowered = raw_tag.strip().lower()
    translit = "".join(_UK_TRANSLIT.get(ch, ch) for ch in lowered)

    # 2. Залишаємо лише [a-z0-9_-] і прибираємо зайві дефіси
    slug = re.sub(r"[^a-z0-9_-]+", "-", translit).strip("-_")
    slug = re.sub(r"-{2,}", "-", slug)
    if not slug or not slug[0].isalnum():
        slug = f"tag-{slug}" if slug else "tag-custom"
    if len(slug) < 2:
        slug = f"t-{slug}"
    return slug[:60]


def require_permission(operator: dict, permission_key: str) -> None:
    """Перевірити 3NF-право ролі оператора з crm_roles (admin має всі права)."""
    perms = operator.get("permissions") or {}
    if perms.get("is_admin") or operator.get("role") == "admin":
        return
    if not perms.get(permission_key):
        raise CrmError(
            f"Недостатньо прав ролі «{operator.get('role', 'unknown')}» "
            f"(потрібне право {permission_key})",
            403,
        )


def _render_template_text(template_text: str, variables: dict[str, str]) -> str:
    """Підставити безпечні плейсхолдери {{key}} у текст шаблону повідомлення."""
    rendered = template_text
    for key, val in variables.items():
        rendered = rendered.replace(f"{{{{{key}}}}}", str(val))
    return rendered


def _recalculate_company_ltv(
    cur,
    company_id: int | None,
    *,
    activate_if_won: bool = False,
) -> Decimal:
    """Детерміновано перерахувати lifetime_value B2B-компанії з усіх won-угод."""
    if company_id is None:
        return Decimal("0.00")

    # 1. Блокуємо рядок компанії FOR UPDATE для узгодженого оновлення LTV
    cur.execute(
        "SELECT id, status FROM crm_companies WHERE id = %s FOR UPDATE",
        (company_id,),
    )
    comp = cur.fetchone()
    if comp is None:
        return Decimal("0.00")

    # 2. Рахуємо точну суму всіх виграних угод компанії в Decimal
    cur.execute(
        """
        SELECT COALESCE(SUM(amount), 0.00) AS total_won
        FROM crm_deals
        WHERE company_id = %s AND status = 'won'
        """,
        (company_id,),
    )
    total_won = Decimal(str(cur.fetchone()["total_won"])).quantize(
        _TWO_DP, rounding=ROUND_HALF_UP
    )
    next_status = (
        "active" if activate_if_won and total_won > Decimal("0.00") else comp["status"]
    )
    cur.execute(
        """
        UPDATE crm_companies
        SET lifetime_value = %s,
            status = %s,
            updated_at = now()
        WHERE id = %s
        """,
        (total_won, next_status, company_id),
    )
    return total_won


def _format_deal_row(row: dict) -> dict:
    """Відформатувати рядок crm_deals із метаданими воронки й клієнта у JSON."""
    return {
        "id": row["id"],
        "pipeline_id": row["pipeline_id"],
        "pipeline_code": row["pipeline_code"],
        "pipeline_name": row["pipeline_name"],
        "stage_id": row["stage_id"],
        "stage_code": row["stage_code"],
        "stage_name": row["stage_name"],
        "stage_type": row["stage_type"],
        "win_probability": int(row["win_probability"]),
        "customer_id": row["customer_id"],
        "customer_name": row["customer_name"],
        "customer_email": row["customer_email"],
        "company_id": row["company_id"],
        "company_name": row["company_name"],
        "owner_operator_id": row["owner_operator_id"],
        "owner_name": row["owner_name"],
        "external_order_id": row["external_order_id"],
        "title": row["title"],
        "currency": row["currency"],
        "amount": money_float(row["amount"]),
        "priority": row["priority"],
        "status": row["status"],
        "lost_reason": row["lost_reason"],
        "items_count": int(row.get("items_count") or 0),
        "expected_close_date": (
            row["expected_close_date"].isoformat()
            if row["expected_close_date"]
            else None
        ),
        "stage_entered_at": row["stage_entered_at"].isoformat(),
        "won_at": row["won_at"].isoformat() if row["won_at"] else None,
        "lost_at": row["lost_at"].isoformat() if row["lost_at"] else None,
        "created_at": row["created_at"].isoformat(),
        "updated_at": row["updated_at"].isoformat(),
    }


def _format_task_row(r: dict, now_utc: datetime) -> dict:
    """Відформатувати рядок crm_tasks із прапорцем прострочення is_overdue."""
    is_overdue = (
        r["status"] in ("todo", "in_progress", "overdue") and r["due_at"] < now_utc
    )
    return {
        "id": r["id"],
        "title": r["title"],
        "description": r["description"],
        "task_type": r["task_type"],
        "priority": r["priority"],
        "status": r["status"],
        "is_overdue": is_overdue,
        "assigned_operator_id": r["assigned_operator_id"],
        "assignee_name": r["assignee_name"],
        "escalate_to_operator_id": r["escalate_to_operator_id"],
        "escalate_to_name": r["escalate_to_name"],
        "customer_id": r["customer_id"],
        "customer_name": r["customer_name"],
        "company_id": r["company_id"],
        "deal_id": r["deal_id"],
        "deal_title": r["deal_title"],
        "ticket_id": r["ticket_id"],
        "due_at": r["due_at"].isoformat(),
        "reminder_at": r["reminder_at"].isoformat() if r["reminder_at"] else None,
        "escalated_at": r["escalated_at"].isoformat() if r["escalated_at"] else None,
        "completed_at": r["completed_at"].isoformat() if r["completed_at"] else None,
        "created_at": r["created_at"].isoformat(),
        "updated_at": r["updated_at"].isoformat(),
    }
