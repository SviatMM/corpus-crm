"""Бізнес-логіка CORPUS CRM: 360° LTV/VIP, Outbox-події, Back-in-Stock і тікети."""

import json
import logging
import time
import urllib.error
import urllib.request
import uuid
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

import psycopg

from config import crm_settings
from crypto import (
    generate_session_token,
    hash_session_token,
    sign_timestamped_payload,
    verify_password,
    verify_password_dummy,
)
from db import escape_ilike, get_crm_connection, money_float, require_row
from logging_setup import get_request_id
from schemas import (
    BackfillSyncRequest,
    CustomerNoteCreateRequest,
    CustomerUpdateRequest,
    InternalBackInStockRequest,
    InternalTicketCreateRequest,
    InternalTicketReplyRequest,
    OrdersBackfillSyncRequest,
    SupplyBackfillSyncRequest,
    TicketUpdateRequest,
)

logger = logging.getLogger("corpus_crm.service")
_TWO_DP = Decimal("0.01")
_WRITE_ROLES = frozenset({"admin", "sales_lead", "manager", "support"})
_ORDER_STATE_NAMESPACE = uuid.UUID("7c8b2e5a-4f10-4b88-9b71-2a3d4e5f6a7b")
_ORDER_STATE_SOURCE = "corpus_crm_order_state"
_MAX_FAILED_LOGIN_ATTEMPTS = 5
_FAST_WEBHOOK_TIMEOUT_SECONDS = 3.0
_VIP_CONCIERGE_DEAL_THRESHOLD = Decimal("15000.00")
_SUPPLY_PROJECTION_EVENTS = frozenset(
    {
        "supply.created",
        "supply.status_updated",
        "supply.received",
        "stock.transfer_created",
        "stock.transfer_updated",
        "stock.transferred",
    }
)


def _upsert_supply_shipment_in_tx(
    cur,
    *,
    shipment_kind: str,
    external_id: int,
    reference_code: str,
    status: str,
    origin_name: str,
    origin_country: str = "",
    destination_name: str,
    destination_city: str = "",
    total_units: int = 0,
    total_cost_usd: Decimal = Decimal("0.00"),
    currency: str = "USD",
    notes: str = "",
    created_by_name: str = "",
    items_summary: list[dict] | None = None,
    ordered_at: datetime | None = None,
    expected_arrival_at: datetime | None = None,
    received_at: datetime | None = None,
) -> None:
    """Ідемпотентно оновити Read-Only проєкцію crm_supply_shipments у транзакції."""
    cur.execute(
        """
        INSERT INTO crm_supply_shipments (
            shipment_kind, external_id, reference_code, status,
            origin_name, origin_country, destination_name, destination_city,
            total_units, total_cost_usd, currency, notes, created_by_name,
            items_summary, ordered_at, expected_arrival_at, received_at, updated_at
        )
        VALUES (
            %s, %s, %s, %s,
            %s, %s, %s, %s,
            %s, %s, %s, %s, %s,
            %s::jsonb, COALESCE(%s, now()), %s, %s, now()
        )
        ON CONFLICT (shipment_kind, external_id) DO UPDATE SET
            reference_code = EXCLUDED.reference_code,
            status = EXCLUDED.status,
            origin_name = EXCLUDED.origin_name,
            origin_country = EXCLUDED.origin_country,
            destination_name = EXCLUDED.destination_name,
            destination_city = EXCLUDED.destination_city,
            total_units = EXCLUDED.total_units,
            total_cost_usd = EXCLUDED.total_cost_usd,
            currency = EXCLUDED.currency,
            notes = EXCLUDED.notes,
            created_by_name = CASE
                WHEN EXCLUDED.created_by_name <> '' THEN EXCLUDED.created_by_name
                ELSE crm_supply_shipments.created_by_name
            END,
            items_summary = CASE
                WHEN jsonb_array_length(EXCLUDED.items_summary) > 0
                    THEN EXCLUDED.items_summary
                ELSE crm_supply_shipments.items_summary
            END,
            expected_arrival_at = COALESCE(
                EXCLUDED.expected_arrival_at,
                crm_supply_shipments.expected_arrival_at
            ),
            received_at = COALESCE(
                EXCLUDED.received_at,
                crm_supply_shipments.received_at
            ),
            updated_at = now()
        """,
        (
            shipment_kind,
            external_id,
            reference_code,
            status,
            origin_name,
            origin_country,
            destination_name,
            destination_city,
            max(0, int(total_units)),
            total_cost_usd.quantize(_TWO_DP, rounding=ROUND_HALF_UP),
            currency if currency in ("USD", "EUR", "UAH") else "USD",
            notes[:500],
            created_by_name[:200],
            json.dumps(items_summary or [], ensure_ascii=False),
            ordered_at,
            expected_arrival_at,
            received_at,
        ),
    )


_ORDER_PROJECTION_EVENTS = frozenset(
    {
        "order.created",
        "order.pos_created",
        "order.status_updated",
        "order.cancelled",
        "order.refunded",
        "order.expired",
        "payment.succeeded",
        "payment.failed",
    }
)
_VALID_ORDER_CHANNELS = frozenset(
    {"web", "pos", "phone", "storefront", "showroom", "b2b", "other"}
)
_VALID_PAYMENT_STATUSES = frozenset(
    {"pending", "paid", "failed", "refunded", "cancelled", "expired"}
)


class CrmError(Exception):
    """Доменний виняток CORPUS CRM із HTTP-статусом для API-шару."""

    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.message = message
        self.status_code = status_code


def _ensure_utc(value: datetime | None) -> datetime | None:
    """Нормалізувати naive/aware datetime до timezone-aware UTC."""
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _build_operator_permissions(row: dict) -> dict[str, bool]:
    """Зібрати повну матрицю прав оператора з 3NF crm_roles і коду ролі."""
    is_admin = bool(row["is_admin"]) or row["role"] == "admin"
    can_manage_deals = is_admin or bool(row["can_manage_deals"])
    can_write_ops = is_admin or can_manage_deals or row["role"] in _WRITE_ROLES
    return {
        "can_manage_pipelines": is_admin or bool(row["can_manage_pipelines"]),
        "can_manage_deals": can_manage_deals,
        "can_escalate_tasks": is_admin or bool(row["can_escalate_tasks"]),
        "can_export_pii": is_admin or bool(row["can_export_pii"]),
        "can_manage_tickets": can_write_ops,
        "can_manage_tasks": can_write_ops,
        "is_admin": is_admin,
    }


def assert_operator_permission(operator: dict, *permission_keys: str) -> None:
    """Перевірити, що оператор має хоча б одне з потрібних 3NF-прав (або admin)."""
    perms = operator.get("permissions") or {}
    if perms.get("is_admin") or operator.get("role") == "admin":
        return
    if any(perms.get(key) for key in permission_keys):
        return
    required = " або ".join(permission_keys)
    raise CrmError(
        f"Недостатньо прав ролі «{operator.get('role', 'unknown')}» "
        f"(потрібне право {required})",
        403,
    )


def _claim_order_state_in_tx(cur, order_id: object, state_key: str) -> bool:
    """Атомарно зафіксувати стан замовлення у processed_events без дублювання."""
    if order_id is None:
        return True
    norm_id = str(order_id).strip()
    if not norm_id:
        return True
    marker_id = str(uuid.uuid5(_ORDER_STATE_NAMESPACE, f"order:{norm_id}:{state_key}"))
    cur.execute(
        """
        INSERT INTO processed_events (event_id, event_type, source_service)
        VALUES (%s::uuid, %s, %s)
        ON CONFLICT (event_id) DO NOTHING
        RETURNING event_id
        """,
        (marker_id, f"order.state.{state_key}", _ORDER_STATE_SOURCE),
    )
    return cur.fetchone() is not None


def compute_customer_metrics(
    lifetime_value: Decimal,
    paid_orders_count: int,
    *,
    current_tier: str = "standard",
    vip_ltv_threshold: Decimal | None = None,
    vip_orders_threshold: int | None = None,
) -> tuple[Decimal, str, str, bool]:
    """Порахувати AOV, сегмент і статус VIP строго в Decimal (чиста функція)."""
    # 1. Нормалізуємо LTV і пороги лояльності в Decimal
    ltv = Decimal(str(lifetime_value)).quantize(_TWO_DP, rounding=ROUND_HALF_UP)
    if ltv < Decimal("0.00"):
        ltv = Decimal("0.00")
    ltv_limit = (
        crm_settings.vip_ltv_threshold
        if vip_ltv_threshold is None
        else Decimal(str(vip_ltv_threshold)).quantize(_TWO_DP, rounding=ROUND_HALF_UP)
    )
    orders_limit = (
        crm_settings.vip_orders_threshold
        if vip_orders_threshold is None
        else vip_orders_threshold
    )

    # 2. Обчислюємо середній чек AOV для оплачених замовлень
    if paid_orders_count > 0:
        aov = (ltv / Decimal(paid_orders_count)).quantize(
            _TWO_DP, rounding=ROUND_HALF_UP
        )
    else:
        aov = Decimal("0.00")

    # 3. Визначаємо чи заслуговує клієнт на VIP-рівень і його сегмент
    qualifies_vip = (
        current_tier == "vip" or ltv >= ltv_limit or paid_orders_count >= orders_limit
    )
    new_tier = "vip" if qualifies_vip else "standard"
    just_promoted = current_tier != "vip" and new_tier == "vip"

    if new_tier == "vip":
        segment = "vip"
    elif paid_orders_count >= 1:
        segment = "active"
    else:
        segment = "new"

    return aov, new_tier, segment, just_promoted


def deliver_outbox_webhook(
    target_url: str,
    payload: dict,
    *,
    timeout: float = _FAST_WEBHOOK_TIMEOUT_SECONDS,
) -> tuple[bool, str | None]:
    """Надіслати підписаний Timestamp-HMAC вебхук із crm_outbox_events без проксі."""
    # 1. Валідуємо схему URL (дозволяємо лише http/https) та підписуємо тіло HMAC
    if not target_url.startswith(("http://", "https://")):
        return False, "Недопустима схема URL вебхуку (дозволено лише http/https)"

    raw_body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    timestamp = str(int(time.time()))
    signature = sign_timestamped_payload(
        raw_body, timestamp, crm_settings.webhook_secret
    )

    # 2. Виконуємо HTTP POST без системного проксі з явним таймаутом та X-Request-ID
    headers = {
        "Content-Type": "application/json",
        "X-Corpus-Crm-Timestamp": timestamp,
        "X-Corpus-Crm-Signature": signature,
    }
    request_id = get_request_id()
    if request_id and request_id != "-":
        headers["X-Request-ID"] = request_id

    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    req = urllib.request.Request(
        target_url,
        data=raw_body,
        method="POST",
        headers=headers,
    )
    try:
        with opener.open(req, timeout=timeout) as resp:
            if 200 <= resp.status < 300:
                return True, None
            return False, f"HTTP {resp.status}"
    except urllib.error.HTTPError as exc:
        return False, f"HTTP {exc.code}: {exc.reason}"[:900]
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        err_text = (str(exc).strip() or type(exc).__name__)[:900]
        return False, err_text


def _enqueue_vip_outbox_in_tx(
    cur,
    *,
    customer_id: int,
    external_user_id: int,
    email: str,
    lifetime_value: Decimal,
    paid_orders_count: int,
) -> dict:
    """Зберегти подію customer.vip_upgraded у crm_outbox_events в тій самій TX."""
    # 1. Генеруємо стабільний UUID події та формуємо підписаний конверт для Store
    event_id = str(uuid.uuid4())
    target_url = crm_settings.store_webhook_url
    payload = {
        "event_id": event_id,
        "event_type": "customer.vip_upgraded",
        "external_user_id": external_user_id,
        "email": email,
        "tier": "vip",
        "lifetime_value": str(lifetime_value.quantize(_TWO_DP, rounding=ROUND_HALF_UP)),
        "paid_orders_count": paid_orders_count,
    }

    # 2. Атомарно записуємо pending-подію у crm_outbox_events перед COMMIT
    cur.execute(
        """
        INSERT INTO crm_outbox_events (
            id, aggregate_type, aggregate_id, event_type,
            target_url, payload_json, status, attempts
        )
        VALUES (
            %s::uuid, 'customer', %s, 'customer.vip_upgraded',
            %s, %s::jsonb, 'pending', 0
        )
        """,
        (
            event_id,
            customer_id,
            target_url,
            json.dumps(payload, ensure_ascii=False),
        ),
    )
    return {
        "outbox_id": event_id,
        "target_url": target_url,
        "payload": payload,
    }


def _attempt_fast_outbox_dispatch(
    outbox_item: dict,
    *,
    timeout: float = _FAST_WEBHOOK_TIMEOUT_SECONDS,
) -> bool:
    """Спробувати доставити outbox-вебхук одразу після COMMIT і оновити його статус."""
    # 1. Надсилаємо HTTP POST поза будь-якою БД-транзакцією
    ok, err_msg = deliver_outbox_webhook(
        outbox_item["target_url"],
        outbox_item["payload"],
        timeout=timeout,
    )
    outbox_id = outbox_item["outbox_id"]

    # 2. Короткою TX фіксуємо published або плануємо ретрай для outbox_worker
    with get_crm_connection() as conn, conn.transaction(), conn.cursor() as cur:
        if ok:
            cur.execute(
                """
                UPDATE crm_outbox_events
                SET status = 'published',
                    published_at = NOW(),
                    last_error = NULL,
                    next_retry_at = NULL
                WHERE id = %s::uuid
                  AND status = 'pending'
                """,
                (outbox_id,),
            )
        else:
            safe_err = (err_msg or "Помилка доставки вебхуку")[:900]
            cur.execute(
                """
                UPDATE crm_outbox_events
                SET attempts = LEAST(20, attempts + 1),
                    last_error = %s,
                    next_retry_at = NOW() + make_interval(
                        secs => LEAST(300, 5 * POWER(2, LEAST(attempts, 6))::int)
                    )
                WHERE id = %s::uuid
                  AND status = 'pending'
                """,
                (safe_err, outbox_id),
            )

    if not ok:
        logger.warning(
            "Швидка доставка VIP-вебхуку %s не вдалася "
            "(залишено в crm_outbox_events для ретраю): %s",
            outbox_id,
            err_msg,
        )
    return ok


