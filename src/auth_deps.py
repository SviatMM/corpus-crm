"""Спільні FastAPI-залежності автентифікації операторів, RBAC і S2S-ключів."""

import os
from collections.abc import Callable
from typing import Annotated

from fastapi import Cookie, Depends, Header

import service
from config import crm_settings
from crypto import verify_service_key

CRM_SESSION_COOKIE_NAME = "corpus_crm_session"


def require_service_key(
    x_corpus_crm_key: str = Header(default="", alias="X-Corpus-Crm-Key"),
) -> None:
    """Перевірити service-to-service API-ключ магазину в constant-time."""
    if not verify_service_key(x_corpus_crm_key, crm_settings.service_api_key):
        raise service.CrmError("Невірний або відсутній X-Corpus-Crm-Key", 401)


def require_cron_or_service_auth(
    authorization: str | None = Header(default=None),
    x_corpus_crm_key: str = Header(default="", alias="X-Corpus-Crm-Key"),
) -> None:
    """Перевірити Bearer CRON_SECRET або X-Corpus-Crm-Key у constant-time."""
    # 1. Дозволяємо авторизований S2S-виклик за X-Corpus-Crm-Key
    if x_corpus_crm_key and verify_service_key(
        x_corpus_crm_key, crm_settings.service_api_key
    ):
        return

    # 2. Дозволяємо Vercel Cron із Authorization: Bearer <CRON_SECRET>
    cron_secret = os.getenv("CRON_SECRET", "").strip()
    if (
        cron_secret
        and authorization is not None
        and authorization.startswith("Bearer ")
    ):
        bearer_token = authorization.removeprefix("Bearer ").strip()
        if verify_service_key(bearer_token, cron_secret):
            return

    # 3. Fail-closed: без валідного ключа або CRON_SECRET завжди повертаємо 401
    raise service.CrmError(
        "Потрібен валідний Bearer CRON_SECRET або X-Corpus-Crm-Key", 401
    )


def extract_operator_token(
    authorization: str | None = Header(default=None),
    corpus_crm_session: str | None = Cookie(
        default=None, alias=CRM_SESSION_COOKIE_NAME
    ),
) -> str:
    """Витягти токен оператора з Bearer-заголовка або HttpOnly-кукі сесії."""
    # 1. Пріоритетно перевіряємо Authorization: Bearer <token>
    if authorization is not None:
        if not authorization.startswith("Bearer "):
            raise service.CrmError("Потрібна авторизація оператора CORPUS CRM", 401)
        token = authorization.removeprefix("Bearer ").strip()
        if not token:
            raise service.CrmError("Порожній токен авторизації", 401)
        return token

    # 2. Якщо заголовка немає — приймаємо HttpOnly-кукі corpus_crm_session
    if corpus_crm_session is not None:
        cookie_token = corpus_crm_session.strip()
        if cookie_token:
            return cookie_token

    raise service.CrmError("Потрібна авторизація оператора CORPUS CRM", 401)


def get_current_operator(
    authorization: str | None = Header(default=None),
    corpus_crm_session: str | None = Cookie(
        default=None, alias=CRM_SESSION_COOKIE_NAME
    ),
) -> dict:
    """Перевірити Bearer-токен або HttpOnly-кукі оператора та його 3NF права."""
    token = extract_operator_token(authorization, corpus_crm_session)
    return service.authenticate_operator_token(token)


CurrentOperator = Annotated[dict, Depends(get_current_operator)]
ServiceAuth = Annotated[None, Depends(require_service_key)]
CronOrServiceAuth = Annotated[None, Depends(require_cron_or_service_auth)]


def require_permission(flag_name: str) -> Callable[[dict], dict]:
    """Створити FastAPI-залежність RBAC, що вимагає 3NF-право flag_name (403)."""

    def _check(operator: CurrentOperator) -> dict:
        """Перевірити конкретне право оператора або статус admin."""
        service.assert_operator_permission(operator, flag_name)
        return operator

    return _check


def require_any_permission(*flag_names: str) -> Callable[[dict], dict]:
    """Створити FastAPI-залежність RBAC для будь-якого з переданих 3NF-прав (403)."""

    def _check(operator: CurrentOperator) -> dict:
        """Перевірити наявність хоча б одного з дозволених прав оператора."""
        service.assert_operator_permission(operator, *flag_names)
        return operator

    return _check
