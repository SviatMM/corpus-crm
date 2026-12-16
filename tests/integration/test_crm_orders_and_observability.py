"""Регресійні тести CQRS crm_orders, авто-VIP угод, Alembic 0002 та обсервабільності."""

from __future__ import annotations

import importlib.util
import json
import logging
import time
import urllib.request
import uuid
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from alembic.config import Config as AlembicConfig
from alembic.script import ScriptDirectory
from conftest import asgi_request, asgi_request_with_headers, crm_db_ready

import crm_api
import seed_demo
import service
from config import crm_settings
from crypto import hash_session_token, sign_timestamped_payload
from db import get_crm_connection
from logging_setup import (
    HealthCheckAccessFilter,
    JsonCrmFormatter,
    bind_request_context,
    reset_request_context,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


def _login_default_admin() -> tuple[str, dict[str, str]]:
    """Авторизувати базового адміністратора CRM і повернути (token, headers)."""
    st, data = asgi_request(
        "POST",
        "/api/v1/auth/login",
        payload={
            "email": crm_settings.default_operator_email,
            "password": crm_settings.default_operator_password,
        },
    )
    assert st == 200, data
    token = str(data["access_token"])
    return token, {"Authorization": f"Bearer {token}"}


def _post_signed_event(event: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    """Надіслати Timestamp-HMAC підписану подію в POST /api/v1/events."""
    raw_body = json.dumps(event, ensure_ascii=False).encode("utf-8")
    ts = str(int(time.time()))
    sig = sign_timestamped_payload(raw_body, ts, crm_settings.webhook_secret)
    return asgi_request(
        "POST",
        "/api/v1/events",
        headers={
            "X-Corpus-Crm-Key": crm_settings.service_api_key,
            "X-Corpus-Crm-Timestamp": ts,
            "X-Corpus-Crm-Signature": sig,
        },
        raw_body=raw_body,
    )


def _cleanup_order_markers(
    cur,
    event_ids: list[str],
    order_ids: list[int],
) -> None:
    """Прибрати синтетичні події, маркери станів та crm_orders після тесту."""
    all_ids = list(event_ids)
    for oid in order_ids:
        for state in ("created", "paid", "refunded"):
            all_ids.append(
                str(
                    uuid.uuid5(
                        service._ORDER_STATE_NAMESPACE,
                        f"order:{oid}:{state}",
                    )
                )
            )
    if all_ids:
        cur.execute(
            "DELETE FROM processed_events WHERE event_id = ANY(%s::uuid[])",
            (all_ids,),
        )
    if order_ids:
        cur.execute(
            "DELETE FROM crm_orders WHERE external_order_id = ANY(%s)",
            (order_ids,),
        )


def test_crm_orders_projection_events_backfill_filters_and_customer_360() -> None:
    """Перевіряємо upsert crm_orders, bulk /sync/orders, /crm/orders та 360° картку."""
    if not crm_db_ready():
        pytest.skip("База crm_db (:5435) недоступна")

    suffix = uuid.uuid4().hex[:8]
    token, admin_headers = _login_default_admin()
    svc_headers = {"X-Corpus-Crm-Key": crm_settings.service_api_key}

    ext_uid = 910_000 + (int(suffix, 16) % 50_000)
    ord_event_id = 920_000 + (int(suffix, 16) % 50_000)
    ord_bf_id = ord_event_id + 1
    ord_bf_email_id = ord_event_id + 2
    cust_email = f"orders.proj.{suffix}@corpusterrae.ua"
    event_ids: list[str] = []
    customer_id: int | None = None

    try:
        # 1. Вхідні події order.created -> payment.succeeded -> order.status_updated
        customer_meta = {
            "external_user_id": ext_uid,
            "email": cust_email,
            "full_name": f"Андрій Проєкція {suffix}",
            "phone": "+380671234567",
            "tier": "standard",
        }
        ev1 = str(uuid.uuid4())
        event_ids.append(ev1)
        st1, res1 = _post_signed_event(
            {
                "event_id": ev1,
                "event_type": "order.created",
                "customer": customer_meta,
                "order": {
                    "order_id": ord_event_id,
                    "status": "pending",
                    "total": "9800.00",
                    "channel": "web",
                    "items_summary": [
                        {
                            "sku": "CT-RADX-35",
                            "product_name": "Рюкзак Radix 35L + Фляга",
                            "quantity": 1,
                        }
                    ],
                },
            }
        )
        assert st1 == 200, res1
        assert res1["vip_deal_created"] is False

        ev2 = str(uuid.uuid4())
        event_ids.append(ev2)
        st2, res2 = _post_signed_event(
            {
                "event_id": ev2,
                "event_type": "payment.succeeded",
                "customer": customer_meta,
                "order": {
                    "order_id": ord_event_id,
                    "status": "paid",
                    "total": "9800.00",
                    "channel": "web",
                    "tracking_number": f"NP-{suffix}",
                },
            }
        )
        assert st2 == 200, res2

        ev3 = str(uuid.uuid4())
        event_ids.append(ev3)
        st3, _ = _post_signed_event(
            {
                "event_id": ev3,
                "event_type": "order.status_updated",
                "customer": customer_meta,
                "order": {"order_id": ord_event_id, "status": "shipped"},
                "payload": {"order_id": ord_event_id, "status": "shipped"},
            }
        )
        assert st3 == 200

        # 2. Пакетний ідемпотентний backfill POST /api/v1/sync/orders (UID + email)
        bf_payload = {
            "orders": [
                {
                    "external_order_id": ord_bf_id,
                    "external_user_id": ext_uid,
                    "customer_email": cust_email,
                    "status": "delivered",
                    "payment_status": "paid",
                    "channel": "pos",
                    "total": "18200.00",
                    "tracking_number": f"POS-{suffix}",
                    "items_summary": [
                        {
                            "sku": "CT-SCOR-M",
                            "product_name": "Карго-штани Scoria 3L",
                            "quantity": 1,
                        }
                    ],
                    "ordered_at": datetime.now(UTC).isoformat(),
                },
                {
                    "external_order_id": ord_bf_email_id,
                    "customer_email": cust_email.upper(),
                    "status": "pending",
                    "payment_status": "pending",
                    "channel": "web",
                    "total": "3200.00",
                    "items_summary": [],
                },
            ]
        }
        st_bf1, bf1 = asgi_request(
            "POST",
            "/api/v1/sync/orders",
            headers=svc_headers,
            payload=bf_payload,
        )
        assert st_bf1 == 200, bf1
        assert bf1["ok"] is True
        assert bf1["synced_orders"] == 2
        assert bf1["linked_customers"] == 2
        assert bf1["vip_deals_created"] == 0

        # Повторний виклик backfill не створює дублікатів
        st_bf2, bf2 = asgi_request(
            "POST",
            "/api/v1/sync/orders",
            headers=svc_headers,
            payload=bf_payload,
        )
        assert st_bf2 == 200, bf2
        assert bf2["synced_orders"] == 2

        # 3. Перевіряємо GET /api/v1/crm/orders із фільтрами q/status/channel/cust
        with get_crm_connection() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT id FROM crm_customers WHERE external_user_id = %s",
                (ext_uid,),
            )
            row = cur.fetchone()
            assert row is not None
            customer_id = int(row["id"])

        st_all, list_all = asgi_request(
            "GET",
            f"/api/v1/crm/orders?customer_id={customer_id}&limit=10&offset=0",
            headers=admin_headers,
        )
        assert st_all == 200, list_all
        assert list_all["total"] == 3
        by_ext = {o["external_order_id"]: o for o in list_all["orders"]}
        assert by_ext[ord_event_id]["status"] == "shipped"
        assert by_ext[ord_event_id]["payment_status"] == "paid"
        assert by_ext[ord_event_id]["tracking_number"] == f"NP-{suffix}"
        assert by_ext[ord_bf_id]["channel"] == "pos"
        assert by_ext[ord_bf_email_id]["customer_id"] == customer_id

        st_q, list_q = asgi_request(
            "GET",
            f"/api/v1/crm/orders?q={ord_event_id}&status=shipped&channel=web",
            headers=admin_headers,
        )
        assert st_q == 200, list_q
        assert list_q["total"] == 1
        assert list_q["orders"][0]["external_order_id"] == ord_event_id

        # 4. Перевіряємо orders у Customer 360° та orders_ro_count у Overview
        st_360, c360 = asgi_request(
            "GET",
            f"/api/v1/crm/customers/{customer_id}",
            headers=admin_headers,
        )
        assert st_360 == 200, c360
        assert len(c360["orders"]) == 3

        st_ov, ov = asgi_request("GET", "/api/v1/crm/overview", headers=admin_headers)
        assert st_ov == 200, ov
        assert int(ov["orders_ro_count"]) >= 3
    finally:
        with get_crm_connection() as conn, conn.transaction(), conn.cursor() as cur:
            _cleanup_order_markers(
                cur, event_ids, [ord_event_id, ord_bf_id, ord_bf_email_id]
            )
            if customer_id is not None:
                cur.execute(
                    """
                    DELETE FROM crm_outbox_events
                    WHERE aggregate_type = 'customer' AND aggregate_id = %s
                    """,
                    (customer_id,),
                )
                cur.execute("DELETE FROM crm_customers WHERE id = %s", (customer_id,))
            cur.execute(
                "DELETE FROM crm_sessions WHERE token_hash = %s",
                (hash_session_token(token),),
            )


def test_auto_vip_concierge_deal_creation_and_idempotency() -> None:
    """Замовлення >= 15 000 UAH створює рівно 1 угоду VIP Concierge без дублювання."""
    if not crm_db_ready():
        pytest.skip("База crm_db (:5435) недоступна")

    suffix = uuid.uuid4().hex[:8]
    ext_uid = 930_000 + (int(suffix, 16) % 50_000)
    vip_order_id = 940_000 + (int(suffix, 16) % 50_000)
    bf_vip_order_id = vip_order_id + 1
    cust_email = f"vip.deal.{suffix}@corpusterrae.ua"
    event_ids: list[str] = []
    customer_id: int | None = None
    svc_headers = {"X-Corpus-Crm-Key": crm_settings.service_api_key}

    try:
        customer_meta = {
            "external_user_id": ext_uid,
            "email": cust_email,
            "full_name": f"Олена Консьєрж {suffix}",
            "tier": "standard",
        }

        # 1. order.created на 18 500 UAH створює угоду в vip_styling
        ev1 = str(uuid.uuid4())
        event_ids.append(ev1)
        st1, res1 = _post_signed_event(
            {
                "event_id": ev1,
                "event_type": "order.created",
                "customer": customer_meta,
                "order": {
                    "order_id": vip_order_id,
                    "status": "pending",
                    "total": "18500.00",
                    "channel": "web",
                },
            }
        )
        assert st1 == 200, res1
        assert res1["vip_deal_created"] is True

        # 2. Повторний payment.succeeded для того ж замовлення ідемпотентний (0 дублів)
        ev2 = str(uuid.uuid4())
        event_ids.append(ev2)
        st2, res2 = _post_signed_event(
            {
                "event_id": ev2,
                "event_type": "payment.succeeded",
                "customer": customer_meta,
                "order": {
                    "order_id": vip_order_id,
                    "status": "paid",
                    "total": "18500.00",
                    "channel": "web",
                },
            }
        )
        assert st2 == 200, res2
        assert res2["vip_deal_created"] is False

        with get_crm_connection() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT id FROM crm_customers WHERE external_user_id = %s",
                (ext_uid,),
            )
            cust_row = cur.fetchone()
            assert cust_row is not None
            customer_id = int(cust_row["id"])

            cur.execute(
                """
                SELECT d.id, d.amount, d.priority, p.code AS pipe_code
                FROM crm_deals d
                JOIN crm_pipelines p ON p.id = d.pipeline_id
                WHERE d.external_order_id = %s
                """,
                (vip_order_id,),
            )
            deals = cur.fetchall()
        assert len(deals) == 1
        assert deals[0]["pipe_code"] == "vip_styling"
        assert float(deals[0]["amount"]) == 18500.0
        assert deals[0]["priority"] == "high"

        # 3. Backfill high-ticket замовлення (>= 25 000 -> urgent) також ідемпотентний
        bf_body = {
            "orders": [
                {
                    "external_order_id": bf_vip_order_id,
                    "external_user_id": ext_uid,
                    "customer_email": cust_email,
                    "status": "paid",
                    "payment_status": "paid",
                    "channel": "pos",
                    "total": "26900.00",
                }
            ]
        }
        st_b1, b1 = asgi_request(
            "POST", "/api/v1/sync/orders", headers=svc_headers, payload=bf_body
        )
        assert st_b1 == 200, b1
        assert b1["vip_deals_created"] == 1

        st_b2, b2 = asgi_request(
            "POST", "/api/v1/sync/orders", headers=svc_headers, payload=bf_body
        )
        assert st_b2 == 200, b2
        assert b2["vip_deals_created"] == 0
    finally:
        with get_crm_connection() as conn, conn.transaction(), conn.cursor() as cur:
            _cleanup_order_markers(cur, event_ids, [vip_order_id, bf_vip_order_id])
            if customer_id is not None:
                cur.execute(
                    """
                    DELETE FROM crm_outbox_events
                    WHERE aggregate_type = 'customer' AND aggregate_id = %s
                    """,
                    (customer_id,),
                )
                cur.execute("DELETE FROM crm_customers WHERE id = %s", (customer_id,))


