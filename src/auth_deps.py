"""Спільні FastAPI-залежності автентифікації операторів і S2S-ключів CORPUS CRM."""

from typing import Annotated

from fastapi import Depends, Header

import service
from config import crm_settings
from crypto import verify_service_key


def require_service_key(
    x_corpus_crm_key: str = Header(default="", alias="X-Corpus-Crm-Key"),
) -> None:
    """Перевірити service-to-service API-ключ магазину в constant-time."""
    if not verify_service_key(x_corpus_crm_key, crm_settings.service_api_key):
        raise service.CrmError("Невірний або відсутній X-Corpus-Crm-Key", 401)


def get_current_operator(
    authorization: str | None = Header(default=None),
) -> dict:
    """Перевірити Bearer-токен сесії оператора CORPUS CRM та його 3NF права."""
    if not authorization or not authorization.startswith("Bearer "):
        raise service.CrmError("Потрібна авторизація оператора CORPUS CRM", 401)
    token = authorization.removeprefix("Bearer ").strip()
    if not token:
        raise service.CrmError("Порожній токен авторизації", 401)
    return service.authenticate_operator_token(token)


CurrentOperator = Annotated[dict, Depends(get_current_operator)]
ServiceAuth = Annotated[None, Depends(require_service_key)]
