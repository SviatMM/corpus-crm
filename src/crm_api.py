"""Точка входу незалежного мікросервісу CORPUS CRM (FastAPI, порт 8102)."""

import json
import logging
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated

import psycopg
from fastapi import Cookie, Depends, FastAPI, Header, Query, Request, Response
from fastapi import Path as FastApiPath
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool

import service
from auth_deps import (
    CRM_SESSION_COOKIE_NAME,
    CurrentOperator,
    ServiceAuth,
    extract_operator_token,
    require_any_permission,
    require_permission,
)
from commerce_router import router as commerce_router
from config import crm_settings
from crypto import verify_timestamped_signature
from db import check_crm_db_connection, close_crm_pool, init_crm_db
from schemas import (
    BackfillSyncRequest,
    CustomerNoteCreateRequest,
    CustomerUpdateRequest,
    InternalBackInStockRequest,
    InternalTicketCreateRequest,
    InternalTicketReplyRequest,
    OperatorLoginRequest,
    TicketMessageCreateRequest,
    TicketUpdateRequest,
)

STATIC_DIR = Path(__file__).parent / "static"
http_logger = logging.getLogger("corpus_crm.http")

_CRM_CSP = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
    "font-src 'self' https://fonts.gstatic.com; "
    "img-src 'self' data:; "
    "connect-src 'self'; "
    "object-src 'none'; "
    "base-uri 'self'; "
    "frame-ancestors 'none'"
)
_DOCS_CSP = (
    "default-src 'self'; "
    "script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
    "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
    "img-src 'self' data: https://fastapi.tiangolo.com; "
    "object-src 'none'; "
    "base-uri 'self'; "
    "frame-ancestors 'none'"
)
_DOCS_PATHS = frozenset({"/docs", "/redoc", "/docs/oauth2-redirect"})

if crm_settings.log_sql:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(message)s",
        datefmt="%H:%M:%S",
    )


def _docs_urls_for_env(app_env: str) -> dict[str, str | None]:
    """Вимкнути Swagger/ReDoc/OpenAPI у production-середовищі (M-06)."""
    if app_env == "production":
        return {"docs_url": None, "redoc_url": None, "openapi_url": None}
    return {"docs_url": "/docs", "redoc_url": "/redoc", "openapi_url": "/openapi.json"}


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """Підготувати схему crm_db у threadpool та коректно закрити пул при зупинці."""
    # 1. Виносимо синхронний DDL/сидинг у threadpool, щоб не блокувати Event Loop
    if not crm_settings.skip_startup_ddl:
        await run_in_threadpool(init_crm_db)
    try:
        yield
    finally:
        # 2. Акуратно закриваємо пул з'єднань PostgreSQL при завершенні процесу
        await run_in_threadpool(close_crm_pool)


_DOCS_CONFIG = _docs_urls_for_env(crm_settings.app_env)

app = FastAPI(
    title="CORPUS CRM · Independent Customer 360, Support & Pipelines Microservice",
    version="0.3.0",
    lifespan=lifespan,
    docs_url=_DOCS_CONFIG["docs_url"],
    redoc_url=_DOCS_CONFIG["redoc_url"],
    openapi_url=_DOCS_CONFIG["openapi_url"],
)


@app.middleware("http")
async def crm_security_headers(request: Request, call_next):
    """Додати захисні HTTP-заголовки та залогувати API-запити CORPUS CRM."""
    started = time.perf_counter()
    response = await call_next(request)
    elapsed_ms = (time.perf_counter() - started) * 1000.0

    path = request.url.path
    if crm_settings.log_sql and path.startswith("/api/") and path != "/api/v1/health":
        http_logger.info(
            "[CRM-HTTP] %s %s -> %s (%.1fms)",
            request.method,
            path,
            response.status_code,
            elapsed_ms,
        )

    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    if crm_settings.app_env == "production":
        response.headers.setdefault(
            "Strict-Transport-Security",
            "max-age=31536000; includeSubDomains",
        )
    csp_policy = _DOCS_CSP if path in _DOCS_PATHS else _CRM_CSP
    response.headers.setdefault("Content-Security-Policy", csp_policy)
    return response