def _format_customer_row(
    row: dict,
    *,
    tag_details: list[dict] | None = None,
) -> dict:
    """Відформатувати рядок crm_customers у чистий JSON-словник із 3NF-тегами."""
    if tag_details:
        tags_list = [t["slug"] for t in tag_details]
    else:
        tags_list = list(row["tags"] or [])
    return {
        "id": row["id"],
        "external_user_id": row["external_user_id"],
        "company_id": row.get("company_id"),
        "company_name": row.get("company_name"),
        "owner_operator_id": row.get("owner_operator_id"),
        "email": row["email"],
        "full_name": row["full_name"],
        "phone": row["phone"],
        "city": row.get("city") or "",
        "lifecycle_stage": row.get("lifecycle_stage") or "lead",
        "lead_source": row.get("lead_source") or "storefront",
        "preferred_channel": row.get("preferred_channel") or "email",
        "tier": row["tier"],
        "segment": row["segment"],
        "orders_count": int(row["orders_count"]),
        "paid_orders_count": int(row["paid_orders_count"]),
        "lifetime_value": money_float(row["lifetime_value"]),
        "avg_order_value": money_float(row["avg_order_value"]),
        "tags": tags_list,
        "tag_details": tag_details or [],
        "last_order_at": (
            row["last_order_at"].isoformat() if row["last_order_at"] else None
        ),
        "vip_promoted_at": (
            row["vip_promoted_at"].isoformat() if row["vip_promoted_at"] else None
        ),
        "updated_at": row["updated_at"].isoformat(),
    }


def _link_or_update_customer_in_tx(
    cur,
    *,
    external_user_id: int,
    clean_email: str,
    clean_name: str,
    phone: str | None,
    clean_tier: str,
) -> dict | None:
    """Знайти існуючого клієнта або холодного ліда FOR UPDATE та оновити/прив'язати."""
    # 1. Шукаємо клієнта за external_user_id під блокуванням FOR UPDATE
    cur.execute(
        """
        SELECT id, external_user_id, email, full_name, phone, tier, segment,
               orders_count, paid_orders_count, lifetime_value, avg_order_value,
               tags, last_order_at, vip_promoted_at, updated_at
        FROM crm_customers
        WHERE external_user_id = %s
        FOR UPDATE
        """,
        (external_user_id,),
    )
    existing = cur.fetchone()
    if existing is not None:
        target_email = existing["email"]
        if existing["email"].strip().lower() != clean_email:
            cur.execute(
                """
                SELECT id
                FROM crm_customers
                WHERE LOWER(email) = LOWER(%s) AND id <> %s
                """,
                (clean_email, existing["id"]),
            )
            if cur.fetchone() is None:
                target_email = clean_email
            else:
                logger.warning(
                    "Пропущено зміну email для customer_id=%s через колізію",
                    existing["id"],
                )
        cur.execute(
            """
            UPDATE crm_customers
            SET email = %s,
                full_name = COALESCE(NULLIF(btrim(%s), ''), full_name),
                phone = COALESCE(%s, phone),
                updated_at = now()
            WHERE id = %s
            RETURNING id, external_user_id, email, full_name, phone, tier, segment,
                      orders_count, paid_orders_count, lifetime_value, avg_order_value,
                      tags, last_order_at, vip_promoted_at, updated_at
            """,
            (target_email, clean_name, phone, existing["id"]),
        )
        return cur.fetchone()

    # 2. Шукаємо існуючий запис за LOWER(email) для атомарного мерджу холодного ліда
    cur.execute(
        """
        SELECT id, external_user_id, email, full_name, phone, tier, segment,
               orders_count, paid_orders_count, lifetime_value, avg_order_value,
               tags, last_order_at, vip_promoted_at, updated_at
        FROM crm_customers
        WHERE LOWER(email) = LOWER(%s)
        FOR UPDATE
        """,
        (clean_email,),
    )
    by_email = cur.fetchone()
    if by_email is not None:
        if by_email["external_user_id"] is not None:
            raise CrmError(
                "Email вже прив'язаний до іншого клієнта CORPUS CRM",
                409,
            )
        cur.execute(
            """
            UPDATE crm_customers
            SET external_user_id = %s,
                email = %s,
                full_name = COALESCE(NULLIF(btrim(%s), ''), full_name),
                phone = COALESCE(%s, phone),
                tier = CASE WHEN tier = 'vip' THEN 'vip' ELSE %s END,
                updated_at = now()
            WHERE id = %s
            RETURNING id, external_user_id, email, full_name, phone, tier, segment,
                      orders_count, paid_orders_count, lifetime_value, avg_order_value,
                      tags, last_order_at, vip_promoted_at, updated_at
            """,
            (
                external_user_id,
                clean_email,
                clean_name,
                phone,
                clean_tier,
                by_email["id"],
            ),
        )
        return cur.fetchone()

    return None


def _upsert_customer_in_tx(
    cur,
    *,
    external_user_id: int,
    email: str,
    full_name: str,
    phone: str | None = None,
    tier: str = "standard",
) -> dict:
    """Знайти, прив'язати холодного ліда або створити клієнта без UniqueViolation."""
    clean_email = email.strip().lower()
    clean_name = full_name.strip() or clean_email
    clean_tier = "vip" if tier == "vip" else "standard"

    # 1. Пробуємо оновити існуючого клієнта або атомарно прив'язати холодного ліда
    matched = _link_or_update_customer_in_tx(
        cur,
        external_user_id=external_user_id,
        clean_email=clean_email,
        clean_name=clean_name,
        phone=phone,
        clean_tier=clean_tier,
    )
    if matched is not None:
        return matched

    # 2. Вставляємо нового клієнта в savepoint із безпечним ретраєм при гонці запису
    try:
        with cur.connection.transaction():
            cur.execute(
                """
                INSERT INTO crm_customers (
                    external_user_id, email, full_name, phone, tier
                )
                VALUES (%s, %s, %s, %s, %s)
                RETURNING id, external_user_id, email, full_name, phone, tier, segment,
                          orders_count, paid_orders_count, lifetime_value,
                          avg_order_value, tags, last_order_at, vip_promoted_at,
                          updated_at
                """,
                (external_user_id, clean_email, clean_name, phone, clean_tier),
            )
            return cur.fetchone()
    except psycopg.errors.UniqueViolation as exc:
        matched = _link_or_update_customer_in_tx(
            cur,
            external_user_id=external_user_id,
            clean_email=clean_email,
            clean_name=clean_name,
            phone=phone,
            clean_tier=clean_tier,
        )
        if matched is not None:
            return matched
        raise CrmError(
            "Конфлікт унікальності клієнта під час синхронізації",
            409,
        ) from exc


def _normalize_order_channel(raw: object) -> str:
    """Привести канал оформлення замовлення до допустимого значення chk_crm_orders."""
    clean = str(raw or "").strip().lower()
    if clean == "store":
        return "storefront"
    if clean in _VALID_ORDER_CHANNELS:
        return clean
    return "web"


def _normalize_payment_status(raw: object, *, fallback: str = "pending") -> str:
    """Нормалізувати статус оплати замовлення для Read-Only проєкції crm_orders."""
    clean = str(raw or "").strip().lower()
    mapping = {
        "succeeded": "paid",
        "completed": "paid",
        "authorized": "pending",
        "unpaid": "pending",
        "declined": "failed",
        "error": "failed",
    }
    normalized = mapping.get(clean, clean)
    if normalized in _VALID_PAYMENT_STATUSES:
        return normalized
    return fallback


def _parse_positive_int(raw: object) -> int | None:
    """Безпечно розпарсити додатний цілий ID (наприклад external_order_id)."""
    if raw is None or isinstance(raw, bool):
        return None
    try:
        parsed = int(str(raw).strip())
    except ValueError:
        return None
    return parsed if parsed > 0 else None


def _parse_optional_timestamp(raw: object) -> datetime | None:
    """Безпечно розпарсити ISO-дату або datetime до timezone-aware UTC."""
    if raw is None:
        return None
    if isinstance(raw, datetime):
        return _ensure_utc(raw)
    text = str(raw).strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return _ensure_utc(parsed)


def _format_crm_order_row(row: dict) -> dict:
    """Відформатувати рядок Read-Only проєкції crm_orders у JSON-словник."""
    raw_items = row.get("items_summary")
    items = list(raw_items) if isinstance(raw_items, list) else []
    return {
        "id": int(row["id"]),
        "external_order_id": int(row["external_order_id"]),
        "customer_id": row.get("customer_id"),
        "customer_name": row.get("customer_name"),
        "customer_email": str(row.get("customer_email") or ""),
        "customer_tier": row.get("customer_tier"),
        "status": str(row["status"]),
        "payment_status": str(row["payment_status"]),
        "channel": str(row["channel"]),
        "total": money_float(row["total"]),
        "tracking_number": row.get("tracking_number"),
        "items_summary": items,
        "ordered_at": row["ordered_at"].isoformat(),
        "updated_at": row["updated_at"].isoformat(),
    }


def _upsert_crm_order_in_tx(
    cur,
    *,
    external_order_id: int,
    customer_id: int | None,
    customer_email: str,
    status: str,
    payment_status: str,
    channel: str,
    total: Decimal,
    tracking_number: str | None = None,
    items_summary: list[dict] | None = None,
    ordered_at: datetime | None = None,
    force_payment_status: bool = False,
    preserve_existing_ordered_at: bool = True,
) -> None:
    """Ідемпотентно оновити або створити Read-Only запис замовлення у crm_orders."""
    # 1. Нормалізуємо вхідні поля до суворих обмежень chk_crm_orders_*
    clean_email = customer_email.strip().lower()[:254]
    clean_status = (status.strip().lower() or "pending")[:40]
    clean_payment = _normalize_payment_status(payment_status)
    clean_channel = _normalize_order_channel(channel)
    clean_total = max(
        Decimal("0.00"),
        Decimal(str(total)).quantize(_TWO_DP, rounding=ROUND_HALF_UP),
    )
    clean_tracking = (
        tracking_number.strip()[:120]
        if isinstance(tracking_number, str) and tracking_number.strip()
        else None
    )
    clean_items = list(items_summary) if isinstance(items_summary, list) else []
    eff_ordered_at = _ensure_utc(ordered_at) or datetime.now(UTC)

    # 2. Виконуємо ідемпотентний UPSERT за унікальним external_order_id
    cur.execute(
        """
        INSERT INTO crm_orders (
            external_order_id, customer_id, customer_email, status,
            payment_status, channel, total, tracking_number,
            items_summary, ordered_at, updated_at
        )
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s, now())
        ON CONFLICT (external_order_id) DO UPDATE
        SET customer_id = COALESCE(EXCLUDED.customer_id, crm_orders.customer_id),
            customer_email = CASE
                WHEN EXCLUDED.customer_email <> '' THEN EXCLUDED.customer_email
                ELSE crm_orders.customer_email
            END,
            status = EXCLUDED.status,
            payment_status = CASE
                WHEN %s THEN EXCLUDED.payment_status
                WHEN EXCLUDED.payment_status <> 'pending'
                     OR crm_orders.payment_status = 'pending'
                    THEN EXCLUDED.payment_status
                ELSE crm_orders.payment_status
            END,
            channel = COALESCE(NULLIF(EXCLUDED.channel, ''), crm_orders.channel),
            total = CASE
                WHEN EXCLUDED.total > 0 OR crm_orders.total = 0 THEN EXCLUDED.total
                ELSE crm_orders.total
            END,
            tracking_number = COALESCE(
                EXCLUDED.tracking_number, crm_orders.tracking_number
            ),
            items_summary = CASE
                WHEN jsonb_array_length(EXCLUDED.items_summary) > 0
                    THEN EXCLUDED.items_summary
                ELSE crm_orders.items_summary
            END,
            ordered_at = CASE
                WHEN %s THEN LEAST(crm_orders.ordered_at, EXCLUDED.ordered_at)
                ELSE EXCLUDED.ordered_at
            END,
            updated_at = now()
        """,
        (
            external_order_id,
            customer_id,
            clean_email,
            clean_status,
            clean_payment,
            clean_channel,
            clean_total,
            clean_tracking,
            json.dumps(clean_items, ensure_ascii=False),
            eff_ordered_at,
            force_payment_status,
            preserve_existing_ordered_at,
        ),
    )


def _ensure_auto_vip_concierge_deal_in_tx(
    cur,
    *,
    external_order_id: int,
    customer_id: int,
    customer_name: str,
    order_total: Decimal,
) -> int | None:
    """Ідемпотентно створити угоду VIP Concierge для замовлення >= 15 000 UAH."""
    # 1. Перевіряємо поріг високого чеку strictly у Decimal
    norm_total = Decimal(str(order_total)).quantize(_TWO_DP, rounding=ROUND_HALF_UP)
    if norm_total < _VIP_CONCIERGE_DEAL_THRESHOLD or external_order_id <= 0:
        return None

    # 2. Знаходимо воронку vip_styling (або дефолтну) та її перший відкритий етап
    cur.execute(
        """
        SELECT id, name
        FROM crm_pipelines
        WHERE is_active = TRUE
        ORDER BY CASE
                     WHEN code = 'vip_styling' THEN 0
                     WHEN is_default THEN 1
                     ELSE 2
                 END,
                 id ASC
        LIMIT 1
        """
    )
    pipe = cur.fetchone()
    if pipe is None:
        return None

    cur.execute(
        """
        SELECT id, name
        FROM crm_pipeline_stages
        WHERE pipeline_id = %s AND stage_type = 'open'
        ORDER BY sort_order ASC
        LIMIT 1
        """,
        (pipe["id"],),
    )
    stage = cur.fetchone()
    if stage is None:
        return None

    cur.execute(
        """
        SELECT id
        FROM crm_operators
        WHERE is_active = TRUE
        ORDER BY CASE role WHEN 'sales_lead' THEN 0 WHEN 'admin' THEN 1 ELSE 2 END,
                 id ASC
        LIMIT 1
        """
    )
    owner_row = cur.fetchone()
    owner_id = int(owner_row["id"]) if owner_row is not None else None

    # 3. Атомарно створюємо угоду під частковим UNIQUE idx_crm_deals_external_order
    priority = "urgent" if norm_total >= Decimal("25000.00") else "high"
    clean_name = (customer_name or "VIP Клієнт").strip()
    deal_title = f"VIP Concierge · Замовлення #{external_order_id} ({clean_name})"[:200]
    cur.execute(
        """
        INSERT INTO crm_deals (
            pipeline_id, stage_id, customer_id, owner_operator_id,
            external_order_id, title, currency, amount, priority, status
        )
        VALUES (%s, %s, %s, %s, %s, %s, 'UAH', %s, %s, 'open')
        ON CONFLICT (external_order_id) WHERE external_order_id IS NOT NULL
        DO NOTHING
        RETURNING id
        """,
        (
            pipe["id"],
            stage["id"],
            customer_id,
            owner_id,
            external_order_id,
            deal_title,
            norm_total,
            priority,
        ),
    )
    created = cur.fetchone()
    if created is None:
        return None

    deal_id = int(created["id"])
    # 4. Фіксуємо початкову історію етапу й подію в 360° Timeline клієнта
    cur.execute(
        """
        INSERT INTO crm_deal_stage_history (
            deal_id, from_stage_id, to_stage_id, changed_by_operator_id, note
        )
        VALUES (%s, NULL, %s, NULL, %s)
        """,
        (
            deal_id,
            stage["id"],
            f"Авто-створено VIP Concierge для замовлення #{external_order_id}",
        ),
    )
    cur.execute(
        """
        INSERT INTO crm_activities (
            customer_id, deal_id, operator_id, activity_type,
            direction, subject, details
        )
        VALUES (%s, %s, %s, 'order_event', 'inbound', %s, %s)
        """,
        (
            customer_id,
            deal_id,
            owner_id,
            f"Авто-VIP угода за замовленням #{external_order_id}"[:200],
            (
                f"Воронка «{pipe['name']}» · Етап «{stage['name']}» · "
                f"Сума {norm_total} UAH"
            ),
        ),
    )
    return deal_id


