"""Бізнес-логіка CORPUS CRM v0.3.0: воронки, угоди, B2B, задачі, PIM RO, 3NF-теги."""

import json
import logging
import re
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

import psycopg

from commerce_schemas import (
    ActivityCreateRequest,
    CatalogSyncRequest,
    CompanyCreateRequest,
    CompanyUpdateRequest,
    CustomerCreateRequest,
    DealCreateRequest,
    DealItemCreateRequest,
    DealMoveStageRequest,
    DealUpdateRequest,
    PipelineCreateRequest,
    TagCreateRequest,
    TaskCreateRequest,
    TaskUpdateRequest,
    TemplateCreateRequest,
    TemplateUpdateRequest,
)
from db import escape_ilike, get_crm_connection, money_float, require_row
from service import CrmError

logger = logging.getLogger("corpus_crm.commerce")
_TWO_DP = Decimal("0.01")
_HUNDRED = Decimal("100")
_MAX_DEAL_AMOUNT = Decimal("9999999999.99")
_PIPELINE_DEFAULT_LOCK_KEY = 8102001


def _ensure_utc(value: datetime | None) -> datetime | None:
    """Нормалізувати naive/aware datetime до timezone-aware UTC."""
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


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


# --- 1. ЧИСТІ ФУНКЦІЇ РОЗРАХУНКУ, СЛАГІВ І RBAC ---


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


# --- 2. 3NF-ТЕГИ КЛІЄНТІВ (crm_tags + crm_customer_tags) ---


def sync_customer_tags_in_tx(
    cur,
    *,
    customer_id: int,
    raw_tags: list[str],
    operator_id: int | None = None,
) -> list[str]:
    """Синхронізувати теги клієнта в 3NF таблицях crm_tags та crm_customer_tags."""
    # 1. Гарантуємо наявність кожного тегу в довіднику crm_tags і збираємо id
    tag_ids: list[int] = []
    slugs: list[str] = []
    seen_slugs: set[str] = set()
    for raw in raw_tags:
        clean_name = raw.strip()[:80]
        if not clean_name:
            continue
        slug = normalize_tag_slug(clean_name)
        if slug in seen_slugs:
            continue
        seen_slugs.add(slug)
        cur.execute(
            """
            INSERT INTO crm_tags (slug, name, category, color_hex)
            VALUES (%s, %s, 'segment', '#6b7280')
            ON CONFLICT (slug) DO NOTHING
            """,
            (slug, clean_name),
        )
        cur.execute("SELECT id, slug FROM crm_tags WHERE slug = %s", (slug,))
        row = cur.fetchone()
        tag_ids.append(int(row["id"]))
        slugs.append(row["slug"])

    # 2. Атомарно оновлюємо зв'язки M:N у crm_customer_tags
    cur.execute(
        "DELETE FROM crm_customer_tags WHERE customer_id = %s",
        (customer_id,),
    )
    for tag_id in tag_ids:
        cur.execute(
            """
            INSERT INTO crm_customer_tags (
                customer_id, tag_id, assigned_by_operator_id
            )
            VALUES (%s, %s, %s)
            ON CONFLICT (customer_id, tag_id) DO NOTHING
            """,
            (customer_id, tag_id, operator_id),
        )
    return slugs


def fetch_customer_tags_map(
    cur,
    customer_ids: list[int],
) -> dict[int, list[dict]]:
    """Пакетно завантажити 3NF-теги для списку клієнтів без N+1 запитів."""
    if not customer_ids:
        return {}
    cur.execute(
        """
        SELECT ct.customer_id, t.id, t.slug, t.name, t.category, t.color_hex
        FROM crm_customer_tags ct
        JOIN crm_tags t ON t.id = ct.tag_id
        WHERE ct.customer_id = ANY(%s)
        ORDER BY t.name ASC
        """,
        (customer_ids,),
    )
    result: dict[int, list[dict]] = {cid: [] for cid in customer_ids}
    for row in cur.fetchall():
        result[int(row["customer_id"])].append(
            {
                "id": row["id"],
                "slug": row["slug"],
                "name": row["name"],
                "category": row["category"],
                "color_hex": row["color_hex"],
            }
        )
    return result


# --- 3. КАСТОМНІ ВОРОНКИ ТА ЕТАПИ ---


def list_pipelines() -> list[dict]:
    """Повернути активні воронки з етапами та агрегованою статистикою угод."""
    with get_crm_connection() as conn, conn.cursor() as cur:
        # 1. Завантажуємо воронки та агрегати відкритих угод за воронкою
        cur.execute(
            """
            SELECT p.id, p.code, p.name, p.description, p.pipeline_type,
                   p.is_default, p.is_active, p.created_at,
                   COUNT(d.id) FILTER (WHERE d.status = 'open') AS open_deals_count,
                   COALESCE(
                       SUM(d.amount) FILTER (WHERE d.status = 'open'), 0
                   ) AS open_deals_amount
            FROM crm_pipelines p
            LEFT JOIN crm_deals d ON d.pipeline_id = p.id
            WHERE p.is_active = TRUE
            GROUP BY p.id
            ORDER BY p.is_default DESC, p.id ASC
            """
        )
        pipelines = cur.fetchall()
        if not pipelines:
            return []

        # 2. Пакетно завантажуємо етапи для всіх воронок (нуль N+1)
        pipe_ids = [int(p["id"]) for p in pipelines]
        cur.execute(
            """
            SELECT id, pipeline_id, code, name, sort_order, stage_type,
                   win_probability, sla_hours, rotting_days, color_hex,
                   auto_actions_json
            FROM crm_pipeline_stages
            WHERE pipeline_id = ANY(%s)
            ORDER BY pipeline_id ASC, sort_order ASC
            """,
            (pipe_ids,),
        )
        stages_by_pipe: dict[int, list[dict]] = {pid: [] for pid in pipe_ids}
        for st in cur.fetchall():
            stages_by_pipe[int(st["pipeline_id"])].append(
                {
                    "id": st["id"],
                    "pipeline_id": st["pipeline_id"],
                    "code": st["code"],
                    "name": st["name"],
                    "sort_order": int(st["sort_order"]),
                    "stage_type": st["stage_type"],
                    "win_probability": int(st["win_probability"]),
                    "sla_hours": st["sla_hours"],
                    "rotting_days": st["rotting_days"],
                    "color_hex": st["color_hex"],
                    "auto_actions": list(st["auto_actions_json"] or []),
                }
            )

    return [
        {
            "id": p["id"],
            "code": p["code"],
            "name": p["name"],
            "description": p["description"],
            "pipeline_type": p["pipeline_type"],
            "is_default": bool(p["is_default"]),
            "open_deals_count": int(p["open_deals_count"]),
            "open_deals_amount": money_float(p["open_deals_amount"]),
            "created_at": p["created_at"].isoformat(),
            "stages": stages_by_pipe.get(int(p["id"]), []),
        }
        for p in pipelines
    ]


def create_pipeline(operator: dict, req: PipelineCreateRequest) -> dict:
    """Створити нову кастомну воронку продажів із набором етапів (RBAC)."""
    require_permission(operator, "can_manage_pipelines")
    try:
        with get_crm_connection() as conn, conn.transaction(), conn.cursor() as cur:
            # 1. Серіалізуємо перемикання is_default advisory-локом проти гонок
            if req.is_default:
                cur.execute(
                    "SELECT pg_advisory_xact_lock(%s)",
                    (_PIPELINE_DEFAULT_LOCK_KEY,),
                )
                cur.execute(
                    """
                    UPDATE crm_pipelines
                    SET is_default = FALSE
                    WHERE is_default = TRUE
                    """
                )

            cur.execute(
                """
                INSERT INTO crm_pipelines (
                    code, name, description, pipeline_type,
                    is_default, created_by_operator_id
                )
                VALUES (%s, %s, %s, %s, %s, %s)
                RETURNING id, code, name, description, pipeline_type,
                          is_default, created_at
                """,
                (
                    req.code,
                    req.name,
                    req.description,
                    req.pipeline_type,
                    req.is_default,
                    operator["id"],
                ),
            )
            pipe = require_row(cur.fetchone(), "create_pipeline")

            # 2. Створюємо всі етапи воронки в одній транзакції
            stages: list[dict] = []
            for st in req.stages:
                cur.execute(
                    """
                    INSERT INTO crm_pipeline_stages (
                        pipeline_id, code, name, sort_order, stage_type,
                        win_probability, sla_hours, rotting_days,
                        color_hex, auto_actions_json
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb)
                    RETURNING id, pipeline_id, code, name, sort_order, stage_type,
                              win_probability, sla_hours, rotting_days, color_hex,
                              auto_actions_json
                    """,
                    (
                        pipe["id"],
                        st.code,
                        st.name,
                        st.sort_order,
                        st.stage_type,
                        st.win_probability,
                        st.sla_hours,
                        st.rotting_days,
                        st.color_hex,
                        json.dumps(st.auto_actions, ensure_ascii=False),
                    ),
                )
                row = require_row(cur.fetchone(), "create_pipeline_stage")
                stages.append(
                    {
                        "id": row["id"],
                        "pipeline_id": row["pipeline_id"],
                        "code": row["code"],
                        "name": row["name"],
                        "sort_order": int(row["sort_order"]),
                        "stage_type": row["stage_type"],
                        "win_probability": int(row["win_probability"]),
                        "sla_hours": row["sla_hours"],
                        "rotting_days": row["rotting_days"],
                        "color_hex": row["color_hex"],
                        "auto_actions": list(row["auto_actions_json"] or []),
                    }
                )
    except psycopg.errors.UniqueViolation as exc:
        raise CrmError(f"Воронка з кодом «{req.code}» уже існує", 409) from exc

    return {
        "pipeline": {
            "id": pipe["id"],
            "code": pipe["code"],
            "name": pipe["name"],
            "description": pipe["description"],
            "pipeline_type": pipe["pipeline_type"],
            "is_default": bool(pipe["is_default"]),
            "created_at": pipe["created_at"].isoformat(),
            "stages": stages,
        }
    }


