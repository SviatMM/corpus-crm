"""Підключення до окремої БД crm_db (PostgreSQL 18), пулінг, DDL та сидинг."""

import atexit
import json
import logging
import os
import queue
import re
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any

import psycopg
from psycopg import sql as psycopg_sql
from psycopg.rows import dict_row

from config import crm_settings
from crypto import hash_password
from logging_setup import (
    get_slow_sql_threshold_ms,
    is_sql_info_suppressed,
    record_sql_execution,
)

_PsycopgConnectionPool: Any | None
try:
    from psycopg_pool import ConnectionPool as _ImportedConnectionPool

    _PsycopgConnectionPool = _ImportedConnectionPool
except ImportError:
    _PsycopgConnectionPool = None

sql_logger = logging.getLogger("corpus_crm.sql")
SCHEMA_PATH = Path(__file__).parent / "schema.sql"
CRM_DB_OPTIONS = "-c lock_timeout=5000 -c statement_timeout=15000"

_pool_lock = threading.Lock()
_crm_pool: Any | None = None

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


_SQL_LITERAL_RE = re.compile(r"Literal\([^)]*\)")
_SQL_PASSWORD_RE = re.compile(r"(?i)(\bPASSWORD\s+)'(?:''|[^'])*'")


def _redact_composed(node: Any) -> Any:
    """Замінити вузли psycopg.sql.Literal на безпечний маркер [REDACTED]."""
    if isinstance(node, psycopg_sql.Literal):
        return psycopg_sql.SQL("[REDACTED]")
    if isinstance(node, psycopg_sql.Composed):
        return psycopg_sql.Composed([_redact_composed(part) for part in node])
    return node


def _sanitize_sql_for_log(query: Any) -> str:
    """Нормалізувати SQL і замаскувати Literal/PASSWORD перед записом у лог."""
    if isinstance(query, bytes):
        raw_str = query.decode("utf-8", errors="replace")
    else:
        raw_str = str(_redact_composed(query))
    compact = " ".join(raw_str.split())
    redacted = _SQL_LITERAL_RE.sub("Literal([REDACTED])", compact)
    redacted = _SQL_PASSWORD_RE.sub(r"\1'[REDACTED]'", redacted)
    if len(redacted) > 180:
        return f"{redacted[:177]}..."
    return redacted


class CrmTracingCursor(psycopg.Cursor):
    """Курсор psycopg із ContextVar-метриками SQL та логуванням без PII."""

    def execute(self, query, params=None, *, prepare=None, binary=False):
        """Виконати SQL-запит у crm_db, оновити лічильники запиту й залогувати."""
        # 1. Заміряємо час виконання SQL-запиту і додаємо до контексту запиту
        started = time.perf_counter()
        result = super().execute(query, params, prepare=prepare, binary=binary)
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        request_id, _, _ = record_sql_execution(elapsed_ms)

        # 2. Форматуємо лише шаблон SQL без значень параметрів і паролів
        slow_threshold = get_slow_sql_threshold_ms()
        should_warn = elapsed_ms >= slow_threshold
        should_log_info = crm_settings.log_sql and not is_sql_info_suppressed()
        if should_warn or should_log_info:
            sql_text = _sanitize_sql_for_log(query)
            if should_warn:
                sql_logger.warning(
                    "[CRM SQL SLOW] [req=%s] %.1fms | %s",
                    request_id,
                    elapsed_ms,
                    sql_text,
                    extra={
                        "request_id": request_id,
                        "elapsed_ms": round(elapsed_ms, 2),
                    },
                )
            elif should_log_info:
                sql_logger.info(
                    "[CRM SQL] [req=%s] %.1fms | %s",
                    request_id,
                    elapsed_ms,
                    sql_text,
                    extra={
                        "request_id": request_id,
                        "elapsed_ms": round(elapsed_ms, 2),
                    },
                )
        return result


