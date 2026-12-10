"""Спільні фікстури та ASGI-клієнт для модульних та інтеграційних тестів CORPUS CRM."""

import asyncio
import json
from collections.abc import Iterator

import pytest

from crm_api import app
from db import check_crm_db_connection, close_crm_pool


def asgi_request_with_headers(
    method: str,
    path: str,
    *,
    headers: dict[str, str] | None = None,
    payload: dict | None = None,
    raw_body: bytes | None = None,
    client_host: str = "127.0.0.1",
) -> tuple[int, dict, list[tuple[str, str]]]:
    """Виконати реальний ASGI-запит у FastAPI та повернути статус, тіло й заголовки."""
    # 1. Формуємо тіло запиту та нормалізовані HTTP-заголовки
    if raw_body is not None:
        body = raw_body
    elif payload is not None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    else:
        body = b""

    raw_headers = [
        (k.lower().encode("latin-1"), v.encode("latin-1"))
        for k, v in (headers or {}).items()
    ]
    if body and not any(k == b"content-type" for k, _ in raw_headers):
        raw_headers.append((b"content-type", b"application/json"))

    query_string = b""
    route_path = path
    if "?" in path:
        route_path, qs = path.split("?", 1)
        query_string = qs.encode("latin-1")

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method.upper(),
        "scheme": "http",
        "path": route_path,
        "raw_path": route_path.encode("latin-1"),
        "query_string": query_string,
        "headers": raw_headers,
        "client": (client_host, 51000),
        "server": ("127.0.0.1", 8102),
    }

    sent = False
    status_code = 500
    response_headers: list[tuple[str, str]] = []
    chunks: list[bytes] = []

    async def receive() -> dict:
        nonlocal sent
        if not sent:
            sent = True
            return {"type": "http.request", "body": body, "more_body": False}
        return {"type": "http.disconnect"}

    async def send(message: dict) -> None:
        nonlocal status_code
        if message["type"] == "http.response.start":
            status_code = message["status"]
            for raw_k, raw_v in message.get("headers", []):
                response_headers.append(
                    (raw_k.decode("latin-1").lower(), raw_v.decode("latin-1"))
                )
        elif message["type"] == "http.response.body":
            chunks.append(message.get("body", b""))

    # 2. Виконуємо ASGI-виклик і розбираємо JSON-відповідь
    asyncio.run(app(scope, receive, send))
    raw_resp = b"".join(chunks).decode("utf-8", errors="replace")
    try:
        parsed = json.loads(raw_resp) if raw_resp else {}
    except json.JSONDecodeError:
        parsed = {"raw": raw_resp}
    return status_code, parsed, response_headers


def asgi_request(
    method: str,
    path: str,
    *,
    headers: dict[str, str] | None = None,
    payload: dict | None = None,
    raw_body: bytes | None = None,
    client_host: str = "127.0.0.1",
) -> tuple[int, dict]:
    """Виконати реальний HTTP-запит через FastAPI ASGI без мережевого сокета."""
    status_code, parsed, _ = asgi_request_with_headers(
        method,
        path,
        headers=headers,
        payload=payload,
        raw_body=raw_body,
        client_host=client_host,
    )
    return status_code, parsed


def extract_set_cookie(
    resp_headers: list[tuple[str, str]],
    cookie_name: str,
) -> str | None:
    """Знайти заголовок Set-Cookie для вказаної назви cookie у відповіді ASGI."""
    prefix = f"{cookie_name}="
    for key, value in resp_headers:
        if key == "set-cookie" and value.startswith(prefix):
            return value
    return None


def crm_db_ready() -> bool:
    """Перевірити, чи доступна локальна/Docker база crm_db (:5435)."""
    try:
        return check_crm_db_connection()
    except Exception:  # noqa: BLE001
        return False


@pytest.fixture
def asgi_client():
    """Надати спільний ASGI-клієнт для інтеграційних тестів."""
    return asgi_request


@pytest.fixture(scope="session", autouse=True)
def _close_pool_after_tests() -> Iterator[None]:
    """Закрити singleton-пул crm_db після завершення тестової сесії pytest."""
    yield
    close_crm_pool()