# --- 4. УГОДИ, ПОЗИЦІЇ, ІСТОРІЯ ПЕРЕХОДІВ І АВТО-ДІЇ ЕТАПІВ ---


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


def _execute_stage_auto_actions_in_tx(
    cur,
    *,
    stage: dict,
    deal: dict,
    customer: dict,
    actor_operator: dict,
) -> list[str]:
    """Виконати декларативні авто-дії auto_actions_json при вході угоди в етап."""
    executed: list[str] = []
    actions = list(stage.get("auto_actions_json") or [])
    if not actions:
        return executed

    assignee_id = deal["owner_operator_id"] or actor_operator["id"]
    cur.execute(
        "SELECT manager_operator_id FROM crm_operators WHERE id = %s",
        (assignee_id,),
    )
    assignee_row = cur.fetchone()
    escalate_to_id = assignee_row["manager_operator_id"] if assignee_row else None

    for act in actions:
        if not isinstance(act, dict):
            continue
        act_type = str(act.get("action") or "")

        # 1. Автоматичне створення SLA-задачі (follow_up / fitting / b2b_proposal)
        if act_type == "create_task":
            raw_task_type = str(act.get("task_type") or "follow_up")
            valid_types = {
                "call",
                "email",
                "follow_up",
                "fitting",
                "b2b_proposal",
                "escalation",
                "other",
            }
            task_type = raw_task_type if raw_task_type in valid_types else "follow_up"
            due_hours = max(
                1, int(act.get("due_hours") or stage.get("sla_hours") or 24)
            )
            due_at = datetime.now(UTC) + timedelta(hours=due_hours)
            reminder_at = due_at - timedelta(hours=min(2, due_hours))
            cur.execute(
                """
                INSERT INTO crm_tasks (
                    title, description, task_type, priority, status,
                    assigned_operator_id, created_by_operator_id,
                    escalate_to_operator_id, customer_id, company_id, deal_id,
                    due_at, reminder_at
                )
                VALUES (
                    %s, %s, %s, %s, 'todo',
                    %s, %s, %s, %s, %s, %s, %s, %s
                )
                """,
                (
                    f"[{stage['name']}] {deal['title']}"[:200],
                    f"Авто-задача етапу «{stage['name']}» (SLA {due_hours} год).",
                    task_type,
                    deal["priority"],
                    assignee_id,
                    actor_operator["id"],
                    escalate_to_id,
                    deal["customer_id"],
                    deal["company_id"],
                    deal["id"],
                    due_at,
                    reminder_at,
                ),
            )
            executed.append(f"create_task:{task_type}")

        # 2. Автоматична відправка шаблонної комунікації клієнту
        elif act_type == "send_template":
            tpl_key = str(act.get("template_key") or "").strip()
            if not tpl_key:
                continue
            cur.execute(
                """
                SELECT id, channel, template_key, subject_template, body_template
                FROM crm_message_templates
                WHERE template_key = %s AND is_active = TRUE
                """,
                (tpl_key,),
            )
            tpl = cur.fetchone()
            if tpl is None:
                continue
            variables = {
                "full_name": customer["full_name"],
                "deal_title": deal["title"],
                "stage_name": stage["name"],
            }
            cur.execute(
                """
                INSERT INTO crm_communications (
                    customer_id, deal_id, template_id, channel, template_key,
                    subject, body, status, sent_at
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, 'sent', now())
                """,
                (
                    deal["customer_id"],
                    deal["id"],
                    tpl["id"],
                    tpl["channel"],
                    tpl["template_key"],
                    _render_template_text(tpl["subject_template"], variables)[:240],
                    _render_template_text(tpl["body_template"], variables)[:4000],
                ),
            )
            executed.append(f"send_template:{tpl_key}")

    return executed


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


def list_deals(
    *,
    pipeline_id: int | None = None,
    pipeline_code: str | None = None,
    stage_id: int | None = None,
    status: str | None = None,
    customer_id: int | None = None,
    company_id: int | None = None,
    limit: int = 120,
) -> list[dict]:
    """Повернути список комерційних угод із фільтрами за воронкою, етапом і статусом."""
    conditions: list[str] = ["TRUE"]
    params: list[object] = []

    if pipeline_id is not None:
        conditions.append("d.pipeline_id = %s")
        params.append(pipeline_id)
    if pipeline_code:
        conditions.append("p.code = %s")
        params.append(pipeline_code.strip().lower())
    if stage_id is not None:
        conditions.append("d.stage_id = %s")
        params.append(stage_id)
    if status in ("open", "won", "lost"):
        conditions.append("d.status = %s")
        params.append(status)
    if customer_id is not None:
        conditions.append("d.customer_id = %s")
        params.append(customer_id)
    if company_id is not None:
        conditions.append("d.company_id = %s")
        params.append(company_id)

    params.append(limit)
    where_sql = " AND ".join(conditions)

    with get_crm_connection() as conn, conn.cursor() as cur:
        cur.execute(
            f"""
            SELECT d.id, d.pipeline_id, p.code AS pipeline_code,
                   p.name AS pipeline_name,
                   d.stage_id, s.code AS stage_code, s.name AS stage_name,
                   s.stage_type, s.win_probability,
                   d.customer_id, c.full_name AS customer_name,
                   c.email AS customer_email,
                   d.company_id, comp.name AS company_name,
                   d.owner_operator_id, op.full_name AS owner_name,
                   d.external_order_id, d.title, d.currency, d.amount,
                   d.priority, d.status, d.lost_reason, d.expected_close_date,
                   d.stage_entered_at, d.won_at, d.lost_at,
                   d.created_at, d.updated_at,
                   (
                       SELECT COUNT(*) FROM crm_deal_items di
                       WHERE di.deal_id = d.id
                   ) AS items_count
            FROM crm_deals d
            JOIN crm_pipelines p ON p.id = d.pipeline_id
            JOIN crm_pipeline_stages s ON s.id = d.stage_id
            JOIN crm_customers c ON c.id = d.customer_id
            LEFT JOIN crm_companies comp ON comp.id = d.company_id
            LEFT JOIN crm_operators op ON op.id = d.owner_operator_id
            WHERE {where_sql}
            ORDER BY d.updated_at DESC, d.id DESC
            LIMIT %s
            """,
            params,
        )
        return [_format_deal_row(row) for row in cur.fetchall()]


def get_deal_detail(deal_id: int) -> dict:
    """Повернути повну картку угоди: деталі, позиції SKU та історію етапів."""
    with get_crm_connection() as conn, conn.cursor() as cur:
        # 1. Основні поля угоди
        cur.execute(
            """
            SELECT d.id, d.pipeline_id, p.code AS pipeline_code,
                   p.name AS pipeline_name,
                   d.stage_id, s.code AS stage_code, s.name AS stage_name,
                   s.stage_type, s.win_probability,
                   d.customer_id, c.full_name AS customer_name,
                   c.email AS customer_email,
                   d.company_id, comp.name AS company_name,
                   d.owner_operator_id, op.full_name AS owner_name,
                   d.external_order_id, d.title, d.currency, d.amount,
                   d.priority, d.status, d.lost_reason, d.expected_close_date,
                   d.stage_entered_at, d.won_at, d.lost_at,
                   d.created_at, d.updated_at,
                   (
                       SELECT COUNT(*) FROM crm_deal_items di
                       WHERE di.deal_id = d.id
                   ) AS items_count
            FROM crm_deals d
            JOIN crm_pipelines p ON p.id = d.pipeline_id
            JOIN crm_pipeline_stages s ON s.id = d.stage_id
            JOIN crm_customers c ON c.id = d.customer_id
            LEFT JOIN crm_companies comp ON comp.id = d.company_id
            LEFT JOIN crm_operators op ON op.id = d.owner_operator_id
            WHERE d.id = %s
            """,
            (deal_id,),
        )
        deal_row = cur.fetchone()
        if deal_row is None:
            raise CrmError("Угоду не знайдено", 404)

        # 2. Товарні позиції crm_deal_items
        cur.execute(
            """
            SELECT id, deal_id, crm_variant_id, sku_snapshot, product_name,
                   quantity, unit_price, discount_percent, line_total, created_at
            FROM crm_deal_items
            WHERE deal_id = %s
            ORDER BY id ASC
            """,
            (deal_id,),
        )
        items = [
            {
                "id": r["id"],
                "crm_variant_id": r["crm_variant_id"],
                "sku_snapshot": r["sku_snapshot"],
                "product_name": r["product_name"],
                "quantity": int(r["quantity"]),
                "unit_price": money_float(r["unit_price"]),
                "discount_percent": money_float(r["discount_percent"]),
                "line_total": money_float(r["line_total"]),
                "created_at": r["created_at"].isoformat(),
            }
            for r in cur.fetchall()
        ]

        # 3. Незмінний аудит переходів по етапах crm_deal_stage_history
        cur.execute(
            """
            SELECT h.id, h.from_stage_id, fs.name AS from_stage_name,
                   h.to_stage_id, ts.name AS to_stage_name,
                   COALESCE(op.full_name, 'Система') AS operator_name,
                   h.note, h.changed_at
            FROM crm_deal_stage_history h
            LEFT JOIN crm_pipeline_stages fs ON fs.id = h.from_stage_id
            JOIN crm_pipeline_stages ts ON ts.id = h.to_stage_id
            LEFT JOIN crm_operators op ON op.id = h.changed_by_operator_id
            WHERE h.deal_id = %s
            ORDER BY h.changed_at DESC, h.id DESC
            """,
            (deal_id,),
        )
        history = [
            {
                "id": r["id"],
                "from_stage_id": r["from_stage_id"],
                "from_stage_name": r["from_stage_name"],
                "to_stage_id": r["to_stage_id"],
                "to_stage_name": r["to_stage_name"],
                "operator_name": r["operator_name"],
                "note": r["note"],
                "changed_at": r["changed_at"].isoformat(),
            }
            for r in cur.fetchall()
        ]

    return {
        "deal": _format_deal_row(deal_row),
        "items": items,
        "history": history,
    }


