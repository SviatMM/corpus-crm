"""Інтеграційні тести Sprint 2: пул БД, lockout, HttpOnly cookie, Outbox і core CRM."""

import asyncio
import json
import threading
import time
import uuid
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import psycopg
import pytest
from conftest import (
    asgi_request,
    asgi_request_with_headers,
    crm_db_ready,
    extract_set_cookie,
)

import crm_api
import outbox_worker
import service
from auth_deps import CRM_SESSION_COOKIE_NAME
from config import crm_settings
from crypto import (
    hash_password,
    hash_session_token,
    sign_timestamped_payload,
    verify_password_dummy,
)
from db import (
    CRM_DB_OPTIONS,
    _FallbackConnectionPool,
    get_crm_connection,
    require_row,
)
from schemas import CustomerUpdateRequest


def _create_temp_operator(role: str = "manager") -> tuple[int, str, str]:
    """Створити тимчасового оператора у crm_db для ізольованого тесту."""
    suffix = uuid.uuid4().hex[:8]
    email = f"sprint2.{role}.{suffix}@corpusterrae.ua"
    password = f"Sp2Pass!{suffix}"
    with get_crm_connection() as conn, conn.transaction(), conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO crm_operators (email, password_hash, full_name, role)
            VALUES (%s, %s, %s, %s)
            RETURNING id
            """,
            (email, hash_password(password), f"Sprint2 {role} {suffix}", role),
        )
        op_id = int(require_row(cur.fetchone(), "temp_operator")["id"])
    return op_id, email, password


def _post_signed_event(event: dict) -> tuple[int, dict]:
    """Надіслати підписану Timestamp-HMAC подію в POST /api/v1/events."""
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


def _unique_ext_user_id() -> int:
    """Згенерувати унікальний зовнішній ID користувача без колізій із живими даними."""
    return 800_000_000 + (uuid.uuid4().int % 100_000_000)


# --- 1. H-08 + M-06: ПУЛ БД, ТАЙМАУТИ, LIFESPAN У THREADPOOL ТА PROD-ЗАГОЛОВКИ ---


def test_db_pool_timeouts_and_fallback_lifo_pool() -> None:
    """Пул crm_db задає lock/statement timeout, а LifoQueue fallback працює надійно."""
    if not crm_db_ready():
        pytest.skip("База crm_db (:5435) недоступна")

    # 1. Перевіряємо активні lock_timeout=5s та statement_timeout=15s у пулі crm_db
    with get_crm_connection() as conn, conn.cursor() as cur:
        cur.execute("SHOW lock_timeout")
        lock_timeout = require_row(cur.fetchone(), "lock_timeout")["lock_timeout"]
        cur.execute("SHOW statement_timeout")
        stmt_timeout = require_row(cur.fetchone(), "stmt_timeout")["statement_timeout"]
    assert lock_timeout == "5s"
    assert stmt_timeout == "15s"

    # 2. Перевіряємо резервний LifoQueue-пул: повторне використання, rollback і таймаут
    fallback_pool = _FallbackConnectionPool(
        crm_settings.database_url,
        min_size=1,
        max_size=1,
        timeout=0.3,
        kwargs={"options": CRM_DB_OPTIONS},
    )
    try:
        with fallback_pool.connection() as conn1, conn1.cursor() as cur1:
            cur1.execute("SELECT pg_backend_pid()")
            pid1 = cur1.fetchone()[0]

        with fallback_pool.connection() as conn2, conn2.cursor() as cur2:
            cur2.execute("SELECT pg_backend_pid()")
            pid2 = cur2.fetchone()[0]
        assert pid1 == pid2

        # Перевіряємо обмеження max_size=1 (другий паралельний запит отримує таймаут)
        with (
            fallback_pool.connection(),
            pytest.raises(psycopg.OperationalError, match="Таймаут"),
            fallback_pool.connection(timeout=0.15),
        ):
            pass

        # Перевіряємо відкат при винятку та збереження працездатності пулу
        with pytest.raises(RuntimeError, match="boom"), fallback_pool.connection():
            raise RuntimeError("boom")

        with fallback_pool.connection() as conn3, conn3.cursor() as cur3:
            cur3.execute("SELECT 1")
            assert cur3.fetchone()[0] == 1
    finally:
        fallback_pool.close()

    with (
        pytest.raises(psycopg.OperationalError, match="закрито"),
        fallback_pool.connection(),
    ):
        pass


def test_lifespan_threadpool_ddl_and_production_headers_m06(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Lifespan виносить init_crm_db у threadpool, prod вмикає HSTS і ховає docs."""
    # 1. Перевіряємо, що init_crm_db працює в worker-потоці, а не в Event Loop
    main_tid = threading.get_ident()
    observed_tids: dict[str, int] = {}

    def _fake_init_db() -> None:
        observed_tids["init"] = threading.get_ident()

    def _fake_close_pool() -> None:
        observed_tids["close"] = threading.get_ident()

    monkeypatch.setattr(crm_api, "init_crm_db", _fake_init_db)
    monkeypatch.setattr(crm_api, "close_crm_pool", _fake_close_pool)
    monkeypatch.setattr(
        crm_api,
        "crm_settings",
        replace(crm_settings, skip_startup_ddl=False),
    )

    async def _run_lifespan() -> None:
        async with crm_api.lifespan(crm_api.app):
            pass

    asyncio.run(_run_lifespan())
    assert observed_tids["init"] != main_tid
    assert observed_tids["close"] != main_tid

    # 2. Перевіряємо вимкнення /docs, /redoc, /openapi.json у production (M-06)
    assert crm_api._docs_urls_for_env("production") == {
        "docs_url": None,
        "redoc_url": None,
        "openapi_url": None,
    }
    assert crm_api._docs_urls_for_env("development") == {
        "docs_url": "/docs",
        "redoc_url": "/redoc",
        "openapi_url": "/openapi.json",
    }

    # 3. Перевіряємо заголовок Strict-Transport-Security у production vs development
    monkeypatch.setattr(
        crm_api,
        "crm_settings",
        replace(crm_settings, app_env="development"),
    )
    _, _, dev_headers = asgi_request_with_headers("GET", "/api/v1/health")
    assert not any(k == "strict-transport-security" for k, _ in dev_headers)

    monkeypatch.setattr(
        crm_api,
        "crm_settings",
        replace(crm_settings, app_env="production"),
    )
    _, _, prod_headers = asgi_request_with_headers("GET", "/api/v1/health")
    hsts_values = [v for k, v in prod_headers if k == "strict-transport-security"]
    assert hsts_values
    assert "max-age=31536000" in hsts_values[0]