def _derive_order_projection_states(
    event_type: str,
    order_meta: dict,
    payload: dict,
) -> tuple[str, str, bool]:
    """Визначити (status, payment_status, force_payment) з події Outbox Relay."""
    raw_status = (
        str(payload.get("status") or order_meta.get("status") or "").strip().lower()
    )
    if event_type == "order.created":
        status = raw_status or "pending"
        pay_status = "paid" if status == "paid" else "pending"
        return status, pay_status, False
    if event_type == "order.pos_created":
        status = raw_status or "paid"
        pay_status = (
            "paid"
            if status in ("paid", "packing", "shipped", "delivered")
            else "pending"
        )
        return status, pay_status, pay_status == "paid"
    if event_type == "payment.succeeded":
        status = raw_status or "paid"
        return status, "paid", True
    if event_type == "payment.failed":
        status = raw_status or "pending"
        return status, "failed", True
    if event_type == "order.cancelled":
        return "cancelled", "cancelled", True
    if event_type == "order.refunded":
        return "refunded", "refunded", True
    if event_type == "order.expired":
        return "expired", "expired", True
    if event_type == "order.status_updated":
        status = raw_status or "pending"
        if payload.get("mark_paid") is True or status == "paid":
            return status, "paid", True
        if status in ("refunded", "cancelled", "expired"):
            return status, status, True
        return (
            status,
            _normalize_payment_status(order_meta.get("payment_status")),
            False,
        )
    return raw_status or "pending", "pending", False


def _log_communication_in_tx(
    cur,
    *,
    customer_id: int,
    channel: str,
    template_key: str,
    subject: str,
    body: str,
    source_event_id: str | None = None,
) -> dict:
    """Записати повідомлення в журнал комунікацій crm_communications."""
    cur.execute(
        """
        INSERT INTO crm_communications (
            customer_id, channel, template_key, subject, body,
            status, source_event_id
        )
        VALUES (%s, %s, %s, %s, %s, 'sent', %s)
        RETURNING id, customer_id, channel, template_key, subject, body,
                  status, source_event_id, created_at
        """,
        (customer_id, channel, template_key, subject, body, source_event_id),
    )
    row = cur.fetchone()
    return {
        "id": row["id"],
        "customer_id": row["customer_id"],
        "channel": row["channel"],
        "template_key": row["template_key"],
        "subject": row["subject"],
        "body": row["body"],
        "status": row["status"],
        "source_event_id": row["source_event_id"],
        "created_at": row["created_at"].isoformat(),
    }


def login_operator(
    email: str,
    password: str,
    ip_address: str | None = None,
    user_agent: str | None = None,
) -> dict:
    """Автентифікувати CRM-оператора з lockout, dummy PBKDF2 та аудитом сесії."""
    # 1. Шукаємо оператора без тривалого локу БД (щоб PBKDF2 не тримав транзакцію)
    normalized_email = email.strip().lower()
    with get_crm_connection() as conn, conn.cursor() as cur:
        cur.execute(
            """
            SELECT o.id, o.email, o.password_hash, o.full_name, o.role,
                   o.team_id, o.manager_operator_id, o.is_active,
                   o.failed_login_attempts, o.locked_until,
                   (o.locked_until IS NOT NULL AND o.locked_until > NOW()) AS is_locked,
                   r.can_manage_pipelines, r.can_manage_deals,
                   r.can_escalate_tasks, r.can_export_pii, r.is_admin
            FROM crm_operators o
            JOIN crm_roles r ON r.code = o.role
            WHERE LOWER(o.email) = LOWER(%s)
            """,
            (normalized_email,),
        )
        op = cur.fetchone()

    # 2. Для невідомого/неактивного email виконуємо повний dummy PBKDF2 (anti-oracle)
    if op is None or not op["is_active"]:
        verify_password_dummy(password)
        raise CrmError("Невірний email або пароль оператора CRM", 401)

    # 3. Блокуємо вхід із 429, якщо акаунт перебуває під активним lockout
    if bool(op["is_locked"]):
        raise CrmError(
            "Акаунт оператора тимчасово заблоковано через перевищення "
            "спроб входу. Спробуйте через 15 хвилин.",
            429,
        )

    # 4. Перевіряємо PBKDF2-хеш пароля у constant-time поза межами транзакції БД
    if not verify_password(password, op["password_hash"]):
        with get_crm_connection() as conn, conn.transaction(), conn.cursor() as cur:
            cur.execute(
                """
                UPDATE crm_operators
                SET failed_login_attempts = CASE
                        WHEN locked_until IS NOT NULL AND locked_until <= NOW() THEN 1
                        ELSE failed_login_attempts + 1
                    END,
                    locked_until = CASE
                        WHEN (
                            CASE
                                WHEN locked_until IS NOT NULL AND locked_until <= NOW()
                                    THEN 1
                                ELSE failed_login_attempts + 1
                            END
                        ) >= %s THEN NOW() + INTERVAL '15 minutes'
                        ELSE NULL
                    END
                WHERE id = %s
                """,
                (_MAX_FAILED_LOGIN_ATTEMPTS, op["id"]),
            )
        raise CrmError("Невірний email або пароль оператора CRM", 401)

    # 5. Короткою TX перевіряємо lockout-гонку, скидаємо лічильник і пишемо сесію
    clean_ip = (ip_address.strip()[:64] or None) if ip_address else None
    clean_ua = (user_agent.strip()[:300] or None) if user_agent else None
    raw_token, token_hash = generate_session_token()
    expires_at = datetime.now(UTC) + timedelta(
        seconds=crm_settings.operator_session_ttl_seconds
    )

    with get_crm_connection() as conn, conn.transaction(), conn.cursor() as cur:
        cur.execute(
            """
            SELECT is_active,
                   (locked_until IS NOT NULL AND locked_until > NOW()) AS is_locked
            FROM crm_operators
            WHERE id = %s
            FOR UPDATE
            """,
            (op["id"],),
        )
        fresh_state = cur.fetchone()
        if fresh_state is None or not fresh_state["is_active"]:
            raise CrmError("Невірний email або пароль оператора CRM", 401)
        if bool(fresh_state["is_locked"]):
            raise CrmError(
                "Акаунт оператора тимчасово заблоковано через перевищення "
                "спроб входу. Спробуйте через 15 хвилин.",
                429,
            )

        cur.execute(
            """
            INSERT INTO crm_sessions (
                operator_id, token_hash, ip_address, user_agent, expires_at
            )
            VALUES (%s, %s, %s, %s, %s)
            """,
            (op["id"], token_hash, clean_ip, clean_ua, expires_at),
        )
        cur.execute(
            """
            UPDATE crm_operators
            SET last_login_at = now(),
                failed_login_attempts = 0,
                locked_until = NULL
            WHERE id = %s
            """,
            (op["id"],),
        )

    return {
        "access_token": raw_token,
        "token_type": "bearer",
        "expires_at": expires_at.isoformat(),
        "operator": {
            "id": op["id"],
            "email": op["email"],
            "full_name": op["full_name"],
            "role": op["role"],
            "team_id": op["team_id"],
            "manager_operator_id": op["manager_operator_id"],
            "permissions": _build_operator_permissions(op),
        },
    }


def authenticate_operator_token(raw_token: str) -> dict:
    """Перевірити Bearer-токен оператора в crm_sessions і повернути його профіль."""
    # 1. Обчислюємо SHA-256 хеш токена й перевіряємо активність сесії та права ролі
    token_hash = hash_session_token(raw_token)
    with get_crm_connection() as conn, conn.cursor() as cur:
        cur.execute(
            """
            SELECT s.id AS session_id, s.expires_at, s.revoked_at,
                   o.id, o.email, o.full_name, o.role, o.team_id,
                   o.manager_operator_id, o.is_active,
                   r.can_manage_pipelines, r.can_manage_deals,
                   r.can_escalate_tasks, r.can_export_pii, r.is_admin
            FROM crm_sessions s
            JOIN crm_operators o ON o.id = s.operator_id
            JOIN crm_roles r ON r.code = o.role
            WHERE s.token_hash = %s
            """,
            (token_hash,),
        )
        row = cur.fetchone()
        if (
            row is None
            or row["revoked_at"] is not None
            or not row["is_active"]
            or row["expires_at"] <= datetime.now(UTC)
        ):
            raise CrmError("Сесія CRM недійсна або завершена", 401)

        return {
            "id": row["id"],
            "session_id": row["session_id"],
            "email": row["email"],
            "full_name": row["full_name"],
            "role": row["role"],
            "team_id": row["team_id"],
            "manager_operator_id": row["manager_operator_id"],
            "permissions": _build_operator_permissions(row),
        }


def logout_operator_token(raw_token: str) -> dict:
    """Відкликати поточну сесію оператора в crm_sessions."""
    token_hash = hash_session_token(raw_token)
    with get_crm_connection() as conn, conn.transaction(), conn.cursor() as cur:
        cur.execute(
            """
            UPDATE crm_sessions
            SET revoked_at = now()
            WHERE token_hash = %s AND revoked_at IS NULL
            """,
            (token_hash,),
        )
    return {"ok": True}


