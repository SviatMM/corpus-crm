"""Підключення до окремої БД crm_db (PostgreSQL 18), DDL-міграції та сидинг."""

import json
import logging
import time
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

import psycopg
from psycopg.rows import dict_row

from config import crm_settings
from crypto import hash_password

sql_logger = logging.getLogger("corpus_crm.sql")
SCHEMA_PATH = Path(__file__).parent / "schema.sql"

SEED_CRM_TEAMS: tuple[tuple[str, str, str], ...] = (
    (
        "vip_concierge",
        "VIP Concierge & Styling",
        "Персональний супровід VIP-клієнтів, примірки й приватні дропи",
    ),
    (
        "customer_support",
        "Customer Support",
        "Обробка тікетів, доставки, повернень і Back-in-Stock сповіщень",
    ),
    (
        "b2b_showrooms",
        "B2B Showrooms & Wholesale",
        "Партнерства з шоурумами, концепт-сторами та стилістами",
    ),
)

SEED_CRM_PIPELINES: tuple[dict, ...] = (
    {
        "code": "vip_styling",
        "name": "VIP Concierge & Styling",
        "description": (
            "Персональні підбори образів, примірки в бутиках і VIP-замовлення"
        ),
        "pipeline_type": "b2c_vip",
        "is_default": True,
        "stages": [
            ("inquiry", "Запит клієнта", 1, "open", 20, 4, 5, "#64748b", []),
            (
                "curation",
                "Підбір капсули",
                2,
                "open",
                45,
                24,
                7,
                "#3b82f6",
                [{"action": "create_task", "task_type": "follow_up", "due_hours": 24}],
            ),
            (
                "fitting",
                "Примірка / Бронь",
                3,
                "open",
                75,
                48,
                7,
                "#8b5cf6",
                [{"action": "create_task", "task_type": "fitting", "due_hours": 48}],
            ),
            (
                "won",
                "Угоду закрито (Оплачено)",
                4,
                "won",
                100,
                None,
                None,
                "#16a34a",
                [{"action": "send_template", "template_key": "vip_welcome"}],
            ),
            ("lost", "Відмова / Відкладено", 5, "lost", 0, None, None, "#dc2626", []),
        ],
    },
    {
        "code": "b2b_wholesale",
        "name": "B2B Showrooms & Wholesale",
        "description": "Оптові поставки та партнерства з шоурумами й концепт-сторами",
        "pipeline_type": "b2b_wholesale",
        "is_default": False,
        "stages": [
            ("lead", "Новий B2B-лід", 1, "open", 15, 12, 7, "#64748b", []),
            (
                "qualification",
                "Кваліфікація шоуруму",
                2,
                "open",
                35,
                24,
                10,
                "#0ea5e9",
                [
                    {
                        "action": "create_task",
                        "task_type": "b2b_proposal",
                        "due_hours": 24,
                    }
                ],
            ),
            (
                "samples_sent",
                "Надіслано семпли / Лайншит",
                3,
                "open",
                60,
                72,
                14,
                "#f59e0b",
                [{"action": "create_task", "task_type": "follow_up", "due_hours": 72}],
            ),
            (
                "contract",
                "Погодження контракту",
                4,
                "open",
                85,
                48,
                10,
                "#8b5cf6",
                [],
            ),
            ("won", "Контракт підписано", 5, "won", 100, None, None, "#16a34a", []),
            ("lost", "Угоду втрачено", 6, "lost", 0, None, None, "#dc2626", []),
        ],
    },
    {
        "code": "preorder_drop",
        "name": "Pre-Order LOT 005",
        "description": "Передзамовлення лімітованого весняного дропу LOT 005 · BASALT",
        "pipeline_type": "preorder",
        "is_default": False,
        "stages": [
            ("waitlist", "Лист очікування", 1, "open", 25, 24, 14, "#64748b", []),
            (
                "size_confirmed",
                "Розмір підтверджено",
                2,
                "open",
                60,
                24,
                10,
                "#3b82f6",
                [{"action": "send_template", "template_key": "deal_followup"}],
            ),
            (
                "deposit_paid",
                "Передоплата внесена",
                3,
                "open",
                90,
                48,
                14,
                "#8b5cf6",
                [],
            ),
            ("won", "Видано з дропу", 4, "won", 100, None, None, "#16a34a", []),
            ("lost", "Скасовано бронь", 5, "lost", 0, None, None, "#dc2626", []),
        ],
    },
)

