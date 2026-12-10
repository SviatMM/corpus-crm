"""Інтеграційні регресійні тести Sprint 1 (C-03, H-01, H-04, M-04, M-05, L-03)."""

import asyncio
import json
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

import commerce_service
import service
from commerce_schemas import PipelineCreateRequest, PipelineStageCreateRequest
from config import crm_settings
from crm_api import app
from crypto import hash_password, hash_session_token, sign_timestamped_payload
from db import check_crm_db_connection, get_crm_connection
from schemas import (
    BackfillCustomerItem,
    BackfillSyncRequest,
    InternalBackInStockRequest,
)


def _asgi_request(
    method: str,
    path: str,
    *,
    headers: dict[str, str] | None = None,
    payload: dict | None = None,
    raw_body: bytes | None = None,
) -> tuple[int, dict]:
    """Виконати реальний HTTP-запит через FastAPI ASGI без мережевого сокета."""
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
        "client": ("127.0.0.1", 51000),
        "server": ("127.0.0.1", 8102),
    }

    sent = False
    status_code = 500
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
        elif message["type"] == "http.response.body":
            chunks.append(message.get("body", b""))

    asyncio.run(app(scope, receive, send))
    raw_resp = b"".join(chunks).decode("utf-8", errors="replace")
    try:
        parsed = json.loads(raw_resp) if raw_resp else {}
    except json.JSONDecodeError:
        parsed = {"raw": raw_resp}
    return status_code, parsed


def _crm_db_ready() -> bool:
    """Перевірити доступність бази crm_db (:5435) для інтеграційних тестів."""
    try:
        return check_crm_db_connection()
    except Exception:  # noqa: BLE001
        return False


def _login(email: str, password: str) -> dict:
    """Авторизувати оператора CRM і повернути access_token із профілем."""
    status, data = _asgi_request(
        "POST",
        "/api/v1/auth/login",
        payload={"email": email, "password": password},
    )
    assert status == 200, data
    return data


def _post_signed_event(event: dict) -> tuple[int, dict]:
    """Надіслати підписану Timestamp-HMAC подію в POST /api/v1/events."""
    raw_body = json.dumps(event, ensure_ascii=False).encode("utf-8")
    ts = str(int(time.time()))
    sig = sign_timestamped_payload(raw_body, ts, crm_settings.webhook_secret)
    return _asgi_request(
        "POST",
        "/api/v1/events",
        headers={
            "X-Corpus-Crm-Key": crm_settings.service_api_key,
            "X-Corpus-Crm-Timestamp": ts,
            "X-Corpus-Crm-Signature": sig,
        },
        raw_body=raw_body,
    )