def create_deal(operator: dict, req: DealCreateRequest) -> dict:
    """Створити нову угоду в обраній воронці з аудитом і авто-діями етапу."""
    require_permission(operator, "can_manage_deals")
    amount = Decimal(str(req.amount)).quantize(_TWO_DP, rounding=ROUND_HALF_UP)

    with get_crm_connection() as conn, conn.transaction(), conn.cursor() as cur:
        # 1. Знаходимо воронку за pipeline_id або pipeline_code
        if req.pipeline_id is not None:
            cur.execute(
                "SELECT id, code, name FROM crm_pipelines WHERE id = %s AND is_active",
                (req.pipeline_id,),
            )
        else:
            cur.execute(
                """
                SELECT id, code, name FROM crm_pipelines
                WHERE code = %s AND is_active
                """,
                (str(req.pipeline_code).strip().lower(),),
            )
        pipe = cur.fetchone()
        if pipe is None:
            raise CrmError("Активну воронку продажів не знайдено", 404)

        # 2. Визначаємо стартовий етап і гарантуємо належність до цієї воронки
        if req.stage_id is not None:
            cur.execute(
                """
                SELECT id, pipeline_id, code, name, stage_type, win_probability,
                       sla_hours, auto_actions_json
                FROM crm_pipeline_stages
                WHERE id = %s AND pipeline_id = %s
                """,
                (req.stage_id, pipe["id"]),
            )
        else:
            cur.execute(
                """
                SELECT id, pipeline_id, code, name, stage_type, win_probability,
                       sla_hours, auto_actions_json
                FROM crm_pipeline_stages
                WHERE pipeline_id = %s
                ORDER BY sort_order ASC
                LIMIT 1
                """,
                (pipe["id"],),
            )
        stage = cur.fetchone()
        if stage is None:
            raise CrmError("Етап не знайдено або він не належить обраній воронці", 400)

        # 3. Перевіряємо існування клієнта та опційної компанії
        cur.execute(
            "SELECT id, full_name, email, company_id FROM crm_customers WHERE id = %s",
            (req.customer_id,),
        )
        customer = cur.fetchone()
        if customer is None:
            raise CrmError("Клієнта CRM не знайдено", 404)

        company_id = req.company_id or customer["company_id"]
        if company_id is not None:
            cur.execute("SELECT id FROM crm_companies WHERE id = %s", (company_id,))
            if cur.fetchone() is None:
                raise CrmError("B2B-компанію не знайдено", 404)

        owner_id = req.owner_operator_id or operator["id"]
        status = stage["stage_type"]
        now_utc = datetime.now(UTC)
        won_at = now_utc if status == "won" else None
        lost_at = now_utc if status == "lost" else None

        # 4. Вставляємо угоду, початковий аудит етапу й запис у 360° Timeline
        cur.execute(
            """
            INSERT INTO crm_deals (
                pipeline_id, stage_id, customer_id, company_id,
                owner_operator_id, external_order_id, title, currency,
                amount, priority, status, expected_close_date, won_at, lost_at
            )
            VALUES (
                %s, %s, %s, %s, %s, %s, %s, %s,
                %s, %s, %s, %s, %s, %s
            )
            RETURNING id, pipeline_id, stage_id, customer_id, company_id,
                      owner_operator_id, title, priority, status, amount
            """,
            (
                pipe["id"],
                stage["id"],
                customer["id"],
                company_id,
                owner_id,
                req.external_order_id,
                req.title,
                req.currency,
                amount,
                req.priority,
                status,
                req.expected_close_date,
                won_at,
                lost_at,
            ),
        )
        deal = require_row(cur.fetchone(), "create_deal")

        cur.execute(
            """
            INSERT INTO crm_deal_stage_history (
                deal_id, from_stage_id, to_stage_id, changed_by_operator_id, note
            )
            VALUES (%s, NULL, %s, %s, %s)
            """,
            (deal["id"], stage["id"], operator["id"], "Створення угоди"),
        )
        cur.execute(
            """
            INSERT INTO crm_activities (
                customer_id, company_id, deal_id, operator_id,
                activity_type, direction, subject, details
            )
            VALUES (%s, %s, %s, %s, 'stage_change', 'internal', %s, %s)
            """,
            (
                customer["id"],
                company_id,
                deal["id"],
                operator["id"],
                f"Нова угода: {req.title}"[:200],
                (
                    f"Воронка «{pipe['name']}» · Етап «{stage['name']}» · "
                    f"{amount} {req.currency}"
                ),
            ),
        )
        if status == "won" and company_id is not None:
            _recalculate_company_ltv(cur, int(company_id), activate_if_won=True)

        executed = _execute_stage_auto_actions_in_tx(
            cur,
            stage=stage,
            deal=deal,
            customer=customer,
            actor_operator=operator,
        )

    detail = get_deal_detail(int(deal["id"]))
    detail["auto_actions_executed"] = executed
    return detail


def update_deal(deal_id: int, operator: dict, req: DealUpdateRequest) -> dict:
    """Оновити реквізити угоди (назва, сума, пріоритет, власник, дедлайн)."""
    require_permission(operator, "can_manage_deals")
    with get_crm_connection() as conn, conn.transaction(), conn.cursor() as cur:
        cur.execute(
            """
            SELECT id, title, company_id, owner_operator_id, external_order_id,
                   currency, amount, priority, status, expected_close_date,
                   lost_reason
            FROM crm_deals
            WHERE id = %s
            FOR UPDATE
            """,
            (deal_id,),
        )
        deal = cur.fetchone()
        if deal is None:
            raise CrmError("Угоду не знайдено", 404)

        old_company_id = deal["company_id"]
        new_company_id = (
            req.company_id if req.company_id is not None else deal["company_id"]
        )
        new_amount = (
            Decimal(str(req.amount)).quantize(_TWO_DP, rounding=ROUND_HALF_UP)
            if req.amount is not None
            else deal["amount"]
        )
        cur.execute(
            """
            UPDATE crm_deals
            SET title = %s,
                company_id = %s,
                owner_operator_id = %s,
                external_order_id = %s,
                currency = %s,
                amount = %s,
                priority = %s,
                expected_close_date = %s,
                lost_reason = %s,
                updated_at = now()
            WHERE id = %s
            """,
            (
                req.title if req.title is not None else deal["title"],
                new_company_id,
                (
                    req.owner_operator_id
                    if req.owner_operator_id is not None
                    else deal["owner_operator_id"]
                ),
                (
                    req.external_order_id
                    if req.external_order_id is not None
                    else deal["external_order_id"]
                ),
                req.currency if req.currency is not None else deal["currency"],
                new_amount,
                req.priority if req.priority is not None else deal["priority"],
                (
                    req.expected_close_date
                    if req.expected_close_date is not None
                    else deal["expected_close_date"]
                ),
                req.lost_reason if req.lost_reason is not None else deal["lost_reason"],
                deal_id,
            ),
        )

        # Перераховуємо LTV B2B-компаній у відсортованому порядку ID (deadlock-free)
        if deal["status"] == "won":
            affected_companies = sorted(
                {
                    int(cid)
                    for cid in (old_company_id, new_company_id)
                    if cid is not None
                }
            )
            for cid in affected_companies:
                _recalculate_company_ltv(
                    cur,
                    cid,
                    activate_if_won=(
                        new_company_id is not None and cid == int(new_company_id)
                    ),
                )
    return get_deal_detail(deal_id)