class _FallbackConnectionPool:
    """Потокобезпечний LifoQueue-пул psycopg (fallback без psycopg_pool)."""

    def __init__(
        self,
        conninfo: str,
        *,
        min_size: int = 2,
        max_size: int = 10,
        timeout: float = 10.0,
        kwargs: dict[str, Any] | None = None,
    ) -> None:
        """Ініціалізувати резервний пул з'єднань із обмеженням max_size."""
        # 1. Зберігаємо параметри підключення та межі пулу
        self._conninfo = conninfo
        self._min_size = max(0, min_size)
        self._max_size = max(1, self._min_size, max_size)
        self._timeout = max(0.5, float(timeout))
        self._kwargs = dict(kwargs or {})

        # 2. Створюємо LIFO-чергу простою, семафор слотів та прапорець закриття
        self._idle: queue.LifoQueue[psycopg.Connection[Any]] = queue.LifoQueue(
            maxsize=self._max_size
        )
        self._slots = threading.Semaphore(self._max_size)
        self._state_lock = threading.Lock()
        self._closed = False

    def _open_connection(self) -> psycopg.Connection[Any]:
        """Створити нове PostgreSQL-з'єднання із заданими опціями безпеки."""
        return psycopg.connect(self._conninfo, **self._kwargs)

    def _checkout_connection(self) -> psycopg.Connection[Any]:
        """Дістати живе з'єднання з LifoQueue або відкрити нове."""
        while True:
            try:
                candidate = self._idle.get_nowait()
            except queue.Empty:
                return self._open_connection()
            if not candidate.closed and not candidate.broken:
                return candidate
            with suppress(psycopg.Error):
                candidate.close()

    def _checkin_connection(self, conn: psycopg.Connection[Any]) -> None:
        """Повернути здорове з'єднання в LifoQueue або закрити пошкоджене."""
        with self._state_lock:
            is_closed = self._closed
        if is_closed or conn.closed or conn.broken:
            with suppress(psycopg.Error):
                conn.close()
            return
        try:
            self._idle.put_nowait(conn)
        except queue.Full:
            with suppress(psycopg.Error):
                conn.close()

    @contextmanager
    def connection(
        self,
        timeout: float | None = None,
    ) -> Iterator[psycopg.Connection[Any]]:
        """Видати з'єднання з пулу як контекстний менеджер із commit/rollback."""
        # 1. Перевіряємо стан пулу й очікуємо вільний слот семафора
        with self._state_lock:
            if self._closed:
                raise psycopg.OperationalError("Пул з'єднань crm_db закрито")

        wait_seconds = self._timeout if timeout is None else max(0.1, float(timeout))
        if not self._slots.acquire(timeout=wait_seconds):
            raise psycopg.OperationalError("Таймаут очікування з'єднання з пулу crm_db")

        # 2. Видаємо з'єднання та гарантуємо commit/rollback і повернення слота
        conn: psycopg.Connection[Any] | None = None
        try:
            conn = self._checkout_connection()
            try:
                yield conn
            except BaseException:
                if not conn.closed and not conn.broken:
                    try:
                        conn.rollback()
                    except psycopg.Error:
                        conn.close()
                raise
            else:
                if not conn.closed and not conn.broken:
                    conn.commit()
        finally:
            if conn is not None:
                self._checkin_connection(conn)
            self._slots.release()

    def close(self) -> None:
        """Закрити пул і коректно звільнити всі вільні з'єднання PostgreSQL."""
        with self._state_lock:
            self._closed = True
        while True:
            try:
                conn = self._idle.get_nowait()
            except queue.Empty:
                break
            with suppress(psycopg.Error):
                conn.close()


def _is_transaction_pooler(database_url: str | None = None) -> bool:
    """Визначити, чи використовується Supavisor/PgBouncer Transaction Pooler."""
    # 1. Явний прапорець DB_TRANSACTION_POOLER=1 завжди вмикає режим пулера
    if os.getenv("DB_TRANSACTION_POOLER", "").strip() == "1":
        return True

    # 2. Автоматично визначаємо Supabase Supavisor за портом :6543 або хостом
    target_url = (
        crm_settings.database_url if database_url is None else database_url
    ).lower()
    return ":6543" in target_url or "pooler.supabase.com" in target_url