# --- 2. H-06: LOCKOUT, CONSTANT-TIME DUMMY PBKDF2, IP/UA ТА HTTPONLY COOKIE ---


def test_operator_login_lockout_constant_time_and_audit_metadata(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Dummy PBKDF2 ховає email, 5 помилок дають 429 lockout, успіх пише IP/UA."""
    if not crm_db_ready():
        pytest.skip("База crm_db (:5435) недоступна")

    # 1. verify_password_dummy завжди повертає False і виконує реальну PBKDF2-роботу
    t0 = time.perf_counter()
    assert verify_password_dummy("NotARealPassword!2026") is False
    assert (time.perf_counter() - t0) >= 0.01

    # 2. Невідомий email гарантовано викликає verify_password_dummy і повертає 401
    dummy_calls = 0

    def _spy_dummy(pwd: str) -> bool:
        nonlocal dummy_calls
        dummy_calls += 1
        return verify_password_dummy(pwd)

    monkeypatch.setattr(service, "verify_password_dummy", _spy_dummy)
    st_unknown, _ = asgi_request(
        "POST",
        "/api/v1/auth/login",
        payload={
            "email": f"ghost.{uuid.uuid4().hex[:8]}@corpusterrae.ua",
            "password": "SomePassword123",
        },
    )
    assert st_unknown == 401
    assert dummy_calls == 1

    # 3. Створюємо тимчасового оператора і перевіряємо lockout після 5 невдалих спроб
    op_id, email, password = _create_temp_operator("manager")
    try:
        for attempt in range(1, 6):
            st_bad, _ = asgi_request(
                "POST",
                "/api/v1/auth/login",
                payload={"email": email, "password": f"WrongPass{attempt}!"},
            )
            assert st_bad == 401

        with get_crm_connection() as conn, conn.cursor() as cur:
            cur.execute(
                """
                SELECT failed_login_attempts,
                       locked_until,
                       (locked_until IS NOT NULL AND locked_until > NOW()) AS is_locked
                FROM crm_operators
                WHERE id = %s
                """,
                (op_id,),
            )
            op_state = require_row(cur.fetchone(), "locked_operator")
        assert int(op_state["failed_login_attempts"]) == 5
        assert op_state["is_locked"] is True

        # 4. 6-та спроба навіть із ПРАВИЛЬНИМ паролем повертає HTTP 429
        st_locked, data_locked = asgi_request(
            "POST",
            "/api/v1/auth/login",
            payload={"email": email, "password": password},
        )
        assert st_locked == 429, data_locked

        # 5. Після закінчення lockout вхід скидає лічильник і зберігає IP/UA
        with get_crm_connection() as conn, conn.transaction(), conn.cursor() as cur:
            cur.execute(
                """
                UPDATE crm_operators
                SET locked_until = NOW() - INTERVAL '1 minute'
                WHERE id = %s
                """,
                (op_id,),
            )

        custom_ua = "CORPUS-CRM-Audit-Client/2.0 (macOS)"
        st_ok, data_ok = asgi_request(
            "POST",
            "/api/v1/auth/login",
            headers={"User-Agent": custom_ua},
            payload={"email": email, "password": password},
            client_host="10.24.0.15",
        )
        assert st_ok == 200, data_ok
        token_hash = hash_session_token(data_ok["access_token"])

        with get_crm_connection() as conn, conn.cursor() as cur:
            cur.execute(
                """
                SELECT failed_login_attempts, locked_until
                FROM crm_operators
                WHERE id = %s
                """,
                (op_id,),
            )
            reset_row = require_row(cur.fetchone(), "reset_operator")
            cur.execute(
                """
                SELECT ip_address, user_agent
                FROM crm_sessions
                WHERE token_hash = %s
                """,
                (token_hash,),
            )
            sess_row = require_row(cur.fetchone(), "session_audit")

        assert int(reset_row["failed_login_attempts"]) == 0
        assert reset_row["locked_until"] is None
        assert sess_row["ip_address"] == "10.24.0.15"
        assert sess_row["user_agent"] == custom_ua
    finally:
        with get_crm_connection() as conn, conn.transaction(), conn.cursor() as cur:
            cur.execute("DELETE FROM crm_operators WHERE id = %s", (op_id,))


def test_httponly_cookie_auth_and_logout_revocation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Логін ставить HttpOnly cookie, API приймає cookie, logout його очищає."""
    if not crm_db_ready():
        pytest.skip("База crm_db (:5435) недоступна")

    op_id, email, password = _create_temp_operator("support")
    try:
        # 1. Входимо через POST /api/v1/auth/login і перевіряємо Set-Cookie
        st_login, data_login, login_headers = asgi_request_with_headers(
            "POST",
            "/api/v1/auth/login",
            payload={"email": email, "password": password},
        )
        assert st_login == 200, data_login
        raw_token = data_login["access_token"]
        set_cookie = extract_set_cookie(login_headers, CRM_SESSION_COOKIE_NAME)
        assert set_cookie is not None
        assert f"{CRM_SESSION_COOKIE_NAME}={raw_token}" in set_cookie
        assert "httponly" in set_cookie.lower()
        assert "samesite=lax" in set_cookie.lower()
        assert "path=/" in set_cookie.lower()

        # 2. Перевіряємо прапорець Secure для cookie у production-режимі
        monkeypatch.setattr(
            crm_api,
            "crm_settings",
            replace(crm_settings, app_env="production"),
        )
        st_prod, _, prod_headers = asgi_request_with_headers(
            "POST",
            "/api/v1/auth/login",
            payload={"email": email, "password": password},
        )
        assert st_prod == 200
        prod_cookie = extract_set_cookie(prod_headers, CRM_SESSION_COOKIE_NAME)
        assert prod_cookie is not None
        assert "; secure" in prod_cookie.lower()
        monkeypatch.setattr(crm_api, "crm_settings", crm_settings)

        # 3. Запити БЕЗ Authorization, лише з HttpOnly-кукі, успішно проходять (200)
        cookie_header = {"Cookie": f"{CRM_SESSION_COOKIE_NAME}={raw_token}"}
        st_me, data_me = asgi_request("GET", "/api/v1/auth/me", headers=cookie_header)
        assert st_me == 200, data_me
        assert data_me["operator"]["email"] == email

        st_ov, data_ov = asgi_request(
            "GET", "/api/v1/crm/overview", headers=cookie_header
        )
        assert st_ov == 200, data_ov
        assert "total_customers" in data_ov

        # 4. Logout лише по cookie відкликає сесію в БД та очищає cookie у відповіді
        st_out, data_out, out_headers = asgi_request_with_headers(
            "POST", "/api/v1/auth/logout", headers=cookie_header
        )
        assert st_out == 200, data_out
        assert data_out["ok"] is True
        clear_cookie = extract_set_cookie(out_headers, CRM_SESSION_COOKIE_NAME)
        assert clear_cookie is not None
        assert "max-age=0" in clear_cookie.lower()

        with get_crm_connection() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT revoked_at FROM crm_sessions WHERE token_hash = %s",
                (hash_session_token(raw_token),),
            )
            revoked_row = require_row(cur.fetchone(), "revoked_session")
        assert revoked_row["revoked_at"] is not None

        # 5. Повторний виклик із відкликаним cookie повертає 401
        st_after, _ = asgi_request("GET", "/api/v1/auth/me", headers=cookie_header)
        assert st_after == 401
    finally:
        with get_crm_connection() as conn, conn.transaction(), conn.cursor() as cur:
            cur.execute("DELETE FROM crm_operators WHERE id = %s", (op_id,))