def test_health_check_access_filter_structured_http_sql_and_outbound_request_id(
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Фільтр глушить /health 200, HTTP-лог пише sql=N, вебхук прокидає X-Request-ID."""
    # 1. HealthCheckAccessFilter прибирає лише 200 /api/v1/health і пропускає решту
    flt = HealthCheckAccessFilter()
    rec_health_200 = logging.LogRecord(
        "uvicorn.access",
        logging.INFO,
        __file__,
        1,
        '%s - "%s %s HTTP/%s" %d',
        ("127.0.0.1:50000", "GET", "/api/v1/health", "1.1", 200),
        None,
    )
    rec_health_503 = logging.LogRecord(
        "uvicorn.access",
        logging.INFO,
        __file__,
        1,
        '%s - "%s %s HTTP/%s" %d',
        ("127.0.0.1:50000", "GET", "/api/v1/health", "1.1", 503),
        None,
    )
    rec_orders_200 = logging.LogRecord(
        "uvicorn.access",
        logging.INFO,
        __file__,
        1,
        '%s - "%s %s HTTP/%s" %d',
        ("127.0.0.1:50000", "GET", "/api/v1/crm/orders", "1.1", 200),
        None,
    )
    assert flt.filter(rec_health_200) is False
    assert flt.filter(rec_health_503) is True
    assert flt.filter(rec_orders_200) is True

    # 2. JsonCrmFormatter формує валідний JSON із request_id та service=corpus_crm
    json_fmt = JsonCrmFormatter()
    tok = bind_request_context("crm_json_trace_1")
    try:
        rec = logging.LogRecord(
            "corpus_crm.http",
            logging.INFO,
            __file__,
            1,
            "[CRM HTTP] [req=crm_json_trace_1] GET /api/v1/crm/orders -> 200",
            (),
            None,
        )
        parsed_json = json.loads(json_fmt.format(rec))
        assert parsed_json["service"] == "corpus_crm"
        assert parsed_json["request_id"] == "crm_json_trace_1"

        # 3. deliver_outbox_webhook прокидає X-Request-ID на вихідний CRM -> Store запит
        captured_headers: dict[str, str] = {}

        class _FakeResp:
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

        class _FakeOpener:
            def open(self, req: urllib.request.Request, timeout: float = 3.0):
                captured_headers.update({k.lower(): v for k, v in req.header_items()})
                return _FakeResp()

        monkeypatch.setattr(
            urllib.request, "build_opener", lambda *_args, **_kwargs: _FakeOpener()
        )
        ok, err = service.deliver_outbox_webhook(
            "http://api:8000/api/v1/webhooks/corpus-crm",
            {"event_type": "customer.vip_upgraded"},
        )
        assert ok is True
        assert err is None
        assert captured_headers.get("x-request-id") == "crm_json_trace_1"
    finally:
        reset_request_context(tok)

    # 4. Живий запит до БД фіксує sql>=1 у структурованому [CRM HTTP] рядку
    if not crm_db_ready():
        return
    token, admin_headers = _login_default_admin()
    try:
        monkeypatch.setattr(
            crm_api,
            "crm_settings",
            replace(crm_settings, log_http=True),
        )
        trace_id = "crm_sql_metrics_99"
        with caplog.at_level(logging.INFO, logger="corpus_crm.http"):
            st_ov, _, _ = asgi_request_with_headers(
                "GET",
                "/api/v1/crm/overview",
                headers={**admin_headers, "X-Request-ID": trace_id},
            )
        assert st_ov == 200
        http_lines = [
            rec.message
            for rec in caplog.records
            if "[CRM HTTP]" in rec.message and f"[req={trace_id}]" in rec.message
        ]
        assert http_lines, (
            "Очікувався структурований [CRM HTTP] рядок із SQL-лічильником"
        )
        assert "sql=" in http_lines[-1]
        assert "sql=0" not in http_lines[-1]
    finally:
        with get_crm_connection() as conn, conn.transaction(), conn.cursor() as cur:
            cur.execute(
                "DELETE FROM crm_sessions WHERE token_hash = %s",
                (hash_session_token(token),),
            )


def test_alembic_0002_crm_orders_head_and_seed_demo_prod_guard(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Alembic head == 0002_crm_orders, індекс deals унікальний, prod guard."""
    # 1. Перевіряємо структуру ревізії 0002_crm_orders та блокування downgrade
    cfg = AlembicConfig(str(REPO_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(REPO_ROOT / "alembic"))
    script = ScriptDirectory.from_config(cfg)
    assert script.get_heads() == ["0002_crm_orders"]

    rev_path = REPO_ROOT / "alembic" / "versions" / "0002_crm_orders_projection.py"
    spec = importlib.util.spec_from_file_location("crm_rev_0002", rev_path)
    assert spec is not None
    assert spec.loader is not None
    rev_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(rev_mod)
    assert rev_mod.revision == "0002_crm_orders"
    assert rev_mod.down_revision == "0001_baseline"
    with pytest.raises(NotImplementedError):
        rev_mod.downgrade()

    # 2. Перевіряємо блокування seed_crm_demo_data() у production
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("CRM_SERVICE_KEY", "prod_crm_service_key_secure_2026")
    monkeypatch.setenv("CRM_WEBHOOK_SECRET", "prod_crm_webhook_secret_secure_2026")
    monkeypatch.setenv("CRM_OPERATOR_PASSWORD", "ProdCrmOperator!2026")
    with pytest.raises(RuntimeError, match="production"):
        seed_demo.seed_crm_demo_data()

    # 3. Перевіряємо живу alembic_version та partial UNIQUE індекс у crm_db
    if not crm_db_ready():
        return
    with get_crm_connection() as conn, conn.cursor() as cur:
        cur.execute("SELECT version_num FROM alembic_version")
        assert [r["version_num"] for r in cur.fetchall()] == ["0002_crm_orders"]
        cur.execute(
            """
            SELECT i.indisunique
            FROM pg_class c
            JOIN pg_index i ON i.indexrelid = c.oid
            WHERE c.relname = 'idx_crm_deals_external_order'
            """
        )
        idx_row = cur.fetchone()
        assert idx_row is not None
        assert idx_row["indisunique"] is True


def test_crm_order_detail_endpoint_and_404() -> None:
    """GET /api/v1/crm/orders/{store_order_id} віддає повні позиції, клієнта та 404."""
    if not crm_db_ready():
        pytest.skip("База crm_db (:5435) недоступна")

    suffix = uuid.uuid4().hex[:8]
    token, admin_headers = _login_default_admin()
    svc_headers = {"X-Corpus-Crm-Key": crm_settings.service_api_key}
    store_order_id = 965_000 + (int(suffix, 16) % 40_000)
    missing_order_id = store_order_id + 999
    cust_email = f"order.detail.{suffix}@corpusterrae.ua"
    customer_id: int | None = None

    try:
        # 1. Без авторизації ендпоінт закритий (401)
        st_unauth, _ = asgi_request("GET", f"/api/v1/crm/orders/{store_order_id}")
        assert st_unauth == 401

        # 2. Створюємо клієнта та замовлення з кількома позиціями SKU
        st_cust, cust_res = asgi_request(
            "POST",
            "/api/v1/crm/customers",
            headers=admin_headers,
            payload={
                "email": cust_email,
                "full_name": f"Дарина Замовлення {suffix}",
                "phone": "+380501234567",
                "city": "Львів",
                "tier": "vip",
                "segment": "vip",
                "lead_source": "showroom",
            },
        )
        assert st_cust == 201, cust_res
        customer_id = int(cust_res["customer"]["id"])
        assert cust_res["customer"]["segment"] == "vip"

        st_sync, sync_res = asgi_request(
            "POST",
            "/api/v1/sync/orders",
            headers=svc_headers,
            payload={
                "orders": [
                    {
                        "external_order_id": store_order_id,
                        "customer_email": cust_email,
                        "status": "shipped",
                        "payment_status": "paid",
                        "channel": "pos",
                        "total": "30700.00",
                        "tracking_number": f"CT-ST-LVIV-{suffix}",
                        "items_summary": [
                            {
                                "sku": "CT-CENE-S",
                                "product_name": "Пуховик Cenere Noctis",
                                "size": "S",
                                "color": "Окислене Срібло",
                                "quantity": 1,
                                "unit_price": "21900.00",
                            },
                            {
                                "sku": "CT-NGHT-M",
                                "product_name": "Штани Nightwalk Straight",
                                "size": "M",
                                "color": "Холодний Попіл",
                                "quantity": 2,
                                "unit_price": "4400.00",
                            },
                        ],
                        "ordered_at": datetime.now(UTC).isoformat(),
                    }
                ]
            },
        )
        assert st_sync == 200, sync_res
        assert sync_res["synced_orders"] == 1

        # 3. Запитуємо GET /api/v1/crm/orders/{store_order_id} і звіряємо всі поля
        st_det, det = asgi_request(
            "GET",
            f"/api/v1/crm/orders/{store_order_id}",
            headers=admin_headers,
        )
        assert st_det == 200, det
        order = det["order"]
        assert order["external_order_id"] == store_order_id
        assert order["customer_id"] == customer_id
        assert order["customer_name"] == f"Дарина Замовлення {suffix}"
        assert order["customer_phone"] == "+380501234567"
        assert order["customer_city"] == "Львів"
        assert order["status"] == "shipped"
        assert order["payment_status"] == "paid"
        assert order["tracking_number"] == f"CT-ST-LVIV-{suffix}"
        assert "ST-LVIV" in order["fulfillment_label"]
        assert order["items_count"] == 2
        assert order["total_units"] == 3
        assert len(order["items_summary"]) == 2
        assert order["items_summary"][0]["sku"] == "CT-CENE-S"

        # 4. Неіснуюче замовлення повертає чистий 404
        st_404, body_404 = asgi_request(
            "GET",
            f"/api/v1/crm/orders/{missing_order_id}",
            headers=admin_headers,
        )
        assert st_404 == 404
        assert "detail" in body_404
    finally:
        with get_crm_connection() as conn, conn.transaction(), conn.cursor() as cur:
            _cleanup_order_markers(cur, [], [store_order_id])
            if customer_id is not None:
                cur.execute("DELETE FROM crm_customers WHERE id = %s", (customer_id,))
            cur.execute(
                "DELETE FROM crm_sessions WHERE token_hash = %s",
                (hash_session_token(token),),
            )


def test_ticket_internal_note_isolated_from_customer_and_outbox() -> None:
    """Внутрішня нотатка тікета не йде клієнту, не створює outbox і не змінює статус."""
    if not crm_db_ready():
        pytest.skip("База crm_db (:5435) недоступна")

    suffix = uuid.uuid4().hex[:8]
    token, admin_headers = _login_default_admin()
    svc_headers = {"X-Corpus-Crm-Key": crm_settings.service_api_key}
    ext_uid = 975_000 + (int(suffix, 16) % 20_000)
    customer_id: int | None = None

    try:
        # 1. Клієнт відкриває тікет через внутрішній S2S-міст
        st_create, created = asgi_request(
            "POST",
            "/api/v1/internal/tickets",
            headers=svc_headers,
            payload={
                "external_user_id": ext_uid,
                "email": f"internal.note.{suffix}@corpusterrae.ua",
                "full_name": "Максим Покупець",
                "tier": "standard",
                "subject": f"Перевірка доставки {suffix}",
                "category": "delivery",
                "message": "Коли відправлять посилку?",
            },
        )
        assert st_create == 201, created
        ticket_id = int(created["ticket"]["id"])
        customer_id = int(created["ticket"]["customer_id"])

        with get_crm_connection() as conn, conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) AS cnt FROM crm_outbox_events")
            outbox_before = int(cur.fetchone()["cnt"])

        # 2. Оператор додає внутрішню нотатку (is_internal_note=True)
        st_note, note_res = asgi_request(
            "POST",
            f"/api/v1/crm/tickets/{ticket_id}/messages",
            headers=admin_headers,
            payload={
                "body": "Внутрішній коментар: уточнити ТТН у менеджера WH-KYIV-HUB",
                "is_internal_note": True,
            },
        )
        assert st_note == 201, note_res
        assert note_res["message"]["is_internal_note"] is True
        assert note_res["ticket_status"] == "open"

        # 3. Перевіряємо: 0 клієнтських сповіщень, 0 outbox, клієнт НЕ бачить нотатку
        st_notif, notif_res = asgi_request(
            "GET",
            f"/api/v1/internal/customers/{ext_uid}/notifications",
            headers=svc_headers,
        )
        assert st_notif == 200
        assert notif_res["notifications"] == []

        with get_crm_connection() as conn, conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) AS cnt FROM crm_outbox_events")
            outbox_after = int(cur.fetchone()["cnt"])
        assert outbox_after == outbox_before

        st_cust_ticks, cust_ticks = asgi_request(
            "GET",
            f"/api/v1/internal/tickets/{ext_uid}",
            headers=svc_headers,
        )
        assert st_cust_ticks == 200
        assert len(cust_ticks["tickets"][0]["messages"]) == 1
        assert all(
            m["is_internal_note"] is False for m in cust_ticks["tickets"][0]["messages"]
        )

        # 4. Оператор бачить внутрішню нотатку в GET /api/v1/crm/tickets
        st_op_ticks, op_ticks = asgi_request(
            "GET", "/api/v1/crm/tickets", headers=admin_headers
        )
        assert st_op_ticks == 200
        matched = next(t for t in op_ticks["tickets"] if t["id"] == ticket_id)
        assert len(matched["messages"]) == 2
        assert matched["messages"][1]["is_internal_note"] is True

        # 5. Звичайна відповідь (is_internal_note=False) переводить тікет і йде клієнту
        st_pub, pub_res = asgi_request(
            "POST",
            f"/api/v1/crm/tickets/{ticket_id}/messages",
            headers=admin_headers,
            payload={
                "body": "Відправили сьогодні, ТТН вже у вашому кабінеті!",
                "is_internal_note": False,
            },
        )
        assert st_pub == 201, pub_res
        assert pub_res["message"]["is_internal_note"] is False
        assert pub_res["ticket_status"] == "waiting_customer"

        st_notif2, notif_res2 = asgi_request(
            "GET",
            f"/api/v1/internal/customers/{ext_uid}/notifications",
            headers=svc_headers,
        )
        assert st_notif2 == 200
        assert len(notif_res2["notifications"]) == 1
        assert notif_res2["notifications"][0]["template_key"] == "ticket_reply"

        st_cust_ticks2, cust_ticks2 = asgi_request(
            "GET",
            f"/api/v1/internal/tickets/{ext_uid}",
            headers=svc_headers,
        )
        assert st_cust_ticks2 == 200
        assert len(cust_ticks2["tickets"][0]["messages"]) == 2
        assert all(
            m["is_internal_note"] is False
            for m in cust_ticks2["tickets"][0]["messages"]
        )
    finally:
        with get_crm_connection() as conn, conn.transaction(), conn.cursor() as cur:
            if customer_id is not None:
                cur.execute("DELETE FROM crm_customers WHERE id = %s", (customer_id,))
            cur.execute(
                "DELETE FROM crm_sessions WHERE token_hash = %s",
                (hash_session_token(token),),
            )