def ingest_outbox_event(event: dict) -> dict:
    """Ідемпотентно обробити подію з Outbox Relay: LTV, VIP, Back-in-Stock, лог."""
    # 1. Валідуємо обов'язкові поля конверту події (event_id як UUID та event_type)
    raw_event_id = str(event.get("event_id") or "").strip()
    event_type = str(event.get("event_type") or "").strip()
    if not raw_event_id or not event_type:
        raise CrmError("Подія повинна містити event_id та event_type", 400)
    try:
        parsed_event_id = str(uuid.UUID(raw_event_id))
    except ValueError as exc:
        raise CrmError("Некоректний UUID у полі event_id", 400) from exc

    payload = event.get("payload") or {}
    customer_meta = event.get("customer")
    order_meta = event.get("order") or {}
    variant_meta = event.get("variant") or {}

    vip_webhook_target: dict | None = None
    vip_deal_created = False
    back_in_stock_notified = 0
    communications_created = 0
    resolved_cust: dict | None = None
    parsed_order_id: int | None = None
    parsed_order_total = Decimal("0.00")

    with get_crm_connection() as conn, conn.transaction(), conn.cursor() as cur:
        # 2. Дедуплікуємо подію в processed_events (захист від повторної доставки)
        cur.execute(
            """
            INSERT INTO processed_events (event_id, event_type, source_service)
            VALUES (%s::uuid, %s, %s)
            ON CONFLICT (event_id) DO NOTHING
            RETURNING event_id
            """,
            (
                parsed_event_id,
                event_type,
                str(event.get("source_service") or "corpus_terrae"),
            ),
        )
        if cur.fetchone() is None:
            return {
                "ok": True,
                "duplicate": True,
                "event_id": parsed_event_id,
            }

        # 3. Оновлюємо Read-Only проєкцію поставок/погрузок crm_supply_shipments
        if event_type in _SUPPLY_PROJECTION_EVENTS:
            raw_kind = str(payload.get("shipment_kind") or "").strip()
            if not raw_kind:
                raw_kind = (
                    "purchase_order"
                    if event_type.startswith("supply.")
                    else "stock_transfer"
                )
            raw_ext_id = payload.get("external_id") or event.get("aggregate_id")
            if raw_ext_id is not None and int(raw_ext_id) > 0:
                ext_id_int = int(raw_ext_id)
                ref_prefix = "PO" if raw_kind == "purchase_order" else "TR"
                ref_code = str(
                    payload.get("reference_code") or f"{ref_prefix}-{ext_id_int:04d}"
                )
                raw_status = str(
                    payload.get("status")
                    or (
                        "received"
                        if event_type in ("supply.received", "stock.transferred")
                        else "ordered"
                    )
                )
                origin_name = str(
                    payload.get("origin_name")
                    or payload.get("supplier")
                    or payload.get("from")
                    or "Центральний склад"
                )
                destination_name = str(
                    payload.get("destination_name")
                    or payload.get("to")
                    or "WH-KYIV-HUB"
                )
                raw_cost = payload.get("total_cost_usd") or "0.00"
                try:
                    parsed_cost = Decimal(str(raw_cost))
                except (InvalidOperation, ValueError):
                    parsed_cost = Decimal("0.00")
                items_list = payload.get("items_summary")
                if not isinstance(items_list, list):
                    sku_val = payload.get("sku")
                    qty_val = int(payload.get("quantity") or 0)
                    items_list = (
                        [{"sku": str(sku_val), "quantity": qty_val}] if sku_val else []
                    )
                _upsert_supply_shipment_in_tx(
                    cur,
                    shipment_kind=raw_kind,
                    external_id=ext_id_int,
                    reference_code=ref_code,
                    status=raw_status,
                    origin_name=origin_name,
                    origin_country=str(
                        payload.get("origin_country") or payload.get("country") or ""
                    ),
                    destination_name=destination_name,
                    destination_city=str(payload.get("destination_city") or ""),
                    total_units=int(
                        payload.get("total_units") or payload.get("quantity") or 0
                    ),
                    total_cost_usd=max(Decimal("0.00"), parsed_cost),
                    currency=str(payload.get("currency") or "USD"),
                    notes=str(payload.get("notes") or ""),
                    created_by_name=str(payload.get("created_by_name") or ""),
                    items_summary=items_list,
                    ordered_at=_parse_optional_timestamp(payload.get("ordered_at")),
                    expected_arrival_at=_parse_optional_timestamp(
                        payload.get("expected_arrival_at")
                    ),
                    received_at=_parse_optional_timestamp(payload.get("received_at")),
                )

        # 3b. Обробляємо поповнення складу -> автоматичні сповіщення Back-in-Stock
        if event_type in ("supply.received", "stock.transferred"):
            target_variant_id = variant_meta.get("variant_id")
            target_sku = str(
                variant_meta.get("sku") or payload.get("sku") or ""
            ).strip()
            subs: list[dict] = []
            if target_variant_id:
                cur.execute(
                    """
                    SELECT b.id, b.customer_id, b.product_name, b.size, b.color, b.sku
                    FROM back_in_stock_subscriptions b
                    WHERE b.status = 'active' AND b.variant_id = %s
                    FOR UPDATE
                    """,
                    (int(target_variant_id),),
                )
                subs = cur.fetchall()
            elif target_sku:
                cur.execute(
                    """
                    SELECT b.id, b.customer_id, b.product_name, b.size, b.color, b.sku
                    FROM back_in_stock_subscriptions b
                    WHERE b.status = 'active' AND UPPER(b.sku) = UPPER(%s)
                    FOR UPDATE
                    """,
                    (target_sku,),
                )
                subs = cur.fetchall()

            for sub in subs:
                cur.execute(
                    """
                    UPDATE back_in_stock_subscriptions
                    SET status = 'notified', notified_at = now()
                    WHERE id = %s
                    """,
                    (sub["id"],),
                )
                _log_communication_in_tx(
                    cur,
                    customer_id=sub["customer_id"],
                    channel="email",
                    template_key="back_in_stock",
                    subject=f"Знову в наявності: {sub['product_name']} ({sub['size']})",
                    body=(
                        f"Модель «{sub['product_name']}» у розмірі {sub['size']} "
                        f"({sub['color']}, SKU {sub['sku']}) щойно надійшла на склад "
                        "CORPUS TERRAE. Встигніть оформити замовлення на вітрині."
                    ),
                    source_event_id=parsed_event_id,
                )
                back_in_stock_notified += 1
                communications_created += 1

        # 4. Обробляємо клієнтські події замовлень/оплат -> LTV, VIP і журнал листів
        if isinstance(customer_meta, dict) and customer_meta.get("external_user_id"):
            cust = _upsert_customer_in_tx(
                cur,
                external_user_id=int(customer_meta["external_user_id"]),
                email=str(customer_meta["email"]),
                full_name=str(customer_meta.get("full_name") or customer_meta["email"]),
                phone=customer_meta.get("phone"),
                tier=str(customer_meta.get("tier") or "standard"),
            )
            orders_count = int(cust["orders_count"])
            paid_orders_count = int(cust["paid_orders_count"])
            ltv = Decimal(str(cust["lifetime_value"]))
            last_order_at = cust["last_order_at"]
            order_id = order_meta.get("order_id") or payload.get("order_id")
            raw_total = order_meta.get("total")
            if raw_total is None:
                raw_total = payload.get("total")
            if raw_total is None:
                raw_total = "0.00"
            try:
                parsed_total = Decimal(str(raw_total))
            except (InvalidOperation, ValueError) as exc:
                raise CrmError("Некоректна сума замовлення у події", 400) from exc
            if not parsed_total.is_finite() or parsed_total < Decimal("0.00"):
                raise CrmError(
                    "Сума замовлення у події має бути скінченним невід'ємним числом",
                    400,
                )
            order_total = parsed_total.quantize(_TWO_DP, rounding=ROUND_HALF_UP)
            resolved_cust = cust
            parsed_order_id = _parse_positive_int(order_id)
            parsed_order_total = order_total

            if event_type in ("order.created", "order.pos_created"):
                if _claim_order_state_in_tx(cur, order_id, "created"):
                    orders_count += 1
                last_order_at = datetime.now(UTC)
                _log_communication_in_tx(
                    cur,
                    customer_id=cust["id"],
                    channel="email",
                    template_key="order_created",
                    subject=f"Замовлення №{order_id} прийнято · CORPUS TERRAE",
                    body=(
                        f"Дякуємо за замовлення №{order_id} на суму {order_total} UAH. "
                        "Статус і деталі доставки доступні у вашому кабінеті."
                    ),
                    source_event_id=parsed_event_id,
                )
                communications_created += 1

            elif event_type == "payment.succeeded":
                if _claim_order_state_in_tx(cur, order_id, "paid"):
                    paid_orders_count += 1
                    ltv = (ltv + order_total).quantize(_TWO_DP, rounding=ROUND_HALF_UP)
                last_order_at = datetime.now(UTC)
                tracking = payload.get("tracking_number") or order_meta.get(
                    "tracking_number"
                )
                tracking_note = f" Номер відправлення: {tracking}." if tracking else ""
                _log_communication_in_tx(
                    cur,
                    customer_id=cust["id"],
                    channel="email",
                    template_key="payment_succeeded",
                    subject=f"Оплату замовлення №{order_id} підтверджено",
                    body=(
                        f"Оплату на суму {order_total} UAH успішно зараховано."
                        f"{tracking_note}"
                    ),
                    source_event_id=parsed_event_id,
                )
                communications_created += 1

            elif event_type == "order.refunded":
                if _claim_order_state_in_tx(cur, order_id, "refunded"):
                    if paid_orders_count > 0:
                        paid_orders_count -= 1
                    ltv = max(
                        Decimal("0.00"),
                        (ltv - order_total).quantize(_TWO_DP, rounding=ROUND_HALF_UP),
                    )
                _log_communication_in_tx(
                    cur,
                    customer_id=cust["id"],
                    channel="email",
                    template_key="order_refunded",
                    subject=f"Повернення коштів за замовленням №{order_id}",
                    body=(
                        f"Замовлення №{order_id} скасовано, повернення на суму "
                        f"{order_total} UAH оформлено."
                    ),
                    source_event_id=parsed_event_id,
                )
                communications_created += 1

            elif event_type == "order.status_updated":
                new_status = str(
                    payload.get("status") or order_meta.get("status") or ""
                )
                if payload.get("mark_paid") is True and _claim_order_state_in_tx(
                    cur, order_id, "paid"
                ):
                    paid_orders_count += 1
                    ltv = (ltv + order_total).quantize(_TWO_DP, rounding=ROUND_HALF_UP)
                _log_communication_in_tx(
                    cur,
                    customer_id=cust["id"],
                    channel="in_app",
                    template_key="order_status_updated",
                    subject=f"Оновлення статусу замовлення №{order_id}: {new_status}",
                    body=(
                        f"Статус вашого замовлення №{order_id} змінено на "
                        f"«{new_status}»."
                    ),
                    source_event_id=parsed_event_id,
                )
                communications_created += 1

            elif event_type == "receipt.issued":
                fiscal_code = payload.get("fiscal_code") or "ПРРО"
                _log_communication_in_tx(
                    cur,
                    customer_id=cust["id"],
                    channel="email",
                    template_key="receipt_issued",
                    subject=f"Фіскальний чек ПРРО за замовленням №{order_id}",
                    body=(
                        f"Сформовано електронний фіскальний чек ({fiscal_code}) "
                        f"для замовлення №{order_id}."
                    ),
                    source_event_id=parsed_event_id,
                )
                communications_created += 1

            # 5. Перераховуємо AOV, сегмент і перевіряємо автоматичний VIP-апгрейд
            aov, new_tier, new_segment, just_promoted = compute_customer_metrics(
                ltv,
                paid_orders_count,
                current_tier=cust["tier"],
            )
            vip_promoted_at = (
                datetime.now(UTC) if just_promoted else cust["vip_promoted_at"]
            )
            cur.execute(
                """
                UPDATE crm_customers
                SET orders_count = %s,
                    paid_orders_count = %s,
                    lifetime_value = %s,
                    avg_order_value = %s,
                    tier = %s,
                    segment = %s,
                    last_order_at = %s,
                    vip_promoted_at = %s,
                    updated_at = now()
                WHERE id = %s
                """,
                (
                    orders_count,
                    paid_orders_count,
                    ltv,
                    aov,
                    new_tier,
                    new_segment,
                    last_order_at,
                    vip_promoted_at,
                    cust["id"],
                ),
            )
            if just_promoted:
                _log_communication_in_tx(
                    cur,
                    customer_id=cust["id"],
                    channel="email",
                    template_key="vip_upgrade",
                    subject="Вітаємо в CORPUS TERRAE VIP",
                    body=(
                        f"Ваш загальний обсяг покупок досяг {ltv} UAH "
                        f"({paid_orders_count} оплачених замовлень). "
                        "Ваш акаунт автоматично отримав статус VIP."
                    ),
                    source_event_id=parsed_event_id,
                )
                communications_created += 1
                vip_webhook_target = _enqueue_vip_outbox_in_tx(
                    cur,
                    customer_id=int(cust["id"]),
                    external_user_id=int(cust["external_user_id"]),
                    email=cust["email"],
                    lifetime_value=ltv,
                    paid_orders_count=paid_orders_count,
                )

        # 5b. Оновлюємо Read-Only проєкцію crm_orders і авто-VIP Concierge угоду
        if event_type in _ORDER_PROJECTION_EVENTS:
            raw_oid = order_meta.get("order_id") or payload.get("order_id")
            ext_oid = parsed_order_id or _parse_positive_int(raw_oid)
            if ext_oid is not None:
                proj_total = parsed_order_total
                if resolved_cust is None:
                    fallback_raw_total = order_meta.get("total")
                    if fallback_raw_total is None:
                        fallback_raw_total = payload.get("total")
                    if fallback_raw_total is not None:
                        try:
                            dec_t = Decimal(str(fallback_raw_total))
                            if dec_t.is_finite() and dec_t >= Decimal("0.00"):
                                proj_total = dec_t.quantize(
                                    _TWO_DP, rounding=ROUND_HALF_UP
                                )
                        except (InvalidOperation, ValueError):
                            proj_total = Decimal("0.00")

                proj_cust_id: int | None = (
                    int(resolved_cust["id"]) if resolved_cust is not None else None
                )
                proj_email = (
                    str(resolved_cust["email"])
                    if resolved_cust is not None
                    else str(
                        (
                            customer_meta.get("email")
                            if isinstance(customer_meta, dict)
                            else ""
                        )
                        or order_meta.get("customer_email")
                        or payload.get("customer_email")
                        or ""
                    )
                    .strip()
                    .lower()
                )
                proj_name = (
                    str(resolved_cust["full_name"])
                    if resolved_cust is not None
                    else str(
                        (
                            customer_meta.get("full_name")
                            if isinstance(customer_meta, dict)
                            else ""
                        )
                        or proj_email
                        or "VIP Клієнт"
                    )
                )
                if proj_cust_id is None and proj_email:
                    cur.execute(
                        """
                        SELECT id, full_name, email
                        FROM crm_customers
                        WHERE LOWER(email) = LOWER(%s)
                        """,
                        (proj_email,),
                    )
                    found_c = cur.fetchone()
                    if found_c is not None:
                        proj_cust_id = int(found_c["id"])
                        proj_name = str(found_c["full_name"])
                        proj_email = str(found_c["email"])

                ord_status, pay_status, force_pay = _derive_order_projection_states(
                    event_type, order_meta, payload
                )
                default_ch = "pos" if event_type == "order.pos_created" else "web"
                ord_channel = (
                    order_meta.get("channel") or payload.get("channel") or default_ch
                )
                ord_tracking = order_meta.get("tracking_number") or payload.get(
                    "tracking_number"
                )
                raw_items = order_meta.get("items_summary") or payload.get(
                    "items_summary"
                )
                ord_items = raw_items if isinstance(raw_items, list) else []
                ord_at = _parse_optional_timestamp(
                    order_meta.get("ordered_at")
                    or order_meta.get("created_at")
                    or event.get("created_at")
                )

                _upsert_crm_order_in_tx(
                    cur,
                    external_order_id=ext_oid,
                    customer_id=proj_cust_id,
                    customer_email=proj_email,
                    status=ord_status,
                    payment_status=pay_status,
                    channel=str(ord_channel),
                    total=proj_total,
                    tracking_number=(
                        str(ord_tracking) if ord_tracking is not None else None
                    ),
                    items_summary=ord_items,
                    ordered_at=ord_at,
                    force_payment_status=force_pay,
                    preserve_existing_ordered_at=True,
                )

                if (
                    event_type
                    in ("order.created", "order.pos_created", "payment.succeeded")
                    and proj_cust_id is not None
                    and proj_total >= _VIP_CONCIERGE_DEAL_THRESHOLD
                ):
                    created_deal_id = _ensure_auto_vip_concierge_deal_in_tx(
                        cur,
                        external_order_id=ext_oid,
                        customer_id=proj_cust_id,
                        customer_name=proj_name,
                        order_total=proj_total,
                    )
                    vip_deal_created = created_deal_id is not None

    # 6. Поза межами БД-транзакції робимо швидку спробу доставки VIP-вебхуку
    vip_webhook_delivered = False
    if vip_webhook_target is not None:
        vip_webhook_delivered = _attempt_fast_outbox_dispatch(vip_webhook_target)

    return {
        "ok": True,
        "duplicate": False,
        "event_id": parsed_event_id,
        "event_type": event_type,
        "back_in_stock_notified": back_in_stock_notified,
        "communications_created": communications_created,
        "vip_promoted": vip_webhook_target is not None,
        "vip_webhook_delivered": vip_webhook_delivered,
        "vip_deal_created": vip_deal_created,
    }


