"""Комерційні угоди, переходи етапів, декларативні авто-дії та SKU-позиції."""

from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal

from commerce_schemas import (
    DealCreateRequest,
    DealItemCreateRequest,
    DealMoveStageRequest,
    DealUpdateRequest,
)
from db import get_crm_connection, money_float, require_row
from service import CrmError

from .common import (
    _TWO_DP,
    _format_deal_row,
    _recalculate_company_ltv,
    _render_template_text,
    calculate_deal_item_total,
    require_permission,
)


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
    # 1. Формуємо безпечні параметризовані умови фільтрації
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

    # 2. Завантажуємо угоди з пов'язаними воронками, етапами та клієнтами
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
        # 1. Блокуємо угоду FOR UPDATE і застосовуємо часткове оновлення полів
        cur.execute(
            """
            SELECT id, customer_id, title, company_id, owner_operator_id,
                   external_order_id, currency, amount, priority, status,
                   expected_close_date, lost_reason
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
        new_title = req.title if req.title is not None else deal["title"]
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
                new_title,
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

        # 2. Якщо передано коментар / наступний крок — фіксуємо в нотатках і Timeline
        if req.note:
            cur.execute(
                """
                INSERT INTO crm_notes (
                    customer_id, company_id, deal_id, author_operator_id,
                    body, is_pinned
                )
                VALUES (%s, %s, %s, %s, %s, FALSE)
                """,
                (
                    deal["customer_id"],
                    new_company_id,
                    deal_id,
                    operator["id"],
                    req.note,
                ),
            )
            cur.execute(
                """
                INSERT INTO crm_activities (
                    customer_id, company_id, deal_id, operator_id,
                    activity_type, direction, subject, details
                )
                VALUES (%s, %s, %s, %s, 'system', 'internal', %s, %s)
                """,
                (
                    deal["customer_id"],
                    new_company_id,
                    deal_id,
                    operator["id"],
                    f"Оновлено угоду «{new_title}»"[:200],
                    req.note,
                ),
            )

        # 3. Перераховуємо LTV B2B-компаній у відсортованому порядку ID (deadlock-free)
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
        # 1. Блокуємо угоду FOR UPDATE та видаляємо позицію за deal_id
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

        # 2. Оновлюємо суму угоди та за потреби перераховуємо B2B LTV компанії
        _recalc_deal_amount_in_tx(cur, deal_id)
        if deal["status"] == "won" and deal["company_id"] is not None:
            _recalculate_company_ltv(
                cur, int(deal["company_id"]), activate_if_won=False
            )
    return get_deal_detail(deal_id)
