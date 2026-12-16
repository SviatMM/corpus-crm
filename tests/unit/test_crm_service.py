"""Автономні юніт-тести мікросервісу CORPUS CRM: криптографія, VIP Decimal і DTO."""

import time
from decimal import Decimal

import pytest
from pydantic import ValidationError

from config import CrmSettings, load_crm_settings
from crypto import (
    generate_session_token,
    hash_password,
    hash_session_token,
    sign_timestamped_payload,
    verify_password,
    verify_service_key,
    verify_timestamped_signature,
)
from schemas import (
    BackfillCustomerItem,
    CustomerNoteCreateRequest,
    CustomerUpdateRequest,
    OperatorLoginRequest,
    TicketMessageCreateRequest,
    TicketUpdateRequest,
)
from service import (
    CrmError,
    _build_operator_permissions,
    _derive_order_fulfillment_label,
    assert_operator_permission,
    compute_customer_metrics,
)

# --- 1. КРИПТОГРАФІЯ: PBKDF2, СЕСІЇ, SERVICE KEY ТА TIMESTAMP-HMAC ---


def test_crm_password_hash_and_verify_roundtrip() -> None:
    """Перевіряємо PBKDF2-HMAC-SHA256 хешування та верифікацію пароля оператора."""
    # 1. Хешуємо пароль і перевіряємо версіонований формат pbkdf2_sha256$600000$...
    stored = hash_password("StrongCrmPass!2026")
    assert stored.startswith("pbkdf2_sha256$600000$")

    # 2. Правильний пароль проходить, хибний або зіпсований хеш відхиляються
    assert verify_password("StrongCrmPass!2026", stored) is True
    assert verify_password("WrongPassword", stored) is False
    assert verify_password("StrongCrmPass!2026", "broken_hash") is False


def test_crm_session_token_and_service_key_helpers() -> None:
    """Перевіряємо генерацію сесійного токена й constant-time перевірку API-ключа."""
    # 1. Сирий токен починається з crm_, а його хеш детермінований (SHA-256)
    raw_token, token_hash = generate_session_token()
    assert raw_token.startswith("crm_")
    assert len(token_hash) == 64
    assert hash_session_token(raw_token) == token_hash

    # 2. Перевірка ключа відхиляє порожні й змінені значення
    assert verify_service_key("cc_live_key_1234", "cc_live_key_1234") is True
    assert verify_service_key("cc_live_key_1234", "cc_live_key_1235") is False
    assert verify_service_key("", "") is False


@pytest.mark.parametrize(
    ("skew_seconds", "tamper_body", "expected"),
    [
        (0, False, True),
        (299, False, True),
        (-299, False, True),
        (301, False, False),
        (-301, False, False),
        (0, True, False),
    ],
)
def test_crm_timestamped_hmac_anti_replay(
    skew_seconds: int,
    tamper_body: bool,
    expected: bool,
) -> None:
    """Перевіряємо Timestamp-HMAC підпис та anti-replay вікно ±300 с."""
    # 1. Підписуємо тіло події з фіксованою міткою часу
    secret = "test_crm_shared_secret_123456"
    now_ts = int(time.time())
    event_ts = now_ts + skew_seconds
    raw_body = b'{"event_type":"customer.vip_upgraded","external_user_id":42}'
    signature = sign_timestamped_payload(raw_body, str(event_ts), secret)

    # 2. Перевіряємо верифікацію з урахуванням зсуву часу та підміни тіла
    checked_body = raw_body + b" " if tamper_body else raw_body
    assert (
        verify_timestamped_signature(
            checked_body, str(event_ts), signature, secret, now_ts=now_ts
        )
        is expected
    )


def test_crm_hmac_rejects_malformed_headers() -> None:
    """Некоректний timestamp або відсутній префікс sha256= завжди відхиляються."""
    raw = b'{"ok":true}'
    secret = "test_crm_shared_secret_123456"
    assert verify_timestamped_signature(raw, "not-a-ts", "sha256=abc", secret) is False
    assert (
        verify_timestamped_signature(raw, str(int(time.time())), "md5=abc", secret)
        is False
    )
    assert verify_timestamped_signature(raw, "", "", secret) is False