def sync_backfill_customers(req: BackfillSyncRequest) -> dict:
    """Ідемпотентно синхронізувати історичних клієнтів та їхні LTV із store_db."""
    synced = 0
    promoted_targets: list[dict] = []

    with get_crm_connection() as conn, conn.transaction(), conn.cursor() as cur:
        # 1. Оновлюємо або створюємо кожного клієнта з точним Decimal LTV/AOV
        for item in req.customers:
            cust = _upsert_customer_in_tx(
                cur,
                external_user_id=item.external_user_id,
                email=item.email,
                full_name=item.full_name,
                phone=item.phone,
                tier=item.tier,
            )
            existing_orders = int(cust["orders_count"])
            existing_paid = int(cust["paid_orders_count"])
            existing_ltv = Decimal(str(cust["lifetime_value"])).quantize(
                _TWO_DP, rounding=ROUND_HALF_UP
            )
            incoming_ltv = Decimal(str(item.lifetime_value)).quantize(
                _TWO_DP, rounding=ROUND_HALF_UP
            )
            kept_orders = max(existing_orders, item.orders_count)
            kept_paid = max(existing_paid, item.paid_orders_count)
            kept_ltv = max(existing_ltv, incoming_ltv)
            effective_tier = "vip" if "vip" in (cust["tier"], item.tier) else "standard"
            aov, new_tier, new_segment, just_promoted = compute_customer_metrics(
                kept_ltv,
                kept_paid,
                current_tier=effective_tier,
            )
            vip_promoted_at = (
                datetime.now(UTC) if just_promoted else cust["vip_promoted_at"]
            )
            existing_last = _ensure_utc(cust["last_order_at"])
            incoming_last = _ensure_utc(item.last_order_at)
            kept_last_order: datetime | None
            if existing_last is not None and incoming_last is not None:
                kept_last_order = max(existing_last, incoming_last)
            else:
                kept_last_order = incoming_last or existing_last
            cur.execute(
                """
                UPDATE crm_customers
                SET orders_count = %s,
                    paid_orders_count = %s,
                    lifetime_value = %s,
                    avg_order_value = %s,
                    tier = %s,
                    segment = %s,
                    last_order_at = %s,
                    vip_promoted_at = %s,
                    updated_at = now()
                WHERE id = %s
                """,
                (
                    kept_orders,
                    kept_paid,
                    kept_ltv,
                    aov,
                    new_tier,
                    new_segment,
                    kept_last_order,
                    vip_promoted_at,
                    cust["id"],
                ),
            )
            synced += 1
            if just_promoted:
                promoted_targets.append(
                    _enqueue_vip_outbox_in_tx(
                        cur,
                        customer_id=int(cust["id"]),
                        external_user_id=item.external_user_id,
                        email=cust["email"],
                        lifetime_value=kept_ltv,
                        paid_orders_count=kept_paid,
                    )
                )

    # 2. Швидко доставляємо VIP-вебхуки після COMMIT (невдалі залишаться в outbox)
    delivered = 0
    for target in promoted_targets:
        if _attempt_fast_outbox_dispatch(target):
            delivered += 1

    return {
        "ok": True,
        "synced_customers": synced,
        "vip_promoted_count": len(promoted_targets),
        "vip_webhooks_delivered": delivered,
    }


def sync_backfill_orders(req: OrdersBackfillSyncRequest) -> dict:
    """Ідемпотентно синхронізувати історичні замовлення store_db у crm_orders."""
    synced = 0
    linked = 0
    vip_deals_created = 0

    with get_crm_connection() as conn, conn.transaction(), conn.cursor() as cur:
        # 1. Пакетно завантажуємо індекси існуючих клієнтів для прив'язки без N+1
        ext_uids = sorted(
            {item.external_user_id for item in req.orders if item.external_user_id}
        )
        emails = sorted(
            {item.customer_email for item in req.orders if item.customer_email}
        )
        by_ext_uid: dict[int, dict] = {}
        by_email: dict[str, dict] = {}
        if ext_uids:
            cur.execute(
                """
                SELECT id, external_user_id, email, full_name
                FROM crm_customers
                WHERE external_user_id = ANY(%s)
                """,
                (ext_uids,),
            )
            for row in cur.fetchall():
                by_ext_uid[int(row["external_user_id"])] = row
        if emails:
            cur.execute(
                """
                SELECT id, external_user_id, email, full_name
                FROM crm_customers
                WHERE LOWER(email) = ANY(%s)
                """,
                (emails,),
            )
            for row in cur.fetchall():
                by_email[str(row["email"]).strip().lower()] = row

        # 2. Виконуємо ідемпотентний UPSERT кожного замовлення й авто-VIP угоду
        for item in req.orders:
            matched_cust = (
                by_ext_uid.get(item.external_user_id)
                if item.external_user_id is not None
                else None
            )
            if matched_cust is None and item.customer_email:
                matched_cust = by_email.get(item.customer_email)

            customer_id = int(matched_cust["id"]) if matched_cust is not None else None
            customer_email = item.customer_email or (
                str(matched_cust["email"]).strip().lower() if matched_cust else ""
            )
            customer_name = (
                item.customer_name
                or (str(matched_cust["full_name"]) if matched_cust else "")
                or customer_email
                or "VIP Клієнт"
            )
            if customer_id is not None:
                linked += 1

            _upsert_crm_order_in_tx(
                cur,
                external_order_id=item.external_order_id,
                customer_id=customer_id,
                customer_email=customer_email,
                status=item.status,
                payment_status=item.payment_status,
                channel=item.channel,
                total=item.total,
                tracking_number=item.tracking_number,
                items_summary=item.items_summary,
                ordered_at=item.ordered_at,
                force_payment_status=True,
                preserve_existing_ordered_at=item.ordered_at is None,
            )
            synced += 1

            if (
                customer_id is not None
                and item.total >= _VIP_CONCIERGE_DEAL_THRESHOLD
                and item.status not in ("cancelled", "expired", "refunded", "delivered")
            ):
                created_deal = _ensure_auto_vip_concierge_deal_in_tx(
                    cur,
                    external_order_id=item.external_order_id,
                    customer_id=customer_id,
                    customer_name=customer_name,
                    order_total=item.total,
                )
                if created_deal is not None:
                    vip_deals_created += 1

    return {
        "ok": True,
        "synced_orders": synced,
        "linked_customers": linked,
        "vip_deals_created": vip_deals_created,
    }


def sync_backfill_supply(req: SupplyBackfillSyncRequest) -> dict:
    """Ідемпотентно синхронізувати поставки та погрузки store_db у CRM."""
    synced = 0
    with get_crm_connection() as conn, conn.transaction(), conn.cursor() as cur:
        for item in req.shipments:
            _upsert_supply_shipment_in_tx(
                cur,
                shipment_kind=item.shipment_kind,
                external_id=item.external_id,
                reference_code=item.reference_code,
                status=item.status,
                origin_name=item.origin_name,
                origin_country=item.origin_country,
                destination_name=item.destination_name,
                destination_city=item.destination_city,
                total_units=item.total_units,
                total_cost_usd=item.total_cost_usd,
                currency=item.currency,
                notes=item.notes,
                created_by_name=item.created_by_name,
                items_summary=item.items_summary,
                ordered_at=item.ordered_at,
                expected_arrival_at=item.expected_arrival_at,
                received_at=item.received_at,
            )
            synced += 1

    return {
        "ok": True,
        "synced_shipments": synced,
    }


def _serialize_supply_shipment(row: dict) -> dict:
    """Серіалізувати рядок crm_supply_shipments у чистий JSON-словник."""
    items = row.get("items_summary") or []
    return {
        "id": int(row["id"]),
        "shipment_kind": row["shipment_kind"],
        "external_id": int(row["external_id"]),
        "reference_code": row["reference_code"],
        "status": row["status"],
        "origin_name": row["origin_name"],
        "origin_country": row["origin_country"],
        "destination_name": row["destination_name"],
        "destination_city": row["destination_city"],
        "total_units": int(row["total_units"]),
        "total_cost_usd": money_float(row["total_cost_usd"]),
        "currency": row["currency"],
        "notes": row["notes"],
        "created_by_name": row["created_by_name"],
        "items_summary": items,
        "items_count": len(items) if isinstance(items, list) else 0,
        "ordered_at": row["ordered_at"].isoformat() if row["ordered_at"] else None,
        "expected_arrival_at": (
            row["expected_arrival_at"].isoformat()
            if row["expected_arrival_at"]
            else None
        ),
        "received_at": row["received_at"].isoformat() if row["received_at"] else None,
        "updated_at": row["updated_at"].isoformat() if row["updated_at"] else None,
    }


def list_supply_shipments(
    *,
    kind: str | None = None,
    status: str | None = None,
    q: str = "",
    limit: int = 100,
    offset: int = 0,
) -> dict:
    """Повернути Read-Only список поставок і погрузок для воронки CRM."""
    conditions: list[str] = ["TRUE"]
    params: list[object] = []

    if kind and kind in ("purchase_order", "stock_transfer"):
        conditions.append("shipment_kind = %s")
        params.append(kind)
    if status and status.strip():
        conditions.append("status = %s")
        params.append(status.strip().lower())
    clean_q = q.strip()
    if clean_q:
        like = f"%{escape_ilike(clean_q)}%"
        conditions.append(
            "(reference_code ILIKE %s OR origin_name ILIKE %s "
            "OR destination_name ILIKE %s OR destination_city ILIKE %s "
            "OR items_summary::text ILIKE %s)"
        )
        params.extend([like, like, like, like, like])

    where_sql = " AND ".join(conditions)
    with get_crm_connection() as conn, conn.cursor() as cur:
        cur.execute(
            f"SELECT COUNT(*) AS cnt FROM crm_supply_shipments WHERE {where_sql}",
            tuple(params),
        )
        count_row = cur.fetchone()
        total = int(count_row["cnt"]) if count_row else 0

        cur.execute(
            f"""
            SELECT id, shipment_kind, external_id, reference_code, status,
                   origin_name, origin_country, destination_name, destination_city,
                   total_units, total_cost_usd, currency, notes, created_by_name,
                   items_summary, ordered_at, expected_arrival_at,
                   received_at, updated_at
            FROM crm_supply_shipments
            WHERE {where_sql}
            ORDER BY ordered_at DESC, id DESC
            LIMIT %s OFFSET %s
            """,
            (*params, limit, offset),
        )
        shipments = [_serialize_supply_shipment(r) for r in cur.fetchall()]

    return {
        "shipments": shipments,
        "total": total,
        "limit": limit,
        "offset": offset,
    }


def get_supply_shipment_detail(shipment_id: int) -> dict:
    """Повернути повну картку однієї поставки або погрузки з crm_supply_shipments."""
    with get_crm_connection() as conn, conn.cursor() as cur:
        cur.execute(
            """
            SELECT id, shipment_kind, external_id, reference_code, status,
                   origin_name, origin_country, destination_name, destination_city,
                   total_units, total_cost_usd, currency, notes, created_by_name,
                   items_summary, ordered_at, expected_arrival_at,
                   received_at, updated_at
            FROM crm_supply_shipments
            WHERE id = %s
            """,
            (shipment_id,),
        )
        row = require_row(cur.fetchone(), "Поставку або погрузку не знайдено")
    return {"shipment": _serialize_supply_shipment(row)}


def list_crm_orders(
    *,
    q: str = "",
    status: str | None = None,
    channel: str | None = None,
    customer_id: int | None = None,
    limit: int = 50,
    offset: int = 0,
) -> dict:
    """Повернути Read-Only список замовлень crm_orders із пошуком і пагінацією."""
    # 1. Будуємо параметризований WHERE без конкатенації користувацьких значень
    conditions: list[str] = ["TRUE"]
    params: list[object] = []

    clean_q = q.strip()
    if clean_q:
        digits = clean_q.lstrip("#").strip()
        pattern = f"%{escape_ilike(clean_q)}%"
        if digits.isdigit():
            conditions.append(
                r"(o.external_order_id = %s "
                r"OR o.customer_email ILIKE %s ESCAPE '\' "
                r"OR COALESCE(o.tracking_number, '') ILIKE %s ESCAPE '\' "
                r"OR COALESCE(c.full_name, '') ILIKE %s ESCAPE '\')"
            )
            params.extend([int(digits), pattern, pattern, pattern])
        else:
            conditions.append(
                r"(o.customer_email ILIKE %s ESCAPE '\' "
                r"OR COALESCE(o.tracking_number, '') ILIKE %s ESCAPE '\' "
                r"OR COALESCE(c.full_name, '') ILIKE %s ESCAPE '\')"
            )
            params.extend([pattern, pattern, pattern])

    if status and status.strip():
        conditions.append("o.status = %s")
        params.append(status.strip().lower())

    if channel and channel.strip():
        conditions.append("o.channel = %s")
        params.append(channel.strip().lower())

    if customer_id is not None:
        conditions.append("o.customer_id = %s")
        params.append(customer_id)

    where_sql = " AND ".join(conditions)
    safe_limit = max(1, min(int(limit), 200))
    safe_offset = max(0, int(offset))

    # 2. Рахуємо загальний total і повертаємо сторінку Read-Only замовлень
    with get_crm_connection() as conn, conn.cursor() as cur:
        cur.execute(
            f"""
            SELECT COUNT(*) AS total
            FROM crm_orders o
            LEFT JOIN crm_customers c ON c.id = o.customer_id
            WHERE {where_sql}
            """,
            params,
        )
        total = int(require_row(cur.fetchone(), "list_crm_orders.total")["total"])

        cur.execute(
            f"""
            SELECT o.id, o.external_order_id, o.customer_id,
                   c.full_name AS customer_name,
                   COALESCE(NULLIF(o.customer_email, ''), c.email, '')
                       AS customer_email,
                   c.tier AS customer_tier,
                   o.status, o.payment_status, o.channel, o.total,
                   o.tracking_number, o.items_summary,
                   o.ordered_at, o.updated_at
            FROM crm_orders o
            LEFT JOIN crm_customers c ON c.id = o.customer_id
            WHERE {where_sql}
            ORDER BY o.ordered_at DESC, o.id DESC
            LIMIT %s OFFSET %s
            """,
            [*params, safe_limit, safe_offset],
        )
        orders = [_format_crm_order_row(row) for row in cur.fetchall()]

    return {"orders": orders, "total": total}


_LOCATION_FULFILLMENT_LABELS: tuple[tuple[str, str], ...] = (
    ("ST-KYIV", "Самовивіз · Простір Київ (ST-KYIV)"),
    ("ST-LVIV", "Самовивіз · Простір Львів (ST-LVIV)"),
    ("ST-ODESA", "Самовивіз · Простір Одеса (ST-ODESA)"),
    ("ST-KHARKIV", "Самовивіз · Простір Харків (ST-KHARKIV)"),
    ("WH-KYIV-HUB", "Центральний склад (WH-KYIV-HUB)"),
)


