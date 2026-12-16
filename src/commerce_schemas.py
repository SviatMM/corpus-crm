"""Pydantic v2 DTO-схеми v0.3.0: воронки, угоди, B2B, задачі, каталог PIM, теги."""

import re
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import Field, field_validator, model_validator

from schemas import CustomerSegment, CustomerTier, StrictBaseModel


def _ensure_utc(value: datetime | None) -> datetime | None:
    """Нормалізувати naive/aware datetime до timezone-aware UTC."""
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


PipelineType = Literal["b2c_vip", "b2b_wholesale", "preorder", "retention", "custom"]
StageType = Literal["open", "won", "lost"]
DealPriority = Literal["low", "normal", "high", "urgent"]
DealCurrency = Literal["UAH", "USD", "EUR"]
CompanyType = Literal[
    "showroom", "concept_store", "corporate", "media_stylist", "partner"
]
CompanyStatus = Literal["prospect", "active", "paused", "inactive"]
LifecycleStage = Literal["lead", "prospect", "customer", "vip", "evangelist", "churned"]
LeadSource = Literal[
    "storefront", "pos", "instagram", "showroom", "referral", "b2b", "other"
]
PreferredChannel = Literal["email", "telegram", "phone", "in_app", "sms"]
TaskType = Literal[
    "call", "email", "follow_up", "fitting", "b2b_proposal", "escalation", "other"
]
TaskStatus = Literal["todo", "in_progress", "overdue", "done", "cancelled"]
ActivityType = Literal[
    "call",
    "meeting",
    "fitting",
    "order_event",
    "stage_change",
    "vip_upgrade",
    "email",
    "system",
]
ActivityDirection = Literal["inbound", "outbound", "internal"]
TagCategory = Literal["segment", "interest", "risk", "b2b", "vip", "campaign"]
TemplateChannel = Literal["email", "in_app", "sms", "telegram"]
CatalogStatus = Literal["draft", "in_review", "published", "archived"]

_CODE_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
_TPL_KEY_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]*$")
_HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")


def _strip_required(value: str, *, min_len: int = 1) -> str:
    """Обрізати пробіли й перевірити мінімальну довжину непорожнього рядка."""
    clean = value.strip()
    if len(clean) < min_len:
        raise ValueError(f"Поле має містити щонайменше {min_len} символ(ів)")
    return clean


# --- 1. КАСТОМНІ ВОРОНКИ Й ЕТАПИ ---


class PipelineStageCreateRequest(StrictBaseModel):
    """Опис одного етапу при створенні кастомної воронки продажів."""

    code: str = Field(min_length=2, max_length=40)
    name: str = Field(min_length=1, max_length=120)
    sort_order: int = Field(gt=0, le=100)
    stage_type: StageType = "open"
    win_probability: int = Field(default=0, ge=0, le=100)
    sla_hours: int | None = Field(default=None, gt=0, le=2000)
    rotting_days: int | None = Field(default=None, gt=0, le=365)
    color_hex: str = Field(default="#475569", min_length=7, max_length=7)
    auto_actions: list[dict] = Field(default_factory=list, max_length=10)

    @field_validator("code")
    @classmethod
    def check_code(cls, value: str) -> str:
        """Нормалізувати й перевірити код етапу за chk_crm_stages_code."""
        clean = value.strip().lower()
        if not _CODE_RE.match(clean):
            raise ValueError("Код етапу має містити лише a-z, 0-9, _ або -")
        return clean

    @field_validator("name")
    @classmethod
    def check_name(cls, value: str) -> str:
        """Перевірити непорожність назви етапу."""
        return _strip_required(value)

    @field_validator("color_hex")
    @classmethod
    def check_color(cls, value: str) -> str:
        """Перевірити HEX-колір формату #RRGGBB."""
        clean = value.strip()
        if not _HEX_COLOR_RE.match(clean):
            raise ValueError("Колір має бути у форматі #RRGGBB")
        return clean