# --- 2. БІЗНЕС-ЛОГІКА LTV / AOV / VIP У DECIMAL ---


@pytest.mark.parametrize(
    (
        "ltv",
        "paid_orders",
        "current_tier",
        "exp_aov",
        "exp_tier",
        "exp_segment",
        "exp_promoted",
    ),
    [
        (Decimal("0.00"), 0, "standard", Decimal("0.00"), "standard", "new", False),
        (
            Decimal("12450.50"),
            1,
            "standard",
            Decimal("12450.50"),
            "standard",
            "active",
            False,
        ),
        (
            Decimal("24999.99"),
            2,
            "standard",
            Decimal("12500.00"),
            "standard",
            "active",
            False,
        ),
        (
            Decimal("25000.00"),
            2,
            "standard",
            Decimal("12500.00"),
            "vip",
            "vip",
            True,
        ),
        (
            Decimal("9000.00"),
            3,
            "standard",
            Decimal("3000.00"),
            "vip",
            "vip",
            True,
        ),
        (
            Decimal("30000.00"),
            4,
            "vip",
            Decimal("7500.00"),
            "vip",
            "vip",
            False,
        ),
    ],
)
def test_compute_customer_metrics_vip_boundaries(
    ltv: Decimal,
    paid_orders: int,
    current_tier: str,
    exp_aov: Decimal,
    exp_tier: str,
    exp_segment: str,
    exp_promoted: bool,
) -> None:
    """Перевіряємо точні межі VIP (24999.99 vs 25000.00 і 2 vs 3 замовлення)."""
    # 1. Викликаємо чисту функцію розрахунку метрик CORPUS CRM
    aov, tier, segment, promoted = compute_customer_metrics(
        ltv,
        paid_orders,
        current_tier=current_tier,
        vip_ltv_threshold=Decimal("25000.00"),
        vip_orders_threshold=3,
    )

    # 2. Звіряємо всі 4 інваріанти у Decimal
    assert aov == exp_aov
    assert tier == exp_tier
    assert segment == exp_segment
    assert promoted is exp_promoted


# --- 3. КОНФІГУРАЦІЯ ТА PYDANTIC DTO (EXTRA=FORBID) ---


def test_crm_production_config_rejects_default_secrets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """CrmSettings має __slots__ і блокує дефолтні секрети в APP_ENV=production."""
    assert hasattr(CrmSettings, "__slots__")

    # 1. У production без власних секретів — RuntimeError
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.delenv("CRM_SERVICE_KEY", raising=False)
    monkeypatch.delenv("CRM_WEBHOOK_SECRET", raising=False)
    monkeypatch.delenv("CRM_OPERATOR_PASSWORD", raising=False)
    with pytest.raises(RuntimeError, match="CRM_"):
        load_crm_settings()

    # 2. Із власними секретами — конфіг валідний
    monkeypatch.setenv("CRM_SERVICE_KEY", "prod_crm_service_key_secure_2026")
    monkeypatch.setenv("CRM_WEBHOOK_SECRET", "prod_crm_webhook_secret_secure_2026")
    monkeypatch.setenv("CRM_OPERATOR_PASSWORD", "ProdCrmOperator!2026")
    settings = load_crm_settings()
    assert settings.app_env == "production"