def _derive_order_fulfillment_label(channel: str, tracking_number: str | None) -> str:
    """Визначити зрозумілий тип виконання/локації замовлення за каналом і ТТН."""
    # 1. Перевіряємо код локації в номері відправлення або чека POS
    upper_tracking = (tracking_number or "").upper()
    for code, label in _LOCATION_FULFILLMENT_LABELS:
        if code in upper_tracking:
            return label

    # 2. Якщо локацію не вказано в ТТН — визначаємо фулфілмент за каналом продажу
    if channel == "pos":
        return "Роздрібний простір (POS)"
    if channel == "showroom":
        return "Персональний шоурум"
    if channel == "b2b":
        return "B2B-відвантаження (WH-KYIV-HUB)"
    return "Доставка · Центральний склад (WH-KYIV-HUB)"


def get_crm_order_detail(store_order_id: int) -> dict:
    """Повернути детальну Read-Only картку одного замовлення з crm_orders."""
    # 1. Шукаємо замовлення за external_order_id разом із контактами клієнта
    with get_crm_connection() as conn, conn.cursor() as cur:
        cur.execute(
            """
            SELECT o.id, o.external_order_id, o.customer_id,
                   c.full_name AS customer_name,
                   COALESCE(NULLIF(o.customer_email, ''), c.email, '')
                       AS customer_email,
                   c.tier AS customer_tier,
                   c.phone AS customer_phone,
                   c.city AS customer_city,
                   o.status, o.payment_status, o.channel, o.total,
                   o.tracking_number, o.items_summary,
                   o.ordered_at, o.updated_at
            FROM crm_orders o
            LEFT JOIN crm_customers c ON c.id = o.customer_id
            WHERE o.external_order_id = %s
            """,
            (store_order_id,),
        )
        row = cur.fetchone()
        if row is None:
            raise CrmError(f"Замовлення #{store_order_id} не знайдено", 404)

    # 2. Формуємо повну відповідь із підсумками товарних позицій і фулфілментом
    formatted = _format_crm_order_row(row)
    items = formatted["items_summary"]
    total_units = 0
    for item in items:
        if isinstance(item, dict):
            raw_qty = item.get("quantity")
            qty = int(raw_qty) if isinstance(raw_qty, int) and raw_qty > 0 else 1
            total_units += qty

    formatted["customer_phone"] = row.get("customer_phone")
    formatted["customer_city"] = row.get("customer_city") or None
    formatted["fulfillment_label"] = _derive_order_fulfillment_label(
        formatted["channel"],
        formatted["tracking_number"],
    )
    formatted["items_count"] = len(items)
    formatted["total_units"] = total_units
    return {"order": formatted}


def get_crm_overview() -> dict:
    """Повернути KPI-дашборд CORPUS CRM для панелі операторів."""
    with get_crm_connection() as conn, conn.cursor() as cur:
        # 1. Агрегуємо клієнтів, VIP та сумарний LTV
        cur.execute(
            """
            SELECT COUNT(*) AS total_customers,
                   COUNT(*) FILTER (WHERE tier = 'vip') AS vip_customers,
                   COALESCE(SUM(lifetime_value), 0) AS total_ltv
            FROM crm_customers
            """
        )
        cust_kpi = require_row(cur.fetchone(), "overview.customers")

        # 2. Агрегуємо відкриті тікети, активні Back-in-Stock та комунікації
        cur.execute(
            """
            SELECT COUNT(*) FILTER (
                       WHERE status IN ('open', 'in_progress', 'waiting_customer')
                   ) AS open_tickets,
                   COUNT(*) AS total_tickets
            FROM crm_tickets
            """
        )
        ticket_kpi = require_row(cur.fetchone(), "overview.tickets")

        cur.execute(
            """
            SELECT COUNT(*) FILTER (WHERE status = 'active') AS active_subscriptions,
                   COUNT(*) FILTER (WHERE status = 'notified') AS notified_subscriptions
            FROM back_in_stock_subscriptions
            """
        )
        bis_kpi = require_row(cur.fetchone(), "overview.back_in_stock")

        cur.execute(
            """
            SELECT COUNT(*) AS communications_sent,
                   (
                       SELECT COUNT(*) FROM processed_events
                       WHERE source_service <> %s
                   ) AS processed_events_count,
                   (
                       SELECT COUNT(*) FROM crm_deals WHERE status = 'open'
                   ) AS open_deals,
                   (
                       SELECT COALESCE(SUM(amount), 0) FROM crm_deals
                       WHERE status = 'open'
                   ) AS open_deals_amount,
                   (SELECT COUNT(*) FROM crm_companies) AS companies_count,
                   (
                       SELECT COUNT(*) FROM crm_tasks
                       WHERE status IN ('todo', 'in_progress', 'overdue')
                   ) AS open_tasks,
                   (
                       SELECT COUNT(*) FROM crm_tasks
                       WHERE status IN ('todo', 'in_progress', 'overdue')
                         AND due_at < now()
                   ) AS overdue_tasks,
                   (
                       SELECT COUNT(*) FROM crm_catalog_products
                   ) AS catalog_products_count,
                   (
                       SELECT COUNT(*) FROM crm_orders
                   ) AS orders_ro_count
            FROM crm_communications
            """,
            (_ORDER_STATE_SOURCE,),
        )
        comm_kpi = require_row(cur.fetchone(), "overview.communications")

    return {
        "total_customers": int(cust_kpi["total_customers"]),
        "vip_customers": int(cust_kpi["vip_customers"]),
        "total_ltv": money_float(cust_kpi["total_ltv"]),
        "open_tickets": int(ticket_kpi["open_tickets"]),
        "total_tickets": int(ticket_kpi["total_tickets"]),
        "active_back_in_stock": int(bis_kpi["active_subscriptions"]),
        "notified_back_in_stock": int(bis_kpi["notified_subscriptions"]),
        "communications_sent": int(comm_kpi["communications_sent"]),
        "processed_events_count": int(comm_kpi["processed_events_count"]),
        "open_deals": int(comm_kpi["open_deals"]),
        "open_deals_amount": money_float(comm_kpi["open_deals_amount"]),
        "companies_count": int(comm_kpi["companies_count"]),
        "open_tasks": int(comm_kpi["open_tasks"]),
        "overdue_tasks": int(comm_kpi["overdue_tasks"]),
        "catalog_products_count": int(comm_kpi["catalog_products_count"]),
        "orders_ro_count": int(comm_kpi["orders_ro_count"]),
        "vip_ltv_threshold": money_float(crm_settings.vip_ltv_threshold),
        "vip_orders_threshold": crm_settings.vip_orders_threshold,
        "store_public_url": crm_settings.store_public_url,
        "bank_public_url": crm_settings.bank_public_url,
    }


def list_customers(
    *,
    q: str = "",
    tier: str | None = None,
    segment: str | None = None,
    limit: int = 100,
) -> list[dict]:
    """Повернути список клієнтів CRM із безпечним пошуком і фільтрами."""
    conditions: list[str] = ["TRUE"]
    params: list[object] = []

    clean_q = q.strip()
    if clean_q:
        pattern = f"%{escape_ilike(clean_q)}%"
        conditions.append(
            r"(c.email ILIKE %s ESCAPE '\' OR c.full_name ILIKE %s ESCAPE '\' "
            r"OR COALESCE(c.phone, '') ILIKE %s ESCAPE '\')"
        )
        params.extend([pattern, pattern, pattern])

    if tier in ("standard", "vip"):
        conditions.append("c.tier = %s")
        params.append(tier)

    if segment in ("new", "active", "vip", "at_risk"):
        conditions.append("c.segment = %s")
        params.append(segment)

    params.append(limit)
    where_sql = " AND ".join(conditions)

    with get_crm_connection() as conn, conn.cursor() as cur:
        from commerce_service import fetch_customer_tags_map

        cur.execute(
            f"""
            SELECT c.id, c.external_user_id, c.company_id,
                   comp.name AS company_name, c.owner_operator_id,
                   c.email, c.full_name, c.phone, c.city,
                   c.lifecycle_stage, c.lead_source, c.preferred_channel,
                   c.tier, c.segment, c.orders_count, c.paid_orders_count,
                   c.lifetime_value, c.avg_order_value, c.tags,
                   c.last_order_at, c.vip_promoted_at, c.updated_at
            FROM crm_customers c
            LEFT JOIN crm_companies comp ON comp.id = c.company_id
            WHERE {where_sql}
            ORDER BY c.lifetime_value DESC, c.id DESC
            LIMIT %s
            """,
            params,
        )
        rows = cur.fetchall()
        tags_map = fetch_customer_tags_map(cur, [int(r["id"]) for r in rows])
        return [
            _format_customer_row(row, tag_details=tags_map.get(int(row["id"])))
            for row in rows
        ]


def get_customer_360(customer_id: int) -> dict:
    """Повернути повну 360°-картку клієнта: метрики, теги, угоди, нотатки, тікети."""
    from commerce_service import fetch_customer_tags_map

    with get_crm_connection() as conn, conn.cursor() as cur:
        # 1. Завантажуємо профіль клієнта та його 3NF-теги
        cur.execute(
            """
            SELECT c.id, c.external_user_id, c.company_id,
                   comp.name AS company_name, c.owner_operator_id,
                   c.email, c.full_name, c.phone, c.city,
                   c.lifecycle_stage, c.lead_source, c.preferred_channel,
                   c.tier, c.segment, c.orders_count, c.paid_orders_count,
                   c.lifetime_value, c.avg_order_value, c.tags,
                   c.last_order_at, c.vip_promoted_at, c.updated_at
            FROM crm_customers c
            LEFT JOIN crm_companies comp ON comp.id = c.company_id
            WHERE c.id = %s
            """,
            (customer_id,),
        )
        cust = cur.fetchone()
        if cust is None:
            raise CrmError("Клієнта CRM не знайдено", 404)
        tag_details = fetch_customer_tags_map(cur, [customer_id]).get(customer_id, [])

        # 1b. Завантажуємо Read-Only історію замовлень клієнта з crm_orders
        cur.execute(
            """
            SELECT o.id, o.external_order_id, o.customer_id,
                   %s AS customer_name,
                   COALESCE(NULLIF(o.customer_email, ''), %s) AS customer_email,
                   %s AS customer_tier,
                   o.status, o.payment_status, o.channel, o.total,
                   o.tracking_number, o.items_summary,
                   o.ordered_at, o.updated_at
            FROM crm_orders o
            WHERE o.customer_id = %s
               OR (o.customer_id IS NULL AND LOWER(o.customer_email) = LOWER(%s))
            ORDER BY o.ordered_at DESC, o.id DESC
            LIMIT 50
            """,
            (
                cust["full_name"],
                cust["email"],
                cust["tier"],
                customer_id,
                cust["email"],
            ),
        )
        orders = [_format_crm_order_row(r) for r in cur.fetchall()]

        # 2. Завантажуємо угоди клієнта та 360° Timeline активностей
        cur.execute(
            """
            SELECT d.id, d.title, d.amount, d.currency, d.priority, d.status,
                   p.name AS pipeline_name, s.name AS stage_name, d.updated_at
            FROM crm_deals d
            JOIN crm_pipelines p ON p.id = d.pipeline_id
            JOIN crm_pipeline_stages s ON s.id = d.stage_id
            WHERE d.customer_id = %s
            ORDER BY d.updated_at DESC
            LIMIT 20
            """,
            (customer_id,),
        )
        deals = [
            {
                "id": r["id"],
                "title": r["title"],
                "amount": money_float(r["amount"]),
                "currency": r["currency"],
                "priority": r["priority"],
                "status": r["status"],
                "pipeline_name": r["pipeline_name"],
                "stage_name": r["stage_name"],
                "updated_at": r["updated_at"].isoformat(),
            }
            for r in cur.fetchall()
        ]

        cur.execute(
            """
            SELECT a.id, a.activity_type, a.direction, a.subject, a.details,
                   a.occurred_at, COALESCE(o.full_name, 'Система') AS operator_name
            FROM crm_activities a
            LEFT JOIN crm_operators o ON o.id = a.operator_id
            WHERE a.customer_id = %s
            ORDER BY a.occurred_at DESC, a.id DESC
            LIMIT 30
            """,
            (customer_id,),
        )
        activities = [
            {
                "id": r["id"],
                "activity_type": r["activity_type"],
                "direction": r["direction"],
                "subject": r["subject"],
                "details": r["details"],
                "operator_name": r["operator_name"],
                "occurred_at": r["occurred_at"].isoformat(),
            }
            for r in cur.fetchall()
        ]

        # 2. Завантажуємо нотатки, тікети, підписки Back-in-Stock та комунікації
        cur.execute(
            """
            SELECT n.id, n.body, n.is_pinned, n.created_at,
                   COALESCE(o.full_name, 'Система') AS author_name
            FROM crm_notes n
            LEFT JOIN crm_operators o ON o.id = n.author_operator_id
            WHERE n.customer_id = %s
            ORDER BY n.is_pinned DESC, n.created_at DESC
            LIMIT 50
            """,
            (customer_id,),
        )
        notes = [
            {
                "id": r["id"],
                "body": r["body"],
                "is_pinned": bool(r["is_pinned"]),
                "author_name": r["author_name"],
                "created_at": r["created_at"].isoformat(),
            }
            for r in cur.fetchall()
        ]

        cur.execute(
            """
            SELECT id, external_order_id, subject, category, priority, status,
                   created_at, updated_at, resolved_at
            FROM crm_tickets
            WHERE customer_id = %s
            ORDER BY updated_at DESC
            LIMIT 30
            """,
            (customer_id,),
        )
        tickets = [
            {
                "id": r["id"],
                "external_order_id": r["external_order_id"],
                "subject": r["subject"],
                "category": r["category"],
                "priority": r["priority"],
                "status": r["status"],
                "created_at": r["created_at"].isoformat(),
                "updated_at": r["updated_at"].isoformat(),
                "resolved_at": (
                    r["resolved_at"].isoformat() if r["resolved_at"] else None
                ),
            }
            for r in cur.fetchall()
        ]

        cur.execute(
            """
            SELECT id, variant_id, sku, product_id, product_name, size, color,
                   status, created_at, notified_at
            FROM back_in_stock_subscriptions
            WHERE customer_id = %s
            ORDER BY created_at DESC
            LIMIT 30
            """,
            (customer_id,),
        )
        subscriptions = [
            {
                "id": r["id"],
                "variant_id": r["variant_id"],
                "sku": r["sku"],
                "product_id": r["product_id"],
                "product_name": r["product_name"],
                "size": r["size"],
                "color": r["color"],
                "status": r["status"],
                "created_at": r["created_at"].isoformat(),
                "notified_at": (
                    r["notified_at"].isoformat() if r["notified_at"] else None
                ),
            }
            for r in cur.fetchall()
        ]

        cur.execute(
            """
            SELECT id, channel, template_key, subject, body, status,
                   source_event_id, created_at
            FROM crm_communications
            WHERE customer_id = %s
            ORDER BY created_at DESC
            LIMIT 40
            """,
            (customer_id,),
        )
        communications = [
            {
                "id": r["id"],
                "channel": r["channel"],
                "template_key": r["template_key"],
                "subject": r["subject"],
                "body": r["body"],
                "status": r["status"],
                "source_event_id": r["source_event_id"],
                "created_at": r["created_at"].isoformat(),
            }
            for r in cur.fetchall()
        ]

    return {
        "customer": _format_customer_row(cust, tag_details=tag_details),
        "orders": orders,
        "deals": deals,
        "activities": activities,
        "notes": notes,
        "tickets": tickets,
        "subscriptions": subscriptions,
        "communications": communications,
    }