def move_deal_stage(
    deal_id: int,
    operator: dict,
    req: DealMoveStageRequest,
) -> dict:
    """Перемістити угоду на інший етап тієї ж воронки з аудитом і авто-діями."""
    require_permission(operator, "can_manage_deals")
    with get_crm_connection() as conn, conn.transaction(), conn.cursor() as cur:
        # 1. Блокуємо угоду FOR UPDATE і перевіряємо належність цільового етапу
        cur.execute(
            """
            SELECT id, pipeline_id, stage_id, customer_id, company_id,
                   owner_operator_id, title, priority, status, amount,
                   won_at, lost_at, lost_reason
            FROM crm_deals
            WHERE id = %s
            FOR UPDATE
            """,
            (deal_id,),
        )
        deal = cur.fetchone()
        if deal is None:
            raise CrmError("Угоду не знайдено", 404)

        cur.execute(
            """
            SELECT id, pipeline_id, code, name, stage_type, win_probability,
                   sla_hours, auto_actions_json
            FROM crm_pipeline_stages
            WHERE id = %s
            """,
            (req.stage_id,),
        )
        target_stage = cur.fetchone()
        if target_stage is None:
            raise CrmError("Цільовий етап воронки не знайдено", 404)
        if int(target_stage["pipeline_id"]) != int(deal["pipeline_id"]):
            raise CrmError(
                "Неможливо перенести угоду на етап іншої воронки "
                "(захист fk_crm_deals_pipeline_stage)",
                400,
            )

        prev_stage_id = int(deal["stage_id"])
        if prev_stage_id == int(target_stage["id"]):
            return {**get_deal_detail(deal_id), "auto_actions_executed": []}

        # 2. Обчислюємо новий статус (open / won / lost) і мітки закриття
        prev_status = deal["status"]
        new_status = target_stage["stage_type"]
        now_utc = datetime.now(UTC)
        won_at = (
            now_utc
            if new_status == "won"
            else (None if new_status == "open" else deal["won_at"])
        )
        lost_at = (
            now_utc
            if new_status == "lost"
            else (None if new_status == "open" else deal["lost_at"])
        )
        lost_reason = (
            req.lost_reason
            if req.lost_reason is not None
            else (None if new_status != "lost" else deal["lost_reason"])
        )

        cur.execute(
            """
            UPDATE crm_deals
            SET stage_id = %s,
                status = %s,
                stage_entered_at = now(),
                won_at = %s,
                lost_at = %s,
                lost_reason = %s,
                updated_at = now()
            WHERE id = %s
            """,
            (target_stage["id"], new_status, won_at, lost_at, lost_reason, deal_id),
        )

        # 3. При вході/виході з won детерміновано перераховуємо LTV B2B-компанії
        if (prev_status == "won" or new_status == "won") and deal[
            "company_id"
        ] is not None:
            _recalculate_company_ltv(
                cur,
                int(deal["company_id"]),
                activate_if_won=(new_status == "won"),
            )

        # 4. Записуємо незмінний аудит переходу, активність і запускаємо авто-дії
        cur.execute(
            """
            INSERT INTO crm_deal_stage_history (
                deal_id, from_stage_id, to_stage_id, changed_by_operator_id, note
            )
            VALUES (%s, %s, %s, %s, %s)
            """,
            (deal_id, prev_stage_id, target_stage["id"], operator["id"], req.note),
        )
        cur.execute(
            "SELECT id, full_name, email FROM crm_customers WHERE id = %s",
            (deal["customer_id"],),
        )
        customer = require_row(cur.fetchone(), "move_deal_stage.customer")
        cur.execute(
            """
            INSERT INTO crm_activities (
                customer_id, company_id, deal_id, operator_id,
                activity_type, direction, subject, details
            )
            VALUES (%s, %s, %s, %s, 'stage_change', 'internal', %s, %s)
            """,
            (
                deal["customer_id"],
                deal["company_id"],
                deal_id,
                operator["id"],
                f"Етап угоди «{deal['title']}» -> {target_stage['name']}"[:200],
                req.note or f"Новий статус угоди: {new_status}",
            ),
        )
        executed = _execute_stage_auto_actions_in_tx(
            cur,
            stage=target_stage,
            deal=deal,
            customer=customer,
            actor_operator=operator,
        )

    detail = get_deal_detail(deal_id)
    detail["auto_actions_executed"] = executed
    return detail


def _recalc_deal_amount_in_tx(cur, deal_id: int) -> Decimal:
    """Перерахувати загальну суму угоди crm_deals.amount із позицій crm_deal_items."""
    cur.execute(
        """
        SELECT COALESCE(SUM(line_total), 0.00) AS total_amount
        FROM crm_deal_items
        WHERE deal_id = %s
        """,
        (deal_id,),
    )
    total = Decimal(str(cur.fetchone()["total_amount"])).quantize(
        _TWO_DP, rounding=ROUND_HALF_UP
    )
    cur.execute(
        "UPDATE crm_deals SET amount = %s, updated_at = now() WHERE id = %s",
        (total, deal_id),
    )
    return total


def add_deal_item(
    deal_id: int,
    operator: dict,
    req: DealItemCreateRequest,
) -> dict:
    """Додати SKU-позицію в угоду з Decimal-перевіркою та перерахунком суми."""
    require_permission(operator, "can_manage_deals")
    with get_crm_connection() as conn, conn.transaction(), conn.cursor() as cur:
        cur.execute(
            "SELECT id, status, company_id FROM crm_deals WHERE id = %s FOR UPDATE",
            (deal_id,),
        )
        deal = cur.fetchone()
        if deal is None:
            raise CrmError("Угоду не знайдено", 404)

        sku_snapshot = req.sku_snapshot
        product_name = req.product_name
        unit_price = req.unit_price

        # 1. Якщо передано crm_variant_id — беремо еталонний знімок із RO-каталогу PIM
        if req.crm_variant_id is not None:
            cur.execute(
                """
                SELECT v.id, v.sku, v.size, v.color, v.unit_price,
                       p.name AS product_name
                FROM crm_catalog_variants v
                JOIN crm_catalog_products p ON p.id = v.crm_product_id
                WHERE v.id = %s
                """,
                (req.crm_variant_id,),
            )
            variant = cur.fetchone()
            if variant is None:
                raise CrmError("SKU-варіант у RO-каталозі CRM не знайдено", 404)
            sku_snapshot = sku_snapshot or variant["sku"]
            product_name = (
                product_name
                or f"{variant['product_name']} ({variant['size']}, {variant['color']})"
            )[:200]
            unit_price = (
                unit_price
                if unit_price is not None
                else Decimal(str(variant["unit_price"]))
            )

        if not sku_snapshot or not product_name or unit_price is None:
            raise CrmError(
                "Недостатньо реквізитів позиції (SKU, назва та ціна обов'язкові)",
                400,
            )

        # 2. Обчислюємо line_total строго в Decimal і оновлюємо суму угоди
        line_total = calculate_deal_item_total(
            unit_price, req.quantity, req.discount_percent
        )
        cur.execute(
            """
            INSERT INTO crm_deal_items (
                deal_id, crm_variant_id, sku_snapshot, product_name,
                quantity, unit_price, discount_percent, line_total
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            RETURNING id
            """,
            (
                deal_id,
                req.crm_variant_id,
                sku_snapshot.strip(),
                product_name.strip(),
                req.quantity,
                Decimal(str(unit_price)).quantize(_TWO_DP, rounding=ROUND_HALF_UP),
                Decimal(str(req.discount_percent)).quantize(
                    _TWO_DP, rounding=ROUND_HALF_UP
                ),
                line_total,
            ),
        )
        item_id = int(require_row(cur.fetchone(), "add_deal_item")["id"])
        _recalc_deal_amount_in_tx(cur, deal_id)
        if deal["status"] == "won" and deal["company_id"] is not None:
            _recalculate_company_ltv(cur, int(deal["company_id"]), activate_if_won=True)

    detail = get_deal_detail(deal_id)
    detail["created_item_id"] = item_id
    return detail


def delete_deal_item(deal_id: int, item_id: int, operator: dict) -> dict:
    """Видалити товарну позицію з угоди й перерахувати її загальну суму."""
    require_permission(operator, "can_manage_deals")
    with get_crm_connection() as conn, conn.transaction(), conn.cursor() as cur:
        cur.execute(
            "SELECT id, status, company_id FROM crm_deals WHERE id = %s FOR UPDATE",
            (deal_id,),
        )
        deal = cur.fetchone()
        if deal is None:
            raise CrmError("Угоду не знайдено", 404)
        cur.execute(
            "DELETE FROM crm_deal_items WHERE id = %s AND deal_id = %s RETURNING id",
            (item_id, deal_id),
        )
        if cur.fetchone() is None:
            raise CrmError("Позицію угоди не знайдено", 404)
        _recalc_deal_amount_in_tx(cur, deal_id)
        if deal["status"] == "won" and deal["company_id"] is not None:
            _recalculate_company_ltv(
                cur, int(deal["company_id"]), activate_if_won=False
            )
    return get_deal_detail(deal_id)


# --- 5. B2B-КОМПАНІЇ ТА ХОЛОДНІ КОНТАКТИ ---