def _build_connect_kwargs(database_url: str | None = None) -> dict[str, Any]:
    """Сформувати параметри psycopg.connect для прямого Postgres або Supavisor."""
    # 1. Базові параметри курсора з dict_row і ContextVar-метриками SQL
    kwargs: dict[str, Any] = {
        "row_factory": dict_row,
        "cursor_factory": CrmTracingCursor,
    }

    # 2. У Supavisor Transaction Mode вимикаємо prepared statements і startup -c options
    if _is_transaction_pooler(database_url):
        kwargs["prepare_threshold"] = None
        return kwargs

    # 3. Для прямого PostgreSQL / Docker задаємо жорсткі lock та statement timeouts
    kwargs["options"] = CRM_DB_OPTIONS
    return kwargs


def _resolve_pool_bounds() -> tuple[int, int, float]:
    """Визначити min_size, max_size і timeout пулу БД для Vercel або Docker."""
    # 1. На Vercel Functions використовуємо лінивий мінімальний пул (0..4)
    is_vercel = os.getenv("VERCEL", "").strip() == "1"
    default_min = "0" if is_vercel else "2"
    default_max = "4" if is_vercel else "10"

    # 2. Дозволяємо перевизначення через env зі збереженням безпечних меж
    min_size = max(0, int(os.getenv("CRM_DB_POOL_MIN", default_min)))
    max_size = max(1, min_size, int(os.getenv("CRM_DB_POOL_MAX", default_max)))
    timeout = max(1.0, float(os.getenv("CRM_DB_POOL_TIMEOUT", "10.0")))
    return min_size, max_size, timeout


def get_crm_pool() -> Any:
    """Повернути singleton-пул з'єднань crm_db (psycopg_pool або LifoQueue fallback)."""
    global _crm_pool
    if _crm_pool is not None:
        return _crm_pool

    with _pool_lock:
        if _crm_pool is not None:
            return _crm_pool

        # 1. Читаємо межі пулу з env та формуємо параметри підключення
        min_size, max_size, timeout = _resolve_pool_bounds()
        connect_kwargs = _build_connect_kwargs(crm_settings.database_url)

        # 2. Використовуємо psycopg_pool.ConnectionPool або резервний LifoQueue-пул
        if _PsycopgConnectionPool is not None:
            _crm_pool = _PsycopgConnectionPool(
                conninfo=crm_settings.database_url,
                min_size=min_size,
                max_size=max_size,
                timeout=timeout,
                kwargs=connect_kwargs,
                check=_PsycopgConnectionPool.check_connection,
                open=True,
            )
        else:
            _crm_pool = _FallbackConnectionPool(
                crm_settings.database_url,
                min_size=min_size,
                max_size=max_size,
                timeout=timeout,
                kwargs=connect_kwargs,
            )
        return _crm_pool


def close_crm_pool() -> None:
    """Коректно закрити singleton-пул з'єднань crm_db при зупинці сервісу."""
    global _crm_pool
    with _pool_lock:
        pool = _crm_pool
        _crm_pool = None
    if pool is not None:
        pool.close()


atexit.register(close_crm_pool)


@contextmanager
def get_crm_connection(
    timeout: float | None = None,
) -> Iterator[psycopg.Connection[Any]]:
    """Видати з'єднання з пулу crm_db (dict_row, lock/statement timeout)."""
    pool = get_crm_pool()
    with pool.connection(timeout=timeout) as conn:
        yield conn


def check_crm_db_connection() -> bool:
    """Перевірити доступність PostgreSQL crm_db через SELECT 1."""
    with get_crm_connection(timeout=3.0) as conn, conn.cursor() as cur:
        cur.execute("SELECT 1 AS ok")
        row = cur.fetchone()
    return bool(row and row.get("ok") == 1)


def money_float(val: Decimal | int | float) -> float:
    """Округлити Decimal до 2 знаків (ROUND_HALF_UP) для JSON-відповіді."""
    return float(Decimal(str(val)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def require_row(
    row: dict[str, Any] | None,
    context: str = "crm_db",
) -> dict[str, Any]:
    """Гарантувати непорожній рядок SQL (RETURNING/COUNT) для типобезпеки mypy."""
    if row is None:
        raise RuntimeError(f"Очікувався рядок результату SQL ({context})")
    return row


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
            with get_crm_connection(timeout=2.0) as conn, conn.cursor() as cur:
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