def _create_temp_operator(role: str, suffix: str) -> tuple[int, dict, dict[str, str]]:
    """Створити тимчасового оператора CRM із заданою роллю та залогінити його."""
    email = f"sprint1-{role}-{suffix}@test.corpusterrae.ua"
    password = f"Sp1Pass!{suffix}"
    with get_crm_connection() as conn, conn.transaction(), conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO crm_operators (email, password_hash, full_name, role)
            VALUES (%s, %s, %s, %s)
            RETURNING id
            """,
            (email, hash_password(password), f"Тест {role}", role),
        )
        op_id = int(cur.fetchone()["id"])
    login_data = _login(email, password)
    headers = {"Authorization": f"Bearer {login_data['access_token']}"}
    return op_id, login_data, headers


def _cleanup_order_markers(cur, event_ids: list[str], order_ids: list[int]) -> None:
    """Видалити тестові події та маркери стану замовлень із processed_events."""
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


def test_c03_cold_lead_email_collision_merges_atomically() -> None:
    """C-03: подія з email холодного ліда лінкує запис без 500 UniqueViolation."""
    if not _crm_db_ready():
        pytest.skip("База crm_db (:5435) недоступна")

    suffix = uuid.uuid4().hex[:8]
    admin_login = _login(
        crm_settings.default_operator_email,
        crm_settings.default_operator_password,
    )
    admin_headers = {"Authorization": f"Bearer {admin_login['access_token']}"}

    company_id: int | None = None
    customer_id: int | None = None
    synth_uid = 810_000 + (int(suffix, 16) % 70_000)
    synth_order_id = 820_000 + (int(suffix, 16) % 70_000)
    event_ids: list[str] = []

    try:
        # 1. Створюємо B2B-компанію та холодного ліда без external_user_id
        st_comp, comp_res = _asgi_request(
            "POST",
            "/api/v1/crm/companies",
            headers=admin_headers,
            payload={"name": f"Merge Showroom {suffix}", "city": "Київ"},
        )
        assert st_comp == 201, comp_res
        company_id = comp_res["company"]["id"]

        lead_email = f"cold-merge-{suffix}@showroom.ua"
        st_lead, lead_res = _asgi_request(
            "POST",
            "/api/v1/crm/customers",
            headers=admin_headers,
            payload={
                "email": lead_email,
                "full_name": "Ірина Холодний Лід",
                "company_id": company_id,
                "lead_source": "b2b",
            },
        )
        assert st_lead == 201, lead_res
        customer_id = lead_res["customer"]["id"]
        assert lead_res["customer"]["external_user_id"] is None

        st_note, _ = _asgi_request(
            "POST",
            f"/api/v1/crm/customers/{customer_id}/notes",
            headers=admin_headers,
            payload={"body": "Нотатка до злиття"},
        )
        assert st_note == 201

        # 2. Вхідна подія order.created з тим самим email (у верхньому регістрі)
        ev1_id = str(uuid.uuid4())
        event_ids.append(ev1_id)
        st_ev1, ev1_res = _post_signed_event(
            {
                "event_id": ev1_id,
                "event_type": "order.created",
                "customer": {
                    "external_user_id": synth_uid,
                    "email": lead_email.upper(),
                    "full_name": "Ірина Покупець",
                    "phone": "+380671112233",
                    "tier": "standard",
                },
                "order": {"order_id": synth_order_id, "total": "5500.00"},
            }
        )
        assert st_ev1 == 200, ev1_res
        assert ev1_res["ok"] is True

        # 3. Перевіряємо: той самий customer_id, прив'язаний external_user_id і нотатка
        st_360, c360 = _asgi_request(
            "GET", f"/api/v1/crm/customers/{customer_id}", headers=admin_headers
        )
        assert st_360 == 200
        assert c360["customer"]["id"] == customer_id
        assert c360["customer"]["external_user_id"] == synth_uid
        assert c360["customer"]["company_id"] == company_id
        assert c360["customer"]["phone"] == "+380671112233"
        assert c360["customer"]["orders_count"] == 1
        assert len(c360["notes"]) == 1

        # 4. Повторна подія для вже прив'язаного external_user_id оновлює без помилок
        ev2_id = str(uuid.uuid4())
        event_ids.append(ev2_id)
        st_ev2, ev2_res = _post_signed_event(
            {
                "event_id": ev2_id,
                "event_type": "payment.succeeded",
                "customer": {
                    "external_user_id": synth_uid,
                    "email": lead_email,
                    "full_name": "Ірина Покупець",
                    "tier": "standard",
                },
                "order": {"order_id": synth_order_id, "total": "5500.00"},
            }
        )
        assert st_ev2 == 200, ev2_res
        st_360_2, c360_2 = _asgi_request(
            "GET", f"/api/v1/crm/customers/{customer_id}", headers=admin_headers
        )
        assert st_360_2 == 200
        assert c360_2["customer"]["paid_orders_count"] == 1
        assert c360_2["customer"]["lifetime_value"] == 5500.0
    finally:
        with get_crm_connection() as conn, conn.transaction(), conn.cursor() as cur:
            _cleanup_order_markers(cur, event_ids, [synth_order_id])
            if customer_id is not None:
                cur.execute("DELETE FROM crm_customers WHERE id = %s", (customer_id,))
            if company_id is not None:
                cur.execute("DELETE FROM crm_companies WHERE id = %s", (company_id,))
            cur.execute(
                "DELETE FROM crm_sessions WHERE token_hash = %s",
                (hash_session_token(admin_login["access_token"]),),
            )


def test_h01_bfla_rbac_matrix_blocks_analyst_and_restricts_support() -> None:
    """H-01: analyst отримує 403 на всі мутації, support обмежений підтримкою."""
    if not _crm_db_ready():
        pytest.skip("База crm_db (:5435) недоступна")

    suffix = uuid.uuid4().hex[:8]
    admin_login = _login(
        crm_settings.default_operator_email,
        crm_settings.default_operator_password,
    )
    admin_headers = {"Authorization": f"Bearer {admin_login['access_token']}"}
    svc_headers = {"X-Corpus-Crm-Key": crm_settings.service_api_key}

    temp_op_ids: list[int] = []
    customer_id: int | None = None
    company_id: int | None = None
    tag_id: int | None = None
    synth_uid = 830_000 + (int(suffix, 16) % 60_000)

    try:
        # 1. Створюємо операторів analyst, support і manager
        analyst_id, _, analyst_h = _create_temp_operator("analyst", suffix)
        support_id, _, support_h = _create_temp_operator("support", suffix)
        manager_id, _, manager_h = _create_temp_operator("manager", suffix)
        temp_op_ids.extend([analyst_id, support_id, manager_id])

        # 2. Готуємо тестові сутності (компанія, клієнт, тікет, угода, задача, тег)
        st, comp_res = _asgi_request(
            "POST",
            "/api/v1/crm/companies",
            headers=admin_headers,
            payload={"name": f"RBAC Corp {suffix}"},
        )
        assert st == 201
        company_id = comp_res["company"]["id"]

        st, tick_res = _asgi_request(
            "POST",
            "/api/v1/internal/tickets",
            headers=svc_headers,
            payload={
                "external_user_id": synth_uid,
                "email": f"rbac-cust-{suffix}@test.ua",
                "full_name": "RBAC Клієнт",
                "subject": "Питання щодо розміру",
                "category": "sizing",
                "message": "Підкажіть заміри M",
            },
        )
        assert st == 201, tick_res
        ticket_id = tick_res["ticket"]["id"]
        customer_id = tick_res["ticket"]["customer_id"]

        st, pipes_res = _asgi_request(
            "GET", "/api/v1/crm/pipelines", headers=admin_headers
        )
        assert st == 200
        vip_pipe = next(p for p in pipes_res["pipelines"] if p["code"] == "vip_styling")
        second_stage_id = vip_pipe["stages"][1]["id"]

        st, deal_res = _asgi_request(
            "POST",
            "/api/v1/crm/deals",
            headers=admin_headers,
            payload={
                "pipeline_id": vip_pipe["id"],
                "customer_id": customer_id,
                "title": f"RBAC Deal {suffix}",
            },
        )
        assert st == 201
        deal_id = deal_res["deal"]["id"]

        st, item_res = _asgi_request(
            "POST",
            f"/api/v1/crm/deals/{deal_id}/items",
            headers=admin_headers,
            payload={
                "sku_snapshot": f"SKU-{suffix}",
                "product_name": "Coat",
                "unit_price": "5000.00",
                "quantity": 1,
            },
        )
        assert st == 201
        item_id = item_res["created_item_id"]

        due_iso = (datetime.now(UTC) + timedelta(hours=12)).isoformat()
        st, admin_task_res = _asgi_request(
            "POST",
            "/api/v1/crm/tasks",
            headers=admin_headers,
            payload={
                "title": f"Admin Task {suffix}",
                "customer_id": customer_id,
                "due_at": due_iso,
            },
        )
        assert st == 201
        admin_task_id = admin_task_res["task"]["id"]

        st, tag_res = _asgi_request(
            "POST",
            "/api/v1/crm/tags",
            headers=admin_headers,
            payload={"slug": f"rbac-tag-{suffix}", "name": "RBAC Tag"},
        )
        assert st == 201
        tag_id = tag_res["tag"]["id"]

        st, meta_res = _asgi_request("GET", "/api/v1/crm/meta", headers=admin_headers)
        assert st == 200
        first_template_id = meta_res["templates"][0]["id"]

        # 3. Analyst: читання дозволено (200), УСІ мутації заборонені (403)
        assert _asgi_request("GET", "/api/v1/crm/overview", headers=analyst_h)[0] == 200
        assert (
            _asgi_request("GET", "/api/v1/crm/customers", headers=analyst_h)[0] == 200
        )

        analyst_mutations = [
            ("PATCH", f"/api/v1/crm/customers/{customer_id}", {"city": "Одеса"}),
            ("POST", f"/api/v1/crm/customers/{customer_id}/notes", {"body": "Note"}),
            ("PATCH", f"/api/v1/crm/tickets/{ticket_id}", {"status": "in_progress"}),
            ("POST", f"/api/v1/crm/tickets/{ticket_id}/messages", {"body": "Reply"}),
            (
                "POST",
                "/api/v1/crm/tasks",
                {"title": "Blocked task", "due_at": due_iso},
            ),
            ("PATCH", f"/api/v1/crm/tasks/{admin_task_id}", {"status": "done"}),
            ("POST", "/api/v1/crm/tasks/escalate-overdue", None),
            (
                "POST",
                f"/api/v1/crm/customers/{customer_id}/activities",
                {"subject": "Blocked call"},
            ),
            (
                "POST",
                "/api/v1/crm/pipelines",
                {
                    "code": f"an-{suffix}",
                    "name": "Blocked Pipe",
                    "stages": [
                        {"code": "s1", "name": "S1", "sort_order": 1},
                        {
                            "code": "s2",
                            "name": "S2",
                            "sort_order": 2,
                            "stage_type": "won",
                        },
                    ],
                },
            ),
            (
                "POST",
                "/api/v1/crm/deals",
                {
                    "pipeline_id": vip_pipe["id"],
                    "customer_id": customer_id,
                    "title": "Blocked Deal",
                },
            ),
            ("PATCH", f"/api/v1/crm/deals/{deal_id}", {"title": "Hacked"}),
            (
                "PATCH",
                f"/api/v1/crm/deals/{deal_id}/stage",
                {"stage_id": second_stage_id},
            ),
            (
                "POST",
                f"/api/v1/crm/deals/{deal_id}/items",
                {
                    "sku_snapshot": "X",
                    "product_name": "X",
                    "unit_price": "100.00",
                },
            ),
            ("DELETE", f"/api/v1/crm/deals/{deal_id}/items/{item_id}", None),
            ("POST", "/api/v1/crm/companies", {"name": "Blocked Corp"}),
            ("PATCH", f"/api/v1/crm/companies/{company_id}", {"city": "Львів"}),
            (
                "POST",
                "/api/v1/crm/customers",
                {"email": f"bl-{suffix}@test.ua", "full_name": "Blocked"},
            ),
            ("POST", "/api/v1/crm/tags", {"slug": f"bl-{suffix}", "name": "BL"}),
            ("DELETE", f"/api/v1/crm/tags/{tag_id}", None),
            (
                "POST",
                "/api/v1/crm/templates",
                {
                    "template_key": f"tpl.{suffix}",
                    "name": "Blocked",
                    "subject_template": "Subj",
                    "body_template": "Body",
                },
            ),
            ("PATCH", f"/api/v1/crm/templates/{first_template_id}", {"name": "Hack"}),
        ]
        for method, path, body in analyst_mutations:
            code, resp = _asgi_request(method, path, headers=analyst_h, payload=body)
            assert code == 403, f"Analyst {method} {path} -> {code}: {resp}"

        # 4. Support: дозволена підтримка, але заборонені VIP/B2B/угоди/воронки/шаблони
        assert (
            _asgi_request(
                "PATCH",
                f"/api/v1/crm/customers/{customer_id}",
                headers=support_h,
                payload={"city": "Львів"},
            )[0]
            == 200
        )
        assert (
            _asgi_request(
                "PATCH",
                f"/api/v1/crm/customers/{customer_id}",
                headers=support_h,
                payload={"tier": "vip"},
            )[0]
            == 403
        )
        assert (
            _asgi_request(
                "PATCH",
                f"/api/v1/crm/customers/{customer_id}",
                headers=support_h,
                payload={"company_id": company_id},
            )[0]
            == 403
        )
        assert (
            _asgi_request(
                "POST",
                f"/api/v1/crm/customers/{customer_id}/notes",
                headers=support_h,
                payload={"body": "Нотатка підтримки"},
            )[0]
            == 201
        )
        assert (
            _asgi_request(
                "PATCH",
                f"/api/v1/crm/tickets/{ticket_id}",
                headers=support_h,
                payload={"status": "in_progress", "assign_to_me": True},
            )[0]
            == 200
        )
        assert (
            _asgi_request(
                "POST",
                f"/api/v1/crm/tickets/{ticket_id}/messages",
                headers=support_h,
                payload={"body": "Підказуємо заміри!"},
            )[0]
            == 201
        )
        assert (
            _asgi_request(
                "POST",
                f"/api/v1/crm/customers/{customer_id}/activities",
                headers=support_h,
                payload={"subject": "Дзвінок підтримки"},
            )[0]
            == 201
        )
        st_stask, stask_res = _asgi_request(
            "POST",
            "/api/v1/crm/tasks",
            headers=support_h,
            payload={
                "title": f"Support Task {suffix}",
                "customer_id": customer_id,
                "due_at": due_iso,
            },
        )
        assert st_stask == 201
        support_task_id = stask_res["task"]["id"]

        # Support може оновити власну задачу (з аудитом), але не задачу адміна (403)
        st_supd, _ = _asgi_request(
            "PATCH",
            f"/api/v1/crm/tasks/{support_task_id}",
            headers=support_h,
            payload={"status": "done"},
        )
        assert st_supd == 200
        assert (
            _asgi_request(
                "PATCH",
                f"/api/v1/crm/tasks/{admin_task_id}",
                headers=support_h,
                payload={"status": "done"},
            )[0]
            == 403
        )

        # Перевіряємо запис аудиту оператора у crm_activities після update_task
        st_acts, acts_res = _asgi_request(
            "GET",
            f"/api/v1/crm/customers/{customer_id}/activities",
            headers=admin_headers,
        )
        assert st_acts == 200
        assert any(
            f"Оновлено задачу #{support_task_id}" in a["subject"]
            and a["operator_name"] == "Тест support"
            for a in acts_res["activities"]
        )

        # Support отримує 403 на комерційні мутації
        assert (
            _asgi_request(
                "POST",
                "/api/v1/crm/deals",
                headers=support_h,
                payload={
                    "pipeline_id": vip_pipe["id"],
                    "customer_id": customer_id,
                    "title": "No Deal",
                },
            )[0]
            == 403
        )
        assert (
            _asgi_request(
                "PATCH",
                f"/api/v1/crm/deals/{deal_id}/stage",
                headers=support_h,
                payload={"stage_id": second_stage_id},
            )[0]
            == 403
        )
        assert (
            _asgi_request("DELETE", f"/api/v1/crm/tags/{tag_id}", headers=support_h)[0]
            == 403
        )

        # 5. Manager: угоди/теги дозволено, але воронки/видалення тегів/ескалація -> 403
        assert (
            _asgi_request(
                "PATCH",
                f"/api/v1/crm/deals/{deal_id}",
                headers=manager_h,
                payload={"priority": "urgent"},
            )[0]
            == 200
        )
        assert (
            _asgi_request(
                "POST", "/api/v1/crm/tasks/escalate-overdue", headers=manager_h
            )[0]
            == 403
        )
        assert (
            _asgi_request("DELETE", f"/api/v1/crm/tags/{tag_id}", headers=manager_h)[0]
            == 403
        )
    finally:
        with get_crm_connection() as conn, conn.transaction(), conn.cursor() as cur:
            if customer_id is not None:
                cur.execute("DELETE FROM crm_customers WHERE id = %s", (customer_id,))
            if company_id is not None:
                cur.execute("DELETE FROM crm_companies WHERE id = %s", (company_id,))
            if tag_id is not None:
                cur.execute("DELETE FROM crm_tags WHERE id = %s", (tag_id,))
            if temp_op_ids:
                cur.execute(
                    "DELETE FROM crm_tasks WHERE assigned_operator_id = ANY(%s)",
                    (temp_op_ids,),
                )
                cur.execute(
                    "DELETE FROM crm_operators WHERE id = ANY(%s)", (temp_op_ids,)
                )
            cur.execute(
                "DELETE FROM crm_sessions WHERE token_hash = %s",
                (hash_session_token(admin_login["access_token"]),),
            )


def test_h04_company_ltv_recalculation_and_idempotent_paid_revenue() -> None:
    """H-04: LTV компанії перераховується точно, а оплата замовлення ідемпотентна."""
    if not _crm_db_ready():
        pytest.skip("База crm_db (:5435) недоступна")

    suffix = uuid.uuid4().hex[:8]
    admin_login = _login(
        crm_settings.default_operator_email,
        crm_settings.default_operator_password,
    )
    admin_headers = {"Authorization": f"Bearer {admin_login['access_token']}"}

    comp1_id: int | None = None
    comp2_id: int | None = None
    cust_b2b_id: int | None = None
    cust_evt_id: int | None = None
    synth_uid = 840_000 + (int(suffix, 16) % 50_000)
    synth_order_id = 850_000 + (int(suffix, 16) % 50_000)
    event_ids: list[str] = []

    try:
        # 1. Перевірка B2B Company LTV: open -> won -> open -> won НЕ подвоює LTV
        _, c1 = _asgi_request(
            "POST",
            "/api/v1/crm/companies",
            headers=admin_headers,
            payload={"name": f"LTV One {suffix}"},
        )
        _, c2 = _asgi_request(
            "POST",
            "/api/v1/crm/companies",
            headers=admin_headers,
            payload={"name": f"LTV Two {suffix}"},
        )
        comp1_id = c1["company"]["id"]
        comp2_id = c2["company"]["id"]

        _, cust_res = _asgi_request(
            "POST",
            "/api/v1/crm/customers",
            headers=admin_headers,
            payload={
                "email": f"ltv-{suffix}@showroom.ua",
                "full_name": "LTV Контакт",
                "company_id": comp1_id,
            },
        )
        cust_b2b_id = cust_res["customer"]["id"]

        _, pipes = _asgi_request("GET", "/api/v1/crm/pipelines", headers=admin_headers)
        vip_pipe = next(p for p in pipes["pipelines"] if p["code"] == "vip_styling")
        stages = {s["code"]: s["id"] for s in vip_pipe["stages"]}

        _, deal_res = _asgi_request(
            "POST",
            "/api/v1/crm/deals",
            headers=admin_headers,
            payload={
                "pipeline_id": vip_pipe["id"],
                "customer_id": cust_b2b_id,
                "company_id": comp1_id,
                "title": f"LTV Deal {suffix}",
                "amount": "10000.00",
            },
        )
        deal_id = deal_res["deal"]["id"]

        def _get_company_ltv(cid: int) -> float:
            with get_crm_connection() as conn, conn.cursor() as cur:
                cur.execute(
                    "SELECT lifetime_value FROM crm_companies WHERE id = %s",
                    (cid,),
                )
                return float(cur.fetchone()["lifetime_value"])

        # open -> won -> open -> won (має бути 10000, потім 0, потім знову 10000!)
        assert (
            _asgi_request(
                "PATCH",
                f"/api/v1/crm/deals/{deal_id}/stage",
                headers=admin_headers,
                payload={"stage_id": stages["won"]},
            )[0]
            == 200
        )
        assert _get_company_ltv(comp1_id) == 10000.0

        assert (
            _asgi_request(
                "PATCH",
                f"/api/v1/crm/deals/{deal_id}/stage",
                headers=admin_headers,
                payload={"stage_id": stages["inquiry"]},
            )[0]
            == 200
        )
        assert _get_company_ltv(comp1_id) == 0.0

        assert (
            _asgi_request(
                "PATCH",
                f"/api/v1/crm/deals/{deal_id}/stage",
                headers=admin_headers,
                payload={"stage_id": stages["won"]},
            )[0]
            == 200
        )
        assert _get_company_ltv(comp1_id) == 10000.0

        # Оновлення суми won-угоди й перенос на іншу компанію
        assert (
            _asgi_request(
                "PATCH",
                f"/api/v1/crm/deals/{deal_id}",
                headers=admin_headers,
                payload={"amount": "15000.00"},
            )[0]
            == 200
        )
        assert _get_company_ltv(comp1_id) == 15000.0

        st_it, it_res = _asgi_request(
            "POST",
            f"/api/v1/crm/deals/{deal_id}/items",
            headers=admin_headers,
            payload={
                "sku_snapshot": f"LTV-{suffix}",
                "product_name": "Jacket",
                "unit_price": "2500.00",
                "quantity": 2,
            },
        )
        assert st_it == 201
        item_id = it_res["created_item_id"]
        assert _get_company_ltv(comp1_id) == 5000.0

        assert (
            _asgi_request(
                "PATCH",
                f"/api/v1/crm/deals/{deal_id}",
                headers=admin_headers,
                payload={"company_id": comp2_id},
            )[0]
            == 200
        )
        assert _get_company_ltv(comp1_id) == 0.0
        assert _get_company_ltv(comp2_id) == 5000.0

        assert (
            _asgi_request(
                "DELETE",
                f"/api/v1/crm/deals/{deal_id}/items/{item_id}",
                headers=admin_headers,
            )[0]
            == 200
        )
        assert _get_company_ltv(comp2_id) == 0.0

        # 2. Ідемпотентність Outbox: order.pos_created + payment.succeeded + mark_paid
        cust_payload = {
            "external_user_id": synth_uid,
            "email": f"pos-idemp-{suffix}@test.ua",
            "full_name": "POS Покупець",
            "tier": "standard",
        }
        order_payload = {"order_id": synth_order_id, "total": "4200.00"}

        for ev_type, extra_payload in (
            ("order.pos_created", {"order_id": synth_order_id, "total": "4200.00"}),
            ("payment.succeeded", {"order_id": synth_order_id, "total": "4200.00"}),
            (
                "order.status_updated",
                {
                    "order_id": synth_order_id,
                    "status": "delivered",
                    "mark_paid": True,
                },
            ),
        ):
            ev_id = str(uuid.uuid4())
            event_ids.append(ev_id)
            st_ev, ev_res = _post_signed_event(
                {
                    "event_id": ev_id,
                    "event_type": ev_type,
                    "customer": cust_payload,
                    "order": order_payload,
                    "payload": extra_payload,
                }
            )
            assert st_ev == 200, ev_res

        with get_crm_connection() as conn, conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, orders_count, paid_orders_count, lifetime_value
                FROM crm_customers
                WHERE external_user_id = %s
                """,
                (synth_uid,),
            )
            row = cur.fetchone()
            assert row is not None
            cust_evt_id = int(row["id"])
            assert int(row["orders_count"]) == 1
            assert int(row["paid_orders_count"]) == 1
            assert Decimal(str(row["lifetime_value"])) == Decimal("4200.00")

        # Повторний order.refunded із різним event_id списує лише один раз
        for _ in range(2):
            ev_id = str(uuid.uuid4())
            event_ids.append(ev_id)
            st_ref, ref_res = _post_signed_event(
                {
                    "event_id": ev_id,
                    "event_type": "order.refunded",
                    "customer": cust_payload,
                    "order": order_payload,
                }
            )
            assert st_ref == 200, ref_res

        with get_crm_connection() as conn, conn.cursor() as cur:
            cur.execute(
                """
                SELECT paid_orders_count, lifetime_value
                FROM crm_customers
                WHERE id = %s
                """,
                (cust_evt_id,),
            )
            row = cur.fetchone()
            assert int(row["paid_orders_count"]) == 0
            assert Decimal(str(row["lifetime_value"])) == Decimal("0.00")
    finally:
        with get_crm_connection() as conn, conn.transaction(), conn.cursor() as cur:
            _cleanup_order_markers(cur, event_ids, [synth_order_id])
            for cid in (cust_b2b_id, cust_evt_id):
                if cid is not None:
                    cur.execute("DELETE FROM crm_customers WHERE id = %s", (cid,))
            for comp_id in (comp1_id, comp2_id):
                if comp_id is not None:
                    cur.execute("DELETE FROM crm_companies WHERE id = %s", (comp_id,))
            cur.execute(
                "DELETE FROM crm_sessions WHERE token_hash = %s",
                (hash_session_token(admin_login["access_token"]),),
            )