def list_companies(
    *,
    q: str = "",
    company_type: str | None = None,
    status: str | None = None,
    limit: int = 100,
) -> list[dict]:
    """Повернути список B2B-компаній із пошуком і лічильниками контактів/угод."""
    conditions: list[str] = ["TRUE"]
    params: list[object] = []

    clean_q = q.strip()
    if clean_q:
        pattern = f"%{escape_ilike(clean_q)}%"
        conditions.append(
            r"(comp.name ILIKE %s ESCAPE '\' OR comp.city ILIKE %s ESCAPE '\' "
            r"OR COALESCE(comp.tax_id, '') ILIKE %s ESCAPE '\')"
        )
        params.extend([pattern, pattern, pattern])
    if company_type in (
        "showroom",
        "concept_store",
        "corporate",
        "media_stylist",
        "partner",
    ):
        conditions.append("comp.company_type = %s")
        params.append(company_type)
    if status in ("prospect", "active", "paused", "inactive"):
        conditions.append("comp.status = %s")
        params.append(status)

    params.append(limit)
    where_sql = " AND ".join(conditions)

    with get_crm_connection() as conn, conn.cursor() as cur:
        cur.execute(
            f"""
            SELECT comp.id, comp.name, comp.company_type, comp.tax_id, comp.city,
                   comp.website, comp.email, comp.phone, comp.owner_operator_id,
                   op.full_name AS owner_name, comp.status, comp.lifetime_value,
                   comp.created_at, comp.updated_at,
                   (
                       SELECT COUNT(*) FROM crm_customers c
                       WHERE c.company_id = comp.id
                   ) AS contacts_count,
                   (
                       SELECT COUNT(*) FROM crm_deals d
                       WHERE d.company_id = comp.id AND d.status = 'open'
                   ) AS open_deals_count
            FROM crm_companies comp
            LEFT JOIN crm_operators op ON op.id = comp.owner_operator_id
            WHERE {where_sql}
            ORDER BY comp.lifetime_value DESC, comp.id DESC
            LIMIT %s
            """,
            params,
        )
        return [
            {
                "id": r["id"],
                "name": r["name"],
                "company_type": r["company_type"],
                "tax_id": r["tax_id"],
                "city": r["city"],
                "website": r["website"],
                "email": r["email"],
                "phone": r["phone"],
                "owner_operator_id": r["owner_operator_id"],
                "owner_name": r["owner_name"],
                "status": r["status"],
                "lifetime_value": money_float(r["lifetime_value"]),
                "contacts_count": int(r["contacts_count"]),
                "open_deals_count": int(r["open_deals_count"]),
                "created_at": r["created_at"].isoformat(),
                "updated_at": r["updated_at"].isoformat(),
            }
            for r in cur.fetchall()
        ]


def create_company(operator: dict, req: CompanyCreateRequest) -> dict:
    """Створити нову B2B-компанію (шоурум, концепт-стор, партнер)."""
    require_permission(operator, "can_manage_deals")
    owner_id = req.owner_operator_id or operator["id"]
    try:
        with get_crm_connection() as conn, conn.transaction(), conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO crm_companies (
                    name, company_type, tax_id, city, website,
                    email, phone, owner_operator_id, status
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING id, name, company_type, tax_id, city, website,
                          email, phone, owner_operator_id, status,
                          lifetime_value, created_at, updated_at
                """,
                (
                    req.name,
                    req.company_type,
                    req.tax_id,
                    req.city.strip(),
                    req.website,
                    req.email,
                    req.phone,
                    owner_id,
                    req.status,
                ),
            )
            r = require_row(cur.fetchone(), "create_company")
    except psycopg.errors.UniqueViolation as exc:
        raise CrmError(
            "Компанія з таким податковим номером (tax_id) уже існує", 409
        ) from exc

    return {
        "company": {
            "id": r["id"],
            "name": r["name"],
            "company_type": r["company_type"],
            "tax_id": r["tax_id"],
            "city": r["city"],
            "website": r["website"],
            "email": r["email"],
            "phone": r["phone"],
            "owner_operator_id": r["owner_operator_id"],
            "owner_name": operator["full_name"],
            "status": r["status"],
            "lifetime_value": money_float(r["lifetime_value"]),
            "contacts_count": 0,
            "open_deals_count": 0,
            "created_at": r["created_at"].isoformat(),
            "updated_at": r["updated_at"].isoformat(),
        }
    }


def update_company(
    company_id: int,
    operator: dict,
    req: CompanyUpdateRequest,
) -> dict:
    """Оновити реквізити або статус B2B-компанії."""
    require_permission(operator, "can_manage_deals")
    try:
        with get_crm_connection() as conn, conn.transaction(), conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, name, company_type, tax_id, city, website,
                       email, phone, owner_operator_id, status
                FROM crm_companies
                WHERE id = %s
                FOR UPDATE
                """,
                (company_id,),
            )
            comp = cur.fetchone()
            if comp is None:
                raise CrmError("B2B-компанію не знайдено", 404)

            cur.execute(
                """
                UPDATE crm_companies
                SET name = %s,
                    company_type = %s,
                    tax_id = %s,
                    city = %s,
                    website = %s,
                    email = %s,
                    phone = %s,
                    owner_operator_id = %s,
                    status = %s,
                    updated_at = now()
                WHERE id = %s
                RETURNING id, name, company_type, tax_id, city, website,
                          email, phone, owner_operator_id, status,
                          lifetime_value, created_at, updated_at
                """,
                (
                    req.name if req.name is not None else comp["name"],
                    (
                        req.company_type
                        if req.company_type is not None
                        else comp["company_type"]
                    ),
                    req.tax_id if req.tax_id is not None else comp["tax_id"],
                    req.city.strip() if req.city is not None else comp["city"],
                    req.website if req.website is not None else comp["website"],
                    req.email if req.email is not None else comp["email"],
                    req.phone if req.phone is not None else comp["phone"],
                    (
                        req.owner_operator_id
                        if req.owner_operator_id is not None
                        else comp["owner_operator_id"]
                    ),
                    req.status if req.status is not None else comp["status"],
                    company_id,
                ),
            )
            r = require_row(cur.fetchone(), "update_company")
    except psycopg.errors.UniqueViolation as exc:
        raise CrmError(
            "Компанія з таким податковим номером (tax_id) уже існує", 409
        ) from exc

    return {
        "company": {
            "id": r["id"],
            "name": r["name"],
            "company_type": r["company_type"],
            "tax_id": r["tax_id"],
            "city": r["city"],
            "website": r["website"],
            "email": r["email"],
            "phone": r["phone"],
            "owner_operator_id": r["owner_operator_id"],
            "status": r["status"],
            "lifetime_value": money_float(r["lifetime_value"]),
            "created_at": r["created_at"].isoformat(),
            "updated_at": r["updated_at"].isoformat(),
        }
    }


def create_cold_customer(operator: dict, req: CustomerCreateRequest) -> dict:
    """Створити холодного B2B-ліда або контакт у crm_customers без store_db ID."""
    require_permission(operator, "can_manage_deals")
    owner_id = req.owner_operator_id or operator["id"]
    try:
        with get_crm_connection() as conn, conn.transaction(), conn.cursor() as cur:
            if req.company_id is not None:
                cur.execute(
                    "SELECT id FROM crm_companies WHERE id = %s", (req.company_id,)
                )
                if cur.fetchone() is None:
                    raise CrmError("B2B-компанію не знайдено", 404)
            cur.execute(
                """
                INSERT INTO crm_customers (
                    external_user_id, company_id, owner_operator_id,
                    email, full_name, phone, city,
                    lifecycle_stage, lead_source, preferred_channel,
                    tier, segment
                )
                VALUES (
                    NULL, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                    CASE WHEN %s = 'vip' THEN 'vip' ELSE 'new' END
                )
                RETURNING id, external_user_id, company_id, owner_operator_id,
                          email, full_name, phone, city, lifecycle_stage,
                          lead_source, preferred_channel, tier, segment,
                          orders_count, paid_orders_count, lifetime_value,
                          avg_order_value, tags, last_order_at,
                          vip_promoted_at, updated_at
                """,
                (
                    req.company_id,
                    owner_id,
                    req.email,
                    req.full_name,
                    req.phone,
                    req.city.strip(),
                    req.lifecycle_stage,
                    req.lead_source,
                    req.preferred_channel,
                    req.tier,
                    req.tier,
                ),
            )
            r = require_row(cur.fetchone(), "create_cold_customer")
    except psycopg.errors.UniqueViolation as exc:
        raise CrmError(
            f"Клієнт із email «{req.email}» уже існує в CORPUS CRM", 409
        ) from exc

    return {
        "customer": {
            "id": r["id"],
            "external_user_id": r["external_user_id"],
            "company_id": r["company_id"],
            "owner_operator_id": r["owner_operator_id"],
            "email": r["email"],
            "full_name": r["full_name"],
            "phone": r["phone"],
            "city": r["city"],
            "lifecycle_stage": r["lifecycle_stage"],
            "lead_source": r["lead_source"],
            "preferred_channel": r["preferred_channel"],
            "tier": r["tier"],
            "segment": r["segment"],
            "orders_count": 0,
            "paid_orders_count": 0,
            "lifetime_value": 0.0,
            "avg_order_value": 0.0,
            "tags": [],
            "tag_details": [],
            "last_order_at": None,
            "vip_promoted_at": None,
            "updated_at": r["updated_at"].isoformat(),
        }
    }


# --- 6. ЗАДАЧІ, ЕСКАЛАЦІЯ SLA ТА 360° АКТИВНОСТІ ---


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