SEED_CRM_TAGS: tuple[tuple[str, str, str, str], ...] = (
    ("vip-client", "VIP Client", "vip", "#7c3aed"),
    ("b2b-showroom", "B2B Showroom", "b2b", "#0284c7"),
    ("outerwear-fan", "Outerwear Fan", "interest", "#0f766e"),
    ("repeat-buyer", "Repeat Buyer", "segment", "#16a34a"),
    ("at-risk", "At Risk", "risk", "#dc2626"),
)

SEED_CRM_TEMPLATES: tuple[tuple[str, str, str, str, str], ...] = (
    (
        "vip_welcome",
        "email",
        "Вітання в клубі CORPUS TERRAE VIP",
        "Вітаємо у CORPUS TERRAE VIP",
        (
            "Вітаємо, {{full_name}}! Ваш акаунт отримав статус VIP із "
            "пріоритетним доступом до дропів та персональним консьєржем."
        ),
    ),
    (
        "back_in_stock",
        "email",
        "Товар знову в наявності (Back-in-Stock)",
        "Знову в наявності: {{product_name}} ({{size}})",
        (
            "Модель «{{product_name}}» ({{size}}, {{color}}, SKU {{sku}}) "
            "щойно надійшла на склад CORPUS TERRAE."
        ),
    ),
    (
        "ticket_reply",
        "in_app",
        "Відповідь оператора в тікеті підтримки",
        "Відповідь підтримки · Тікет №{{ticket_id}}",
        "{{reply_body}}",
    ),
    (
        "deal_followup",
        "email",
        "Супровід персональної угоди / примірки",
        "CORPUS TERRAE · Оновлення щодо вашої заявки «{{deal_title}}»",
        (
            "Вітаємо, {{full_name}}! Ваш персональний менеджер підготував "
            "деталі за заявкою «{{deal_title}}»."
        ),
    ),
)


class CrmTracingCursor(psycopg.Cursor):
    """Курсор psycopg із безпечним логуванням шаблонів SQL у crm_db (без PII)."""

    def execute(self, query, params=None, *, prepare=None, binary=False):
        """Виконати SQL-запит у crm_db і залогувати тривалість виконання."""
        # 1. Заміряємо час виконання SQL-запиту
        started = time.perf_counter()
        result = super().execute(query, params, prepare=prepare, binary=binary)
        elapsed_ms = (time.perf_counter() - started) * 1000.0

        # 2. Логуємо лише шаблон SQL без значень параметрів
        sql_text = " ".join(str(query).split())
        if len(sql_text) > 180:
            sql_text = f"{sql_text[:177]}..."
        sql_logger.info("[CRM-SQL] %.1fms | %s", elapsed_ms, sql_text)
        return result


def get_crm_connection():
    """Відкрити з'єднання з окремою базою crm_db (dict_row)."""
    if crm_settings.log_sql:
        return psycopg.connect(
            crm_settings.database_url,
            row_factory=dict_row,
            cursor_factory=CrmTracingCursor,
        )
    return psycopg.connect(crm_settings.database_url, row_factory=dict_row)


def check_crm_db_connection() -> bool:
    """Перевірити доступність PostgreSQL crm_db через SELECT 1."""
    with get_crm_connection() as conn, conn.cursor() as cur:
        cur.execute("SELECT 1 AS ok")
        row = cur.fetchone()
    return bool(row and row.get("ok") == 1)