@app.exception_handler(service.CrmError)
async def handle_crm_error(_request: Request, exc: service.CrmError) -> JSONResponse:
    """Перетворити доменний виняток CrmError у чисту JSON-відповідь HTTP."""
    return JSONResponse(status_code=exc.status_code, content={"detail": exc.message})


@app.exception_handler(psycopg.errors.ForeignKeyViolation)
async def handle_fk_violation(
    _request: Request,
    _exc: psycopg.errors.ForeignKeyViolation,
) -> JSONResponse:
    """Перетворити порушення зовнішнього ключа БД на чистий HTTP 400."""
    return JSONResponse(
        status_code=400,
        content={
            "detail": (
                "Вказано неіснуючий пов'язаний запис "
                "(перевірте ID клієнта, компанії, угоди, тікета або оператора)"
            )
        },
    )


@app.exception_handler(psycopg.errors.NumericValueOutOfRange)
async def handle_numeric_overflow(
    _request: Request,
    _exc: psycopg.errors.NumericValueOutOfRange,
) -> JSONResponse:
    """Перетворити переповнення числового поля БД на чистий HTTP 400."""
    return JSONResponse(
        status_code=400,
        content={"detail": "Числове значення виходить за допустимі межі"},
    )


app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
app.include_router(commerce_router)


@app.get("/api/v1/health", tags=["system"])
def health_route() -> JSONResponse:
    """Перевірити стан мікросервісу CORPUS CRM та підключення до crm_db."""
    try:
        if check_crm_db_connection():
            return JSONResponse(
                status_code=200,
                content={"status": "ok", "service": "corpus_crm", "db": "connected"},
            )
    except Exception:  # noqa: BLE001
        pass
    return JSONResponse(
        status_code=503,
        content={"status": "error", "service": "corpus_crm", "db": "disconnected"},
    )


@app.post("/api/v1/auth/login", tags=["auth"])
def login_route(
    body: OperatorLoginRequest,
    request: Request,
    response: Response,
) -> dict:
    """Увійти в панель CORPUS CRM, зберегти IP/UA і встановити HttpOnly-кукі."""
    # 1. Витягуємо метадані клієнта й автентифікуємо оператора із захистом lockout
    client_ip = request.client.host if request.client else None
    user_agent = request.headers.get("user-agent")
    result = service.login_operator(
        body.email,
        body.password,
        ip_address=client_ip,
        user_agent=user_agent,
    )

    # 2. Встановлюємо HttpOnly-кукі сесії (Secure у production) паралельно з JSON
    response.set_cookie(
        key=CRM_SESSION_COOKIE_NAME,
        value=result["access_token"],
        max_age=crm_settings.operator_session_ttl_seconds,
        httponly=True,
        samesite="lax",
        secure=crm_settings.app_env == "production",
        path="/",
    )
    return result


@app.get("/api/v1/auth/me", tags=["auth"])
def me_route(operator: CurrentOperator) -> dict:
    """Повернути профіль поточного авторизованого оператора CRM."""
    return {"operator": operator}


@app.post("/api/v1/auth/logout", tags=["auth"])
def logout_route(
    response: Response,
    _operator: CurrentOperator,
    authorization: str | None = Header(default=None),
    corpus_crm_session: str | None = Cookie(
        default=None, alias=CRM_SESSION_COOKIE_NAME
    ),
) -> dict:
    """Завершити поточну сесію оператора CRM та очистити HttpOnly-кукі."""
    # 1. Витягуємо активний токен (Bearer або HttpOnly-кукі) і відкликаємо сесію
    token = extract_operator_token(authorization, corpus_crm_session)
    result = service.logout_operator_token(token)

    # 2. Очищаємо сесійну HttpOnly-кукі у браузері оператора
    response.delete_cookie(
        key=CRM_SESSION_COOKIE_NAME,
        path="/",
        httponly=True,
        samesite="lax",
        secure=crm_settings.app_env == "production",
    )
    return result


