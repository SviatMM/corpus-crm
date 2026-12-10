"""Конфігурація незалежного мікросервісу CORPUS CRM із змінних середовища."""

import os
from dataclasses import dataclass
from decimal import Decimal

DEV_DEFAULT_CRM_SERVICE_KEY = "cc_live_corpus_terrae_crm_key_2026"
DEV_DEFAULT_CRM_WEBHOOK_SECRET = "cc_whsec_corpus_terrae_crm_hmac_2026"
DEV_DEFAULT_OPERATOR_PASSWORD = "crm2026"


def _parse_bool(raw: str | None, default: bool = False) -> bool:
    """Перетворити рядкову змінну середовища на булеве значення."""
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


@dataclass(frozen=True, slots=True)
class CrmSettings:
    """Параметри БД crm_db, ключів HMAC, сесій операторів і VIP-порогів."""

    app_env: str
    database_url: str
    skip_startup_ddl: bool
    service_api_key: str
    webhook_secret: str
    store_webhook_url: str
    store_public_url: str
    bank_public_url: str
    crm_public_url: str
    operator_session_ttl_seconds: int
    vip_ltv_threshold: Decimal
    vip_orders_threshold: int
    default_operator_email: str
    default_operator_password: str
    log_sql: bool
    log_http: bool = True
    log_format: str = "pretty"
    slow_sql_ms: float = 50.0


def load_crm_settings() -> CrmSettings:
    """Зчитати конфігурацію CORPUS CRM із змінних середовища з prod-перевіркою."""
    # 1. Завантажуємо змінні оточення, БД, криптографії та VIP-порогів
    app_env = os.getenv("APP_ENV", "development").strip().lower() or "development"
    service_api_key = os.getenv("CRM_SERVICE_KEY", DEV_DEFAULT_CRM_SERVICE_KEY)
    webhook_secret = os.getenv("CRM_WEBHOOK_SECRET", DEV_DEFAULT_CRM_WEBHOOK_SECRET)
    default_operator_password = os.getenv(
        "CRM_OPERATOR_PASSWORD", DEV_DEFAULT_OPERATOR_PASSWORD
    )

    # 2. У production-режимі блокуємо старт із дефолтними або слабкими dev-секретами
    if app_env == "production" and (
        service_api_key == DEV_DEFAULT_CRM_SERVICE_KEY
        or webhook_secret == DEV_DEFAULT_CRM_WEBHOOK_SECRET
        or default_operator_password == DEV_DEFAULT_OPERATOR_PASSWORD
        or len(service_api_key.strip()) < 16
        or len(webhook_secret.strip()) < 16
        or len(default_operator_password.strip()) < 10
    ):
        raise RuntimeError(
            "У production-середовищі обов'язково задайте надійні "
            "CRM_SERVICE_KEY, CRM_WEBHOOK_SECRET та CRM_OPERATOR_PASSWORD"
        )

    # 3. Повертаємо незмінний конфіг сервісу CORPUS CRM
    return CrmSettings(
        app_env=app_env,
        database_url=os.getenv(
            "CRM_DATABASE_URL",
            "postgresql://crm_admin:crm_dev_super@127.0.0.1:5435/crm_db",
        ),
        skip_startup_ddl=_parse_bool(os.getenv("SKIP_STARTUP_DDL", "0")),
        service_api_key=service_api_key,
        webhook_secret=webhook_secret,
        store_webhook_url=os.getenv(
            "STORE_CRM_WEBHOOK_URL",
            "http://api:8000/api/v1/webhooks/corpus-crm",
        ),
        store_public_url=os.getenv("STORE_PUBLIC_URL", "http://127.0.0.1:8000").rstrip(
            "/"
        ),
        bank_public_url=os.getenv("BANK_PUBLIC_URL", "http://127.0.0.1:8101").rstrip(
            "/"
        ),
        crm_public_url=os.getenv("CRM_PUBLIC_URL", "http://127.0.0.1:8102").rstrip("/"),
        operator_session_ttl_seconds=int(
            os.getenv("CRM_SESSION_TTL_SECONDS", str(60 * 60 * 12))
        ),
        vip_ltv_threshold=Decimal(os.getenv("CRM_VIP_LTV_THRESHOLD", "25000.00")),
        vip_orders_threshold=int(os.getenv("CRM_VIP_ORDERS_THRESHOLD", "3")),
        default_operator_email=os.getenv(
            "CRM_OPERATOR_EMAIL", "crm.lead@corpusterrae.ua"
        ),
        default_operator_password=default_operator_password,
        log_sql=_parse_bool(os.getenv("LOG_SQL", "1"), default=True),
        log_http=_parse_bool(os.getenv("LOG_HTTP", "1"), default=True),
        log_format=(os.getenv("LOG_FORMAT", "pretty").strip().lower() or "pretty"),
        slow_sql_ms=max(1.0, float(os.getenv("CRM_SLOW_SQL_MS", "50.0"))),
    )


crm_settings = load_crm_settings()