def test_m04_delete_tag_syncs_legacy_jsonb_column() -> None:
    """M-04: видалення 3NF-тегу очищає його slug із legacy JSONB crm_customers.tags."""
    if not _crm_db_ready():
        pytest.skip("База crm_db (:5435) недоступна")

    suffix = uuid.uuid4().hex[:8]
    admin_login = _login(
        crm_settings.default_operator_email,
        crm_settings.default_operator_password,
    )
    admin_headers = {"Authorization": f"Bearer {admin_login['access_token']}"}

    customer_id: int | None = None
    tag_id: int | None = None
    slug = f"m04-tag-{suffix}"

    try:
        _, tag_res = _asgi_request(
            "POST",
            "/api/v1/crm/tags",
            headers=admin_headers,
            payload={"slug": slug, "name": "M04 Tag", "category": "campaign"},
        )
        tag_id = tag_res["tag"]["id"]

        _, cust_res = _asgi_request(
            "POST",
            "/api/v1/crm/customers",
            headers=admin_headers,
            payload={"email": f"m04-{suffix}@test.ua", "full_name": "M04 Клієнт"},
        )
        customer_id = cust_res["customer"]["id"]

        st_upd, upd_res = _asgi_request(
            "PATCH",
            f"/api/v1/crm/customers/{customer_id}",
            headers=admin_headers,
            payload={"tags": [slug]},
        )
        assert st_upd == 200
        assert upd_res["customer"]["tags"] == [slug]

        st_del, _ = _asgi_request(
            "DELETE", f"/api/v1/crm/tags/{tag_id}", headers=admin_headers
        )
        assert st_del == 200
        tag_id = None

        # Перевіряємо і API 360°, і фізичну колонку JSONB crm_customers.tags
        st_360, c360 = _asgi_request(
            "GET", f"/api/v1/crm/customers/{customer_id}", headers=admin_headers
        )
        assert st_360 == 200
        assert c360["customer"]["tags"] == []
        assert c360["customer"]["tag_details"] == []

        with get_crm_connection() as conn, conn.cursor() as cur:
            cur.execute("SELECT tags FROM crm_customers WHERE id = %s", (customer_id,))
            assert cur.fetchone()["tags"] == []
    finally:
        with get_crm_connection() as conn, conn.transaction(), conn.cursor() as cur:
            if customer_id is not None:
                cur.execute("DELETE FROM crm_customers WHERE id = %s", (customer_id,))
            if tag_id is not None:
                cur.execute("DELETE FROM crm_tags WHERE id = %s", (tag_id,))
            cur.execute(
                "DELETE FROM crm_sessions WHERE token_hash = %s",
                (hash_session_token(admin_login["access_token"]),),
            )


