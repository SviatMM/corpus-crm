"""Неруйнівний ідемпотентний dev-сидер операційних даних CORPUS CRM."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from commerce.common import _recalculate_company_ltv, calculate_deal_item_total
from config import crm_settings, load_crm_settings
from crypto import hash_password
from db import get_crm_connection, require_row

_PROTECTED_CUSTOMER_EMAIL = "hmarasvatoslav@gmail.com"
_TWO_DP = Decimal("0.01")

_DEMO_OPERATORS: tuple[tuple[str, str, str, str, str], ...] = (
    (
        "vip.stylist@corpusterrae.ua",
        "Софія Ковальчук · VIP Concierge",
        "manager",
        "vip_concierge",
        "crm2026",
    ),
    (
        "support.lead@corpusterrae.ua",
        "Максим Дорошенко · Support Lead",
        "support",
        "customer_support",
        "crm2026",
    ),
)

_DEMO_COMPANIES: tuple[dict[str, str], ...] = (
    {
        "name": "TSUM Kyiv Concept",
        "company_type": "concept_store",
        "tax_id": "40192831",
        "city": "Київ",
        "website": "https://tsum.ua",
        "email": "buying@tsum-concept.ua",
        "phone": "+380442201901",
        "status": "active",
    },
    {
        "name": "Lviv Atelier Gallery",
        "company_type": "showroom",
        "tax_id": "38910422",
        "city": "Львів",
        "website": "https://lviv-atelier.ua",
        "email": "curator@lviv-atelier.ua",
        "phone": "+380322451812",
        "status": "active",
    },
    {
        "name": "Odesa Archival Room",
        "company_type": "concept_store",
        "tax_id": "41205519",
        "city": "Одеса",
        "website": "https://odesa-archival.ua",
        "email": "hello@odesa-archival.ua",
        "phone": "+380487904411",
        "status": "prospect",
    },
    {
        "name": "Kharkiv Mono Space",
        "company_type": "showroom",
        "tax_id": "39874105",
        "city": "Харків",
        "website": "https://kharkiv-mono.ua",
        "email": "space@kharkiv-mono.ua",
        "phone": "+380577318204",
        "status": "prospect",
    },
)


def _pick_variant(variants: list[dict[str, Any]], index: int) -> dict[str, Any]:
    """Безпечно обрати реальний SKU-варіант із RO-каталогу за циклічним індексом."""
    return variants[index % len(variants)]


def _pick_customer(customers: list[dict[str, Any]], index: int) -> dict[str, Any]:
    """Безпечно обрати реального демо-клієнта crm_customers за індексом."""
    return customers[index % len(customers)]


def _ensure_demo_operators_in_tx(cur) -> dict[str, int]:
    """Неруйнівно забезпечити базовий склад dev-операторів для розподілу задач."""
    # 1. Знаходимо керівника CRM (admin), який буде менеджером для SLA-ескалації
    cur.execute(
        """
        SELECT id, email, role
        FROM crm_operators
        WHERE is_active = TRUE
        ORDER BY CASE WHEN role = 'admin' THEN 0 ELSE 1 END, id ASC
        LIMIT 1
        """
    )
    lead = cur.fetchone()
    if lead is None:
        raise RuntimeError("У crm_operators відсутній базовий оператор CRM")
    lead_id = int(lead["id"])
    op_ids: dict[str, int] = {"lead": lead_id, "stylist": lead_id, "support": lead_id}

    # 2. Ідемпотентно створюємо VIP-стиліста та саппорт-ліда з прив'язкою до команд
    cur.execute("SELECT id, code FROM crm_teams")
    teams = {str(r["code"]): int(r["id"]) for r in cur.fetchall()}

    for email, full_name, role, team_code, password in _DEMO_OPERATORS:
        cur.execute(
            """
            INSERT INTO crm_operators (
                email, password_hash, full_name, role, team_id, manager_operator_id
            )
            VALUES (%s, %s, %s, %s, %s, %s)
            ON CONFLICT (email) DO NOTHING
            """,
            (
                email,
                hash_password(password),
                full_name,
                role,
                teams.get(team_code),
                lead_id,
            ),
        )
        cur.execute(
            "SELECT id FROM crm_operators WHERE LOWER(email) = LOWER(%s)",
            (email,),
        )
        row = cur.fetchone()
        if row is not None:
            if role == "manager":
                op_ids["stylist"] = int(row["id"])
            elif role == "support":
                op_ids["support"] = int(row["id"])
    return op_ids


def seed_crm_demo_data() -> dict[str, Any]:
    """Ідемпотентно засіяти реалістичні dev-дані CRM без зміни метрик клієнтів."""
    # 1. Категорично блокуємо запуск demo-сидера в production-середовищі
    runtime_settings = load_crm_settings()
    if runtime_settings.app_env == "production" or crm_settings.app_env == "production":
        raise RuntimeError(
            "Запуск seed_crm_demo_data() у production-середовищі заборонено"
        )

    now_utc = datetime.now(UTC)
    summary: dict[str, Any] = {
        "companies_created": 0,
        "deals_created": 0,
        "deal_items_created": 0,
        "tasks_created": 0,
        "tickets_created": 0,
        "ticket_messages_created": 0,
        "activities_created": 0,
        "notes_created": 0,
        "skipped_tables": [],
    }

    with get_crm_connection() as conn, conn.transaction(), conn.cursor() as cur:
        # 2. Завантажуємо операторів, реальних демо-клієнтів, воронки та RO-каталог
        ops = _ensure_demo_operators_in_tx(cur)

        cur.execute(
            """
            SELECT id, email, full_name, tier, lifetime_value
            FROM crm_customers
            WHERE LOWER(email) <> LOWER(%s)
            ORDER BY lifetime_value DESC, id ASC
            LIMIT 24
            """,
            (_PROTECTED_CUSTOMER_EMAIL,),
        )
        customers = cur.fetchall()
        if not customers:
            raise RuntimeError(
                "У crm_customers немає доступних демо-клієнтів для сидингу"
            )

        cur.execute(
            """
            SELECT v.id, v.sku, v.size, v.color, v.unit_price, p.name AS product_name
            FROM crm_catalog_variants v
            JOIN crm_catalog_products p ON p.id = v.crm_product_id
            WHERE v.is_active = TRUE
            ORDER BY v.id ASC
            """
        )
        variants = cur.fetchall()

        cur.execute("SELECT id, code, name FROM crm_pipelines WHERE is_active = TRUE")
        pipelines = {str(r["code"]): r for r in cur.fetchall()}

        cur.execute(
            """
            SELECT id, pipeline_id, code, name, stage_type
            FROM crm_pipeline_stages
            ORDER BY pipeline_id ASC, sort_order ASC
            """
        )
        stages_by_pipe: dict[int, dict[str, dict[str, Any]]] = {}
        for st in cur.fetchall():
            pid = int(st["pipeline_id"])
            stages_by_pipe.setdefault(pid, {})[str(st["code"])] = st

        # 3. Засіюємо 4 українські B2B концепт-стори та шоуруми (лише якщо порожньо)
        cur.execute("SELECT COUNT(*) AS cnt FROM crm_companies")
        if int(require_row(cur.fetchone(), "seed.companies")["cnt"]) == 0:
            for idx, comp in enumerate(_DEMO_COMPANIES):
                owner_id = ops["lead"] if idx % 2 == 0 else ops["stylist"]
                cur.execute(
                    """
                    INSERT INTO crm_companies (
                        name, company_type, tax_id, city, website,
                        email, phone, owner_operator_id, status
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (tax_id) DO NOTHING
                    """,
                    (
                        comp["name"],
                        comp["company_type"],
                        comp["tax_id"],
                        comp["city"],
                        comp["website"],
                        comp["email"],
                        comp["phone"],
                        owner_id,
                        comp["status"],
                    ),
                )
                summary["companies_created"] += 1
        else:
            summary["skipped_tables"].append("crm_companies")

        cur.execute("SELECT id, name FROM crm_companies ORDER BY id ASC")
        companies_by_name = {str(r["name"]): int(r["id"]) for r in cur.fetchall()}

        # 4. Засіюємо 9 реалістичних угод у vip_styling та b2b_wholesale із SKU
        cur.execute("SELECT COUNT(*) AS cnt FROM crm_deals")
        if int(require_row(cur.fetchone(), "seed.deals")["cnt"]) == 0:
            vip_pipe = pipelines.get("vip_styling")
            b2b_pipe = pipelines.get("b2b_wholesale")
            if vip_pipe is None or b2b_pipe is None:
                raise RuntimeError(
                    "Очікувалися базові воронки vip_styling та b2b_wholesale"
                )
            vip_stages = stages_by_pipe[int(vip_pipe["id"])]
            b2b_stages = stages_by_pipe[int(b2b_pipe["id"])]

            deal_specs: list[dict[str, Any]] = [
                {
                    "pipe": vip_pipe,
                    "stage": vip_stages["inquiry"],
                    "cust_idx": 0,
                    "company": None,
                    "owner": ops["stylist"],
                    "title": "Приватний підбір LOT 004 · Технічний верхній одяг",
                    "priority": "high",
                    "close_days": 5,
                    "items": [(0, 1, "0.00"), (8, 1, "0.00")],
                },
                {
                    "pipe": vip_pipe,
                    "stage": vip_stages["curation"],
                    "cust_idx": 1,
                    "company": None,
                    "owner": ops["stylist"],
                    "title": "Капсула Cenere Noctis для зимової подорожі",
                    "priority": "high",
                    "close_days": 4,
                    "items": [(10, 1, "0.00"), (12, 1, "5.00")],
                },
                {
                    "pipe": vip_pipe,
                    "stage": vip_stages["fitting"],
                    "cust_idx": 2,
                    "company": None,
                    "owner": ops["lead"],
                    "title": "Персональна примірка в ST-KYIV · Повний образ",
                    "priority": "urgent",
                    "close_days": 2,
                    "items": [(6, 1, "0.00"), (4, 1, "0.00")],
                },
                {
                    "pipe": vip_pipe,
                    "stage": vip_stages["fitting"],
                    "cust_idx": 3,
                    "company": None,
                    "owner": ops["stylist"],
                    "title": "Бронь куртки Specimen Reflect у розмірі M",
                    "priority": "normal",
                    "close_days": 3,
                    "items": [(13, 1, "0.00")],
                },
                {
                    "pipe": vip_pipe,
                    "stage": vip_stages["won"],
                    "cust_idx": 4,
                    "company": None,
                    "owner": ops["lead"],
                    "title": "VIP-гардероб сезону · Закрита примірка LOT 004",
                    "priority": "high",
                    "close_days": -3,
                    "items": [(9, 1, "0.00"), (2, 1, "5.00")],
                },
                {
                    "pipe": b2b_pipe,
                    "stage": b2b_stages["qualification"],
                    "cust_idx": 5,
                    "company": "Kharkiv Mono Space",
                    "owner": ops["lead"],
                    "title": "Капсульна поставка LOT 004 · Kharkiv Mono Space",
                    "priority": "normal",
                    "close_days": 14,
                    "items": [(1, 4, "15.00"), (5, 3, "15.00")],
                },
                {
                    "pipe": b2b_pipe,
                    "stage": b2b_stages["samples_sent"],
                    "cust_idx": 6,
                    "company": "Odesa Archival Room",
                    "owner": ops["stylist"],
                    "title": "Лайншит і семпли LOT 004 · Odesa Archival Room",
                    "priority": "high",
                    "close_days": 10,
                    "items": [(7, 5, "20.00"), (12, 4, "20.00")],
                },
                {
                    "pipe": b2b_pipe,
                    "stage": b2b_stages["contract"],
                    "cust_idx": 7,
                    "company": "Lviv Atelier Gallery",
                    "owner": ops["lead"],
                    "title": "Сезонний корнер CORPUS TERRAE · Lviv Atelier Gallery",
                    "priority": "urgent",
                    "close_days": 4,
                    "items": [(11, 6, "20.00"), (14, 5, "20.00")],
                },
                {
                    "pipe": b2b_pipe,
                    "stage": b2b_stages["won"],
                    "cust_idx": 8,
                    "company": "TSUM Kyiv Concept",
                    "owner": ops["lead"],
                    "title": "Сезонний оптовий контракт · TSUM Kyiv Concept",
                    "priority": "high",
                    "close_days": -7,
                    "items": [(0, 8, "22.00"), (10, 6, "22.00"), (6, 4, "22.00")],
                },
            ]

            won_company_ids: set[int] = set()
            for spec in deal_specs:
                cust = _pick_customer(customers, int(spec["cust_idx"]))
                comp_name = spec["company"]
                company_id = companies_by_name.get(comp_name) if comp_name else None
                stage = spec["stage"]
                status = str(stage["stage_type"])
                won_at = now_utc - timedelta(days=2) if status == "won" else None
                expected_close = (
                    now_utc + timedelta(days=int(spec["close_days"]))
                ).date()

                # Обчислюємо точну суму угоди в Decimal на основі реальних SKU
                prepared_items: list[
                    tuple[int | None, str, str, int, Decimal, Decimal, Decimal]
                ] = []
                deal_total = Decimal("0.00")
                for var_idx, qty, disc_str in spec["items"]:
                    discount = Decimal(disc_str)
                    if variants:
                        var = _pick_variant(variants, var_idx)
                        unit_price = Decimal(str(var["unit_price"])).quantize(
                            _TWO_DP, rounding=ROUND_HALF_UP
                        )
                        line_total = calculate_deal_item_total(
                            unit_price, qty, discount
                        )
                        item_label = (
                            f"{var['product_name']} ({var['size']}, {var['color']})"
                        )[:200]
                        prepared_items.append(
                            (
                                int(var["id"]),
                                str(var["sku"]),
                                item_label,
                                qty,
                                unit_price,
                                discount,
                                line_total,
                            )
                        )
                        deal_total += line_total
                    else:
                        unit_price = Decimal("14800.00")
                        line_total = calculate_deal_item_total(
                            unit_price, qty, discount
                        )
                        prepared_items.append(
                            (
                                None,
                                f"CT-DEMO-{var_idx:02d}",
                                "Архівна модель CORPUS TERRAE LOT 004",
                                qty,
                                unit_price,
                                discount,
                                line_total,
                            )
                        )
                        deal_total += line_total

                cur.execute(
                    """
                    INSERT INTO crm_deals (
                        pipeline_id, stage_id, customer_id, company_id,
                        owner_operator_id, title, currency, amount,
                        priority, status, expected_close_date, won_at
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, 'UAH', %s, %s, %s, %s, %s)
                    RETURNING id
                    """,
                    (
                        spec["pipe"]["id"],
                        stage["id"],
                        cust["id"],
                        company_id,
                        spec["owner"],
                        spec["title"],
                        deal_total.quantize(_TWO_DP, rounding=ROUND_HALF_UP),
                        spec["priority"],
                        status,
                        expected_close,
                        won_at,
                    ),
                )
                deal_id = int(require_row(cur.fetchone(), "seed.deal")["id"])
                summary["deals_created"] += 1

                for (
                    var_id,
                    sku_snap,
                    prod_name,
                    qty,
                    u_price,
                    disc,
                    l_total,
                ) in prepared_items:
                    cur.execute(
                        """
                        INSERT INTO crm_deal_items (
                            deal_id, crm_variant_id, sku_snapshot, product_name,
                            quantity, unit_price, discount_percent, line_total
                        )
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                        """,
                        (
                            deal_id,
                            var_id,
                            sku_snap,
                            prod_name,
                            qty,
                            u_price,
                            disc,
                            l_total,
                        ),
                    )
                    summary["deal_items_created"] += 1

                cur.execute(
                    """
                    INSERT INTO crm_deal_stage_history (
                        deal_id, from_stage_id, to_stage_id,
                        changed_by_operator_id, note
                    )
                    VALUES (%s, NULL, %s, %s, %s)
                    """,
                    (
                        deal_id,
                        stage["id"],
                        spec["owner"],
                        f"Ініціалізація етапу «{stage['name']}»",
                    ),
                )
                if status == "won" and company_id is not None:
                    won_company_ids.add(company_id)

            for cid in sorted(won_company_ids):
                _recalculate_company_ltv(cur, cid, activate_if_won=True)
        else:
            summary["skipped_tables"].append("crm_deals")

        cur.execute(
            "SELECT id, title, customer_id, company_id FROM crm_deals ORDER BY id ASC"
        )
        deals_rows = cur.fetchall()

        # 5. Засіюємо 6 операційних задач (прострочена, сьогодні, майбутні, виконана)
        cur.execute("SELECT COUNT(*) AS cnt FROM crm_tasks")
        if int(require_row(cur.fetchone(), "seed.tasks")["cnt"]) == 0:
            task_specs: list[dict[str, Any]] = [
                {
                    "title": "Підтвердити час примірки капсули LOT 004 у ST-KYIV",
                    "desc": "VIP-клієнт просив зарезервувати розміри M та L на 17:00.",
                    "type": "fitting",
                    "priority": "urgent",
                    "status": "todo",
                    "assignee": ops["stylist"],
                    "due_delta": timedelta(hours=-6),
                    "completed_delta": None,
                    "deal_idx": 2,
                },
                {
                    "title": ("Погодити специфікацію контракту · Lviv Atelier Gallery"),
                    "desc": (
                        "Звірити оптову знижку 20% та графік відвантаження "
                        "зі складу WH-KYIV-HUB."
                    ),
                    "type": "b2b_proposal",
                    "priority": "high",
                    "status": "in_progress",
                    "assignee": ops["lead"],
                    "due_delta": timedelta(hours=3),
                    "completed_delta": None,
                    "deal_idx": 7,
                },
                {
                    "title": "Надіслати індивідуальні заміри пуховика Cenere Noctis",
                    "desc": (
                        "Уточнити довжину рукава й ширину плечей для розмірів M і L."
                    ),
                    "type": "email",
                    "priority": "high",
                    "status": "todo",
                    "assignee": ops["support"],
                    "due_delta": timedelta(hours=5),
                    "completed_delta": None,
                    "deal_idx": 1,
                },
                {
                    "title": (
                        "Контрольний дзвінок після семплів в Odesa Archival Room"
                    ),
                    "desc": (
                        "Зібрати фідбек баєра щодо фактури "
                        "вощеного костюму Cruda Stripe."
                    ),
                    "type": "call",
                    "priority": "normal",
                    "status": "todo",
                    "assignee": ops["stylist"],
                    "due_delta": timedelta(hours=28),
                    "completed_delta": None,
                    "deal_idx": 6,
                },
                {
                    "title": ("Підготувати B2B-презентацію для Kharkiv Mono Space"),
                    "desc": (
                        "Сформувати добірку з 10 ключових SKU і прорахувати "
                        "мінімальне замовлення."
                    ),
                    "type": "follow_up",
                    "priority": "normal",
                    "status": "todo",
                    "assignee": ops["lead"],
                    "due_delta": timedelta(hours=52),
                    "completed_delta": None,
                    "deal_idx": 5,
                },
                {
                    "title": "Закрити пакет документів для TSUM Kyiv Concept",
                    "desc": (
                        "Акт прийому-передачі та сертифікати на першу поставку "
                        "підписано."
                    ),
                    "type": "b2b_proposal",
                    "priority": "normal",
                    "status": "done",
                    "assignee": ops["lead"],
                    "due_delta": timedelta(hours=-24),
                    "completed_delta": timedelta(hours=-20),
                    "deal_idx": 8,
                },
            ]
            for idx, spec in enumerate(task_specs):
                deal_row = (
                    deals_rows[spec["deal_idx"] % len(deals_rows)]
                    if deals_rows
                    else None
                )
                cust = _pick_customer(customers, idx)
                due_at = now_utc + spec["due_delta"]
                reminder_at = due_at - timedelta(hours=2)
                completed_at = (
                    now_utc + spec["completed_delta"]
                    if spec["completed_delta"] is not None
                    else None
                )
                cur.execute(
                    """
                    INSERT INTO crm_tasks (
                        title, description, task_type, priority, status,
                        assigned_operator_id, created_by_operator_id,
                        escalate_to_operator_id, customer_id, company_id,
                        deal_id, due_at, reminder_at, completed_at
                    )
                    VALUES (
                        %s, %s, %s, %s, %s,
                        %s, %s, %s, %s, %s,
                        %s, %s, %s, %s
                    )
                    """,
                    (
                        spec["title"],
                        spec["desc"],
                        spec["type"],
                        spec["priority"],
                        spec["status"],
                        spec["assignee"],
                        ops["lead"],
                        ops["lead"],
                        deal_row["customer_id"] if deal_row else cust["id"],
                        deal_row["company_id"] if deal_row else None,
                        deal_row["id"] if deal_row else None,
                        due_at,
                        reminder_at,
                        completed_at,
                    ),
                )
                summary["tasks_created"] += 1
        else:
            summary["skipped_tables"].append("crm_tasks")

        # 6. Засіюємо 4 тікети підтримки з реалістичними українськими діалогами
        cur.execute("SELECT COUNT(*) AS cnt FROM crm_tickets")
        if int(require_row(cur.fetchone(), "seed.tickets")["cnt"]) == 0:
            ticket_specs: list[dict[str, Any]] = [
                {
                    "cust_idx": 0,
                    "subject": (
                        "Уточнення довжини рукава для пуховика Cenere Noctis (L)"
                    ),
                    "category": "sizing",
                    "priority": "urgent",
                    "status": "open",
                    "assignee": ops["support"],
                    "resolved_at": None,
                    "messages": [
                        (
                            "customer",
                            None,
                            "Вітаю! Підкажіть точну довжину рукава від коміра "
                            "у розмірі L для Cenere Noctis. Мій зріст 186 см.",
                        ),
                        (
                            "operator",
                            ops["support"],
                            "Доброго дня! Передали запит у київський бутик "
                            "ST-KYIV для точного заміру — відповімо за 20 хв.",
                        ),
                    ],
                },
                {
                    "cust_idx": 1,
                    "subject": "Зміна відділення Нової Пошти для доставки у Львів",
                    "category": "delivery",
                    "priority": "high",
                    "status": "in_progress",
                    "assignee": ops["support"],
                    "resolved_at": None,
                    "messages": [
                        (
                            "customer",
                            None,
                            "Прошу змінити доставку на відділення №12 у Львові "
                            "(вул. Коперника), якщо посилку ще не передано.",
                        ),
                        (
                            "operator",
                            ops["support"],
                            "Прийняли в роботу! Перевіряємо статус комплектації "
                            "на WH-KYIV-HUB і оновлюємо ТТН.",
                        ),
                        (
                            "customer",
                            None,
                            "Дякую, чекаю підтвердження нового номера накладної.",
                        ),
                    ],
                },
                {
                    "cust_idx": 2,
                    "subject": (
                        "Бронь двох розмірів анораку 3L Terroni Shell на примірку"
                    ),
                    "category": "order",
                    "priority": "normal",
                    "status": "waiting_customer",
                    "assignee": ops["stylist"],
                    "resolved_at": None,
                    "messages": [
                        (
                            "customer",
                            None,
                            "Чи можу приміряти завтра ввечері розміри M та L "
                            "у вашому просторі в Києві?",
                        ),
                        (
                            "operator",
                            ops["stylist"],
                            "Так, обидва розміри є у ST-KYIV. Зарезервували "
                            "на завтра з 16:00 до 19:30 — на котру чекати?",
                        ),
                    ],
                },
                {
                    "cust_idx": 3,
                    "subject": "Підтвердження зарахування оплати через CORPUS BANK",
                    "category": "payment",
                    "priority": "normal",
                    "status": "resolved",
                    "assignee": ops["lead"],
                    "resolved_at": now_utc - timedelta(hours=18),
                    "messages": [
                        (
                            "customer",
                            None,
                            "Оплата списалась із картки CORPUS BANK, але лист "
                            "із фіскальним чеком прийшов із затримкою.",
                        ),
                        (
                            "operator",
                            ops["lead"],
                            "Оплату зараховано, фіскальний чек ПРРО сформовано "
                            "і замовлення передано на пакування.",
                        ),
                        (
                            "customer",
                            None,
                            "Супер, чек щойно отримав, дякую за оперативність!",
                        ),
                    ],
                },
            ]

            for idx, spec in enumerate(ticket_specs):
                cust = _pick_customer(customers, int(spec["cust_idx"]))
                ticket_deal_id: int | None = (
                    int(deals_rows[idx]["id"]) if idx < len(deals_rows) else None
                )
                cur.execute(
                    """
                    INSERT INTO crm_tickets (
                        customer_id, deal_id, subject, category, priority,
                        status, assigned_operator_id, sla_due_at,
                        first_response_at, resolved_at
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    RETURNING id
                    """,
                    (
                        cust["id"],
                        ticket_deal_id,
                        spec["subject"],
                        spec["category"],
                        spec["priority"],
                        spec["status"],
                        spec["assignee"],
                        now_utc + timedelta(hours=4),
                        now_utc - timedelta(hours=1),
                        spec["resolved_at"],
                    ),
                )
                ticket_id = int(require_row(cur.fetchone(), "seed.ticket")["id"])
                summary["tickets_created"] += 1

                for msg_idx, (sender_type, op_id, body) in enumerate(spec["messages"]):
                    if sender_type == "customer":
                        sender_name = str(cust["full_name"])
                    elif op_id == ops["stylist"]:
                        sender_name = "Софія Ковальчук · VIP Concierge"
                    elif op_id == ops["support"]:
                        sender_name = "Максим Дорошенко · Support Lead"
                    else:
                        sender_name = "Олена Савченко · CRM Lead"

                    cur.execute(
                        """
                        INSERT INTO crm_ticket_messages (
                            ticket_id, sender_type, sender_operator_id,
                            sender_name, body, created_at
                        )
                        VALUES (%s, %s, %s, %s, %s, %s)
                        """,
                        (
                            ticket_id,
                            sender_type,
                            op_id,
                            sender_name,
                            body,
                            now_utc - timedelta(hours=max(1, 10 - msg_idx * 2)),
                        ),
                    )
                    summary["ticket_messages_created"] += 1
        else:
            summary["skipped_tables"].append("crm_tickets")

        # 7. Засіюємо багатий 360° Timeline активностей (crm_activities)
        cur.execute("SELECT COUNT(*) AS cnt FROM crm_activities")
        if int(require_row(cur.fetchone(), "seed.activities")["cnt"]) == 0:
            activity_specs = [
                (
                    0,
                    0,
                    None,
                    ops["stylist"],
                    "fitting",
                    "inbound",
                    "Запит на персональну примірку LOT 004",
                    "Клієнт зацікавився анораком Terroni Shell та балаклавою Stratum.",
                    3,
                ),
                (
                    1,
                    1,
                    None,
                    ops["stylist"],
                    "call",
                    "outbound",
                    "Консультація щодо капсули Cenere Noctis",
                    "Погодили розмірну сітку й підібрали рюкзак Radix 35L у комплект.",
                    7,
                ),
                (
                    2,
                    2,
                    None,
                    ops["lead"],
                    "meeting",
                    "inbound",
                    "Бронювання приватної примірки у ST-KYIV",
                    "Заброньовано залу на п'ятницю, 17:00. Підготовлено 4 позиції.",
                    11,
                ),
                (
                    3,
                    3,
                    None,
                    ops["stylist"],
                    "email",
                    "outbound",
                    "Надіслано лукбук Specimen Reflect",
                    "Передано фото деталей фурнітури та догляд за 3M тканиною.",
                    18,
                ),
                (
                    4,
                    4,
                    None,
                    ops["lead"],
                    "vip_upgrade",
                    "internal",
                    "Підтверджено VIP-статус і закрито сезонну капсулу",
                    "Завершено закриту примірку, активовано доступ до LOT 005.",
                    36,
                ),
                (
                    5,
                    5,
                    "Kharkiv Mono Space",
                    ops["lead"],
                    "call",
                    "outbound",
                    "Первинний дзвінок із Kharkiv Mono Space",
                    "Обговорили мінімальну оптову закупівлю та терміни поставки.",
                    26,
                ),
                (
                    6,
                    6,
                    "Odesa Archival Room",
                    ops["stylist"],
                    "email",
                    "outbound",
                    "Відправлено лайншит і зразки тканин в Одесу",
                    "Передано коробку з 5 семплами LOT 004 Новою Поштою.",
                    48,
                ),
                (
                    7,
                    7,
                    "Lviv Atelier Gallery",
                    ops["lead"],
                    "meeting",
                    "outbound",
                    "Переговори щодо корнера в Lviv Atelier Gallery",
                    "Узгодили площу експозиції 18 м² та стартову матрицю розмірів.",
                    60,
                ),
                (
                    8,
                    8,
                    "TSUM Kyiv Concept",
                    ops["lead"],
                    "stage_change",
                    "internal",
                    "Підписано сезонний B2B-контракт із TSUM Kyiv Concept",
                    "Угоду переведено в won, LTV компанії перераховано автоматично.",
                    96,
                ),
                (
                    0,
                    None,
                    None,
                    ops["support"],
                    "system",
                    "internal",
                    "Синхронізовано 360° профіль та історію покупок",
                    "Перевірено контакти й вподобання каналу комунікації (email).",
                    120,
                ),
            ]
            for (
                cust_idx,
                deal_idx,
                comp_name,
                op_id,
                act_type,
                direction,
                subject,
                details,
                hours_ago,
            ) in activity_specs:
                cust = _pick_customer(customers, cust_idx)
                act_deal_id: int | None = (
                    int(deals_rows[deal_idx]["id"])
                    if deal_idx is not None and deal_idx < len(deals_rows)
                    else None
                )
                comp_id = companies_by_name.get(comp_name) if comp_name else None
                cur.execute(
                    """
                    INSERT INTO crm_activities (
                        customer_id, company_id, deal_id, operator_id,
                        activity_type, direction, subject, details, occurred_at
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        cust["id"],
                        comp_id,
                        act_deal_id,
                        op_id,
                        act_type,
                        direction,
                        subject,
                        details,
                        now_utc - timedelta(hours=hours_ago),
                    ),
                )
                summary["activities_created"] += 1
        else:
            summary["skipped_tables"].append("crm_activities")

        # 8. Засіюємо стартові закріплені нотатки стиліста для топ-клієнтів
        cur.execute("SELECT COUNT(*) AS cnt FROM crm_notes")
        if int(require_row(cur.fetchone(), "seed.notes")["cnt"]) == 0:
            note_specs = [
                (
                    0,
                    ops["stylist"],
                    "Надає перевагу вільній посадці (L верх, M штани). "
                    "Запрошувати першим на закриті дропи LOT 005.",
                    True,
                ),
                (
                    1,
                    ops["lead"],
                    "Постійний покупець лінії Cenere. Зручний контакт — "
                    "email у першій половині дня.",
                    True,
                ),
                (
                    2,
                    ops["stylist"],
                    "Часто забирає замовлення самовивозом у ST-KYIV, "
                    "цінує персональну примірку за попереднім записом.",
                    False,
                ),
                (
                    8,
                    ops["lead"],
                    "Ключовий контакт баєра TSUM Kyiv Concept для "
                    "узгодження оптових поставок.",
                    True,
                ),
            ]
            for cust_idx, author_id, body, is_pinned in note_specs:
                cust = _pick_customer(customers, cust_idx)
                cur.execute(
                    """
                    INSERT INTO crm_notes (
                        customer_id, author_operator_id, body, is_pinned
                    )
                    VALUES (%s, %s, %s, %s)
                    """,
                    (cust["id"], author_id, body, is_pinned),
                )
                summary["notes_created"] += 1
        else:
            summary["skipped_tables"].append("crm_notes")

    return summary


if __name__ == "__main__":
    result = seed_crm_demo_data()
    print(json.dumps(result, ensure_ascii=False, indent=2))