# --- 3. H-05: НАДІЙНИЙ CRM_OUTBOX_EVENTS ТА 2-TX ВОРКЕР (BACKOFF + DLQ) ---


def test_vip_promotion_persists_durable_outbox_across_all_three_paths(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Апгрейд до VIP пише customer.vip_upgraded у crm_outbox_events у всіх 3 шляхах."""
    if not crm_db_ready():
        pytest.skip("База crm_db (:5435) недоступна")

    created_cust_ids: list[int] = []
    created_event_ids: list[str] = []
    op_id, email_op, pwd_op = _create_temp_operator("admin")

    try:
        # 1. Шлях 1: ingest_outbox_event при збої Store залишає pending (attempts=1)
        monkeypatch.setattr(
            service,
            "deliver_outbox_webhook",
            lambda _url, _payload, timeout=3.0: (False, "HTTP 503: Store down"),
        )
        ext_uid_1 = _unique_ext_user_id()
        ev_id_1 = str(uuid.uuid4())
        created_event_ids.append(ev_id_1)
        order_id_1 = ext_uid_1 + 101
        created_event_ids.append(
            str(uuid.uuid5(service._ORDER_STATE_NAMESPACE, f"order:{order_id_1}:paid"))
        )

        res_ev = service.ingest_outbox_event(
            {
                "event_id": ev_id_1,
                "event_type": "payment.succeeded",
                "source_service": "corpus_terrae",
                "customer": {
                    "external_user_id": ext_uid_1,
                    "email": f"vip.ev.{ext_uid_1}@corpusterrae.ua",
                    "full_name": "VIP Подія",
                    "tier": "standard",
                },
                "order": {"order_id": order_id_1, "total": "27500.00"},
            }
        )
        assert res_ev["vip_promoted"] is True
        assert res_ev["vip_webhook_delivered"] is False

        with get_crm_connection() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT id FROM crm_customers WHERE external_user_id = %s",
                (ext_uid_1,),
            )
            cid1 = int(require_row(cur.fetchone(), "cid1")["id"])
            created_cust_ids.append(cid1)
            cur.execute(
                """
                SELECT id, event_type, status, attempts, next_retry_at,
                       last_error, payload_json
                FROM crm_outbox_events
                WHERE aggregate_type = 'customer' AND aggregate_id = %s
                """,
                (cid1,),
            )
            ob1 = require_row(cur.fetchone(), "outbox1")
        assert ob1["event_type"] == "customer.vip_upgraded"
        assert ob1["status"] == "pending"
        assert int(ob1["attempts"]) == 1
        assert ob1["next_retry_at"] is not None
        assert "503" in str(ob1["last_error"])
        assert ob1["payload_json"]["event_id"] == str(ob1["id"])
        assert ob1["payload_json"]["external_user_id"] == ext_uid_1

        # 2. Шлях 2: update_customer при успіху Store одразу позначає рядок як published
        ext_uid_2 = _unique_ext_user_id()
        with get_crm_connection() as conn, conn.transaction(), conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO crm_customers (
                    external_user_id, email, full_name, tier, segment
                )
                VALUES (%s, %s, 'Ручний VIP', 'standard', 'active')
                RETURNING id
                """,
                (ext_uid_2, f"vip.upd.{ext_uid_2}@corpusterrae.ua"),
            )
            cid2 = int(require_row(cur.fetchone(), "cid2")["id"])
            created_cust_ids.append(cid2)

        login_data = service.login_operator(email_op, pwd_op)
        monkeypatch.setattr(
            service,
            "deliver_outbox_webhook",
            lambda _url, _payload, timeout=3.0: (True, None),
        )
        upd_res = service.update_customer(
            cid2,
            CustomerUpdateRequest(tier="vip"),
            operator=login_data["operator"],
        )
        assert upd_res["vip_webhook_delivered"] is True

        with get_crm_connection() as conn, conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, status, published_at, last_error, payload_json
                FROM crm_outbox_events
                WHERE aggregate_type = 'customer' AND aggregate_id = %s
                """,
                (cid2,),
            )
            ob2 = require_row(cur.fetchone(), "outbox2")
        assert ob2["status"] == "published"
        assert ob2["published_at"] is not None
        assert ob2["last_error"] is None
        assert ob2["payload_json"]["event_id"] == str(ob2["id"])

        # 3. Шлях 3: sync_backfill_customers також надійно пише в crm_outbox_events
        monkeypatch.setattr(
            service,
            "deliver_outbox_webhook",
            lambda _url, _payload, timeout=3.0: (False, "Connection refused"),
        )
        ext_uid_3 = _unique_ext_user_id()
        st_bf, bf_res = asgi_request(
            "POST",
            "/api/v1/sync/backfill",
            headers={"X-Corpus-Crm-Key": crm_settings.service_api_key},
            payload={
                "customers": [
                    {
                        "external_user_id": ext_uid_3,
                        "email": f"vip.bf.{ext_uid_3}@corpusterrae.ua",
                        "full_name": "Backfill VIP",
                        "tier": "standard",
                        "orders_count": 3,
                        "paid_orders_count": 3,
                        "lifetime_value": "31000.00",
                    }
                ]
            },
        )
        assert st_bf == 200, bf_res
        assert bf_res["vip_promoted_count"] == 1
        assert bf_res["vip_webhooks_delivered"] == 0

        with get_crm_connection() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT id FROM crm_customers WHERE external_user_id = %s",
                (ext_uid_3,),
            )
            cid3 = int(require_row(cur.fetchone(), "cid3")["id"])
            created_cust_ids.append(cid3)
            cur.execute(
                """
                SELECT status, attempts, last_error
                FROM crm_outbox_events
                WHERE aggregate_type = 'customer' AND aggregate_id = %s
                """,
                (cid3,),
            )
            ob3 = require_row(cur.fetchone(), "outbox3")
        assert ob3["status"] == "pending"
        assert int(ob3["attempts"]) == 1
        assert "Connection refused" in str(ob3["last_error"])
    finally:
        with get_crm_connection() as conn, conn.transaction(), conn.cursor() as cur:
            if created_cust_ids:
                cur.execute(
                    """
                    DELETE FROM crm_outbox_events
                    WHERE aggregate_type = 'customer' AND aggregate_id = ANY(%s)
                    """,
                    (created_cust_ids,),
                )
                cur.execute(
                    "DELETE FROM crm_customers WHERE id = ANY(%s)",
                    (created_cust_ids,),
                )
            if created_event_ids:
                cur.execute(
                    "DELETE FROM processed_events WHERE event_id = ANY(%s::uuid[])",
                    (created_event_ids,),
                )
            cur.execute(
                "DELETE FROM crm_orders WHERE external_order_id = %s",
                (order_id_1,),
            )
            cur.execute("DELETE FROM crm_operators WHERE id = %s", (op_id,))


def test_outbox_worker_two_tx_lease_backoff_dlq_and_heartbeat(tmp_path: Path) -> None:
    """Воркер crm_outbox_events виконує 2-TX lease, backoff, DLQ (10) і heartbeat."""
    if not crm_db_ready():
        pytest.skip("База crm_db (:5435) недоступна")

    ok_id = str(uuid.uuid4())
    dlq_id = str(uuid.uuid4())
    inserted_ids = [ok_id, dlq_id]
    lease_verified = False

    try:
        # 1. Вставляємо дві готові pending-події в crm_outbox_events
        with get_crm_connection() as conn, conn.transaction(), conn.cursor() as cur:
            for ev_id, agg_id in ((ok_id, 991001), (dlq_id, 991002)):
                payload = {
                    "event_id": ev_id,
                    "event_type": "customer.vip_upgraded",
                    "external_user_id": agg_id,
                    "email": f"worker.{agg_id}@corpusterrae.ua",
                    "tier": "vip",
                    "lifetime_value": "25500.00",
                    "paid_orders_count": 3,
                }
                cur.execute(
                    """
                    INSERT INTO crm_outbox_events (
                        id, aggregate_type, aggregate_id, event_type,
                        target_url, payload_json, status, attempts
                    )
                    VALUES (
                        %s::uuid, 'customer', %s, 'customer.vip_upgraded',
                        'http://127.0.0.1:8000/api/v1/webhooks/corpus-crm',
                        %s::jsonb, 'pending', 0
                    )
                    """,
                    (ev_id, agg_id, json.dumps(payload)),
                )

        # 2. Перший прохід: ok_id доставлено (з перевіркою 2-TX lease), dlq_id у backoff
        def _spy_dispatch(_url: str, payload: dict) -> tuple[bool, str | None]:
            nonlocal lease_verified
            ev_id = str(payload.get("event_id") or "")
            if ev_id == ok_id:
                # Окреме з'єднання бачить уже закомічений lease TX #1 без блокування
                with get_crm_connection() as conn2, conn2.cursor() as cur2:
                    cur2.execute(
                        """
                        SELECT (
                            next_retry_at IS NOT NULL AND next_retry_at > NOW()
                        ) AS leased
                        FROM crm_outbox_events
                        WHERE id = %s::uuid
                        """,
                        (ok_id,),
                    )
                    lease_verified = bool(
                        require_row(cur2.fetchone(), "lease_check")["leased"]
                    )
                return True, None
            if ev_id == dlq_id:
                return False, "HTTP 503: Store unavailable"
            return False, "Unrelated test event skipped"

        stats1 = outbox_worker.relay_pending_outbox_events(
            _spy_dispatch,
            limit=50,
            max_attempts=10,
            lease_seconds=45,
        )
        assert lease_verified is True
        assert stats1["published"] >= 1
        assert stats1["failed"] >= 1

        with get_crm_connection() as conn, conn.cursor() as cur:
            cur.execute(
                """
                SELECT status, published_at, next_retry_at, last_error
                FROM crm_outbox_events
                WHERE id = %s::uuid
                """,
                (ok_id,),
            )
            ok_row = require_row(cur.fetchone(), "ok_row")
            cur.execute(
                """
                SELECT status, attempts, next_retry_at, last_error,
                       (next_retry_at > NOW()) AS has_backoff
                FROM crm_outbox_events
                WHERE id = %s::uuid
                """,
                (dlq_id,),
            )
            retry_row = require_row(cur.fetchone(), "retry_row")

        assert ok_row["status"] == "published"
        assert ok_row["published_at"] is not None
        assert ok_row["next_retry_at"] is None
        assert retry_row["status"] == "pending"
        assert int(retry_row["attempts"]) == 1
        assert retry_row["has_backoff"] is True
        assert "503" in str(retry_row["last_error"])

        # 3. На 10-й невдалій спробі подія переводиться у DLQ (status='failed')
        with get_crm_connection() as conn, conn.transaction(), conn.cursor() as cur:
            cur.execute(
                """
                UPDATE crm_outbox_events
                SET attempts = 9, next_retry_at = NOW() - INTERVAL '1 second'
                WHERE id = %s::uuid
                """,
                (dlq_id,),
            )

        stats2 = outbox_worker.relay_pending_outbox_events(
            _spy_dispatch,
            limit=50,
            max_attempts=10,
        )
        assert stats2["dead_lettered"] >= 1

        with get_crm_connection() as conn, conn.cursor() as cur:
            cur.execute(
                """
                SELECT status, attempts, next_retry_at, last_error
                FROM crm_outbox_events
                WHERE id = %s::uuid
                """,
                (dlq_id,),
            )
            dlq_row = require_row(cur.fetchone(), "dlq_row")
        assert dlq_row["status"] == "failed"
        assert int(dlq_row["attempts"]) == 10
        assert dlq_row["next_retry_at"] is None
        assert "503" in str(dlq_row["last_error"])

        # 4. Перевіряємо запис heartbeat-файлу для Docker healthcheck
        hb_path = tmp_path / "corpus-crm-outbox.heartbeat"
        written = outbox_worker.write_heartbeat(hb_path)
        assert written == hb_path
        ts_value = float(hb_path.read_text(encoding="utf-8").strip())
        assert abs(ts_value - time.time()) < 5.0
    finally:
        with get_crm_connection() as conn, conn.transaction(), conn.cursor() as cur:
            cur.execute(
                "DELETE FROM crm_outbox_events WHERE id = ANY(%s::uuid[])",
                (inserted_ids,),
            )


# --- 4. CORE SERVICE.PY LIVE INTEGRATION TESTS ---


def test_core_service_customer_360_events_notes_and_search_live() -> None:
    """Перевіряємо ingest_outbox_event, дедуплікацію, нотатки, пошук і 360°-картку."""
    if not crm_db_ready():
        pytest.skip("База crm_db (:5435) недоступна")

    op_id, op_email, op_pwd = _create_temp_operator("manager")
    ext_uid = _unique_ext_user_id()
    cust_email = f"core360.{ext_uid}@corpusterrae.ua"
    order_id = ext_uid + 55
    ev_created = str(uuid.uuid4())
    ev_paid = str(uuid.uuid4())
    ev_receipt = str(uuid.uuid4())
    ev_refund = str(uuid.uuid4())
    all_event_ids = [
        ev_created,
        ev_paid,
        ev_receipt,
        ev_refund,
        str(uuid.uuid5(service._ORDER_STATE_NAMESPACE, f"order:{order_id}:created")),
        str(uuid.uuid5(service._ORDER_STATE_NAMESPACE, f"order:{order_id}:paid")),
        str(uuid.uuid5(service._ORDER_STATE_NAMESPACE, f"order:{order_id}:refunded")),
    ]
    cust_id: int | None = None

    try:
        # 1. Доставляємо життєвий цикл подій замовлення через POST /api/v1/events
        customer_meta = {
            "external_user_id": ext_uid,
            "email": cust_email,
            "full_name": "Марія Коваленко_Test%",
            "phone": "+380671112233",
            "tier": "standard",
        }
        st1, d1 = _post_signed_event(
            {
                "event_id": ev_created,
                "event_type": "order.created",
                "customer": customer_meta,
                "order": {"order_id": order_id, "total": "6400.00"},
            }
        )
        assert st1 == 200
        assert d1["duplicate"] is False

        st2, d2 = _post_signed_event(
            {
                "event_id": ev_paid,
                "event_type": "payment.succeeded",
                "customer": customer_meta,
                "order": {
                    "order_id": order_id,
                    "total": "6400.00",
                    "tracking_number": "20450987654321",
                },
            }
        )
        assert st2 == 200
        assert d2["communications_created"] == 1

        # Повторна доставка того ж event_id ідемпотентно повертає duplicate=True
        st_dup, d_dup = _post_signed_event(
            {
                "event_id": ev_paid,
                "event_type": "payment.succeeded",
                "customer": customer_meta,
                "order": {"order_id": order_id, "total": "6400.00"},
            }
        )
        assert st_dup == 200
        assert d_dup["duplicate"] is True

        st3, _ = _post_signed_event(
            {
                "event_id": ev_receipt,
                "event_type": "receipt.issued",
                "customer": customer_meta,
                "order": {"order_id": order_id, "total": "6400.00"},
                "payload": {"fiscal_code": "PRRO-TEST-001"},
            }
        )
        assert st3 == 200

        # 2. Знаходимо клієнта через безпечний ILIKE-пошук із спецсимволами % та _
        login_data = service.login_operator(op_email, op_pwd)
        auth_headers = {"Authorization": f"Bearer {login_data['access_token']}"}
        st_list, d_list = asgi_request(
            "GET",
            f"/api/v1/crm/customers?q={cust_email}&tier=standard&segment=active",
            headers=auth_headers,
        )
        assert st_list == 200, d_list
        assert len(d_list["customers"]) == 1
        cust_id = int(d_list["customers"][0]["id"])
        assert d_list["customers"][0]["lifetime_value"] == 6400.0
        assert d_list["customers"][0]["paid_orders_count"] == 1

        # 3. Додаємо закріплену нотатку і перевіряємо повну 360°-картку
        st_note, d_note = asgi_request(
            "POST",
            f"/api/v1/crm/customers/{cust_id}/notes",
            headers=auth_headers,
            payload={"body": "Полюбляє графітові пальта розміру M", "is_pinned": True},
        )
        assert st_note == 201, d_note

        st_360, d_360 = asgi_request(
            "GET",
            f"/api/v1/crm/customers/{cust_id}",
            headers=auth_headers,
        )
        assert st_360 == 200, d_360
        assert d_360["customer"]["id"] == cust_id
        assert len(d_360["notes"]) == 1
        assert d_360["notes"][0]["is_pinned"] is True
        assert len(d_360["communications"]) == 3

        # 4. Повернення коштів коректно зменшує LTV і paid_orders_count до 0
        st_ref, _ = _post_signed_event(
            {
                "event_id": ev_refund,
                "event_type": "order.refunded",
                "customer": customer_meta,
                "order": {"order_id": order_id, "total": "6400.00"},
            }
        )
        assert st_ref == 200
        after_360 = service.get_customer_360(cust_id)
        assert after_360["customer"]["lifetime_value"] == 0.0
        assert after_360["customer"]["paid_orders_count"] == 0
    finally:
        with get_crm_connection() as conn, conn.transaction(), conn.cursor() as cur:
            if cust_id is not None:
                cur.execute("DELETE FROM crm_customers WHERE id = %s", (cust_id,))
            cur.execute(
                "DELETE FROM processed_events WHERE event_id = ANY(%s::uuid[])",
                (all_event_ids,),
            )
            cur.execute(
                "DELETE FROM crm_orders WHERE external_order_id = %s",
                (order_id,),
            )
            cur.execute("DELETE FROM crm_operators WHERE id = %s", (op_id,))


def test_core_service_support_tickets_and_idor_live() -> None:
    """Перевіряємо тікети підтримки, IDOR-захист, відповіді оператора й сповіщення."""
    if not crm_db_ready():
        pytest.skip("База crm_db (:5435) недоступна")

    op_id, op_email, op_pwd = _create_temp_operator("support")
    ext_uid = _unique_ext_user_id()
    other_uid = ext_uid + 1
    s2s_headers = {"X-Corpus-Crm-Key": crm_settings.service_api_key}
    cust_id: int | None = None

    try:
        # 1. Клієнт створює тікет через внутрішній S2S-міст
        st_create, d_create = asgi_request(
            "POST",
            "/api/v1/internal/tickets",
            headers=s2s_headers,
            payload={
                "external_user_id": ext_uid,
                "email": f"ticket.{ext_uid}@corpusterrae.ua",
                "full_name": "Іван Покупець",
                "tier": "standard",
                "subject": "Уточнення замірів куртки",
                "category": "sizing",
                "message": "Підкажіть ширину плечей для розміру L.",
            },
        )
        assert st_create == 201, d_create
        ticket = d_create["ticket"]
        ticket_id = int(ticket["id"])
        cust_id = int(ticket["customer_id"])
        assert ticket["priority"] == "normal"
        assert ticket["status"] == "open"
        assert len(ticket["messages"]) == 1

        # 2. Інший клієнт не може дописати в чужий тікет (IDOR -> 404)
        st_idor, _ = asgi_request(
            "POST",
            f"/api/v1/internal/tickets/{ticket_id}/messages",
            headers=s2s_headers,
            payload={
                "external_user_id": other_uid,
                "sender_name": "Зловмисник",
                "body": "Спроба доступу до чужого тікета",
            },
        )
        assert st_idor == 404

        # 3. Оператор підтримки бере тікет у роботу та відповідає клієнту
        login_data = service.login_operator(op_email, op_pwd)
        op_headers = {"Authorization": f"Bearer {login_data['access_token']}"}

        st_upd, d_upd = asgi_request(
            "PATCH",
            f"/api/v1/crm/tickets/{ticket_id}",
            headers=op_headers,
            payload={"status": "in_progress", "priority": "high", "assign_to_me": True},
        )
        assert st_upd == 200, d_upd
        assert d_upd["ticket"]["priority"] == "high"

        st_reply, d_reply = asgi_request(
            "POST",
            f"/api/v1/crm/tickets/{ticket_id}/messages",
            headers=op_headers,
            payload={"body": "Для розміру L ширина плечей становить 49 см."},
        )
        assert st_reply == 201, d_reply
        assert d_reply["ticket_status"] == "waiting_customer"

        # 4. Клієнт відповідає у тікет (статус знову open) і отримує сповіщення
        st_cust_reply, _ = asgi_request(
            "POST",
            f"/api/v1/internal/tickets/{ticket_id}/messages",
            headers=s2s_headers,
            payload={
                "external_user_id": ext_uid,
                "sender_name": "Іван Покупець",
                "body": "Дякую, розмір L підходить!",
            },
        )
        assert st_cust_reply == 201

        st_list, d_list = asgi_request(
            "GET", f"/api/v1/internal/tickets/{ext_uid}", headers=s2s_headers
        )
        assert st_list == 200
        assert d_list["tickets"][0]["status"] == "open"
        assert len(d_list["tickets"][0]["messages"]) == 3

        st_notif, d_notif = asgi_request(
            "GET",
            f"/api/v1/internal/customers/{ext_uid}/notifications",
            headers=s2s_headers,
        )
        assert st_notif == 200
        assert any(
            n["template_key"] == "ticket_reply" for n in d_notif["notifications"]
        )
    finally:
        with get_crm_connection() as conn, conn.transaction(), conn.cursor() as cur:
            if cust_id is not None:
                cur.execute("DELETE FROM crm_customers WHERE id = %s", (cust_id,))
            cur.execute("DELETE FROM crm_operators WHERE id = %s", (op_id,))


def test_core_service_back_in_stock_and_supply_received_live() -> None:
    """Back-in-Stock ідемпотентний, а supply.received переводить його у notified."""
    if not crm_db_ready():
        pytest.skip("База crm_db (:5435) недоступна")

    ext_uid = _unique_ext_user_id()
    variant_1 = 700_000 + (uuid.uuid4().int % 90_000)
    variant_2 = variant_1 + 1
    sku_1 = f"CT-BIS-{variant_1}"
    sku_2 = f"CT-BIS-{variant_2}"
    ev_supply = str(uuid.uuid4())
    s2s_headers = {"X-Corpus-Crm-Key": crm_settings.service_api_key}
    cust_id: int | None = None

    try:
        # 1. Підписуємо клієнта двічі на той самий SKU — ідемпотентно без дублів
        sub_payload = {
            "external_user_id": ext_uid,
            "email": f"bis.{ext_uid}@corpusterrae.ua",
            "full_name": "Олена Очікує",
            "tier": "standard",
            "variant_id": variant_1,
            "sku": sku_1,
            "product_id": 501,
            "product_name": "Basalt Wool Coat",
            "size": "M",
            "color": "Graphite",
        }
        st1, d1 = asgi_request(
            "POST",
            "/api/v1/internal/back-in-stock",
            headers=s2s_headers,
            payload=sub_payload,
        )
        st2, d2 = asgi_request(
            "POST",
            "/api/v1/internal/back-in-stock",
            headers=s2s_headers,
            payload=sub_payload,
        )
        assert st1 == 201
        assert st2 == 201
        assert d1["subscription"]["id"] == d2["subscription"]["id"]
        assert d2["variant_ids"] == [variant_1]

        with get_crm_connection() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT id FROM crm_customers WHERE external_user_id = %s",
                (ext_uid,),
            )
            cust_id = int(require_row(cur.fetchone(), "bis_cust")["id"])

        # 2. Подія supply.received переводить підписку в notified і пише email-лог
        st_ev, d_ev = _post_signed_event(
            {
                "event_id": ev_supply,
                "event_type": "supply.received",
                "variant": {"variant_id": variant_1, "sku": sku_1},
                "payload": {"sku": sku_1, "qty": 12},
            }
        )
        assert st_ev == 200, d_ev
        assert d_ev["back_in_stock_notified"] == 1
        assert d_ev["communications_created"] == 1

        st_list, d_list = asgi_request(
            "GET", f"/api/v1/internal/back-in-stock/{ext_uid}", headers=s2s_headers
        )
        assert st_list == 200
        assert d_list["subscriptions"][0]["status"] == "notified"
        assert d_list["subscriptions"][0]["notified_at"] is not None
        assert d_list["variant_ids"] == []

        # 3. Перевіряємо скасування активної підписки (DELETE)
        sub2 = {**sub_payload, "variant_id": variant_2, "sku": sku_2}
        st_s2, _ = asgi_request(
            "POST", "/api/v1/internal/back-in-stock", headers=s2s_headers, payload=sub2
        )
        assert st_s2 == 201
        st_del, d_del = asgi_request(
            "DELETE",
            f"/api/v1/internal/back-in-stock/{ext_uid}/{variant_2}",
            headers=s2s_headers,
        )
        assert st_del == 200
        assert d_del["subscribed"] is False
        assert d_del["variant_ids"] == []
    finally:
        with get_crm_connection() as conn, conn.transaction(), conn.cursor() as cur:
            if cust_id is not None:
                cur.execute("DELETE FROM crm_customers WHERE id = %s", (cust_id,))
            cur.execute(
                "DELETE FROM processed_events WHERE event_id = %s::uuid",
                (ev_supply,),
            )


def test_core_service_sync_backfill_idempotent_merge_live(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """sync_backfill_customers зберігає максимум LTV і авто-підвищує до VIP."""
    if not crm_db_ready():
        pytest.skip("База crm_db (:5435) недоступна")

    monkeypatch.setattr(
        service,
        "deliver_outbox_webhook",
        lambda _url, _payload, timeout=3.0: (True, None),
    )
    ext_uid = _unique_ext_user_id()
    email = f"bfmerge.{ext_uid}@corpusterrae.ua"
    s2s_headers = {"X-Corpus-Crm-Key": crm_settings.service_api_key}
    cust_id: int | None = None

    try:
        # 1. Початковий backfill створює клієнта з LTV 12 000 UAH
        t1 = datetime(2026, 10, 1, 10, 0, tzinfo=UTC).isoformat()
        st1, d1 = asgi_request(
            "POST",
            "/api/v1/sync/backfill",
            headers=s2s_headers,
            payload={
                "customers": [
                    {
                        "external_user_id": ext_uid,
                        "email": email,
                        "full_name": "Артем Бекфіл",
                        "orders_count": 2,
                        "paid_orders_count": 1,
                        "lifetime_value": "12000.00",
                        "last_order_at": t1,
                    }
                ]
            },
        )
        assert st1 == 200, d1
        assert d1["synced_customers"] == 1
        assert d1["vip_promoted_count"] == 0

        # 2. Застарілий менший знімок не регресує LTV або лічильник оплачених замовлень
        st2, _ = asgi_request(
            "POST",
            "/api/v1/sync/backfill",
            headers=s2s_headers,
            payload={
                "customers": [
                    {
                        "external_user_id": ext_uid,
                        "email": email,
                        "full_name": "Артем Бекфіл",
                        "orders_count": 1,
                        "paid_orders_count": 0,
                        "lifetime_value": "4000.00",
                    }
                ]
            },
        )
        assert st2 == 200

        with get_crm_connection() as conn, conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, lifetime_value, paid_orders_count, tier
                FROM crm_customers
                WHERE external_user_id = %s
                """,
                (ext_uid,),
            )
            mid = require_row(cur.fetchone(), "bf_mid")
            cust_id = int(mid["id"])
        assert Decimal(str(mid["lifetime_value"])) == Decimal("12000.00")
        assert int(mid["paid_orders_count"]) == 1
        assert mid["tier"] == "standard"

        # 3. Оновлений знімок із LTV 26 000 UAH підвищує клієнта до VIP та пише outbox
        st3, d3 = asgi_request(
            "POST",
            "/api/v1/sync/backfill",
            headers=s2s_headers,
            payload={
                "customers": [
                    {
                        "external_user_id": ext_uid,
                        "email": email,
                        "full_name": "Артем Бекфіл",
                        "orders_count": 2,
                        "paid_orders_count": 2,
                        "lifetime_value": "26000.00",
                    }
                ]
            },
        )
        assert st3 == 200, d3
        assert d3["vip_promoted_count"] == 1
        assert d3["vip_webhooks_delivered"] == 1

        profile = service.get_customer_360(cust_id)["customer"]
        assert profile["tier"] == "vip"
        assert profile["avg_order_value"] == 13000.0
    finally:
        with get_crm_connection() as conn, conn.transaction(), conn.cursor() as cur:
            if cust_id is not None:
                cur.execute(
                    """
                    DELETE FROM crm_outbox_events
                    WHERE aggregate_type = 'customer' AND aggregate_id = %s
                    """,
                    (cust_id,),
                )
                cur.execute("DELETE FROM crm_customers WHERE id = %s", (cust_id,))
