"""Pydantic v2 DTO-схеми CORPUS CRM (синхронізовані з chk_crm_* у schema.sql)."""

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


def _ensure_utc(value: datetime | None) -> datetime | None:
    """Нормалізувати naive/aware datetime до timezone-aware UTC."""
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


CustomerTier = Literal["standard", "vip"]
CustomerSegment = Literal["new", "active", "vip", "at_risk"]
LifecycleStage = Literal["lead", "prospect", "customer", "vip", "evangelist", "churned"]
LeadSource = Literal[
    "storefront", "pos", "instagram", "showroom", "referral", "b2b", "other"
]
PreferredChannel = Literal["email", "telegram", "phone", "in_app", "sms"]
TicketCategory = Literal["order", "delivery", "sizing", "payment", "return", "other"]
TicketPriority = Literal["low", "normal", "high", "urgent"]
TicketStatus = Literal["open", "in_progress", "waiting_customer", "resolved", "closed"]


class StrictBaseModel(BaseModel):
    """Базова схема із забороною зайвих полів (захист від Mass Assignment)."""

    model_config = ConfigDict(extra="forbid")


class OperatorLoginRequest(StrictBaseModel):
    """Запит входу оператора CORPUS CRM за email і паролем."""

    email: str = Field(min_length=5, max_length=254)
    password: str = Field(min_length=4, max_length=128)

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: str) -> str:
        """Нормалізувати email оператора до нижнього регістру."""
        clean = value.strip().lower()
        if "@" not in clean or len(clean) < 5:
            raise ValueError("Некоректний email оператора")
        return clean


class CustomerUpdateRequest(StrictBaseModel):
    """Часткове оновлення 3NF-тегів, сегменту, B2B-прив'язки або VIP клієнта."""

    tier: CustomerTier | None = None
    segment: CustomerSegment | None = None
    lifecycle_stage: LifecycleStage | None = None
    lead_source: LeadSource | None = None
    preferred_channel: PreferredChannel | None = None
    city: str | None = Field(default=None, max_length=120)
    company_id: int | None = Field(default=None, gt=0)
    owner_operator_id: int | None = Field(default=None, gt=0)
    tags: list[str] | None = Field(default=None, max_length=20)

    @field_validator("tags")
    @classmethod
    def clean_tags(cls, value: list[str] | None) -> list[str] | None:
        """Очистити й дедуплікувати теги клієнта (до 32 символів кожен)."""
        if value is None:
            return None
        cleaned: list[str] = []
        seen: set[str] = set()
        for raw in value:
            tag = raw.strip()
            if not tag:
                continue
            if len(tag) > 32:
                raise ValueError("Довжина тегу не може перевищувати 32 символи")
            key = tag.lower()
            if key not in seen:
                seen.add(key)
                cleaned.append(tag)
        return cleaned


class CustomerNoteCreateRequest(StrictBaseModel):
    """Схема створення менеджерської нотатки в 360°-картці клієнта."""

    body: str = Field(min_length=1, max_length=2000)
    is_pinned: bool = False

    @field_validator("body")
    @classmethod
    def strip_body(cls, value: str) -> str:
        """Перевірити непорожність тексту нотатки."""
        clean = value.strip()
        if not clean:
            raise ValueError("Текст нотатки не може бути порожнім")
        return clean


class TicketUpdateRequest(StrictBaseModel):
    """Оновлення статусу або пріоритету тікета оператором CRM."""

    status: TicketStatus | None = None
    priority: TicketPriority | None = None
    assign_to_me: bool = False


class TicketMessageCreateRequest(StrictBaseModel):
    """Повідомлення або внутрішня нотатка у треді тікета підтримки."""

    body: str = Field(min_length=1, max_length=3000)
    is_internal_note: bool = False

    @field_validator("body")
    @classmethod
    def strip_body(cls, value: str) -> str:
        """Перевірити непорожність тексту відповіді."""
        clean = value.strip()
        if not clean:
            raise ValueError("Повідомлення не може бути порожнім")
        return clean


class InternalBackInStockRequest(StrictBaseModel):
    """Service-to-service запит підписки клієнта на появу SKU в наявності."""

    external_user_id: int = Field(gt=0)
    email: str = Field(min_length=5, max_length=254)
    full_name: str = Field(min_length=1, max_length=200)
    phone: str | None = Field(default=None, max_length=32)
    tier: CustomerTier = "standard"
    variant_id: int = Field(gt=0)
    sku: str = Field(min_length=1, max_length=64)
    product_id: int = Field(gt=0)
    product_name: str = Field(min_length=1, max_length=200)
    size: str = Field(min_length=1, max_length=40)
    color: str = Field(min_length=1, max_length=80)


class InternalTicketCreateRequest(StrictBaseModel):
    """Service-to-service запит створення тікета клієнтом із вітрини."""

    external_user_id: int = Field(gt=0)
    email: str = Field(min_length=5, max_length=254)
    full_name: str = Field(min_length=1, max_length=200)
    phone: str | None = Field(default=None, max_length=32)
    tier: CustomerTier = "standard"
    external_order_id: int | None = Field(default=None, gt=0)
    subject: str = Field(min_length=2, max_length=200)
    category: TicketCategory = "order"
    message: str = Field(min_length=2, max_length=3000)

    @field_validator("subject", "message")
    @classmethod
    def check_non_empty(cls, value: str) -> str:
        """Очистити й перевірити непорожність теми й повідомлення тікета."""
        clean = value.strip()
        if len(clean) < 2:
            raise ValueError("Поле має містити щонайменше 2 символи")
        return clean