@app.post("/api/v1/events", tags=["service-to-service"])
async def ingest_event_route(
    request: Request,
    _auth: ServiceAuth,
    x_corpus_crm_timestamp: str = Header(default="", alias="X-Corpus-Crm-Timestamp"),
    x_corpus_crm_signature: str = Header(default="", alias="X-Corpus-Crm-Signature"),
) -> dict:
    """Прийняти підписану Timestamp-HMAC подію від Outbox Relay магазину."""
    # 1. Читаємо сирі байти тіла та перевіряємо Timestamp-bound HMAC (±300 с)
    raw_body = await request.body()
    if not verify_timestamped_signature(
        raw_body,
        x_corpus_crm_timestamp,
        x_corpus_crm_signature,
        crm_settings.webhook_secret,
    ):
        raise service.CrmError("Невалідний HMAC-підпис або прострочений timestamp", 401)

    try:
        payload = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise service.CrmError("Некоректний JSON у тілі події", 400) from exc

    # 2. Виносимо синхронний PostgreSQL-запис у threadpool (без блокування Event Loop)
    return await run_in_threadpool(service.ingest_outbox_event, payload)


@app.post("/api/v1/sync/backfill", tags=["service-to-service"])
def backfill_sync_route(body: BackfillSyncRequest, _auth: ServiceAuth) -> dict:
    """Синхронізувати існуючих клієнтів і LTV із store_db."""
    return service.sync_backfill_customers(body)


@app.post(
    "/api/v1/internal/back-in-stock", status_code=201, tags=["service-to-service"]
)
def internal_bis_subscribe_route(
    body: InternalBackInStockRequest,
    _auth: ServiceAuth,
) -> dict:
    """Створити підписку клієнта на появу SKU у наявності."""
    return service.subscribe_back_in_stock_internal(body)


@app.get(
    "/api/v1/internal/back-in-stock/{external_user_id}", tags=["service-to-service"]
)
def internal_bis_list_route(
    external_user_id: Annotated[int, FastApiPath(gt=0)],
    _auth: ServiceAuth,
) -> dict:
    """Повернути підписки Back-in-Stock конкретного клієнта."""
    return service.list_customer_back_in_stock_internal(external_user_id)


@app.delete(
    "/api/v1/internal/back-in-stock/{external_user_id}/{variant_id}",
    tags=["service-to-service"],
)
def internal_bis_delete_route(
    external_user_id: Annotated[int, FastApiPath(gt=0)],
    variant_id: Annotated[int, FastApiPath(gt=0)],
    _auth: ServiceAuth,
) -> dict:
    """Скасувати підписку Back-in-Stock конкретного клієнта."""
    return service.unsubscribe_back_in_stock_internal(external_user_id, variant_id)


@app.post("/api/v1/internal/tickets", status_code=201, tags=["service-to-service"])
def internal_ticket_create_route(
    body: InternalTicketCreateRequest,
    _auth: ServiceAuth,
) -> dict:
    """Створити тікет підтримки від клієнта вітрини."""
    return service.create_ticket_internal(body)


@app.get("/api/v1/internal/tickets/{external_user_id}", tags=["service-to-service"])
def internal_tickets_list_route(
    external_user_id: Annotated[int, FastApiPath(gt=0)],
    _auth: ServiceAuth,
) -> dict:
    """Повернути тікети конкретного клієнта вітрини."""
    return service.list_customer_tickets_internal(external_user_id)


@app.post(
    "/api/v1/internal/tickets/{ticket_id}/messages",
    status_code=201,
    tags=["service-to-service"],
)
def internal_ticket_reply_route(
    ticket_id: Annotated[int, FastApiPath(gt=0)],
    body: InternalTicketReplyRequest,
    _auth: ServiceAuth,
) -> dict:
    """Додати повідомлення клієнта в його власний тікет."""
    return service.add_customer_ticket_message_internal(ticket_id, body)


@app.get(
    "/api/v1/internal/customers/{external_user_id}/notifications",
    tags=["service-to-service"],
)
def internal_notifications_route(
    external_user_id: Annotated[int, FastApiPath(gt=0)],
    _auth: ServiceAuth,
) -> dict:
    """Повернути стрічку сповіщень клієнта з crm_communications."""
    return service.list_customer_notifications_internal(external_user_id)