class PipelineCreateRequest(StrictBaseModel):
    """Запит на створення кастомної воронки з набором етапів."""

    code: str = Field(min_length=2, max_length=40)
    name: str = Field(min_length=2, max_length=120)
    description: str = Field(default="", max_length=400)
    pipeline_type: PipelineType = "custom"
    is_default: bool = False
    stages: list[PipelineStageCreateRequest] = Field(min_length=2, max_length=15)

    @field_validator("code")
    @classmethod
    def check_code(cls, value: str) -> str:
        """Перевірити код воронки за chk_crm_pipelines_code."""
        clean = value.strip().lower()
        if not _CODE_RE.match(clean):
            raise ValueError("Код воронки має містити лише a-z, 0-9, _ або -")
        return clean

    @field_validator("name")
    @classmethod
    def check_name(cls, value: str) -> str:
        """Перевірити непорожність назви воронки."""
        return _strip_required(value, min_len=2)

    @model_validator(mode="after")
    def check_unique_stage_codes_and_orders(self) -> "PipelineCreateRequest":
        """Гарантувати унікальність кодів і порядку етапів усередині воронки."""
        codes = [s.code for s in self.stages]
        orders = [s.sort_order for s in self.stages]
        if len(set(codes)) != len(codes):
            raise ValueError("Коди етапів у межах воронки не можуть повторюватися")
        if len(set(orders)) != len(orders):
            raise ValueError(
                "Порядкові номери sort_order етапів мають бути унікальними"
            )
        return self


# --- 2. УГОДИ ТА ПОЗИЦІЇ УГОД ---


class DealCreateRequest(StrictBaseModel):
    """Запит на створення нової комерційної угоди в обраній воронці."""

    pipeline_id: int | None = Field(default=None, gt=0)
    pipeline_code: str | None = Field(default=None, min_length=2, max_length=40)
    stage_id: int | None = Field(default=None, gt=0)
    customer_id: int = Field(gt=0)
    company_id: int | None = Field(default=None, gt=0)
    owner_operator_id: int | None = Field(default=None, gt=0)
    external_order_id: int | None = Field(default=None, gt=0)
    title: str = Field(min_length=2, max_length=200)
    currency: DealCurrency = "UAH"
    amount: Decimal = Field(
        default=Decimal("0.00"),
        ge=Decimal("0.00"),
        le=Decimal("9999999999.99"),
        allow_inf_nan=False,
    )
    priority: DealPriority = "normal"
    expected_close_date: date | None = None

    @field_validator("title")
    @classmethod
    def check_title(cls, value: str) -> str:
        """Перевірити непорожність назви угоди."""
        return _strip_required(value, min_len=2)

    @model_validator(mode="after")
    def check_pipeline_selector(self) -> "DealCreateRequest":
        """Вимагати pipeline_id або pipeline_code для однозначної прив'язки."""
        if self.pipeline_id is None and not self.pipeline_code:
            raise ValueError("Вкажіть pipeline_id або pipeline_code")
        return self


class DealUpdateRequest(StrictBaseModel):
    """Часткове оновлення реквізитів існуючої угоди."""

    title: str | None = Field(default=None, min_length=2, max_length=200)
    company_id: int | None = Field(default=None, gt=0)
    owner_operator_id: int | None = Field(default=None, gt=0)
    external_order_id: int | None = Field(default=None, gt=0)
    currency: DealCurrency | None = None
    amount: Decimal | None = Field(
        default=None,
        ge=Decimal("0.00"),
        le=Decimal("9999999999.99"),
        allow_inf_nan=False,
    )
    priority: DealPriority | None = None
    expected_close_date: date | None = None
    lost_reason: str | None = Field(default=None, max_length=300)
    note: str | None = Field(default=None, max_length=500)

    @field_validator("title")
    @classmethod
    def check_title(cls, value: str | None) -> str | None:
        """Перевірити непорожність назви, якщо вона передана."""
        return None if value is None else _strip_required(value, min_len=2)

    @field_validator("note")
    @classmethod
    def normalize_note(cls, value: str | None) -> str | None:
        """Очистити опційний коментар / наступний крок угоди."""
        if value is None:
            return None
        clean = value.strip()
        return clean or None


class DealMoveStageRequest(StrictBaseModel):
    """Запит на переміщення угоди на інший етап із аудитом та авто-діями."""

    stage_id: int = Field(gt=0)
    note: str | None = Field(default=None, max_length=500)
    lost_reason: str | None = Field(default=None, max_length=300)