def list_tasks(
    *,
    status: str | None = None,
    priority: str | None = None,
    assigned_operator_id: int | None = None,
    only_overdue: bool = False,
    limit: int = 100,
) -> list[dict]:
    """Повернути список задач операторів із SLA-фільтрацією й простроченнями."""
    conditions: list[str] = ["TRUE"]
    params: list[object] = []

    if status in ("todo", "in_progress", "overdue", "done", "cancelled"):
        conditions.append("t.status = %s")
        params.append(status)
    if priority in ("low", "normal", "high", "urgent"):
        conditions.append("t.priority = %s")
        params.append(priority)
    if assigned_operator_id is not None:
        conditions.append("t.assigned_operator_id = %s")
        params.append(assigned_operator_id)
    if only_overdue:
        conditions.append(
            "t.status IN ('todo', 'in_progress', 'overdue') AND t.due_at < now()"
        )

    params.append(limit)
    where_sql = " AND ".join(conditions)
    now_utc = datetime.now(UTC)

    with get_crm_connection() as conn, conn.cursor() as cur:
        cur.execute(
            f"""
            SELECT t.id, t.title, t.description, t.task_type, t.priority,
                   t.status, t.assigned_operator_id,
                   op.full_name AS assignee_name,
                   t.escalate_to_operator_id,
                   esc.full_name AS escalate_to_name,
                   t.customer_id, c.full_name AS customer_name,
                   t.company_id, t.deal_id, d.title AS deal_title,
                   t.ticket_id, t.due_at, t.reminder_at, t.escalated_at,
                   t.completed_at, t.created_at, t.updated_at
            FROM crm_tasks t
            JOIN crm_operators op ON op.id = t.assigned_operator_id
            LEFT JOIN crm_operators esc ON esc.id = t.escalate_to_operator_id
            LEFT JOIN crm_customers c ON c.id = t.customer_id
            LEFT JOIN crm_deals d ON d.id = t.deal_id
            WHERE {where_sql}
            ORDER BY
                CASE t.status
                    WHEN 'overdue' THEN 0
                    WHEN 'in_progress' THEN 1
                    WHEN 'todo' THEN 2
                    WHEN 'done' THEN 3
                    ELSE 4
                END,
                t.due_at ASC
            LIMIT %s
            """,
            params,
        )
        return [_format_task_row(r, now_utc) for r in cur.fetchall()]


def _fetch_task_by_id(cur, task_id: int) -> dict:
    """Завантажити одну задачу crm_tasks за первинним ключем без ліміту списку."""
    cur.execute(
        """
        SELECT t.id, t.title, t.description, t.task_type, t.priority,
               t.status, t.assigned_operator_id,
               op.full_name AS assignee_name,
               t.escalate_to_operator_id,
               esc.full_name AS escalate_to_name,
               t.customer_id, c.full_name AS customer_name,
               t.company_id, t.deal_id, d.title AS deal_title,
               t.ticket_id, t.due_at, t.reminder_at, t.escalated_at,
               t.completed_at, t.created_at, t.updated_at
        FROM crm_tasks t
        JOIN crm_operators op ON op.id = t.assigned_operator_id
        LEFT JOIN crm_operators esc ON esc.id = t.escalate_to_operator_id
        LEFT JOIN crm_customers c ON c.id = t.customer_id
        LEFT JOIN crm_deals d ON d.id = t.deal_id
        WHERE t.id = %s
        """,
        (task_id,),
    )
    row = cur.fetchone()
    if row is None:
        raise CrmError("Задачу не знайдено", 404)
    return _format_task_row(row, datetime.now(UTC))


def create_task(operator: dict, req: TaskCreateRequest) -> dict:
    """Створити задачу оператора з автовизначенням керівника для ескалації."""
    require_permission(operator, "can_manage_tasks")
    assigned_id = req.assigned_operator_id or operator["id"]
    due_at = _ensure_utc(req.due_at)
    reminder_at = _ensure_utc(req.reminder_at)
    if due_at is not None and reminder_at is not None and reminder_at > due_at:
        raise CrmError("reminder_at не може бути пізніше due_at", 400)

    with get_crm_connection() as conn, conn.transaction(), conn.cursor() as cur:
        # 1. Перевіряємо виконавця і підтягуємо manager_operator_id за замовчуванням
        cur.execute(
            "SELECT id, manager_operator_id FROM crm_operators WHERE id = %s",
            (assigned_id,),
        )
        assignee = cur.fetchone()
        if assignee is None:
            raise CrmError("Виконавця (оператора) не знайдено", 404)

        escalate_to = (
            req.escalate_to_operator_id
            if req.escalate_to_operator_id is not None
            else assignee["manager_operator_id"]
        )

        # 2. Вставляємо задачу в crm_tasks та повертаємо її напряму за id
        cur.execute(
            """
            INSERT INTO crm_tasks (
                title, description, task_type, priority, status,
                assigned_operator_id, created_by_operator_id,
                escalate_to_operator_id, customer_id, company_id,
                deal_id, ticket_id, due_at, reminder_at
            )
            VALUES (
                %s, %s, %s, %s, 'todo',
                %s, %s, %s, %s, %s, %s, %s, %s, %s
            )
            RETURNING id
            """,
            (
                req.title,
                req.description,
                req.task_type,
                req.priority,
                assigned_id,
                operator["id"],
                escalate_to,
                req.customer_id,
                req.company_id,
                req.deal_id,
                req.ticket_id,
                due_at,
                reminder_at,
            ),
        )
        task_id = int(require_row(cur.fetchone(), "create_task")["id"])
        task = _fetch_task_by_id(cur, task_id)

    return {"task": task}


def update_task(task_id: int, operator: dict, req: TaskUpdateRequest) -> dict:
    """Оновити статус, пріоритет, дедлайн або виконавця задачі з аудитом оператора."""
    require_permission(operator, "can_manage_tasks")
    perms = operator.get("permissions") or {}
    can_manage_any_task = bool(
        perms.get("is_admin")
        or operator.get("role") == "admin"
        or perms.get("can_escalate_tasks")
        or perms.get("can_manage_deals")
    )

    with get_crm_connection() as conn, conn.transaction(), conn.cursor() as cur:
        # 1. Блокуємо задачу FOR UPDATE і перевіряємо права оператора на зміну
        cur.execute(
            """
            SELECT id, title, description, priority, status,
                   assigned_operator_id, created_by_operator_id,
                   escalate_to_operator_id, customer_id, company_id, deal_id,
                   due_at, reminder_at, completed_at
            FROM crm_tasks
            WHERE id = %s
            FOR UPDATE
            """,
            (task_id,),
        )
        task = cur.fetchone()
        if task is None:
            raise CrmError("Задачу не знайдено", 404)

        if not can_manage_any_task:
            if operator["id"] not in (
                task["assigned_operator_id"],
                task["created_by_operator_id"],
            ):
                raise CrmError(
                    "Оператор підтримки може змінювати лише власні задачі",
                    403,
                )
            if (
                req.assigned_operator_id is not None
                and req.assigned_operator_id != task["assigned_operator_id"]
                and req.assigned_operator_id != operator["id"]
            ):
                raise CrmError(
                    "Перепризначення задачі іншому оператору потребує вищих прав",
                    403,
                )

        # 2. Нормалізуємо naive/aware дати до UTC перед порівнянням дедлайнів
        new_due = _ensure_utc(req.due_at if req.due_at is not None else task["due_at"])
        new_rem = _ensure_utc(
            req.reminder_at if req.reminder_at is not None else task["reminder_at"]
        )
        if new_due is not None and new_rem is not None and new_rem > new_due:
            raise CrmError("reminder_at не може бути пізніше due_at", 400)

        new_status = req.status if req.status is not None else task["status"]
        new_assignee = (
            req.assigned_operator_id
            if req.assigned_operator_id is not None
            else task["assigned_operator_id"]
        )
        completed_at = (
            datetime.now(UTC)
            if new_status == "done" and task["completed_at"] is None
            else (None if new_status != "done" else task["completed_at"])
        )

        # 3. Оновлюємо задачу та фіксуємо аудит дій оператора
        cur.execute(
            """
            UPDATE crm_tasks
            SET title = %s,
                description = %s,
                priority = %s,
                status = %s,
                assigned_operator_id = %s,
                escalate_to_operator_id = %s,
                due_at = %s,
                reminder_at = %s,
                completed_at = %s,
                updated_at = now()
            WHERE id = %s
            """,
            (
                req.title if req.title is not None else task["title"],
                req.description if req.description is not None else task["description"],
                req.priority if req.priority is not None else task["priority"],
                new_status,
                new_assignee,
                (
                    req.escalate_to_operator_id
                    if req.escalate_to_operator_id is not None
                    else task["escalate_to_operator_id"]
                ),
                new_due,
                new_rem,
                completed_at,
                task_id,
            ),
        )
        if task["customer_id"] is not None:
            cur.execute(
                """
                INSERT INTO crm_activities (
                    customer_id, company_id, deal_id, operator_id,
                    activity_type, direction, subject, details
                )
                VALUES (%s, %s, %s, %s, 'system', 'internal', %s, %s)
                """,
                (
                    task["customer_id"],
                    task["company_id"],
                    task["deal_id"],
                    operator["id"],
                    f"Оновлено задачу #{task_id}: {new_status}"[:200],
                    (
                        f"Оператор {operator['full_name']} змінив статус задачі "
                        f"з «{task['status']}» на «{new_status}»."
                    ),
                ),
            )
        logger.info(
            "Задачу #%s оновлено оператором id=%s (статус %s -> %s)",
            task_id,
            operator["id"],
            task["status"],
            new_status,
        )
        updated_task = _fetch_task_by_id(cur, task_id)

    return {"task": updated_task}


