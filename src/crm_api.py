"""Точка входу незалежного мікросервісу CORPUS CRM (FastAPI, порт 8102)."""

import json
import logging
import re
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Any

import psycopg
from fastapi import (
    BackgroundTasks,
    Cookie,
    Depends,
    FastAPI,
    Header,
    Query,
    Request,
    Response,
)
from fastapi import Path as FastApiPath
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool

import outbox_worker
import service
from auth_deps import (
    CRM_SESSION_COOKIE_NAME,
    CronOrServiceAuth,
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
from logging_setup import (
    bind_request_context,
    configure_crm_logging,
    get_request_context,
    log_http_summary,
    reset_request_context,
)
from response_schemas import (
    BackfillSyncResponse,
    BackInStockListResponse,
    CommunicationsListResponse,
    Customer360Response,
    CustomerNoteCreatedResponse,
    CustomersListResponse,
    CustomerUpdateResponse,
    EventIngestResponse,
    HealthResponse,
    InternalBackInStockListResponse,
    InternalBackInStockSubscribeResponse,
    InternalBackInStockUnsubscribeResponse,
    InternalNotificationsListResponse,
    InternalTicketResponse,
    InternalTicketsListResponse,
    LogoutResponse,
    OperatorLoginResponse,
    OperatorMeResponse,
    OperatorTicketReplyResponse,
    OrderDetailResponse,
    OrdersBackfillSyncResponse,
    OrdersListResponse,
    OutboxDrainResponse,
    OverviewResponse,
    TicketMessageCreatedResponse,
    TicketsListResponse,
    TicketUpdateResponse,
)
from schemas import (
    BackfillSyncRequest,
    CustomerNoteCreateRequest,
    CustomerUpdateRequest,
    InternalBackInStockRequest,
    InternalTicketCreateRequest,
    InternalTicketReplyRequest,
    OperatorLoginRequest,
    OrdersBackfillSyncRequest,
    SupplyBackfillSyncRequest,
    TicketMessageCreateRequest,
    TicketUpdateRequest,
)

STATIC_DIR = Path(__file__).resolve().parent / "static"
_SAFE_REQUEST_ID_RE = re.compile(r"\A[A-Za-z0-9_-]{1,64}\Z")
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

configure_crm_logging(log_format=crm_settings.log_format)


def _resolve_request_id(raw_value: str | None) -> str:
    """Перевірити безпечний вхідний X-Request-ID або згенерувати 16-hex UUID."""
    # 1. Приймаємо лише ASCII буквено-цифровий ID з дефісом/підкресленням (<= 64)
    if raw_value is not None and _SAFE_REQUEST_ID_RE.match(raw_value):
        return raw_value

    # 2. Інакше генеруємо новий трасувальний ідентифікатор запиту
    return uuid.uuid4().hex[:16]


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
    """Прокинути X-Request-ID, додати заголовки безпеки й залогувати запит CRM."""
    # 1. Визначаємо безпечний X-Request-ID і прив'язуємо ContextVar SQL-метрик
    request_id = _resolve_request_id(request.headers.get("x-request-id"))
    request.state.request_id = request_id
    ctx_token = bind_request_context(
        request_id,
        suppress_sql_info=(request.url.path == "/api/v1/health"),
    )

    started = time.perf_counter()
    try:
        response = await call_next(request)
        elapsed_ms = (time.perf_counter() - started) * 1000.0

        # 2. Логуємо API-запити з X-Request-ID і SQL-статистикою (без /health 200)
        path = request.url.path
        req_ctx = get_request_context()
        sql_count, sql_total_ms = (
            req_ctx.snapshot() if req_ctx is not None else (0, 0.0)
        )
        is_ok_health = path == "/api/v1/health" and response.status_code == 200
        if crm_settings.log_http and path.startswith("/api/") and not is_ok_health:
            log_http_summary(
                http_logger,
                request_id=request_id,
                method=request.method,
                path=path,
                status_code=response.status_code,
                elapsed_ms=elapsed_ms,
                sql_count=sql_count,
                sql_total_ms=sql_total_ms,
            )
    finally:
        reset_request_context(ctx_token)

    # 3. Додаємо X-Request-ID та обов'язкові HTTP-заголовки безпеки
    response.headers["X-Request-ID"] = request_id
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    if crm_settings.app_env != "production" and (
        request.url.path == "/" or request.url.path.startswith("/static/")
    ):
        response.headers["Cache-Control"] = "no-store, must-revalidate"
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


@app.get("/api/v1/health", response_model=HealthResponse, tags=["system"])
def health_route(response: Response) -> dict[str, str]:
    """Перевірити стан мікросервісу CORPUS CRM та підключення до crm_db."""
    try:
        if check_crm_db_connection():
            return {
                "status": "ok",
                "service": "corpus_crm",
                "db": "connected",
                "store_public_url": crm_settings.store_public_url,
                "bank_public_url": crm_settings.bank_public_url,
            }
    except (psycopg.Error, OSError, TimeoutError):
        http_logger.warning("[CRM-HEALTH] Помилка підключення до crm_db")
    response.status_code = 503
    return {
        "status": "error",
        "service": "corpus_crm",
        "db": "disconnected",
        "store_public_url": crm_settings.store_public_url,
        "bank_public_url": crm_settings.bank_public_url,
    }


@app.post("/api/v1/auth/login", response_model=OperatorLoginResponse, tags=["auth"])
def login_route(
    body: OperatorLoginRequest,
    request: Request,
    response: Response,
) -> dict[str, Any]:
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


@app.get("/api/v1/auth/me", response_model=OperatorMeResponse, tags=["auth"])
def me_route(operator: CurrentOperator) -> dict[str, Any]:
    """Повернути профіль поточного авторизованого оператора CRM і публічні URL."""
    return {
        "operator": operator,
        "store_public_url": crm_settings.store_public_url,
        "bank_public_url": crm_settings.bank_public_url,
    }


@app.post("/api/v1/auth/logout", response_model=LogoutResponse, tags=["auth"])
def logout_route(
    response: Response,
    _operator: CurrentOperator,
    authorization: str | None = Header(default=None),
    corpus_crm_session: str | None = Cookie(
        default=None, alias=CRM_SESSION_COOKIE_NAME
    ),
) -> dict[str, Any]:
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


@app.post(
    "/api/v1/events",
    response_model=EventIngestResponse,
    response_model_exclude_none=True,
    tags=["service-to-service"],
)
async def ingest_event_route(
    request: Request,
    background_tasks: BackgroundTasks,
    _auth: ServiceAuth,
    x_corpus_crm_timestamp: str = Header(default="", alias="X-Corpus-Crm-Timestamp"),
    x_corpus_crm_signature: str = Header(default="", alias="X-Corpus-Crm-Signature"),
) -> dict[str, Any]:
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
    result = await run_in_threadpool(service.ingest_outbox_event, payload)

    # 3. У Vercel/serverless режимі плануємо неблокуючу фонову доставку outbox
    if outbox_worker.should_inline_flush_outbox():
        background_tasks.add_task(outbox_worker.flush_outbox_inline)
    return result


def _drain_outbox_batch(limit: int) -> dict[str, Any]:
    """Виконати один обмежений 2-TX батч доставки подій із crm_outbox_events."""
    # 1. Запускаємо безпечну 2-TX доставку вихідних вебхуків у CORPUS TERRAE
    stats = outbox_worker.relay_once(limit=limit)
    return {"ok": True, **stats}


@app.get(
    "/api/v1/internal/outbox/drain",
    response_model=OutboxDrainResponse,
    tags=["service-to-service"],
)
def internal_outbox_drain_get_route(
    _auth: CronOrServiceAuth,
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
) -> dict[str, Any]:
    """Прогнати один батч crm_outbox_events за GET-запитом Vercel Cron."""
    return _drain_outbox_batch(limit)


@app.post(
    "/api/v1/internal/outbox/drain",
    response_model=OutboxDrainResponse,
    tags=["service-to-service"],
)
def internal_outbox_drain_post_route(
    _auth: CronOrServiceAuth,
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
) -> dict[str, Any]:
    """Прогнати один батч crm_outbox_events за POST-запитом S2S/оператора."""
    return _drain_outbox_batch(limit)


@app.post(
    "/api/v1/sync/backfill",
    response_model=BackfillSyncResponse,
    tags=["service-to-service"],
)
def backfill_sync_route(
    body: BackfillSyncRequest, _auth: ServiceAuth
) -> dict[str, Any]:
    """Синхронізувати існуючих клієнтів і LTV із store_db."""
    return service.sync_backfill_customers(body)


@app.post(
    "/api/v1/sync/orders",
    response_model=OrdersBackfillSyncResponse,
    tags=["service-to-service"],
)
def orders_backfill_sync_route(
    body: OrdersBackfillSyncRequest,
    _auth: ServiceAuth,
) -> dict[str, Any]:
    """Пакетно синхронізувати історичні замовлення store_db у crm_orders."""
    return service.sync_backfill_orders(body)


@app.post(
    "/api/v1/sync/supply",
    tags=["service-to-service"],
)
def supply_backfill_sync_route(
    body: SupplyBackfillSyncRequest,
    _auth: ServiceAuth,
) -> dict[str, Any]:
    """Пакетно синхронізувати поставки та погрузки store_db у crm_supply_shipments."""
    return service.sync_backfill_supply(body)


@app.post(
    "/api/v1/internal/back-in-stock",
    status_code=201,
    response_model=InternalBackInStockSubscribeResponse,
    tags=["service-to-service"],
)
def internal_bis_subscribe_route(
    body: InternalBackInStockRequest,
    _auth: ServiceAuth,
) -> dict[str, Any]:
    """Створити підписку клієнта на появу SKU у наявності."""
    return service.subscribe_back_in_stock_internal(body)


@app.get(
    "/api/v1/internal/back-in-stock/{external_user_id}",
    response_model=InternalBackInStockListResponse,
    tags=["service-to-service"],
)
def internal_bis_list_route(
    external_user_id: Annotated[int, FastApiPath(gt=0)],
    _auth: ServiceAuth,
) -> dict[str, Any]:
    """Повернути підписки Back-in-Stock конкретного клієнта."""
    return service.list_customer_back_in_stock_internal(external_user_id)


@app.delete(
    "/api/v1/internal/back-in-stock/{external_user_id}/{variant_id}",
    response_model=InternalBackInStockUnsubscribeResponse,
    tags=["service-to-service"],
)
def internal_bis_delete_route(
    external_user_id: Annotated[int, FastApiPath(gt=0)],
    variant_id: Annotated[int, FastApiPath(gt=0)],
    _auth: ServiceAuth,
) -> dict[str, Any]:
    """Скасувати підписку Back-in-Stock конкретного клієнта."""
    return service.unsubscribe_back_in_stock_internal(external_user_id, variant_id)


@app.post(
    "/api/v1/internal/tickets",
    status_code=201,
    response_model=InternalTicketResponse,
    tags=["service-to-service"],
)
def internal_ticket_create_route(
    body: InternalTicketCreateRequest,
    _auth: ServiceAuth,
) -> dict[str, Any]:
    """Створити тікет підтримки від клієнта вітрини."""
    return service.create_ticket_internal(body)


@app.get(
    "/api/v1/internal/tickets/{external_user_id}",
    response_model=InternalTicketsListResponse,
    tags=["service-to-service"],
)
def internal_tickets_list_route(
    external_user_id: Annotated[int, FastApiPath(gt=0)],
    _auth: ServiceAuth,
) -> dict[str, Any]:
    """Повернути тікети конкретного клієнта вітрини."""
    return service.list_customer_tickets_internal(external_user_id)


@app.post(
    "/api/v1/internal/tickets/{ticket_id}/messages",
    status_code=201,
    response_model=TicketMessageCreatedResponse,
    tags=["service-to-service"],
)
def internal_ticket_reply_route(
    ticket_id: Annotated[int, FastApiPath(gt=0)],
    body: InternalTicketReplyRequest,
    _auth: ServiceAuth,
) -> dict[str, Any]:
    """Додати повідомлення клієнта в його власний тікет."""
    return service.add_customer_ticket_message_internal(ticket_id, body)


@app.get(
    "/api/v1/internal/customers/{external_user_id}/notifications",
    response_model=InternalNotificationsListResponse,
    tags=["service-to-service"],
)
def internal_notifications_route(
    external_user_id: Annotated[int, FastApiPath(gt=0)],
    _auth: ServiceAuth,
) -> dict[str, Any]:
    """Повернути стрічку сповіщень клієнта з crm_communications."""
    return service.list_customer_notifications_internal(external_user_id)


@app.get("/api/v1/crm/overview", response_model=OverviewResponse, tags=["crm"])
def crm_overview_route(_operator: CurrentOperator) -> dict[str, Any]:
    """Повернути KPI-дашборд CORPUS CRM для авторизованого оператора."""
    return service.get_crm_overview()


@app.get("/api/v1/crm/orders", response_model=OrdersListResponse, tags=["crm"])
def crm_orders_route(
    _operator: CurrentOperator,
    q: Annotated[str, Query(max_length=120)] = "",
    status: Annotated[str | None, Query(max_length=40)] = None,
    channel: Annotated[str | None, Query(max_length=32)] = None,
    customer_id: Annotated[int | None, Query(gt=0)] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> dict[str, Any]:
    """Повернути Read-Only проєкцію замовлень crm_orders із фільтрами й пошуком."""
    return service.list_crm_orders(
        q=q,
        status=status,
        channel=channel,
        customer_id=customer_id,
        limit=limit,
        offset=offset,
    )


@app.get(
    "/api/v1/crm/orders/{store_order_id}",
    response_model=OrderDetailResponse,
    tags=["crm"],
)
def crm_order_detail_route(
    store_order_id: Annotated[int, FastApiPath(gt=0)],
    _operator: CurrentOperator,
) -> dict[str, Any]:
    """Повернути повну Read-Only картку одного замовлення за store_order_id."""
    return service.get_crm_order_detail(store_order_id)


@app.get("/api/v1/crm/customers", response_model=CustomersListResponse, tags=["crm"])
def crm_customers_route(
    _operator: CurrentOperator,
    q: Annotated[str, Query(max_length=120)] = "",
    tier: str | None = None,
    segment: str | None = None,
) -> dict[str, Any]:
    """Повернути перелік клієнтів із LTV, сегментами та пошуком."""
    return {"customers": service.list_customers(q=q, tier=tier, segment=segment)}


@app.get(
    "/api/v1/crm/customers/{customer_id}",
    response_model=Customer360Response,
    tags=["crm"],
)
def crm_customer_360_route(
    customer_id: Annotated[int, FastApiPath(gt=0)],
    _operator: CurrentOperator,
) -> dict[str, Any]:
    """Повернути 360°-картку клієнта з нотатками, тікетами й комунікаціями."""
    return service.get_customer_360(customer_id)


@app.patch(
    "/api/v1/crm/customers/{customer_id}",
    response_model=CustomerUpdateResponse,
    tags=["crm"],
)
def crm_customer_update_route(
    customer_id: Annotated[int, FastApiPath(gt=0)],
    body: CustomerUpdateRequest,
    operator: Annotated[
        dict,
        Depends(require_any_permission("can_manage_deals", "can_manage_tickets")),
    ],
) -> dict[str, Any]:
    """Оновити 3NF-теги, сегмент, B2B-прив'язку або VIP-рівень клієнта."""
    return service.update_customer(customer_id, body, operator=operator)


@app.post(
    "/api/v1/crm/customers/{customer_id}/notes",
    status_code=201,
    response_model=CustomerNoteCreatedResponse,
    tags=["crm"],
)
def crm_customer_note_route(
    customer_id: Annotated[int, FastApiPath(gt=0)],
    body: CustomerNoteCreateRequest,
    operator: Annotated[dict, Depends(require_permission("can_manage_tickets"))],
) -> dict[str, Any]:
    """Додати нотатку оператора до картки клієнта."""
    return service.add_customer_note(customer_id, operator, body)


@app.get("/api/v1/crm/tickets", response_model=TicketsListResponse, tags=["crm"])
def crm_tickets_route(
    _operator: CurrentOperator,
    status: str | None = None,
    priority: str | None = None,
) -> dict[str, Any]:
    """Повернути чергу тікетів підтримки."""
    return {"tickets": service.list_tickets_operator(status=status, priority=priority)}


@app.patch(
    "/api/v1/crm/tickets/{ticket_id}",
    response_model=TicketUpdateResponse,
    tags=["crm"],
)
def crm_ticket_update_route(
    ticket_id: Annotated[int, FastApiPath(gt=0)],
    body: TicketUpdateRequest,
    operator: Annotated[dict, Depends(require_permission("can_manage_tickets"))],
) -> dict[str, Any]:
    """Змінити статус, пріоритет або призначити тікет на оператора."""
    return service.update_ticket_operator(ticket_id, operator, body)


@app.post(
    "/api/v1/crm/tickets/{ticket_id}/messages",
    status_code=201,
    response_model=OperatorTicketReplyResponse,
    tags=["crm"],
)
def crm_ticket_reply_route(
    ticket_id: Annotated[int, FastApiPath(gt=0)],
    body: TicketMessageCreateRequest,
    background_tasks: BackgroundTasks,
    operator: Annotated[dict, Depends(require_permission("can_manage_tickets"))],
) -> dict[str, Any]:
    """Надіслати відповідь клієнту або зберегти внутрішню нотатку в треді тікета."""
    # 1. Зберігаємо повідомлення оператора в треді тікета та оновлюємо статус
    result = service.add_operator_ticket_message(
        ticket_id,
        operator,
        body.body,
        is_internal_note=body.is_internal_note,
    )

    # 2. У Vercel/serverless режимі доставляємо вихідні outbox-події для відповіді
    if not body.is_internal_note and outbox_worker.should_inline_flush_outbox():
        background_tasks.add_task(outbox_worker.flush_outbox_inline)
    return result


@app.get(
    "/api/v1/crm/back-in-stock",
    response_model=BackInStockListResponse,
    tags=["crm"],
)
def crm_bis_route(
    _operator: CurrentOperator,
    status: str | None = None,
) -> dict[str, Any]:
    """Повернути перелік підписок Back-in-Stock по SKU."""
    return {"subscriptions": service.list_back_in_stock_operator(status=status)}


@app.get(
    "/api/v1/crm/communications",
    response_model=CommunicationsListResponse,
    tags=["crm"],
)
def crm_communications_route(_operator: CurrentOperator) -> dict[str, Any]:
    """Повернути журнал надісланих повідомлень клієнтам."""
    return {"communications": service.list_communications_operator()}


@app.get(
    "/api/v1/crm/supply-shipments",
    tags=["crm"],
)
def crm_supply_shipments_route(
    _operator: CurrentOperator,
    kind: str | None = None,
    status: str | None = None,
    q: str = "",
    limit: Annotated[int, Query(ge=1, le=1000)] = 500,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> dict[str, Any]:
    """Повернути Read-Only список поставок і погрузок для воронки CRM."""
    return service.list_supply_shipments(
        kind=kind,
        status=status,
        q=q,
        limit=limit,
        offset=offset,
    )


@app.get(
    "/api/v1/crm/supply-shipments/{shipment_id}",
    tags=["crm"],
)
def crm_supply_shipment_detail_route(
    shipment_id: Annotated[int, FastApiPath(gt=0)],
    _operator: CurrentOperator,
) -> dict[str, Any]:
    """Повернути детальну картку однієї поставки або погрузки."""
    return service.get_supply_shipment_detail(shipment_id)


@app.get("/")
def crm_ui_route() -> FileResponse:
    """Віддати автономну веб-панель CORPUS CRM (:8102)."""
    return FileResponse(STATIC_DIR / "index.html")