class DealItemCreateRequest(StrictBaseModel):
    """Додавання товарної позиції (з RO-каталогу PIM або вручну) в угоду."""

    crm_variant_id: int | None = Field(default=None, gt=0)
    sku_snapshot: str | None = Field(default=None, min_length=1, max_length=64)
    product_name: str | None = Field(default=None, min_length=1, max_length=200)
    quantity: int = Field(default=1, ge=1, le=500)
    unit_price: Decimal | None = Field(
        default=None,
        gt=Decimal("0.00"),
        le=Decimal("99999999.99"),
        allow_inf_nan=False,
    )
    discount_percent: Decimal = Field(
        default=Decimal("0.00"),
        ge=Decimal("0.00"),
        le=Decimal("100.00"),
        allow_inf_nan=False,
    )

    @model_validator(mode="after")
    def check_source_fields(self) -> "DealItemCreateRequest":
        """Якщо crm_variant_id не задано, вимагати SKU, назву та ціну вручну."""
        if self.crm_variant_id is None and (
            not self.sku_snapshot or not self.product_name or self.unit_price is None
        ):
            raise ValueError(
                "Вкажіть crm_variant_id або вручну задайте "
                "sku_snapshot, product_name і unit_price"
            )
        return self


# --- 3. B2B-КОМПАНІЇ ТА ХОЛОДНІ КОНТАКТИ ---


class CompanyCreateRequest(StrictBaseModel):
    """Створення B2B-компанії (шоурум, концепт-стор, стиліст, партнер)."""

    name: str = Field(min_length=2, max_length=200)
    company_type: CompanyType = "showroom"
    tax_id: str | None = Field(default=None, min_length=4, max_length=32)
    city: str = Field(default="", max_length=120)
    website: str | None = Field(default=None, max_length=300)
    email: str | None = Field(default=None, min_length=5, max_length=254)
    phone: str | None = Field(default=None, max_length=32)
    owner_operator_id: int | None = Field(default=None, gt=0)
    status: CompanyStatus = "prospect"

    @field_validator("name")
    @classmethod
    def check_name(cls, value: str) -> str:
        """Перевірити непорожність назви компанії."""
        return _strip_required(value, min_len=2)

    @field_validator("website")
    @classmethod
    def check_website(cls, value: str | None) -> str | None:
        """Перевірити URL сайту компанії відповідно до chk_crm_companies_website."""
        if value is None or not value.strip():
            return None
        clean = value.strip()
        if not clean.startswith(("http://", "https://")):
            raise ValueError("URL сайту має починатися з http:// або https://")
        return clean

    @field_validator("email")
    @classmethod
    def check_email(cls, value: str | None) -> str | None:
        """Нормалізувати опційний email компанії."""
        if value is None or not value.strip():
            return None
        clean = value.strip().lower()
        if "@" not in clean:
            raise ValueError("Некоректний email компанії")
        return clean

    @field_validator("tax_id")
    @classmethod
    def check_tax_id(cls, value: str | None) -> str | None:
        """Очистити опційний ЄДРПОУ / ІПН компанії."""
        if value is None or not value.strip():
            return None
        return value.strip()


class CompanyUpdateRequest(StrictBaseModel):
    """Часткове оновлення B2B-компанії."""

    name: str | None = Field(default=None, min_length=2, max_length=200)
    company_type: CompanyType | None = None
    tax_id: str | None = Field(default=None, min_length=4, max_length=32)
    city: str | None = Field(default=None, max_length=120)
    website: str | None = Field(default=None, max_length=300)
    email: str | None = Field(default=None, min_length=5, max_length=254)
    phone: str | None = Field(default=None, max_length=32)
    owner_operator_id: int | None = Field(default=None, gt=0)
    status: CompanyStatus | None = None

    @field_validator("website")
    @classmethod
    def check_website(cls, value: str | None) -> str | None:
        """Перевірити URL сайту, якщо передано."""
        if value is None or not value.strip():
            return None
        clean = value.strip()
        if not clean.startswith(("http://", "https://")):
            raise ValueError("URL сайту має починатися з http:// або https://")
        return clean