def update_customer(
    customer_id: int,
    req: CustomerUpdateRequest,
    *,
    operator_id: int | None = None,
    operator: dict | None = None,
) -> dict:
    """Оновити 3NF-теги, сегмент, B2B-реквізити або VIP-рівень клієнта."""
    from commerce_service import fetch_customer_tags_map, sync_customer_tags_in_tx

    if operator is not None:
        assert_operator_permission(operator, "can_manage_deals", "can_manage_tickets")
        requires_commercial_priv = (
            req.tier is not None
            or req.company_id is not None
            or req.owner_operator_id is not None
            or req.lifecycle_stage == "vip"
            or req.segment == "vip"
        )
        if requires_commercial_priv:
            assert_operator_permission(operator, "can_manage_deals")
        effective_operator_id = operator["id"]
    else:
        effective_operator_id = operator_id

    vip_target: dict | None = None
    with get_crm_connection() as conn, conn.transaction(), conn.cursor() as cur:
        cur.execute(
            """
            SELECT id, external_user_id, company_id, owner_operator_id,
                   email, full_name, phone, city, lifecycle_stage, lead_source,
                   preferred_channel, tier, segment, orders_count,
                   paid_orders_count, lifetime_value, avg_order_value,
                   tags, last_order_at, vip_promoted_at, updated_at
            FROM crm_customers
            WHERE id = %s
            FOR UPDATE
            """,
            (customer_id,),
        )
        cust = cur.fetchone()
        if cust is None:
            raise CrmError("Клієнта CRM не знайдено", 404)

        new_tier = req.tier if req.tier is not None else cust["tier"]
        new_segment = req.segment if req.segment is not None else cust["segment"]
        if new_tier == "vip" and req.segment is None:
            new_segment = "vip"
        new_lifecycle = (
            req.lifecycle_stage
            if req.lifecycle_stage is not None
            else ("vip" if new_tier == "vip" else cust["lifecycle_stage"])
        )
        just_promoted = cust["tier"] != "vip" and new_tier == "vip"
        vip_promoted_at = (
            datetime.now(UTC) if just_promoted else cust["vip_promoted_at"]
        )

        # 1. Якщо передано теги — синхронізуємо 3NF crm_tags + crm_customer_tags
        if req.tags is not None:
            synced_slugs = sync_customer_tags_in_tx(
                cur,
                customer_id=customer_id,
                raw_tags=req.tags,
                operator_id=effective_operator_id,
            )
            compat_tags = synced_slugs
        else:
            compat_tags = list(cust["tags"] or [])

        # 2. Оновлюємо основний рядок клієнта
        cur.execute(
            """
            UPDATE crm_customers
            SET tier = %s,
                segment = %s,
                lifecycle_stage = %s,
                lead_source = %s,
                preferred_channel = %s,
                city = %s,
                company_id = %s,
                owner_operator_id = %s,
                tags = %s::jsonb,
                vip_promoted_at = %s,
                updated_at = now()
            WHERE id = %s
            RETURNING id, external_user_id, company_id, owner_operator_id,
                      email, full_name, phone, city, lifecycle_stage,
                      lead_source, preferred_channel, tier, segment,
                      orders_count, paid_orders_count, lifetime_value,
                      avg_order_value, tags, last_order_at,
                      vip_promoted_at, updated_at
            """,
            (
                new_tier,
                new_segment,
                new_lifecycle,
                (
                    req.lead_source
                    if req.lead_source is not None
                    else cust["lead_source"]
                ),
                (
                    req.preferred_channel
                    if req.preferred_channel is not None
                    else cust["preferred_channel"]
                ),
                req.city.strip() if req.city is not None else cust["city"],
                req.company_id if req.company_id is not None else cust["company_id"],
                (
                    req.owner_operator_id
                    if req.owner_operator_id is not None
                    else cust["owner_operator_id"]
                ),
                json.dumps(compat_tags, ensure_ascii=False),
                vip_promoted_at,
                customer_id,
            ),
        )
        updated = require_row(cur.fetchone(), "update_customer")
        tag_details = fetch_customer_tags_map(cur, [customer_id]).get(customer_id, [])

        if just_promoted and updated["external_user_id"] is not None:
            vip_target = _enqueue_vip_outbox_in_tx(
                cur,
                customer_id=int(updated["id"]),
                external_user_id=int(updated["external_user_id"]),
                email=updated["email"],
                lifetime_value=Decimal(str(updated["lifetime_value"])),
                paid_orders_count=int(updated["paid_orders_count"]),
            )

    vip_webhook_delivered = (
        _attempt_fast_outbox_dispatch(vip_target) if vip_target else False
    )
    return {
        "customer": _format_customer_row(updated, tag_details=tag_details),
        "vip_webhook_delivered": vip_webhook_delivered,
    }


def add_customer_note(
    customer_id: int,
    operator: dict,
    req: CustomerNoteCreateRequest,
) -> dict:
    """Додати нотатку оператора в 360°-картку клієнта."""
    assert_operator_permission(operator, "can_manage_tickets", "can_manage_deals")
    with get_crm_connection() as conn, conn.transaction(), conn.cursor() as cur:
        cur.execute("SELECT id FROM crm_customers WHERE id = %s", (customer_id,))
        if cur.fetchone() is None:
            raise CrmError("Клієнта CRM не знайдено", 404)

        cur.execute(
            """
            INSERT INTO crm_notes (customer_id, author_operator_id, body, is_pinned)
            VALUES (%s, %s, %s, %s)
            RETURNING id, body, is_pinned, created_at
            """,
            (customer_id, operator["id"], req.body, req.is_pinned),
        )
        row = require_row(cur.fetchone(), "add_customer_note")
    return {
        "note": {
            "id": row["id"],
            "body": row["body"],
            "is_pinned": bool(row["is_pinned"]),
            "author_name": operator["full_name"],
            "created_at": row["created_at"].isoformat(),
        }
    }


def subscribe_back_in_stock_internal(req: InternalBackInStockRequest) -> dict:
    """Ідемпотентно підписати клієнта на появу SKU у back_in_stock_subscriptions."""
    with get_crm_connection() as conn, conn.transaction(), conn.cursor() as cur:
        cust = _upsert_customer_in_tx(
            cur,
            external_user_id=req.external_user_id,
            email=req.email,
            full_name=req.full_name,
            phone=req.phone,
            tier=req.tier,
        )
        # 1. Ідемпотентно вставляємо активну підписку під частковий унікальний індекс
        cur.execute(
            """
            INSERT INTO back_in_stock_subscriptions (
                customer_id, external_user_id, variant_id, sku,
                product_id, product_name, size, color, status
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'active')
            ON CONFLICT (external_user_id, variant_id) WHERE status = 'active'
            DO NOTHING
            RETURNING id, variant_id, sku, product_id, product_name, size, color,
                      status, created_at, notified_at
            """,
            (
                cust["id"],
                req.external_user_id,
                req.variant_id,
                req.sku,
                req.product_id,
                req.product_name,
                req.size,
                req.color,
            ),
        )
        sub = cur.fetchone()
        if sub is None:
            cur.execute(
                """
                SELECT id, variant_id, sku, product_id, product_name, size, color,
                       status, created_at, notified_at
                FROM back_in_stock_subscriptions
                WHERE external_user_id = %s AND variant_id = %s AND status = 'active'
                """,
                (req.external_user_id, req.variant_id),
            )
            sub = require_row(cur.fetchone(), "subscribe_back_in_stock")

        cur.execute(
            """
            SELECT variant_id
            FROM back_in_stock_subscriptions
            WHERE external_user_id = %s AND status = 'active'
            ORDER BY created_at DESC
            """,
            (req.external_user_id,),
        )
        variant_ids = [int(r["variant_id"]) for r in cur.fetchall()]

    return {
        "subscribed": True,
        "subscription": {
            "id": sub["id"],
            "variant_id": sub["variant_id"],
            "sku": sub["sku"],
            "product_id": sub["product_id"],
            "product_name": sub["product_name"],
            "size": sub["size"],
            "color": sub["color"],
            "status": sub["status"],
            "created_at": sub["created_at"].isoformat(),
            "notified_at": (
                sub["notified_at"].isoformat() if sub["notified_at"] else None
            ),
        },
        "variant_ids": variant_ids,
    }


def list_customer_back_in_stock_internal(external_user_id: int) -> dict:
    """Повернути підписки Back-in-Stock конкретного клієнта (IDOR-safe)."""
    with get_crm_connection() as conn, conn.cursor() as cur:
        cur.execute(
            """
            SELECT id, variant_id, sku, product_id, product_name, size, color,
                   status, created_at, notified_at
            FROM back_in_stock_subscriptions
            WHERE external_user_id = %s
            ORDER BY created_at DESC
            LIMIT 50
            """,
            (external_user_id,),
        )
        rows = cur.fetchall()
    items = [
        {
            "id": r["id"],
            "variant_id": r["variant_id"],
            "sku": r["sku"],
            "product_id": r["product_id"],
            "product_name": r["product_name"],
            "size": r["size"],
            "color": r["color"],
            "status": r["status"],
            "created_at": r["created_at"].isoformat(),
            "notified_at": (r["notified_at"].isoformat() if r["notified_at"] else None),
        }
        for r in rows
    ]
    active_ids = [item["variant_id"] for item in items if item["status"] == "active"]
    return {"subscriptions": items, "variant_ids": active_ids}


def unsubscribe_back_in_stock_internal(external_user_id: int, variant_id: int) -> dict:
    """Скасувати активну підписку Back-in-Stock власника."""
    with get_crm_connection() as conn, conn.transaction(), conn.cursor() as cur:
        cur.execute(
            """
            UPDATE back_in_stock_subscriptions
            SET status = 'cancelled'
            WHERE external_user_id = %s AND variant_id = %s AND status = 'active'
            """,
            (external_user_id, variant_id),
        )
        cur.execute(
            """
            SELECT variant_id
            FROM back_in_stock_subscriptions
            WHERE external_user_id = %s AND status = 'active'
            ORDER BY created_at DESC
            """,
            (external_user_id,),
        )
        variant_ids = [int(r["variant_id"]) for r in cur.fetchall()]
    return {"subscribed": False, "variant_id": variant_id, "variant_ids": variant_ids}


def _attach_ticket_messages(
    cur,
    tickets: list[dict],
    *,
    include_internal: bool = False,
) -> list[dict]:
    """Пакетно приєднати повідомлення до списку тікетів (без N+1 і витоку нотаток)."""
    if not tickets:
        return []
    ticket_ids = [t["id"] for t in tickets]
    if include_internal:
        cur.execute(
            """
            SELECT id, ticket_id, sender_type, sender_name, body,
                   is_internal_note, created_at
            FROM crm_ticket_messages
            WHERE ticket_id = ANY(%s)
            ORDER BY created_at ASC, id ASC
            """,
            (ticket_ids,),
        )
    else:
        cur.execute(
            """
            SELECT id, ticket_id, sender_type, sender_name, body,
                   is_internal_note, created_at
            FROM crm_ticket_messages
            WHERE ticket_id = ANY(%s) AND is_internal_note = FALSE
            ORDER BY created_at ASC, id ASC
            """,
            (ticket_ids,),
        )
    by_ticket: dict[int, list[dict]] = {tid: [] for tid in ticket_ids}
    for row in cur.fetchall():
        by_ticket[row["ticket_id"]].append(
            {
                "id": row["id"],
                "sender_type": row["sender_type"],
                "sender_name": row["sender_name"],
                "body": row["body"],
                "is_internal_note": bool(row["is_internal_note"]),
                "created_at": row["created_at"].isoformat(),
            }
        )
    for ticket in tickets:
        ticket["messages"] = by_ticket.get(ticket["id"], [])
    return tickets


def create_ticket_internal(req: InternalTicketCreateRequest) -> dict:
    """Створити звернення в підтримку від клієнта вітрини з першим повідомленням."""
    with get_crm_connection() as conn, conn.transaction(), conn.cursor() as cur:
        cust = _upsert_customer_in_tx(
            cur,
            external_user_id=req.external_user_id,
            email=req.email,
            full_name=req.full_name,
            phone=req.phone,
            tier=req.tier,
        )
        priority = "high" if cust["tier"] == "vip" else "normal"
        cur.execute(
            """
            INSERT INTO crm_tickets (
                customer_id, external_order_id, subject, category, priority, status
            )
            VALUES (%s, %s, %s, %s, %s, 'open')
            RETURNING id, customer_id, external_order_id, subject, category,
                      priority, status, created_at, updated_at, resolved_at
            """,
            (
                cust["id"],
                req.external_order_id,
                req.subject,
                req.category,
                priority,
            ),
        )
        row = require_row(cur.fetchone(), "create_ticket_internal")
        cur.execute(
            """
            INSERT INTO crm_ticket_messages (
                ticket_id, sender_type, sender_name, body
            )
            VALUES (%s, 'customer', %s, %s)
            """,
            (row["id"], cust["full_name"], req.message),
        )
        ticket = {
            "id": row["id"],
            "customer_id": row["customer_id"],
            "external_user_id": cust["external_user_id"],
            "customer_email": cust["email"],
            "customer_name": cust["full_name"],
            "customer_tier": cust["tier"],
            "external_order_id": row["external_order_id"],
            "subject": row["subject"],
            "category": row["category"],
            "priority": row["priority"],
            "status": row["status"],
            "created_at": row["created_at"].isoformat(),
            "updated_at": row["updated_at"].isoformat(),
            "resolved_at": None,
        }
        _attach_ticket_messages(cur, [ticket])
    return {"ticket": ticket}


