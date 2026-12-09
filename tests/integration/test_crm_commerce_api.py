"""Інтеграційні ASGI-тести CORPUS CRM v0.3.0 на живій БД crm_db (:5435)."""

import asyncio
import json
import uuid
from datetime import UTC, datetime, timedelta

import pytest

from config import crm_settings
from crm_api import app
from crypto import hash_password, hash_session_token
from db import check_crm_db_connection, get_crm_connection


def _asgi_request(
    method: str,
    path: str,
    *,
    headers: dict[str, str] | None = None,
    payload: dict | None = None,
) -> tuple[int, dict]:
    """Виконати реальний HTTP-запит через FastAPI ASGI без мережевого сокета."""
    body = (
        json.dumps(payload, ensure_ascii=False).encode("utf-8")
        if payload is not None
        else b""
    )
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
    """Перевірити, чи доступна локальна/Docker база crm_db (:5435)."""
    try:
        return check_crm_db_connection()
    except Exception:  # noqa: BLE001
        return False


def _login(email: str, password: str) -> dict:
    """Увійти під акаунтом оператора CRM та повернути відповідь з токеном."""
    status, data = _asgi_request(
        "POST",
        "/api/v1/auth/login",
        payload={"email": email, "password": password},
    )
    assert status == 200, data
    return data


