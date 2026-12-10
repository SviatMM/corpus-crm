"""Юніт-тести CORPUS CRM v0.3.0: Decimal-математика позицій, 3NF-слаги, RBAC і DTO."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from pydantic import ValidationError

from commerce_schemas import (
    CatalogVariantSyncItem,
    CompanyCreateRequest,
    DealCreateRequest,
    DealItemCreateRequest,
    DealUpdateRequest,
    PipelineCreateRequest,
    PipelineStageCreateRequest,
    TagCreateRequest,
    TaskCreateRequest,
    TaskUpdateRequest,
)
from commerce_service import (
    calculate_deal_item_total,
    normalize_tag_slug,
    require_permission,
)
from service import CrmError

# --- 1. DECIMAL-МАТЕМАТИКА ПОЗИЦІЙ УГОДИ (chk_crm_deal_items_total_math) ---


@pytest.mark.parametrize(
    ("unit_price", "quantity", "discount", "expected"),
    [
        (Decimal("7400.00"), 1, Decimal("0.00"), Decimal("7400.00")),
        (Decimal("7400.00"), 2, Decimal("10.00"), Decimal("13320.00")),
        (Decimal("3999.99"), 3, Decimal("15.50"), Decimal("10139.97")),
        (Decimal("1250.55"), 1, Decimal("33.33"), Decimal("833.74")),
        (Decimal("5000.00"), 4, Decimal("100.00"), Decimal("0.00")),
    ],
)
def test_calculate_deal_item_total_decimal_precision(
    unit_price: Decimal,
    quantity: int,
    discount: Decimal,
    expected: Decimal,
) -> None:
    """Формула позиції угоди строго відповідає PostgreSQL ROUND(..., 2) у Decimal."""
    assert calculate_deal_item_total(unit_price, quantity, discount) == expected


def test_calculate_deal_item_total_rejects_invalid_bounds() -> None:
    """Нульова ціна, вихід кількості або знижки за межі кидають CrmError 400."""
    with pytest.raises(CrmError):
        calculate_deal_item_total(Decimal("0.00"), 1, Decimal("0.00"))
    with pytest.raises(CrmError):
        calculate_deal_item_total(Decimal("100.00"), 0, Decimal("0.00"))
    with pytest.raises(CrmError):
        calculate_deal_item_total(Decimal("100.00"), 1, Decimal("101.00"))


# --- 2. НОРМАЛІЗАЦІЯ 3NF-СЛАГІВ ТЕГІВ ---


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("VIP Client", "vip-client"),
        ("  outerwear_fan  ", "outerwear_fan"),
        ("Київ Шоурум", "kyyiv-shourum"),
        ("Пальто 2026!", "palto-2026"),
        ("x", "t-x"),
    ],
)
def test_normalize_tag_slug_matches_db_constraint(raw: str, expected: str) -> None:
    """Нормалізований slug завжди відповідає ^[a-z0-9][a-z0-9_-]*$ (2..60)."""
    slug = normalize_tag_slug(raw)
    assert slug == expected
    assert 2 <= len(slug) <= 60


# --- 3. 3NF RBAC (crm_roles PERMISSIONS) ---


def test_require_permission_enforces_crm_roles_matrix() -> None:
    """Права ролей із crm_roles блокують заборонені дії з HTTP 403."""
    admin = {"role": "admin", "permissions": {"is_admin": True}}
    lead = {
        "role": "sales_lead",
        "permissions": {
            "is_admin": False,
            "can_manage_pipelines": True,
            "can_manage_deals": True,
            "can_escalate_tasks": True,
        },
    }
    support = {
        "role": "support",
        "permissions": {
            "is_admin": False,
            "can_manage_pipelines": False,
            "can_manage_deals": False,
            "can_escalate_tasks": False,
        },
    }

    # 1. Admin і sales_lead проходять дозволені перевірки
    require_permission(admin, "can_manage_pipelines")
    require_permission(lead, "can_manage_pipelines")
    require_permission(lead, "can_escalate_tasks")

    # 2. Support отримує 403 на керування воронками, угодами та ескалацію
    for perm in ("can_manage_pipelines", "can_manage_deals", "can_escalate_tasks"):
        with pytest.raises(CrmError) as exc_info:
            require_permission(support, perm)
        assert exc_info.value.status_code == 403


# --- 4. PYDANTIC V2 DTO ВАЛІДАЦІЯ (EXTRA=FORBID ТА CROSS-FIELD) ---


def test_commerce_schemas_strict_validation() -> None:
    """Схеми v0.3.0 відхиляють дублікати етапів, зайві поля й порушення дедлайнів."""
    now = datetime.now(UTC)

    # 1. Валідна воронка та задача проходять перевірку
    pipe = PipelineCreateRequest(
        code="custom_vip",
        name="Приватні покази",
        stages=[
            PipelineStageCreateRequest(code="lead", name="Запит", sort_order=1),
            PipelineStageCreateRequest(
                code="won",
                name="Оплачено",
                sort_order=2,
                stage_type="won",
                win_probability=100,
            ),
        ],
    )
    assert len(pipe.stages) == 2

    task = TaskCreateRequest(
        title="Уточнити заміри",
        due_at=now + timedelta(hours=24),
        reminder_at=now + timedelta(hours=12),
    )
    assert task.task_type == "follow_up"

    # 2. Дублікат sort_order або code етапів відхиляється
    with pytest.raises(ValidationError):
        PipelineCreateRequest(
            code="bad_pipe",
            name="Bad",
            stages=[
                PipelineStageCreateRequest(code="s1", name="A", sort_order=1),
                PipelineStageCreateRequest(code="s2", name="B", sort_order=1),
            ],
        )

    # 3. Угода без pipeline_id і без pipeline_code — ValidationError
    with pytest.raises(ValidationError):
        DealCreateRequest(customer_id=1, title="Тестова угода")

    # 4. Позиція угоди без crm_variant_id і без ручної ціни — ValidationError
    with pytest.raises(ValidationError):
        DealItemCreateRequest(quantity=2)

    # 5. Нагадування пізніше дедлайну (reminder_at > due_at) — ValidationError
    with pytest.raises(ValidationError):
        TaskCreateRequest(
            title="Поганий дедлайн",
            due_at=now + timedelta(hours=2),
            reminder_at=now + timedelta(hours=5),
        )

    # 6. Небезпечний URL сайту компанії та зайве поле (Mass Assignment)
    with pytest.raises(ValidationError):
        CompanyCreateRequest(name="Bad Site", website="javascript:alert(1)")
    with pytest.raises(ValidationError):
        TagCreateRequest(
            slug="valid-tag",
            name="Valid",
            extra_hack=True,  # type: ignore[call-arg]
        )


def test_commerce_schemas_reject_inf_nan_overflow_and_normalize_naive_dates() -> None:
    """Грошові DTO блокують NaN/Infinity/переповнення, а дати нормалізуються в UTC."""
    # 1. NaN, Infinity та переповнення NUMERIC відхиляються ValidationError
    for bad_amount in (
        Decimal("Infinity"),
        Decimal("-Infinity"),
        Decimal("NaN"),
        Decimal("10000000000.00"),
    ):
        with pytest.raises(ValidationError):
            DealCreateRequest(
                pipeline_id=1, customer_id=1, title="Deal", amount=bad_amount
            )
        with pytest.raises(ValidationError):
            DealUpdateRequest(amount=bad_amount)

    for bad_price in (Decimal("Infinity"), Decimal("NaN"), Decimal("100000000.00")):
        with pytest.raises(ValidationError):
            DealItemCreateRequest(
                sku_snapshot="CT-1",
                product_name="Coat",
                unit_price=bad_price,
            )
        with pytest.raises(ValidationError):
            CatalogVariantSyncItem(
                external_variant_id=1,
                sku="CT-1",
                size="M",
                color="Black",
                unit_price=bad_price,
            )

    with pytest.raises(CrmError):
        calculate_deal_item_total(Decimal("Infinity"), 1, Decimal("0.00"))
    with pytest.raises(CrmError):
        calculate_deal_item_total(Decimal("100.00"), 1, Decimal("NaN"))

    # 2. Змішані naive та aware дати коректно нормалізуються в UTC без TypeError
    aware_due = datetime(2026, 12, 15, 14, 0, tzinfo=UTC)
    naive_rem_ok = datetime(2026, 12, 15, 12, 0, tzinfo=UTC).replace(tzinfo=None)
    naive_rem_late = datetime(2026, 12, 15, 16, 0, tzinfo=UTC).replace(tzinfo=None)

    valid_task = TaskCreateRequest(
        title="Перевірити примірку",
        due_at=aware_due,
        reminder_at=naive_rem_ok,
    )
    assert valid_task.due_at.tzinfo == UTC
    assert valid_task.reminder_at is not None
    assert valid_task.reminder_at.tzinfo == UTC

    with pytest.raises(ValidationError):
        TaskCreateRequest(
            title="Пізнє нагадування",
            due_at=aware_due,
            reminder_at=naive_rem_late,
        )

    upd = TaskUpdateRequest(due_at=aware_due, reminder_at=naive_rem_ok)
    assert upd.reminder_at is not None
    assert upd.reminder_at.tzinfo == UTC
    with pytest.raises(ValidationError):
        TaskUpdateRequest(due_at=aware_due, reminder_at=naive_rem_late)
