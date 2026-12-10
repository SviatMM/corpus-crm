"""Задачі операторів, SLA-ескалація прострочень та 360° активності клієнтів."""

from datetime import UTC, datetime

from commerce_schemas import (
    ActivityCreateRequest,
    TaskCreateRequest,
    TaskUpdateRequest,
)
from db import get_crm_connection, require_row
from service import CrmError

from .common import _ensure_utc, _format_task_row, logger, require_permission


def list_tasks(
    *,
    status: str | None = None,
    priority: str | None = None,
    assigned_operator_id: int | None = None,
    only_overdue: bool = False,
    limit: int = 100,
) -> list[dict]:
    """Повернути список задач операторів із SLA-фільтрацією й простроченнями."""
    # 1. Будуємо параметризований фільтр по статусу, пріоритету й SLA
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

    # 2. Завантажуємо чергу задач із пріоритетним сортуванням прострочень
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
        # 1. Перевіряємо існування картки клієнта в crm_customers
        cur.execute(
            "SELECT id, company_id FROM crm_customers WHERE id = %s",
            (customer_id,),
        )
        cust = cur.fetchone()
        if cust is None:
            raise CrmError("Клієнта CRM не знайдено", 404)

        # 2. Записуємо подію комунікації/візиту в crm_activities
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