def test_crm_schemas_validation_and_mass_assignment_guard() -> None:
    """Перевіряємо нормалізацію email/тегів і заборону зайвих полів (extra=forbid)."""
    # 1. Валідні запити нормалізують пробіли, регістр і дублікати тегів
    login = OperatorLoginRequest(
        email="  CRM.Lead@CorpusTerrae.UA ", password="crm2026"
    )
    assert login.email == "crm.lead@corpusterrae.ua"

    upd = CustomerUpdateRequest(
        tier="vip",
        segment="vip",
        tags=[" VIP ", "vip", "  Outerwear  ", ""],
    )
    assert upd.tags == ["VIP", "Outerwear"]

    note = CustomerNoteCreateRequest(body="  Уточнити розмір M  ", is_pinned=True)
    assert note.body == "Уточнити розмір M"

    # 2. Зайві поля й невалідні значення відхиляються ValidationError
    with pytest.raises(ValidationError):
        OperatorLoginRequest(
            email="crm@corpusterrae.ua",
            password="pass",
            role="admin",  # type: ignore[call-arg]
        )
    with pytest.raises(ValidationError):
        CustomerNoteCreateRequest(body="   ")
    with pytest.raises(ValidationError):
        TicketUpdateRequest(status="invalid_status")  # type: ignore[arg-type]


def test_backfill_schema_rejects_inf_nan_and_overflow() -> None:
    """BackfillCustomerItem відхиляє NaN, Infinity та LTV > 9999999999.99."""
    for bad_ltv in (
        Decimal("Infinity"),
        Decimal("-Infinity"),
        Decimal("NaN"),
        Decimal("10000000000.00"),
    ):
        with pytest.raises(ValidationError):
            BackfillCustomerItem(
                external_user_id=10,
                email="user@corpusterrae.ua",
                full_name="Тест Клієнт",
                lifetime_value=bad_ltv,
            )


def test_operator_permissions_matrix_blocks_readonly_analyst() -> None:
    """Роль analyst не має жодних прав запису, а support має лише тікети/задачі."""
    # 1. Будуємо матрицю прав для analyst і support
    analyst_perms = _build_operator_permissions(
        {
            "role": "analyst",
            "can_manage_pipelines": False,
            "can_manage_deals": False,
            "can_escalate_tasks": False,
            "can_export_pii": False,
            "is_admin": False,
        }
    )
    support_perms = _build_operator_permissions(
        {
            "role": "support",
            "can_manage_pipelines": False,
            "can_manage_deals": False,
            "can_escalate_tasks": False,
            "can_export_pii": False,
            "is_admin": False,
        }
    )

    assert all(v is False for v in analyst_perms.values())
    assert support_perms["can_manage_tickets"] is True
    assert support_perms["can_manage_tasks"] is True
    assert support_perms["can_manage_deals"] is False
    assert support_perms["can_manage_pipelines"] is False

    # 2. assert_operator_permission блокує analyst на будь-якому write-праві (403)
    analyst = {"role": "analyst", "permissions": analyst_perms}
    for flag in ("can_manage_tickets", "can_manage_tasks", "can_manage_deals"):
        with pytest.raises(CrmError) as exc_info:
            assert_operator_permission(analyst, flag)
        assert exc_info.value.status_code == 403


def test_ticket_message_internal_note_schema_and_order_fulfillment_label() -> None:
    """Перевіряємо DTO внутрішньої нотатки тікета й визначення фулфілменту."""
    # 1. TicketMessageCreateRequest підтримує is_internal_note із дефолтом False
    public_msg = TicketMessageCreateRequest(body="  Відповідь клієнту  ")
    assert public_msg.body == "Відповідь клієнту"
    assert public_msg.is_internal_note is False

    internal_msg = TicketMessageCreateRequest(
        body="  Перевірити залишок у ST-LVIV  ",
        is_internal_note=True,
    )
    assert internal_msg.body == "Перевірити залишок у ST-LVIV"
    assert internal_msg.is_internal_note is True

    # 2. _derive_order_fulfillment_label визначає простір за ТТН або каналом
    assert "ST-KYIV" in _derive_order_fulfillment_label("pos", "CT-ST-KYIV-00017")
    assert "WH-KYIV-HUB" in _derive_order_fulfillment_label("web", "20451223882526")
    assert "B2B" in _derive_order_fulfillment_label("b2b", None)