def test_m05_l03_stability_fk_400_infinity_422_tasks_200plus_bis_and_backfill() -> None:
    """M-05/L-03: FK->400, Infinity->422, >200 задач, конкурентний BiS, AOV backfill."""
    if not _crm_db_ready():
        pytest.skip("База crm_db (:5435) недоступна")

    suffix = uuid.uuid4().hex[:8]
    admin_login = _login(
        crm_settings.default_operator_email,
        crm_settings.default_operator_password,
    )
    admin_op = admin_login["operator"]
    admin_headers = {"Authorization": f"Bearer {admin_login['access_token']}"}

    customer_id: int | None = None
    backfill_cust_id: int | None = None
    bis_cust_id: int | None = None
    bulk_task_ids: list[int] = []
    created_pipe_codes: list[str] = []
    synth_bis_uid = 860_000 + (int(suffix, 16) % 40_000)
    synth_bf_uid = 870_000 + (int(suffix, 16) % 40_000)

    try:
        # 1. Infinity та переповнення суми угоди -> 422 (без 500)
        _, pipes = _asgi_request("GET", "/api/v1/crm/pipelines", headers=admin_headers)
        vip_pipe_id = next(
            p["id"] for p in pipes["pipelines"] if p["code"] == "vip_styling"
        )
        _, cust_res = _asgi_request(
            "POST",
            "/api/v1/crm/customers",
            headers=admin_headers,
            payload={"email": f"m05-{suffix}@test.ua", "full_name": "M05 Клієнт"},
        )
        customer_id = cust_res["customer"]["id"]

        for bad_amt in ("Infinity", "NaN", "99999999999.99"):
            st_inf, _ = _asgi_request(
                "POST",
                "/api/v1/crm/deals",
                headers=admin_headers,
                payload={
                    "pipeline_id": vip_pipe_id,
                    "customer_id": customer_id,
                    "title": "Bad Amount Deal",
                    "amount": bad_amt,
                },
            )
            assert st_inf == 422, f"Expected 422 for amount={bad_amt}, got {st_inf}"

        # 2. ForeignKeyViolation -> чистий HTTP 400 замість 500
        st_fk1, fk1_res = _asgi_request(
            "PATCH",
            f"/api/v1/crm/customers/{customer_id}",
            headers=admin_headers,
            payload={"company_id": 999_999_999},
        )
        assert st_fk1 == 400, fk1_res
        assert "detail" in fk1_res

        st_fk2, fk2_res = _asgi_request(
            "POST",
            "/api/v1/crm/tasks",
            headers=admin_headers,
            payload={
                "title": "FK Bad Deal Task",
                "deal_id": 999_999_999,
                "due_at": (datetime.now(UTC) + timedelta(hours=4)).isoformat(),
            },
        )
        assert st_fk2 == 400, fk2_res

        # 3. Змішані naive reminder_at + aware due_at не кидають 500 TypeError
        aware_due = datetime(2027, 1, 10, 15, 0, tzinfo=UTC)
        naive_rem_ok = "2027-01-10T12:00:00"
        naive_rem_late = "2027-01-10T18:00:00"
        st_dt_bad, _ = _asgi_request(
            "POST",
            "/api/v1/crm/tasks",
            headers=admin_headers,
            payload={
                "title": "Bad naive reminder",
                "due_at": aware_due.isoformat(),
                "reminder_at": naive_rem_late,
            },
        )
        assert st_dt_bad == 422

        # 4. >200 задач у crm_tasks: create_task та update_task не падають з IndexError
        earlier_due = datetime.now(UTC) - timedelta(days=30)
        with get_crm_connection() as conn, conn.transaction(), conn.cursor() as cur:
            for idx in range(205):
                cur.execute(
                    """
                    INSERT INTO crm_tasks (
                        title, task_type, priority, status,
                        assigned_operator_id, due_at
                    )
                    VALUES (%s, 'follow_up', 'normal', 'overdue', %s, %s)
                    RETURNING id
                    """,
                    (
                        f"Bulk {suffix} #{idx}",
                        admin_op["id"],
                        earlier_due + timedelta(seconds=idx),
                    ),
                )
                bulk_task_ids.append(int(cur.fetchone()["id"]))

        st_t206, t206_res = _asgi_request(
            "POST",
            "/api/v1/crm/tasks",
            headers=admin_headers,
            payload={
                "title": f"Task 206 {suffix}",
                "due_at": aware_due.isoformat(),
                "reminder_at": naive_rem_ok,
            },
        )
        assert st_t206 == 201, t206_res
        task_206_id = t206_res["task"]["id"]
        bulk_task_ids.append(task_206_id)

        st_u206, u206_res = _asgi_request(
            "PATCH",
            f"/api/v1/crm/tasks/{task_206_id}",
            headers=admin_headers,
            payload={"status": "done", "reminder_at": "2027-01-10T13:00:00"},
        )
        assert st_u206 == 200, u206_res
        assert u206_res["task"]["status"] == "done"

        # 5. Конкурентна підписка Back-in-Stock без 500 UniqueViolation
        bis_req = InternalBackInStockRequest(
            external_user_id=synth_bis_uid,
            email=f"bis-race-{suffix}@test.ua",
            full_name="BiS Race",
            variant_id=777123,
            sku=f"SKU-BIS-{suffix}",
            product_id=101,
            product_name="Parka",
            size="L",
            color="Black",
        )
        with ThreadPoolExecutor(max_workers=2) as pool:
            futs = [
                pool.submit(service.subscribe_back_in_stock_internal, bis_req)
                for _ in range(2)
            ]
            bis_results = [f.result() for f in futs]
        assert all(r["subscribed"] is True for r in bis_results)
        assert (
            bis_results[0]["subscription"]["id"] == bis_results[1]["subscription"]["id"]
        )
        with get_crm_connection() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT id FROM crm_customers WHERE external_user_id = %s",
                (synth_bis_uid,),
            )
            bis_cust_id = int(cur.fetchone()["id"])

        # 6. sync_backfill_customers перераховує AOV узгоджено з GREATEST(ltv, paid)
        service.sync_backfill_customers(
            BackfillSyncRequest(
                customers=[
                    BackfillCustomerItem(
                        external_user_id=synth_bf_uid,
                        email=f"bf-aov-{suffix}@test.ua",
                        full_name="Backfill AOV",
                        orders_count=3,
                        paid_orders_count=3,
                        lifetime_value=Decimal("30000.00"),
                    )
                ]
            )
        )
        # Надсилаємо менший застарілий знімок -> LTV 30000, paid 3, AOV має бути 10000!
        service.sync_backfill_customers(
            BackfillSyncRequest(
                customers=[
                    BackfillCustomerItem(
                        external_user_id=synth_bf_uid,
                        email=f"bf-aov-{suffix}@test.ua",
                        full_name="Backfill AOV",
                        orders_count=1,
                        paid_orders_count=1,
                        lifetime_value=Decimal("5000.00"),
                    )
                ]
            )
        )
        with get_crm_connection() as conn, conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, paid_orders_count, lifetime_value, avg_order_value
                FROM crm_customers
                WHERE external_user_id = %s
                """,
                (synth_bf_uid,),
            )
            bf_row = cur.fetchone()
            backfill_cust_id = int(bf_row["id"])
            assert int(bf_row["paid_orders_count"]) == 3
            assert Decimal(str(bf_row["lifetime_value"])) == Decimal("30000.00")
            assert Decimal(str(bf_row["avg_order_value"])) == Decimal("10000.00")

        # 7. Конкурентне створення default-воронки лишає рівно одну is_default=TRUE
        pipe_reqs = [
            PipelineCreateRequest(
                code=f"def-race-a-{suffix}",
                name=f"Default Race A {suffix}",
                is_default=True,
                stages=[
                    PipelineStageCreateRequest(code="open", name="Open", sort_order=1),
                    PipelineStageCreateRequest(
                        code="won", name="Won", sort_order=2, stage_type="won"
                    ),
                ],
            ),
            PipelineCreateRequest(
                code=f"def-race-b-{suffix}",
                name=f"Default Race B {suffix}",
                is_default=True,
                stages=[
                    PipelineStageCreateRequest(code="open", name="Open", sort_order=1),
                    PipelineStageCreateRequest(
                        code="won", name="Won", sort_order=2, stage_type="won"
                    ),
                ],
            ),
        ]
        created_pipe_codes.extend([r.code for r in pipe_reqs])
        with ThreadPoolExecutor(max_workers=2) as pool:
            pfuts = [
                pool.submit(commerce_service.create_pipeline, admin_op, r)
                for r in pipe_reqs
            ]
            for f in pfuts:
                f.result()

        with get_crm_connection() as conn, conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) AS cnt FROM crm_pipelines WHERE is_default")
            assert int(cur.fetchone()["cnt"]) == 1
    finally:
        with get_crm_connection() as conn, conn.transaction(), conn.cursor() as cur:
            if bulk_task_ids:
                cur.execute(
                    "DELETE FROM crm_tasks WHERE id = ANY(%s)", (bulk_task_ids,)
                )
            if created_pipe_codes:
                cur.execute(
                    "DELETE FROM crm_pipelines WHERE code = ANY(%s)",
                    (created_pipe_codes,),
                )
                cur.execute(
                    """
                    UPDATE crm_pipelines
                    SET is_default = (code = 'vip_styling')
                    WHERE code = 'vip_styling' OR is_default = TRUE
                    """
                )
            for cid in (customer_id, backfill_cust_id, bis_cust_id):
                if cid is not None:
                    cur.execute("DELETE FROM crm_customers WHERE id = %s", (cid,))
            cur.execute(
                "DELETE FROM crm_sessions WHERE token_hash = %s",
                (hash_session_token(admin_login["access_token"]),),
            )