def money_float(val: Decimal | int | float) -> float:
    """Округлити Decimal до 2 знаків (ROUND_HALF_UP) для JSON-відповіді."""
    return float(Decimal(str(val)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def escape_ilike(term: str) -> str:
    """Екранувати спецсимволи LIKE (\\, %, _) для безпечного ILIKE-пошуку."""
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _seed_crm_catalogs(cur, lead_operator_id: int | None) -> None:
    """Неруйнівно засіяти команди, 3 кастомні воронки, теги й шаблони листів."""
    # 1. Засіюємо 3 команди відділів CRM (VIP, підтримка, B2B-шоуруми)
    for code, name, desc in SEED_CRM_TEAMS:
        cur.execute(
            """
            INSERT INTO crm_teams (code, name, description)
            VALUES (%s, %s, %s)
            ON CONFLICT (code) DO NOTHING
            """,
            (code, name, desc),
        )

    # 2. М'яко прив'язуємо стартового CRM-ліда до vip_concierge, якщо team_id порожній
    if lead_operator_id is not None:
        cur.execute(
            """
            UPDATE crm_operators
            SET team_id = (SELECT id FROM crm_teams WHERE code = 'vip_concierge')
            WHERE id = %s AND team_id IS NULL
            """,
            (lead_operator_id,),
        )

    # 3. Засіюємо 3 готові кастомні воронки продажів і їхні етапи з SLA/авто-діями
    for pipe in SEED_CRM_PIPELINES:
        cur.execute(
            """
            INSERT INTO crm_pipelines (
                code, name, description, pipeline_type,
                is_default, created_by_operator_id
            )
            VALUES (%s, %s, %s, %s, %s, %s)
            ON CONFLICT (code) DO NOTHING
            """,
            (
                pipe["code"],
                pipe["name"],
                pipe["description"],
                pipe["pipeline_type"],
                pipe["is_default"],
                lead_operator_id,
            ),
        )
        cur.execute(
            "SELECT id FROM crm_pipelines WHERE code = %s",
            (pipe["code"],),
        )
        pipeline_id = cur.fetchone()["id"]

        for (
            st_code,
            st_name,
            sort_order,
            stage_type,
            win_prob,
            sla_hours,
            rotting_days,
            color_hex,
            auto_actions,
        ) in pipe["stages"]:
            cur.execute(
                """
                INSERT INTO crm_pipeline_stages (
                    pipeline_id, code, name, sort_order, stage_type,
                    win_probability, sla_hours, rotting_days,
                    color_hex, auto_actions_json
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb)
                ON CONFLICT (pipeline_id, code) DO NOTHING
                """,
                (
                    pipeline_id,
                    st_code,
                    st_name,
                    sort_order,
                    stage_type,
                    win_prob,
                    sla_hours,
                    rotting_days,
                    color_hex,
                    json.dumps(auto_actions, ensure_ascii=False),
                ),
            )

    # 4. Засіюємо базові 3NF-теги клієнтів і шаблони повідомлень
    for slug, name, category, color_hex in SEED_CRM_TAGS:
        cur.execute(
            """
            INSERT INTO crm_tags (slug, name, category, color_hex)
            VALUES (%s, %s, %s, %s)
            ON CONFLICT (slug) DO NOTHING
            """,
            (slug, name, category, color_hex),
        )

    for tpl_key, channel, name, subj_tpl, body_tpl in SEED_CRM_TEMPLATES:
        cur.execute(
            """
            INSERT INTO crm_message_templates (
                template_key, channel, name, subject_template, body_template
            )
            VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (template_key) DO NOTHING
            """,
            (tpl_key, channel, name, subj_tpl, body_tpl),
        )


def init_crm_db() -> None:
    """Неруйнівно застосувати 25-табличну схему crm_db і засіяти довідники."""
    # 1. Чекаємо готовності TCP-порту crm-db при старті контейнера
    last_err: Exception | None = None
    for _ in range(12):
        try:
            with get_crm_connection() as conn, conn.cursor() as cur:
                cur.execute("SELECT 1")
            last_err = None
            break
        except psycopg.OperationalError as err:
            last_err = err
            time.sleep(1)
    if last_err is not None:
        raise last_err

    # 2. Виконуємо ідемпотентний DDL із schema.sql (25 таблиць, 38 індексів)
    ddl_sql = SCHEMA_PATH.read_text(encoding="utf-8")
    with get_crm_connection() as conn, conn.transaction(), conn.cursor() as cur:
        cur.execute(ddl_sql)

        # 3. Забезпечуємо наявність стартового CRM-оператора без перезапису існуючого
        cur.execute(
            "SELECT id FROM crm_operators WHERE LOWER(email) = LOWER(%s)",
            (crm_settings.default_operator_email,),
        )
        existing_op = cur.fetchone()
        if existing_op is None:
            cur.execute(
                """
                INSERT INTO crm_operators (email, password_hash, full_name, role)
                VALUES (%s, %s, %s, 'admin')
                ON CONFLICT (email) DO NOTHING
                RETURNING id
                """,
                (
                    crm_settings.default_operator_email.lower(),
                    hash_password(crm_settings.default_operator_password),
                    "Олена Савченко · CRM Lead",
                ),
            )
            inserted = cur.fetchone()
            lead_operator_id = inserted["id"] if inserted else None
        else:
            lead_operator_id = existing_op["id"]

        # 4. Неруйнівно засіюємо команди, 3 кастомні воронки, теги й шаблони
        _seed_crm_catalogs(cur, lead_operator_id)