def test_commerce_routes_closed_perimeter_and_rbac_403() -> None:
    """Маршрути v0.3.0 вимагають авторизацію (401) і права crm_roles (403)."""
    if not _crm_db_ready():
        pytest.skip("База crm_db (:5435) недоступна")

    # 1. Без токена всі операторські та S2S-маршрути відхиляються з 401
    for method, path in (
        ("GET", "/api/v1/crm/pipelines"),
        ("GET", "/api/v1/crm/deals"),
        ("GET", "/api/v1/crm/companies"),
        ("GET", "/api/v1/crm/tasks"),
        ("GET", "/api/v1/crm/catalog"),
        ("GET", "/api/v1/crm/meta"),
        ("POST", "/api/v1/sync/catalog"),
    ):
        st, _ = _asgi_request(method, path)
        assert st == 401, f"{method} {path} -> {st}"

    # 2. Створюємо тимчасового оператора support і перевіряємо RBAC 403
    suffix = uuid.uuid4().hex[:8]
    sup_email = f"support-{suffix}@test.corpusterrae.ua"
    sup_pwd = "SupPass!2026"
    with get_crm_connection() as conn, conn.transaction(), conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO crm_operators (email, password_hash, full_name, role)
            VALUES (%s, %s, 'Тест Саппорт', 'support')
            RETURNING id
            """,
            (sup_email, hash_password(sup_pwd)),
        )
        sup_op_id = int(cur.fetchone()["id"])

    try:
        login_res = _login(sup_email, sup_pwd)
        assert login_res["operator"]["permissions"]["can_manage_deals"] is False
        sup_headers = {"Authorization": f"Bearer {login_res['access_token']}"}

        st_read, _ = _asgi_request("GET", "/api/v1/crm/pipelines", headers=sup_headers)
        assert st_read == 200

        st_403_comp, _ = _asgi_request(
            "POST",
            "/api/v1/crm/companies",
            headers=sup_headers,
            payload={"name": "Forbidden Showroom"},
        )
        assert st_403_comp == 403

        st_403_esc, _ = _asgi_request(
            "POST",
            "/api/v1/crm/tasks/escalate-overdue",
            headers=sup_headers,
        )
        assert st_403_esc == 403
    finally:
        with get_crm_connection() as conn, conn.transaction(), conn.cursor() as cur:
            cur.execute("DELETE FROM crm_operators WHERE id = %s", (sup_op_id,))


def test_commerce_full_e2e_lifecycle_pipelines_deals_b2b_tasks_tags_catalog() -> None:
    """Повний E2E цикл v0.3.0: B2B, 3NF-теги, RO-каталог, угоди, авто-дії й SLA."""
    if not _crm_db_ready():
        pytest.skip("База crm_db (:5435) недоступна")

    suffix = uuid.uuid4().hex[:8]
    login_res = _login(
        crm_settings.default_operator_email,
        crm_settings.default_operator_password,
    )
    op_headers = {"Authorization": f"Bearer {login_res['access_token']}"}
    svc_headers = {"X-Corpus-Crm-Key": crm_settings.service_api_key}

    created_company_id: int | None = None
    created_customer_id: int | None = None
    created_tag_id: int | None = None
    created_custom_tag_slug = f"e2e-tag-{suffix}"
    synth_prod_ext_id = 910_000 + (int(suffix, 16) % 80_000)
    synth_var_ext_id = synth_prod_ext_id * 10 + 1

    try:
        # 1. B2B-компанія: створення (201), дублікат tax_id (409), оновлення (200)
        tax_id = f"UA{suffix.upper()}"
        st_c, comp_res = _asgi_request(
            "POST",
            "/api/v1/crm/companies",
            headers=op_headers,
            payload={
                "name": f"Showroom Test {suffix}",
                "company_type": "concept_store",
                "tax_id": tax_id,
                "city": "Київ",
                "email": f"b2b-{suffix}@showroom.ua",
            },
        )
        assert st_c == 201, comp_res
        created_company_id = comp_res["company"]["id"]

        st_dup, _ = _asgi_request(
            "POST",
            "/api/v1/crm/companies",
            headers=op_headers,
            payload={"name": "Duplicate Tax", "tax_id": tax_id},
        )
        assert st_dup == 409

        # 2. Холодний B2B-лід (external_user_id=NULL) + синхронізація 3NF-тегів
        st_cust, cust_res = _asgi_request(
            "POST",
            "/api/v1/crm/customers",
            headers=op_headers,
            payload={
                "email": f"lead-{suffix}@showroom.ua",
                "full_name": "Оксана Байєр",
                "company_id": created_company_id,
                "lead_source": "b2b",
            },
        )
        assert st_cust == 201, cust_res
        created_customer_id = cust_res["customer"]["id"]
        assert cust_res["customer"]["external_user_id"] is None

        st_tag_upd, upd_res = _asgi_request(
            "PATCH",
            f"/api/v1/crm/customers/{created_customer_id}",
            headers=op_headers,
            payload={"tags": ["b2b-showroom", f"Київ Дроп {suffix}"]},
        )
        assert st_tag_upd == 200, upd_res
        assert "b2b-showroom" in upd_res["customer"]["tags"]
        assert len(upd_res["customer"]["tag_details"]) == 2

        # 3. Синхронізація Read-Only каталогу PIM -> GET /api/v1/crm/catalog
        st_sync, sync_res = _asgi_request(
            "POST",
            "/api/v1/sync/catalog",
            headers=svc_headers,
            payload={
                "products": [
                    {
                        "external_product_id": synth_prod_ext_id,
                        "slug": f"coat-basalt-{suffix}",
                        "name": f"Пальто BASALT {suffix}",
                        "category_name": "Верхній одяг",
                        "collection_code": "LOT-005",
                        "variants": [
                            {
                                "external_variant_id": synth_var_ext_id,
                                "sku": f"CT-BSL-{suffix.upper()}",
                                "size": "M",
                                "color": "Graphite",
                                "unit_price": "10000.00",
                                "total_available_qty": 7,
                            }
                        ],
                    }
                ]
            },
        )
        assert st_sync == 200, sync_res
        assert sync_res["variants_synced"] == 1

        st_cat, cat_res = _asgi_request(
            "GET",
            f"/api/v1/crm/catalog?q={suffix}",
            headers=op_headers,
        )
        assert st_cat == 200, cat_res
        assert len(cat_res["products"]) == 1
        crm_variant_id = cat_res["products"][0]["variants"][0]["id"]

        # 4. Воронки -> створення угоди -> SKU-позиція -> композитний FK + авто-дії
        st_pipes, pipes_res = _asgi_request(
            "GET", "/api/v1/crm/pipelines", headers=op_headers
        )
        assert st_pipes == 200
        pipes_by_code = {p["code"]: p for p in pipes_res["pipelines"]}
        vip_pipe = pipes_by_code["vip_styling"]
        b2b_pipe = pipes_by_code["b2b_wholesale"]
        vip_stages = {s["code"]: s["id"] for s in vip_pipe["stages"]}

        st_deal, deal_res = _asgi_request(
            "POST",
            "/api/v1/crm/deals",
            headers=op_headers,
            payload={
                "pipeline_id": vip_pipe["id"],
                "customer_id": created_customer_id,
                "company_id": created_company_id,
                "title": f"Шоурум капсула {suffix}",
                "priority": "high",
            },
        )
        assert st_deal == 201, deal_res
        deal_id = deal_res["deal"]["id"]

        # Додаємо SKU з RO-каталогу зі знижкою 10%: 2 * 10000 * 0.9 = 18000.00
        st_item, item_res = _asgi_request(
            "POST",
            f"/api/v1/crm/deals/{deal_id}/items",
            headers=op_headers,
            payload={
                "crm_variant_id": crm_variant_id,
                "quantity": 2,
                "discount_percent": "10.00",
            },
        )
        assert st_item == 201, item_res
        assert item_res["deal"]["amount"] == 18000.0
        assert item_res["items"][0]["line_total"] == 18000.0

        # Захист композитного FK: етап із іншої воронки відхиляється 400
        foreign_stage_id = b2b_pipe["stages"][0]["id"]
        st_bad_mv, _ = _asgi_request(
            "PATCH",
            f"/api/v1/crm/deals/{deal_id}/stage",
            headers=op_headers,
            payload={"stage_id": foreign_stage_id},
        )
        assert st_bad_mv == 400

        # Перехід на curation запускає авто-дію create_task:follow_up
        st_mv1, mv1_res = _asgi_request(
            "PATCH",
            f"/api/v1/crm/deals/{deal_id}/stage",
            headers=op_headers,
            payload={"stage_id": vip_stages["curation"], "note": "Готуємо луки"},
        )
        assert st_mv1 == 200, mv1_res
        assert "create_task:follow_up" in mv1_res["auto_actions_executed"]
        assert len(mv1_res["history"]) == 2

        # Перехід на won закриває угоду, шле vip_welcome і збільшує LTV компанії
        st_won, won_res = _asgi_request(
            "PATCH",
            f"/api/v1/crm/deals/{deal_id}/stage",
            headers=op_headers,
            payload={"stage_id": vip_stages["won"]},
        )
        assert st_won == 200, won_res
        assert won_res["deal"]["status"] == "won"
        assert "send_template:vip_welcome" in won_res["auto_actions_executed"]

        st_comps, comps_res = _asgi_request(
            "GET", f"/api/v1/crm/companies?q={suffix}", headers=op_headers
        )
        assert st_comps == 200
        assert comps_res["companies"][0]["lifetime_value"] == 18000.0
        assert comps_res["companies"][0]["status"] == "active"

        # 5. Прострочена задача -> ескалація SLA + 360° активність + meta/tags CRUD
        past_due = (datetime.now(UTC) - timedelta(hours=3)).isoformat()
        st_tk, tk_res = _asgi_request(
            "POST",
            "/api/v1/crm/tasks",
            headers=op_headers,
            payload={
                "title": f"Прострочений дзвінок {suffix}",
                "task_type": "call",
                "priority": "urgent",
                "customer_id": created_customer_id,
                "deal_id": deal_id,
                "due_at": past_due,
            },
        )
        assert st_tk == 201, tk_res
        overdue_task_id = tk_res["task"]["id"]

        st_esc, esc_res = _asgi_request(
            "POST",
            "/api/v1/crm/tasks/escalate-overdue",
            headers=op_headers,
        )
        assert st_esc == 200, esc_res
        assert overdue_task_id in esc_res["escalated_task_ids"]

        st_act, _ = _asgi_request(
            "POST",
            f"/api/v1/crm/customers/{created_customer_id}/activities",
            headers=op_headers,
            payload={
                "activity_type": "fitting",
                "direction": "outbound",
                "subject": "Примірка в шоурумі Київ",
            },
        )
        assert st_act == 201

        st_360, c360 = _asgi_request(
            "GET",
            f"/api/v1/crm/customers/{created_customer_id}",
            headers=op_headers,
        )
        assert st_360 == 200
        assert len(c360["deals"]) == 1
        assert len(c360["activities"]) >= 3

        st_meta, meta_res = _asgi_request("GET", "/api/v1/crm/meta", headers=op_headers)
        assert st_meta == 200
        assert len(meta_res["teams"]) >= 3
        assert len(meta_res["roles"]) == 5

        st_ctag, ctag_res = _asgi_request(
            "POST",
            "/api/v1/crm/tags",
            headers=op_headers,
            payload={
                "slug": created_custom_tag_slug,
                "name": "E2E Tag",
                "category": "campaign",
            },
        )
        assert st_ctag == 201
        created_tag_id = ctag_res["tag"]["id"]
        st_dtag, _ = _asgi_request(
            "DELETE",
            f"/api/v1/crm/tags/{created_tag_id}",
            headers=op_headers,
        )
        assert st_dtag == 200
        created_tag_id = None
    finally:
        # Чистимо всі тестові записи, не торкаючись реальних клієнтів і довідників
        with get_crm_connection() as conn, conn.transaction(), conn.cursor() as cur:
            if created_customer_id is not None:
                cur.execute(
                    "DELETE FROM crm_customers WHERE id = %s",
                    (created_customer_id,),
                )
            if created_company_id is not None:
                cur.execute(
                    "DELETE FROM crm_companies WHERE id = %s",
                    (created_company_id,),
                )
            cur.execute(
                "DELETE FROM crm_catalog_products WHERE external_product_id = %s",
                (synth_prod_ext_id,),
            )
            cur.execute(
                "DELETE FROM crm_tags WHERE slug LIKE %s",
                (f"%{suffix}%",),
            )
            if created_tag_id is not None:
                cur.execute("DELETE FROM crm_tags WHERE id = %s", (created_tag_id,))
            cur.execute(
                "DELETE FROM crm_sessions WHERE token_hash = %s",
                (hash_session_token(login_res["access_token"]),),
            )