class InternalTicketReplyRequest(StrictBaseModel):
    """Service-to-service повідомлення клієнта в існуючий власний тікет."""

    external_user_id: int = Field(gt=0)
    sender_name: str = Field(min_length=1, max_length=160)
    body: str = Field(min_length=1, max_length=3000)


class BackfillCustomerItem(StrictBaseModel):
    """Знімок одного історичного клієнта для ідемпотентного backfill у CRM."""

    external_user_id: int = Field(gt=0)
    email: str = Field(min_length=5, max_length=254)
    full_name: str = Field(min_length=1, max_length=200)
    phone: str | None = Field(default=None, max_length=32)
    tier: CustomerTier = "standard"
    orders_count: int = Field(default=0, ge=0)
    paid_orders_count: int = Field(default=0, ge=0)
    lifetime_value: Decimal = Field(
        default=Decimal("0.00"),
        ge=Decimal("0.00"),
        le=Decimal("9999999999.99"),
        allow_inf_nan=False,
    )
    last_order_at: datetime | None = None

    @field_validator("last_order_at")
    @classmethod
    def normalize_last_order_at(cls, value: datetime | None) -> datetime | None:
        """Нормалізувати часову мітку останнього замовлення до UTC."""
        return _ensure_utc(value)


class BackfillSyncRequest(StrictBaseModel):
    """Пакетний запит синхронізації клієнтів і LTV із store_db."""

    customers: list[BackfillCustomerItem] = Field(max_length=1000)


class BackfillOrderItem(StrictBaseModel):
    """Знімок одного історичного замовлення для CQRS-проєкції crm_orders."""

    external_order_id: int = Field(gt=0)
    external_user_id: int | None = Field(default=None, gt=0)
    customer_email: str = Field(default="", max_length=254)
    customer_name: str | None = Field(default=None, max_length=200)
    status: str = Field(min_length=1, max_length=40)
    payment_status: str = Field(default="pending", min_length=1, max_length=32)
    channel: str = Field(default="web", min_length=1, max_length=32)
    total: Decimal = Field(
        default=Decimal("0.00"),
        ge=Decimal("0.00"),
        le=Decimal("9999999999.99"),
        allow_inf_nan=False,
    )
    tracking_number: str | None = Field(default=None, max_length=120)
    items_summary: list[dict[str, Any]] = Field(default_factory=list, max_length=500)
    ordered_at: datetime | None = None

    @field_validator("customer_email")
    @classmethod
    def normalize_customer_email(cls, value: str) -> str:
        """Нормалізувати email клієнта замовлення до нижнього регістру."""
        return value.strip().lower()

    @field_validator("status")
    @classmethod
    def normalize_status(cls, value: str) -> str:
        """Очистити й перевірити непорожність статусу замовлення."""
        clean = value.strip().lower()
        if not clean:
            raise ValueError("Статус замовлення не може бути порожнім")
        return clean

    @field_validator("ordered_at")
    @classmethod
    def normalize_ordered_at(cls, value: datetime | None) -> datetime | None:
        """Нормалізувати часову мітку оформлення замовлення до UTC."""
        return _ensure_utc(value)


class OrdersBackfillSyncRequest(StrictBaseModel):
    """Пакетний запит ідемпотентного backfill замовлень із store_db у crm_orders."""

    orders: list[BackfillOrderItem] = Field(max_length=1000)


class BackfillSupplyShipmentItem(StrictBaseModel):
    """Знімок однієї поставки (PO) або погрузки (Transfer) для crm_supply_shipments."""

    shipment_kind: Literal["purchase_order", "stock_transfer"]
    external_id: int = Field(gt=0)
    reference_code: str = Field(min_length=2, max_length=40)
    status: Literal[
        "draft", "ordered", "created", "in_transit", "received", "cancelled"
    ]
    origin_name: str = Field(min_length=1, max_length=200)
    origin_country: str = Field(default="", max_length=120)
    destination_name: str = Field(min_length=1, max_length=200)
    destination_city: str = Field(default="", max_length=120)
    total_units: int = Field(default=0, ge=0)
    total_cost_usd: Decimal = Field(
        default=Decimal("0.00"),
        ge=Decimal("0.00"),
        le=Decimal("9999999999.99"),
        allow_inf_nan=False,
    )
    currency: Literal["USD", "EUR", "UAH"] = "USD"
    notes: str = Field(default="", max_length=500)
    created_by_name: str = Field(default="", max_length=200)
    items_summary: list[dict[str, Any]] = Field(default_factory=list, max_length=500)
    ordered_at: datetime | None = None
    expected_arrival_at: datetime | None = None
    received_at: datetime | None = None

    @field_validator("ordered_at", "expected_arrival_at", "received_at")
    @classmethod
    def normalize_supply_timestamps(cls, value: datetime | None) -> datetime | None:
        """Нормалізувати часові мітки поставки до UTC."""
        return _ensure_utc(value)


class SupplyBackfillSyncRequest(StrictBaseModel):
    """Пакетний запит ідемпотентного backfill поставок і погрузок у CRM."""

    shipments: list[BackfillSupplyShipmentItem] = Field(max_length=1000)