@app.get("/api/v1/crm/overview", tags=["crm"])
def crm_overview_route(_operator: CurrentOperator) -> dict:
    """Повернути KPI-дашборд CORPUS CRM для авторизованого оператора."""
    return service.get_crm_overview()


@app.get("/api/v1/crm/customers", tags=["crm"])
def crm_customers_route(
    _operator: CurrentOperator,
    q: Annotated[str, Query(max_length=120)] = "",
    tier: str | None = None,
    segment: str | None = None,
) -> dict:
    """Повернути перелік клієнтів із LTV, сегментами та пошуком."""
    return {"customers": service.list_customers(q=q, tier=tier, segment=segment)}


@app.get("/api/v1/crm/customers/{customer_id}", tags=["crm"])
def crm_customer_360_route(
    customer_id: Annotated[int, FastApiPath(gt=0)],
    _operator: CurrentOperator,
) -> dict:
    """Повернути 360°-картку клієнта з нотатками, тікетами й комунікаціями."""
    return service.get_customer_360(customer_id)


@app.patch("/api/v1/crm/customers/{customer_id}", tags=["crm"])
def crm_customer_update_route(
    customer_id: Annotated[int, FastApiPath(gt=0)],
    body: CustomerUpdateRequest,
    operator: Annotated[
        dict,
        Depends(require_any_permission("can_manage_deals", "can_manage_tickets")),
    ],
) -> dict:
    """Оновити 3NF-теги, сегмент, B2B-прив'язку або VIP-рівень клієнта."""
    return service.update_customer(customer_id, body, operator=operator)


@app.post("/api/v1/crm/customers/{customer_id}/notes", status_code=201, tags=["crm"])
def crm_customer_note_route(
    customer_id: Annotated[int, FastApiPath(gt=0)],
    body: CustomerNoteCreateRequest,
    operator: Annotated[dict, Depends(require_permission("can_manage_tickets"))],
) -> dict:
    """Додати нотатку оператора до картки клієнта."""
    return service.add_customer_note(customer_id, operator, body)


@app.get("/api/v1/crm/tickets", tags=["crm"])
def crm_tickets_route(
    _operator: CurrentOperator,
    status: str | None = None,
    priority: str | None = None,
) -> dict:
    """Повернути чергу тікетів підтримки."""
    return {"tickets": service.list_tickets_operator(status=status, priority=priority)}


@app.patch("/api/v1/crm/tickets/{ticket_id}", tags=["crm"])
def crm_ticket_update_route(
    ticket_id: Annotated[int, FastApiPath(gt=0)],
    body: TicketUpdateRequest,
    operator: Annotated[dict, Depends(require_permission("can_manage_tickets"))],
) -> dict:
    """Змінити статус, пріоритет або призначити тікет на оператора."""
    return service.update_ticket_operator(ticket_id, operator, body)


@app.post("/api/v1/crm/tickets/{ticket_id}/messages", status_code=201, tags=["crm"])
def crm_ticket_reply_route(
    ticket_id: Annotated[int, FastApiPath(gt=0)],
    body: TicketMessageCreateRequest,
    operator: Annotated[dict, Depends(require_permission("can_manage_tickets"))],
) -> dict:
    """Надіслати відповідь оператора клієнту в треді тікета."""
    return service.add_operator_ticket_message(ticket_id, operator, body.body)


@app.get("/api/v1/crm/back-in-stock", tags=["crm"])
def crm_bis_route(
    _operator: CurrentOperator,
    status: str | None = None,
) -> dict:
    """Повернути перелік підписок Back-in-Stock по SKU."""
    return {"subscriptions": service.list_back_in_stock_operator(status=status)}


@app.get("/api/v1/crm/communications", tags=["crm"])
def crm_communications_route(_operator: CurrentOperator) -> dict:
    """Повернути журнал надісланих повідомлень клієнтам."""
    return {"communications": service.list_communications_operator()}


@app.get("/")
def crm_ui_route() -> FileResponse:
    """Віддати автономну веб-панель CORPUS CRM (:8102)."""
    return FileResponse(STATIC_DIR / "index.html")