def escalate_overdue_tasks(operator: dict) -> dict:
    """Ескалувати всі прострочені задачі згідно з partial-індексом SLA (RBAC)."""
    require_permission(operator, "can_escalate_tasks")
    escalated_ids: list[int] = []
    with get_crm_connection() as conn, conn.transaction(), conn.cursor() as cur:
        # 1. Вибираємо прострочені активні задачі під блокуванням FOR UPDATE
        cur.execute(
            """
            SELECT id, title, customer_id, company_id, deal_id,
                   escalate_to_operator_id
            FROM crm_tasks
            WHERE status IN ('todo', 'in_progress')
              AND due_at < now()
              AND escalated_at IS NULL
            ORDER BY due_at ASC
            FOR UPDATE
            """
        )
        overdue_rows = cur.fetchall()

        # 2. Переводимо кожну в overdue, фіксуємо escalated_at і логуємо активність
        for row in overdue_rows:
            cur.execute(
                """
                UPDATE crm_tasks
                SET status = 'overdue',
                    escalated_at = now(),
                    updated_at = now()
                WHERE id = %s
                """,
                (row["id"],),
            )
            escalated_ids.append(int(row["id"]))
            if row["customer_id"] is not None:
                cur.execute(
                    """
                    INSERT INTO crm_activities (
                        customer_id, company_id, deal_id, operator_id,
                        activity_type, direction, subject, details
                    )
                    VALUES (%s, %s, %s, %s, 'system', 'internal', %s, %s)
                    """,
                    (
                        row["customer_id"],
                        row["company_id"],
                        row["deal_id"],
                        operator["id"],
                        f"SLA-ескалація задачі #{row['id']}: {row['title']}"[:200],
                        "Дедлайн due_at прострочено; задачу передано на ескалацію.",
                    ),
                )

    return {
        "escalated_count": len(escalated_ids),
        "escalated_task_ids": escalated_ids,
    }


def list_customer_activities(customer_id: int, limit: int = 50) -> list[dict]:
    """Повернути хронологічний 360° Timeline активностей клієнта."""
    with get_crm_connection() as conn, conn.cursor() as cur:
        cur.execute(
            """
            SELECT a.id, a.customer_id, a.company_id, a.deal_id,
                   a.operator_id, COALESCE(op.full_name, 'Система') AS operator_name,
                   a.activity_type, a.direction, a.subject, a.details,
                   a.duration_seconds, a.occurred_at, a.created_at
            FROM crm_activities a
            LEFT JOIN crm_operators op ON op.id = a.operator_id
            WHERE a.customer_id = %s
            ORDER BY a.occurred_at DESC, a.id DESC
            LIMIT %s
            """,
            (customer_id, limit),
        )
        return [
            {
                "id": r["id"],
                "customer_id": r["customer_id"],
                "company_id": r["company_id"],
                "deal_id": r["deal_id"],
                "operator_name": r["operator_name"],
                "activity_type": r["activity_type"],
                "direction": r["direction"],
                "subject": r["subject"],
                "details": r["details"],
                "duration_seconds": r["duration_seconds"],
                "occurred_at": r["occurred_at"].isoformat(),
            }
            for r in cur.fetchall()
        ]


def create_customer_activity(
    customer_id: int,
    operator: dict,
    req: ActivityCreateRequest,
) -> dict:
    """Додати запис дзвінка, примірки чи зустрічі в 360° Timeline клієнта."""
    require_permission(operator, "can_manage_tickets")
    with get_crm_connection() as conn, conn.transaction(), conn.cursor() as cur:
        cur.execute(
            "SELECT id, company_id FROM crm_customers WHERE id = %s",
            (customer_id,),
        )
        cust = cur.fetchone()
        if cust is None:
            raise CrmError("Клієнта CRM не знайдено", 404)

        cur.execute(
            """
            INSERT INTO crm_activities (
                customer_id, company_id, deal_id, operator_id,
                activity_type, direction, subject, details,
                duration_seconds, occurred_at
            )
            VALUES (
                %s, %s, %s, %s, %s, %s, %s, %s, %s,
                COALESCE(%s, now())
            )
            RETURNING id, activity_type, direction, subject, details,
                      duration_seconds, occurred_at
            """,
            (
                customer_id,
                req.company_id or cust["company_id"],
                req.deal_id,
                operator["id"],
                req.activity_type,
                req.direction,
                req.subject,
                req.details,
                req.duration_seconds,
                req.occurred_at,
            ),
        )
        r = require_row(cur.fetchone(), "create_activity")
    return {
        "activity": {
            "id": r["id"],
            "customer_id": customer_id,
            "operator_name": operator["full_name"],
            "activity_type": r["activity_type"],
            "direction": r["direction"],
            "subject": r["subject"],
            "details": r["details"],
            "duration_seconds": r["duration_seconds"],
            "occurred_at": r["occurred_at"].isoformat(),
        }
    }


# --- 7. READ-ONLY ПРОЄКЦІЯ КАТАЛОГУ PIM ---


def sync_catalog_snapshot(req: CatalogSyncRequest) -> dict:
    """Ідемпотентно оновити Read-Only проєкцію каталогу PIM у crm_db."""
    products_synced = 0
    variants_synced = 0

    with get_crm_connection() as conn, conn.transaction(), conn.cursor() as cur:
        for prod in req.products:
            # 1. Upsert моделі в crm_catalog_products
            cur.execute(
                """
                INSERT INTO crm_catalog_products (
                    external_product_id, slug, name, brand, category_name,
                    collection_code, status, image_url, synced_at
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, now())
                ON CONFLICT (external_product_id) DO UPDATE
                SET slug = EXCLUDED.slug,
                    name = EXCLUDED.name,
                    brand = EXCLUDED.brand,
                    category_name = EXCLUDED.category_name,
                    collection_code = EXCLUDED.collection_code,
                    status = EXCLUDED.status,
                    image_url = EXCLUDED.image_url,
                    synced_at = now()
                RETURNING id
                """,
                (
                    prod.external_product_id,
                    prod.slug,
                    prod.name,
                    prod.brand,
                    prod.category_name,
                    prod.collection_code,
                    prod.status,
                    prod.image_url,
                ),
            )
            crm_prod_id = int(require_row(cur.fetchone(), "sync_catalog_product")["id"])
            products_synced += 1

            # 2. Upsert усіх SKU-варіантів у crm_catalog_variants
            for var in prod.variants:
                unit_price = Decimal(str(var.unit_price)).quantize(
                    _TWO_DP, rounding=ROUND_HALF_UP
                )
                cur.execute(
                    """
                    INSERT INTO crm_catalog_variants (
                        crm_product_id, external_variant_id, sku, size, color,
                        unit_price, total_available_qty, is_active, synced_at
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, now())
                    ON CONFLICT (external_variant_id) DO UPDATE
                    SET crm_product_id = EXCLUDED.crm_product_id,
                        sku = EXCLUDED.sku,
                        size = EXCLUDED.size,
                        color = EXCLUDED.color,
                        unit_price = EXCLUDED.unit_price,
                        total_available_qty = EXCLUDED.total_available_qty,
                        is_active = EXCLUDED.is_active,
                        synced_at = now()
                    """,
                    (
                        crm_prod_id,
                        var.external_variant_id,
                        var.sku,
                        var.size,
                        var.color,
                        unit_price,
                        var.total_available_qty,
                        var.is_active,
                    ),
                )
                variants_synced += 1

    return {
        "ok": True,
        "products_synced": products_synced,
        "variants_synced": variants_synced,
    }


def list_catalog_products(
    *,
    q: str = "",
    collection_code: str | None = None,
    status: str | None = None,
    limit: int = 100,
) -> list[dict]:
    """Повернути Read-Only проєкцію каталогу PIM із вкладеними SKU (без N+1)."""
    conditions: list[str] = ["TRUE"]
    params: list[object] = []

    clean_q = q.strip()
    if clean_q:
        pattern = f"%{escape_ilike(clean_q)}%"
        conditions.append(
            r"(p.name ILIKE %s ESCAPE '\' OR p.slug ILIKE %s ESCAPE '\' "
            r"OR p.category_name ILIKE %s ESCAPE '\' "
            r"OR EXISTS (SELECT 1 FROM crm_catalog_variants v "
            r"WHERE v.crm_product_id = p.id AND v.sku ILIKE %s ESCAPE '\'))"
        )
        params.extend([pattern, pattern, pattern, pattern])
    if collection_code:
        conditions.append("p.collection_code = %s")
        params.append(collection_code.strip())
    if status in ("draft", "in_review", "published", "archived"):
        conditions.append("p.status = %s")
        params.append(status)

    params.append(limit)
    where_sql = " AND ".join(conditions)

    with get_crm_connection() as conn, conn.cursor() as cur:
        cur.execute(
            f"""
            SELECT p.id, p.external_product_id, p.slug, p.name, p.brand,
                   p.category_name, p.collection_code, p.status, p.image_url,
                   p.synced_at
            FROM crm_catalog_products p
            WHERE {where_sql}
            ORDER BY p.name ASC
            LIMIT %s
            """,
            params,
        )
        products = cur.fetchall()
        if not products:
            return []

        prod_ids = [int(p["id"]) for p in products]
        cur.execute(
            """
            SELECT id, crm_product_id, external_variant_id, sku, size, color,
                   unit_price, total_available_qty, is_active, synced_at
            FROM crm_catalog_variants
            WHERE crm_product_id = ANY(%s)
            ORDER BY crm_product_id ASC, sku ASC
            """,
            (prod_ids,),
        )
        variants_by_prod: dict[int, list[dict]] = {pid: [] for pid in prod_ids}
        for v in cur.fetchall():
            variants_by_prod[int(v["crm_product_id"])].append(
                {
                    "id": v["id"],
                    "external_variant_id": v["external_variant_id"],
                    "sku": v["sku"],
                    "size": v["size"],
                    "color": v["color"],
                    "unit_price": money_float(v["unit_price"]),
                    "total_available_qty": int(v["total_available_qty"]),
                    "is_active": bool(v["is_active"]),
                }
            )

    return [
        {
            "id": p["id"],
            "external_product_id": p["external_product_id"],
            "slug": p["slug"],
            "name": p["name"],
            "brand": p["brand"],
            "category_name": p["category_name"],
            "collection_code": p["collection_code"],
            "status": p["status"],
            "image_url": p["image_url"],
            "synced_at": p["synced_at"].isoformat(),
            "variants": variants_by_prod.get(int(p["id"]), []),
        }
        for p in products
    ]