class CustomerCreateRequest(StrictBaseModel):
    """Створення холодного B2B-ліда або контакту без акаунту в store_db."""

    email: str = Field(min_length=5, max_length=254)
    full_name: str = Field(min_length=2, max_length=200)
    phone: str | None = Field(default=None, max_length=32)
    city: str = Field(default="", max_length=120)
    company_id: int | None = Field(default=None, gt=0)
    owner_operator_id: int | None = Field(default=None, gt=0)
    lifecycle_stage: LifecycleStage = "lead"
    lead_source: LeadSource = "b2b"
    preferred_channel: PreferredChannel = "email"
    tier: CustomerTier = "standard"
    segment: CustomerSegment | None = None

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: str) -> str:
        """Нормалізувати email контакту до нижнього регістру."""
        clean = value.strip().lower()
        if "@" not in clean or len(clean) < 5:
            raise ValueError("Некоректний email клієнта")
        return clean

    @field_validator("full_name")
    @classmethod
    def check_full_name(cls, value: str) -> str:
        """Перевірити непорожність імені контакту."""
        return _strip_required(value, min_len=2)


# --- 4. ЗАДАЧІ З ЕСКАЛАЦІЄЮ ТА 360° АКТИВНОСТІ ---


class TaskCreateRequest(StrictBaseModel):
    """Створення задачі оператора з дедлайном і ескалацією."""

    title: str = Field(min_length=2, max_length=200)
    description: str = Field(default="", max_length=2000)
    task_type: TaskType = "follow_up"
    priority: DealPriority = "normal"
    assigned_operator_id: int | None = Field(default=None, gt=0)
    escalate_to_operator_id: int | None = Field(default=None, gt=0)
    customer_id: int | None = Field(default=None, gt=0)
    company_id: int | None = Field(default=None, gt=0)
    deal_id: int | None = Field(default=None, gt=0)
    ticket_id: int | None = Field(default=None, gt=0)
    due_at: datetime
    reminder_at: datetime | None = None

    @field_validator("title")
    @classmethod
    def check_title(cls, value: str) -> str:
        """Перевірити непорожність заголовка задачі."""
        return _strip_required(value, min_len=2)

    @field_validator("due_at", "reminder_at")
    @classmethod
    def normalize_datetimes(cls, value: datetime | None) -> datetime | None:
        """Нормалізувати naive/aware дедлайн і нагадування до UTC."""
        return _ensure_utc(value)

    @model_validator(mode="after")
    def check_reminder_le_due(self) -> "TaskCreateRequest":
        """Гарантувати reminder_at <= due_at згідно з chk_crm_tasks_reminder_le_due."""
        if self.reminder_at is not None and self.reminder_at > self.due_at:
            raise ValueError("Час нагадування reminder_at не може бути пізніше due_at")
        return self


class TaskUpdateRequest(StrictBaseModel):
    """Часткове оновлення задачі (статус, пріоритет, виконавець, дедлайн)."""

    title: str | None = Field(default=None, min_length=2, max_length=200)
    description: str | None = Field(default=None, max_length=2000)
    priority: DealPriority | None = None
    status: TaskStatus | None = None
    assigned_operator_id: int | None = Field(default=None, gt=0)
    escalate_to_operator_id: int | None = Field(default=None, gt=0)
    due_at: datetime | None = None
    reminder_at: datetime | None = None

    @field_validator("due_at", "reminder_at")
    @classmethod
    def normalize_datetimes(cls, value: datetime | None) -> datetime | None:
        """Нормалізувати naive/aware дедлайн і нагадування до UTC."""
        return _ensure_utc(value)

    @model_validator(mode="after")
    def check_reminder_le_due(self) -> "TaskUpdateRequest":
        """Перевірити reminder_at <= due_at, якщо обидва поля передано в запиті."""
        if (
            self.due_at is not None
            and self.reminder_at is not None
            and self.reminder_at > self.due_at
        ):
            raise ValueError("Час нагадування reminder_at не може бути пізніше due_at")
        return self


class ActivityCreateRequest(StrictBaseModel):
    """Запис події 360° Timeline клієнта (дзвінок, примірка, зустріч, лист)."""

    activity_type: ActivityType = "call"
    direction: ActivityDirection = "outbound"
    subject: str = Field(min_length=2, max_length=200)
    details: str = Field(default="", max_length=2000)
    company_id: int | None = Field(default=None, gt=0)
    deal_id: int | None = Field(default=None, gt=0)
    duration_seconds: int | None = Field(default=None, ge=0, le=86400)
    occurred_at: datetime | None = None

    @field_validator("subject")
    @classmethod
    def check_subject(cls, value: str) -> str:
        """Перевірити непорожність теми активності."""
        return _strip_required(value, min_len=2)

    @field_validator("occurred_at")
    @classmethod
    def normalize_occurred_at(cls, value: datetime | None) -> datetime | None:
        """Нормалізувати часову мітку події до UTC."""
        return _ensure_utc(value)