def test_patch_deal_records_optional_note_in_customer_360() -> None:
    """PATCH /api/v1/crm/deals/{id} із note оновлює угоду й пише в 360° Timeline."""
    if not crm_db_ready():
        pytest.skip("База crm_db (:5435) недоступна")

    suffix = uuid.uuid4().hex[:8]
    token, admin_headers = _login_default_admin()
    customer_id: int | None = None

    try:
        st_c, c_res = asgi_request(
            "POST",
            "/api/v1/crm/customers",
            headers=admin_headers,
            payload={
                "email": f"deal.note.{suffix}@corpusterrae.ua",
                "full_name": f"Ігор Угода {suffix}",
            },
        )
        assert st_c == 201, c_res
        customer_id = int(c_res["customer"]["id"])

        st_p, p_res = asgi_request(
            "GET", "/api/v1/crm/pipelines", headers=admin_headers
        )
        assert st_p == 200
        pipe = p_res["pipelines"][0]

        st_d, d_res = asgi_request(
            "POST",
            "/api/v1/crm/deals",
            headers=admin_headers,
            payload={
                "pipeline_id": pipe["id"],
                "customer_id": customer_id,
                "title": f"Капсула {suffix}",
                "amount": "12000.00",
                "priority": "normal",
            },
        )
        assert st_d == 201, d_res
        deal_id = int(d_res["deal"]["id"])

        st_upd, upd_res = asgi_request(
            "PATCH",
            f"/api/v1/crm/deals/{deal_id}",
            headers=admin_headers,
            payload={
                "title": f"Капсула VIP {suffix}",
                "amount": "18500.00",
                "priority": "urgent",
                "note": "Узгодити примірку в ST-KYIV у п'ятницю",
            },
        )
        assert st_upd == 200, upd_res
        assert upd_res["deal"]["title"] == f"Капсула VIP {suffix}"
        assert upd_res["deal"]["amount"] == 18500.0
        assert upd_res["deal"]["priority"] == "urgent"

        st_360, c360 = asgi_request(
            "GET", f"/api/v1/crm/customers/{customer_id}", headers=admin_headers
        )
        assert st_360 == 200
        assert any("ST-KYIV" in n["body"] for n in c360["notes"]), (
            "Нотатка з PATCH deal має з'явитися у 360° нотатках"
        )
        assert any("ST-KYIV" in a["details"] for a in c360["activities"]), (
            "Нотатка з PATCH deal має з'явитися у 360° Timeline"
        )
    finally:
        with get_crm_connection() as conn, conn.transaction(), conn.cursor() as cur:
            if customer_id is not None:
                cur.execute("DELETE FROM crm_customers WHERE id = %s", (customer_id,))
            cur.execute(
                "DELETE FROM crm_sessions WHERE token_hash = %s",
                (hash_session_token(token),),
            )