# --- 8. ДОВІДНИКИ CRM: КОМАНДИ, РОЛІ 3NF, ОПЕРАТОРИ, ТЕГИ Й ШАБЛОНИ ---


def get_crm_meta() -> dict:
    """Повернути всі 3NF-довідники CRM: команди, ролі, оператори, теги й шаблони."""
    with get_crm_connection() as conn, conn.cursor() as cur:
        cur.execute(
            """
            SELECT t.id, t.code, t.name, t.description, t.is_active,
                   COUNT(o.id) AS operators_count
            FROM crm_teams t
            LEFT JOIN crm_operators o ON o.team_id = t.id AND o.is_active = TRUE
            GROUP BY t.id
            ORDER BY t.id ASC
            """
        )
        teams = [
            {
                "id": r["id"],
                "code": r["code"],
                "name": r["name"],
                "description": r["description"],
                "is_active": bool(r["is_active"]),
                "operators_count": int(r["operators_count"]),
            }
            for r in cur.fetchall()
        ]

        cur.execute(
            """
            SELECT code, title, description,
                   can_manage_pipelines, can_manage_deals,
                   can_escalate_tasks, can_export_pii, is_admin
            FROM crm_roles
            ORDER BY is_admin DESC, can_manage_pipelines DESC, code ASC
            """
        )
        roles = []
        for r in cur.fetchall():
            flags = [
                label
                for key, label in (
                    ("is_admin", "Адмін"),
                    ("can_manage_pipelines", "Воронки"),
                    ("can_manage_deals", "Угоди"),
                    ("can_escalate_tasks", "Ескалація"),
                    ("can_export_pii", "Експорт PII"),
                )
                if r[key]
            ]
            roles.append(
                {
                    "code": r["code"],
                    "title": r["title"],
                    "description": r["description"],
                    "perms": " · ".join(flags) if flags else "Read-only / Базові права",
                    "can_manage_pipelines": bool(r["can_manage_pipelines"]),
                    "can_manage_deals": bool(r["can_manage_deals"]),
                    "can_escalate_tasks": bool(r["can_escalate_tasks"]),
                    "can_export_pii": bool(r["can_export_pii"]),
                    "is_admin": bool(r["is_admin"]),
                }
            )

        cur.execute(
            """
            SELECT o.id, o.email, o.full_name, o.role, o.team_id,
                   t.name AS team_name, o.manager_operator_id, o.is_active
            FROM crm_operators o
            LEFT JOIN crm_teams t ON t.id = o.team_id
            WHERE o.is_active = TRUE
            ORDER BY o.id ASC
            """
        )
        operators = [
            {
                "id": r["id"],
                "email": r["email"],
                "full_name": r["full_name"],
                "role": r["role"],
                "team_id": r["team_id"],
                "team_name": r["team_name"],
                "manager_operator_id": r["manager_operator_id"],
            }
            for r in cur.fetchall()
        ]

        cur.execute(
            """
            SELECT t.id, t.slug, t.name, t.category, t.color_hex,
                   COUNT(ct.customer_id) AS usage_count
            FROM crm_tags t
            LEFT JOIN crm_customer_tags ct ON ct.tag_id = t.id
            GROUP BY t.id
            ORDER BY usage_count DESC, t.name ASC
            """
        )
        tags = [
            {
                "id": r["id"],
                "slug": r["slug"],
                "name": r["name"],
                "category": r["category"],
                "color_hex": r["color_hex"],
                "usage_count": int(r["usage_count"]),
            }
            for r in cur.fetchall()
        ]

        cur.execute(
            """
            SELECT id, template_key, channel, name, subject_template,
                   body_template, is_active, updated_at
            FROM crm_message_templates
            ORDER BY id ASC
            """
        )
        templates = [
            {
                "id": r["id"],
                "template_key": r["template_key"],
                "channel": r["channel"],
                "name": r["name"],
                "subject_template": r["subject_template"],
                "body_template": r["body_template"],
                "is_active": bool(r["is_active"]),
                "updated_at": r["updated_at"].isoformat(),
            }
            for r in cur.fetchall()
        ]

    return {
        "teams": teams,
        "roles": roles,
        "operators": operators,
        "tags": tags,
        "templates": templates,
    }


def create_tag(operator: dict, req: TagCreateRequest) -> dict:
    """Створити новий 3NF-тег у довіднику crm_tags."""
    require_permission(operator, "can_manage_deals")
    try:
        with get_crm_connection() as conn, conn.transaction(), conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO crm_tags (slug, name, category, color_hex)
                VALUES (%s, %s, %s, %s)
                RETURNING id, slug, name, category, color_hex
                """,
                (req.slug, req.name, req.category, req.color_hex),
            )
            r = require_row(cur.fetchone(), "create_tag")
    except psycopg.errors.UniqueViolation as exc:
        raise CrmError(f"Тег із slug «{req.slug}» уже існує", 409) from exc

    return {
        "tag": {
            "id": r["id"],
            "slug": r["slug"],
            "name": r["name"],
            "category": r["category"],
            "color_hex": r["color_hex"],
            "usage_count": 0,
        }
    }


def delete_tag(tag_id: int, operator: dict) -> dict:
    """Видалити 3NF-тег із crm_tags і синхронно очистити legacy JSONB tags."""
    require_permission(operator, "can_manage_pipelines")
    with get_crm_connection() as conn, conn.transaction(), conn.cursor() as cur:
        # 1. Видаляємо 3NF-тег (каскад очищає crm_customer_tags) і беремо його slug
        cur.execute(
            "DELETE FROM crm_tags WHERE id = %s RETURNING id, slug",
            (tag_id,),
        )
        deleted = cur.fetchone()
        if deleted is None:
            raise CrmError("Тег не знайдено", 404)

        # 2. Видаляємо slug із legacy JSONB-масиву crm_customers.tags
        slug = deleted["slug"]
        cur.execute(
            """
            UPDATE crm_customers
            SET tags = COALESCE(
                    (
                        SELECT jsonb_agg(elem)
                        FROM jsonb_array_elements_text(tags) AS elem
                        WHERE elem <> %s
                    ),
                    '[]'::jsonb
                ),
                updated_at = now()
            WHERE jsonb_typeof(tags) = 'array' AND tags ? %s
            """,
            (slug, slug),
        )
    return {"deleted": True, "tag_id": tag_id}


def create_template(operator: dict, req: TemplateCreateRequest) -> dict:
    """Створити шаблон повідомлення у crm_message_templates (RBAC)."""
    require_permission(operator, "can_manage_pipelines")
    try:
        with get_crm_connection() as conn, conn.transaction(), conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO crm_message_templates (
                    template_key, channel, name, subject_template, body_template
                )
                VALUES (%s, %s, %s, %s, %s)
                RETURNING id, template_key, channel, name, subject_template,
                          body_template, is_active, updated_at
                """,
                (
                    req.template_key,
                    req.channel,
                    req.name,
                    req.subject_template,
                    req.body_template,
                ),
            )
            r = require_row(cur.fetchone(), "create_template")
    except psycopg.errors.UniqueViolation as exc:
        raise CrmError(f"Шаблон із ключем «{req.template_key}» уже існує", 409) from exc

    return {
        "template": {
            "id": r["id"],
            "template_key": r["template_key"],
            "channel": r["channel"],
            "name": r["name"],
            "subject_template": r["subject_template"],
            "body_template": r["body_template"],
            "is_active": bool(r["is_active"]),
            "updated_at": r["updated_at"].isoformat(),
        }
    }


def update_template(
    template_id: int,
    operator: dict,
    req: TemplateUpdateRequest,
) -> dict:
    """Оновити шаблон повідомлення у crm_message_templates (RBAC)."""
    require_permission(operator, "can_manage_pipelines")
    with get_crm_connection() as conn, conn.transaction(), conn.cursor() as cur:
        cur.execute(
            """
            SELECT id, channel, name, subject_template, body_template, is_active
            FROM crm_message_templates
            WHERE id = %s
            FOR UPDATE
            """,
            (template_id,),
        )
        tpl = cur.fetchone()
        if tpl is None:
            raise CrmError("Шаблон повідомлення не знайдено", 404)

        cur.execute(
            """
            UPDATE crm_message_templates
            SET channel = %s,
                name = %s,
                subject_template = %s,
                body_template = %s,
                is_active = %s,
                updated_at = now()
            WHERE id = %s
            RETURNING id, template_key, channel, name, subject_template,
                      body_template, is_active, updated_at
            """,
            (
                req.channel if req.channel is not None else tpl["channel"],
                req.name if req.name is not None else tpl["name"],
                (
                    req.subject_template
                    if req.subject_template is not None
                    else tpl["subject_template"]
                ),
                (
                    req.body_template
                    if req.body_template is not None
                    else tpl["body_template"]
                ),
                req.is_active if req.is_active is not None else tpl["is_active"],
                template_id,
            ),
        )
        r = require_row(cur.fetchone(), "update_template")

    return {
        "template": {
            "id": r["id"],
            "template_key": r["template_key"],
            "channel": r["channel"],
            "name": r["name"],
            "subject_template": r["subject_template"],
            "body_template": r["body_template"],
            "is_active": bool(r["is_active"]),
            "updated_at": r["updated_at"].isoformat(),
        }
    }