# --- 5. READ-ONLY ПРОЄКЦІЯ КАТАЛОГУ PIM ---


class CatalogVariantSyncItem(StrictBaseModel):
    """Знімок одного SKU-варіанту для Read-Only проєкції в crm_catalog_variants."""

    external_variant_id: int = Field(gt=0)
    sku: str = Field(min_length=1, max_length=64)
    size: str = Field(min_length=1, max_length=40)
    color: str = Field(min_length=1, max_length=80)
    unit_price: Decimal = Field(
        gt=Decimal("0.00"),
        le=Decimal("99999999.99"),
        allow_inf_nan=False,
    )
    total_available_qty: int = Field(default=0, ge=0)
    is_active: bool = True


class CatalogProductSyncItem(StrictBaseModel):
    """Знімок одного товару PIM для Read-Only проєкції в crm_catalog_products."""

    external_product_id: int = Field(gt=0)
    slug: str = Field(min_length=2, max_length=120)
    name: str = Field(min_length=1, max_length=200)
    brand: str = Field(default="CORPUS TERRAE", min_length=1, max_length=120)
    category_name: str = Field(default="", max_length=120)
    collection_code: str | None = Field(default=None, max_length=40)
    status: CatalogStatus = "published"
    image_url: str | None = Field(default=None, max_length=500)
    variants: list[CatalogVariantSyncItem] = Field(default_factory=list, max_length=100)


class CatalogSyncRequest(StrictBaseModel):
    """Пакетна синхронізація Read-Only каталогу PIM із corpus-store."""

    products: list[CatalogProductSyncItem] = Field(max_length=500)


# --- 6. ДОВІДНИКИ: 3NF ТЕГИ ТА ШАБЛОНИ ПОВІДОМЛЕНЬ ---


class TagCreateRequest(StrictBaseModel):
    """Створення 3NF-тегу в довіднику crm_tags."""

    slug: str = Field(min_length=2, max_length=60)
    name: str = Field(min_length=1, max_length=80)
    category: TagCategory = "segment"
    color_hex: str = Field(default="#6b7280", min_length=7, max_length=7)

    @field_validator("slug")
    @classmethod
    def check_slug(cls, value: str) -> str:
        """Перевірити slug тегу за chk_crm_tags_slug."""
        clean = value.strip().lower()
        if not _CODE_RE.match(clean):
            raise ValueError("Slug тегу має містити лише a-z, 0-9, _ або -")
        return clean

    @field_validator("name")
    @classmethod
    def check_name(cls, value: str) -> str:
        """Перевірити непорожність назви тегу."""
        return _strip_required(value)

    @field_validator("color_hex")
    @classmethod
    def check_color(cls, value: str) -> str:
        """Перевірити HEX-колір тегу."""
        clean = value.strip()
        if not _HEX_COLOR_RE.match(clean):
            raise ValueError("Колір має бути у форматі #RRGGBB")
        return clean


class TemplateCreateRequest(StrictBaseModel):
    """Створення шаблону комунікації в crm_message_templates."""

    template_key: str = Field(min_length=2, max_length=80)
    channel: TemplateChannel = "email"
    name: str = Field(min_length=2, max_length=120)
    subject_template: str = Field(min_length=2, max_length=240)
    body_template: str = Field(min_length=2, max_length=4000)

    @field_validator("template_key")
    @classmethod
    def check_key(cls, value: str) -> str:
        """Перевірити ключ шаблону за chk_crm_tpl_key."""
        clean = value.strip().lower()
        if not _TPL_KEY_RE.match(clean):
            raise ValueError("Ключ шаблону має містити лише a-z, 0-9, _, . або -")
        return clean

    @field_validator("name", "subject_template", "body_template")
    @classmethod
    def check_non_empty(cls, value: str) -> str:
        """Перевірити непорожність назви, теми та тіла шаблону."""
        return _strip_required(value, min_len=2)


class TemplateUpdateRequest(StrictBaseModel):
    """Часткове оновлення шаблону комунікації."""

    channel: TemplateChannel | None = None
    name: str | None = Field(default=None, min_length=2, max_length=120)
    subject_template: str | None = Field(default=None, min_length=2, max_length=240)
    body_template: str | None = Field(default=None, min_length=2, max_length=4000)
    is_active: bool | None = None