def list_customer_tickets_internal(external_user_id: int) -> dict:
    """Повернути всі тікети конкретного клієнта з повідомленнями (IDOR-safe)."""
    with get_crm_connection() as conn, conn.cursor() as cur:
        cur.execute(
            """
            SELECT t.id, t.customer_id, c.external_user_id, c.email AS customer_email,
                   c.full_name AS customer_name, c.tier AS customer_tier,
                   t.external_order_id, t.subject, t.category, t.priority,
                   t.status, t.created_at, t.updated_at, t.resolved_at
            FROM crm_tickets t
            JOIN crm_customers c ON c.id = t.customer_id
            WHERE c.external_user_id = %s
            ORDER BY t.updated_at DESC, t.id DESC
            LIMIT 30
            """,
            (external_user_id,),
        )
        tickets = [
            {
                "id": r["id"],
                "customer_id": r["customer_id"],
                "external_user_id": r["external_user_id"],
                "customer_email": r["customer_email"],
                "customer_name": r["customer_name"],
                "customer_tier": r["customer_tier"],
                "external_order_id": r["external_order_id"],
                "subject": r["subject"],
                "category": r["category"],
                "priority": r["priority"],
                "status": r["status"],
                "created_at": r["created_at"].isoformat(),
                "updated_at": r["updated_at"].isoformat(),
                "resolved_at": (
                    r["resolved_at"].isoformat() if r["resolved_at"] else None
                ),
            }
            for r in cur.fetchall()
        ]
        _attach_ticket_messages(cur, tickets)
    return {"tickets": tickets}


def add_customer_ticket_message_internal(
    ticket_id: int,
    req: InternalTicketReplyRequest,
) -> dict:
    """Додати повідомлення клієнта у його власний тікет (IDOR-safe)."""
    with get_crm_connection() as conn, conn.transaction(), conn.cursor() as cur:
        cur.execute(
            """
            SELECT t.id, t.status, c.external_user_id
            FROM crm_tickets t
            JOIN crm_customers c ON c.id = t.customer_id
            WHERE t.id = %s AND c.external_user_id = %s
            FOR UPDATE
            """,
            (ticket_id, req.external_user_id),
        )
        ticket = cur.fetchone()
        if ticket is None:
            raise CrmError("Тікет не знайдено або він належить іншому клієнту", 404)
        if ticket["status"] == "closed":
            raise CrmError("Тікет уже закрито — створіть нове звернення", 409)

        cur.execute(
            """
            INSERT INTO crm_ticket_messages (
                ticket_id, sender_type, sender_name, body
            )
            VALUES (%s, 'customer', %s, %s)
            RETURNING id, sender_type, sender_name, body, created_at
            """,
            (ticket_id, req.sender_name, req.body),
        )
        msg = require_row(cur.fetchone(), "add_customer_ticket_message")
        new_status = (
            "open" if ticket["status"] == "waiting_customer" else ticket["status"]
        )
        cur.execute(
            "UPDATE crm_tickets SET status = %s, updated_at = now() WHERE id = %s",
            (new_status, ticket_id),
        )
    return {
        "message": {
            "id": msg["id"],
            "sender_type": msg["sender_type"],
            "sender_name": msg["sender_name"],
            "body": msg["body"],
            "is_internal_note": False,
            "created_at": msg["created_at"].isoformat(),
        }
    }


def list_tickets_operator(
    *,
    status: str | None = None,
    priority: str | None = None,
    limit: int = 80,
) -> list[dict]:
    """Повернути чергу тікетів підтримки для операторів CORPUS CRM."""
    conditions: list[str] = ["TRUE"]
    params: list[object] = []
    if status in ("open", "in_progress", "waiting_customer", "resolved", "closed"):
        conditions.append("t.status = %s")
        params.append(status)
    if priority in ("low", "normal", "high", "urgent"):
        conditions.append("t.priority = %s")
        params.append(priority)
    params.append(limit)
    where_sql = " AND ".join(conditions)

    with get_crm_connection() as conn, conn.cursor() as cur:
        cur.execute(
            f"""
            SELECT t.id, t.customer_id, c.external_user_id, c.email AS customer_email,
                   c.full_name AS customer_name, c.tier AS customer_tier,
                   t.external_order_id, t.subject, t.category, t.priority,
                   t.status, op.full_name AS assigned_operator_name,
                   t.created_at, t.updated_at, t.resolved_at
            FROM crm_tickets t
            JOIN crm_customers c ON c.id = t.customer_id
            LEFT JOIN crm_operators op ON op.id = t.assigned_operator_id
            WHERE {where_sql}
            ORDER BY
                CASE t.status
                    WHEN 'open' THEN 0
                    WHEN 'in_progress' THEN 1
                    WHEN 'waiting_customer' THEN 2
                    WHEN 'resolved' THEN 3
                    ELSE 4
                END,
                t.updated_at DESC
            LIMIT %s
            """,
            params,
        )
        tickets = [
            {
                "id": r["id"],
                "customer_id": r["customer_id"],
                "external_user_id": r["external_user_id"],
                "customer_email": r["customer_email"],
                "customer_name": r["customer_name"],
                "customer_tier": r["customer_tier"],
                "external_order_id": r["external_order_id"],
                "subject": r["subject"],
                "category": r["category"],
                "priority": r["priority"],
                "status": r["status"],
                "assigned_operator_name": r["assigned_operator_name"],
                "created_at": r["created_at"].isoformat(),
                "updated_at": r["updated_at"].isoformat(),
                "resolved_at": (
                    r["resolved_at"].isoformat() if r["resolved_at"] else None
                ),
            }
            for r in cur.fetchall()
        ]
        _attach_ticket_messages(cur, tickets, include_internal=True)
    return tickets


def update_ticket_operator(
    ticket_id: int,
    operator: dict,
    req: TicketUpdateRequest,
) -> dict:
    """Оновити статус, пріоритет або призначеного оператора тікета."""
    assert_operator_permission(operator, "can_manage_tickets", "can_manage_deals")
    with get_crm_connection() as conn, conn.transaction(), conn.cursor() as cur:
        cur.execute(
            """
            SELECT id, customer_id, subject, priority, status, assigned_operator_id,
                   resolved_at
            FROM crm_tickets
            WHERE id = %s
            FOR UPDATE
            """,
            (ticket_id,),
        )
        ticket = cur.fetchone()
        if ticket is None:
            raise CrmError("Тікет не знайдено", 404)

        new_status = req.status if req.status is not None else ticket["status"]
        new_priority = req.priority if req.priority is not None else ticket["priority"]
        new_assigned = (
            operator["id"] if req.assign_to_me else ticket["assigned_operator_id"]
        )
        resolved_at = (
            datetime.now(UTC)
            if new_status in ("resolved", "closed") and ticket["resolved_at"] is None
            else ticket["resolved_at"]
        )
        cur.execute(
            """
            UPDATE crm_tickets
            SET status = %s,
                priority = %s,
                assigned_operator_id = %s,
                resolved_at = %s,
                updated_at = now()
            WHERE id = %s
            RETURNING id, status, priority, resolved_at, updated_at
            """,
            (new_status, new_priority, new_assigned, resolved_at, ticket_id),
        )
        row = require_row(cur.fetchone(), "update_ticket_operator")
    return {
        "ticket": {
            "id": row["id"],
            "status": row["status"],
            "priority": row["priority"],
            "resolved_at": (
                row["resolved_at"].isoformat() if row["resolved_at"] else None
            ),
            "updated_at": row["updated_at"].isoformat(),
        }
    }


def add_operator_ticket_message(
    ticket_id: int,
    operator: dict,
    body: str,
    *,
    is_internal_note: bool = False,
) -> dict:
    """Додати відповідь клієнту або внутрішню нотатку команди у тред тікета."""
    # 1. Перевіряємо RBAC-права оператора та блокуємо тікет FOR UPDATE
    assert_operator_permission(operator, "can_manage_tickets", "can_manage_deals")
    with get_crm_connection() as conn, conn.transaction(), conn.cursor() as cur:
        cur.execute(
            """
            SELECT id, customer_id, subject, status
            FROM crm_tickets
            WHERE id = %s
            FOR UPDATE
            """,
            (ticket_id,),
        )
        ticket = cur.fetchone()
        if ticket is None:
            raise CrmError("Тікет не знайдено", 404)

        # 2. Зберігаємо повідомлення з прапорцем is_internal_note та автором
        cur.execute(
            """
            INSERT INTO crm_ticket_messages (
                ticket_id, sender_type, sender_operator_id,
                sender_name, body, is_internal_note
            )
            VALUES (%s, 'operator', %s, %s, %s, %s)
            RETURNING id, sender_type, sender_name, body,
                      is_internal_note, created_at
            """,
            (
                ticket_id,
                operator["id"],
                operator["full_name"],
                body,
                is_internal_note,
            ),
        )
        msg = require_row(cur.fetchone(), "add_operator_ticket_message")

        # 3. Внутрішня нотатка не змінює статус і не створює клієнтських сповіщень
        if is_internal_note:
            next_status = ticket["status"]
            cur.execute(
                """
                UPDATE crm_tickets
                SET assigned_operator_id = COALESCE(assigned_operator_id, %s),
                    updated_at = now()
                WHERE id = %s
                """,
                (operator["id"], ticket_id),
            )
        else:
            next_status = (
                "waiting_customer"
                if ticket["status"] in ("open", "in_progress")
                else ticket["status"]
            )
            cur.execute(
                """
                UPDATE crm_tickets
                SET status = %s,
                    assigned_operator_id = COALESCE(assigned_operator_id, %s),
                    first_response_at = COALESCE(first_response_at, now()),
                    updated_at = now()
                WHERE id = %s
                """,
                (next_status, operator["id"], ticket_id),
            )
            _log_communication_in_tx(
                cur,
                customer_id=ticket["customer_id"],
                channel="in_app",
                template_key="ticket_reply",
                subject=(
                    f"Відповідь підтримки · Тікет №{ticket_id}: {ticket['subject']}"
                ),
                body=body,
            )
    return {
        "message": {
            "id": msg["id"],
            "sender_type": msg["sender_type"],
            "sender_name": msg["sender_name"],
            "body": msg["body"],
            "is_internal_note": bool(msg["is_internal_note"]),
            "created_at": msg["created_at"].isoformat(),
        },
        "ticket_status": next_status,
    }


def list_customer_notifications_internal(
    external_user_id: int,
    limit: int = 30,
) -> dict:
    """Повернути персональні сповіщення клієнта з crm_communications (IDOR-safe)."""
    with get_crm_connection() as conn, conn.cursor() as cur:
        cur.execute(
            """
            SELECT m.id, m.channel, m.template_key, m.subject, m.body,
                   m.status, m.created_at
            FROM crm_communications m
            JOIN crm_customers c ON c.id = m.customer_id
            WHERE c.external_user_id = %s
            ORDER BY m.created_at DESC, m.id DESC
            LIMIT %s
            """,
            (external_user_id, limit),
        )
        items = [
            {
                "id": r["id"],
                "channel": r["channel"],
                "template_key": r["template_key"],
                "subject": r["subject"],
                "body": r["body"],
                "status": r["status"],
                "created_at": r["created_at"].isoformat(),
            }
            for r in cur.fetchall()
        ]
    return {"notifications": items}


def list_back_in_stock_operator(
    *,
    status: str | None = None,
    limit: int = 100,
) -> list[dict]:
    """Повернути список підписок Back-in-Stock для операторів CORPUS CRM."""
    where_sql = (
        "WHERE b.status = %s" if status in ("active", "notified", "cancelled") else ""
    )
    params: list[object] = (
        [status, limit] if status in ("active", "notified", "cancelled") else [limit]
    )
    with get_crm_connection() as conn, conn.cursor() as cur:
        cur.execute(
            f"""
            SELECT b.id, b.customer_id, c.email AS customer_email,
                   c.full_name AS customer_name, b.variant_id, b.sku,
                   b.product_id, b.product_name, b.size, b.color,
                   b.status, b.created_at, b.notified_at
            FROM back_in_stock_subscriptions b
            JOIN crm_customers c ON c.id = b.customer_id
            {where_sql}
            ORDER BY CASE WHEN b.status = 'active' THEN 0 ELSE 1 END,
                     b.created_at DESC
            LIMIT %s
            """,
            params,
        )
        return [
            {
                "id": r["id"],
                "customer_id": r["customer_id"],
                "customer_email": r["customer_email"],
                "customer_name": r["customer_name"],
                "variant_id": r["variant_id"],
                "sku": r["sku"],
                "product_id": r["product_id"],
                "product_name": r["product_name"],
                "size": r["size"],
                "color": r["color"],
                "status": r["status"],
                "created_at": r["created_at"].isoformat(),
                "notified_at": (
                    r["notified_at"].isoformat() if r["notified_at"] else None
                ),
            }
            for r in cur.fetchall()
        ]


def list_communications_operator(limit: int = 80) -> list[dict]:
    """Повернути журнал комунікацій усіх клієнтів для операторів CORPUS CRM."""
    with get_crm_connection() as conn, conn.cursor() as cur:
        cur.execute(
            """
            SELECT m.id, m.customer_id, c.email AS customer_email,
                   c.full_name AS customer_name, m.channel, m.template_key,
                   m.subject, m.body, m.status, m.source_event_id, m.created_at
            FROM crm_communications m
            JOIN crm_customers c ON c.id = m.customer_id
            ORDER BY m.created_at DESC, m.id DESC
            LIMIT %s
            """,
            (limit,),
        )
        return [
            {
                "id": r["id"],
                "customer_id": r["customer_id"],
                "customer_email": r["customer_email"],
                "customer_name": r["customer_name"],
                "channel": r["channel"],
                "template_key": r["template_key"],
                "subject": r["subject"],
                "body": r["body"],
                "status": r["status"],
                "source_event_id": r["source_event_id"],
                "created_at": r["created_at"].isoformat(),
            }
            for r in cur.fetchall()
        ]
