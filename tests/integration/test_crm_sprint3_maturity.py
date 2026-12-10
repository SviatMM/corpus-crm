"""Інтеграційні тести Sprint 3 CORPUS CRM: X-Request-ID, OpenAPI DTO, Alembic, UI."""

import importlib
import importlib.util
import logging
import re
from dataclasses import replace
from pathlib import Path

import pytest
from alembic.config import Config as AlembicConfig
from alembic.script import ScriptDirectory
from conftest import asgi_request, asgi_request_with_headers, crm_db_ready
from fastapi.routing import APIRoute

import commerce
import commerce_router
import commerce_service
import crm_api
from config import crm_settings
from db import get_crm_connection

REPO_ROOT = Path(__file__).resolve().parents[2]


def _get_header_values(
    headers: list[tuple[str, str]],
    name: str,
) -> list[str]:
    """Повернути всі значення HTTP-заголовка за регістронезалежною назвою."""
    target = name.lower()
    return [val for key, val in headers if key == target]


def test_x_request_id_echo_autogeneration_sanitization_and_http_log(
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Middleware прокидає/генерує X-Request-ID, чистить сміття і пише в [CRM-HTTP]."""
    if not crm_db_ready():
        pytest.skip("База crm_db (:5435) недоступна")

    # 1. Запит без X-Request-ID отримує автозгенерований 16-hex ідентифікатор
    st_auto, body_auto, headers_auto = asgi_request_with_headers(
        "GET", "/api/v1/health"
    )
    assert st_auto == 200
    assert body_auto["status"] == "ok"
    auto_vals = _get_header_values(headers_auto, "x-request-id")
    assert len(auto_vals) == 1
    assert re.fullmatch(r"[0-9a-f]{16}", auto_vals[0]) is not None

    # 2. Безпечний вхідний X-Request-ID повертається у відповіді без змін
    custom_rid = "store_sync-2026_03"
    st_echo, _, headers_echo = asgi_request_with_headers(
        "GET",
        "/api/v1/health",
        headers={"X-Request-ID": custom_rid},
    )
    assert st_echo == 200
    assert _get_header_values(headers_echo, "x-request-id") == [custom_rid]

    # 3. Небезпечний або задовгий X-Request-ID ігнорується й замінюється на 16-hex
    for bad_rid in ("bad id;drop", "x" * 65, "trace/../../etc"):
        st_bad, _, headers_bad = asgi_request_with_headers(
            "GET",
            "/api/v1/health",
            headers={"X-Request-ID": bad_rid},
        )
        assert st_bad == 200
        returned = _get_header_values(headers_bad, "x-request-id")[0]
        assert returned != bad_rid
        assert re.fullmatch(r"[0-9a-f]{16}", returned) is not None

    # 4. У лог-рядку [CRM HTTP] фіксується точний X-Request-ID і SQL-метрики запиту
    monkeypatch.setattr(
        crm_api,
        "crm_settings",
        replace(crm_settings, log_sql=True, log_http=True),
    )
    trace_id = "crm_http_log-42"
    with caplog.at_level(logging.INFO, logger="corpus_crm.http"):
        st_me, _, headers_me = asgi_request_with_headers(
            "GET",
            "/api/v1/auth/me",
            headers={"X-Request-ID": trace_id},
        )
    assert st_me == 401
    assert _get_header_values(headers_me, "x-request-id") == [trace_id]
    assert any(
        "[CRM HTTP]" in rec.message and f"[req={trace_id}]" in rec.message
        for rec in caplog.records
    )


def test_openapi_typed_response_models_and_public_urls() -> None:
    """Усі API-маршрути мають типізований response_model і віддають публічні URL."""
    if not crm_db_ready():
        pytest.skip("База crm_db (:5435) недоступна")

    # 1. Кожен API-маршрут (/api/*) у crm_api та commerce_router має response_model
    all_routes = [*crm_api.app.routes, *commerce_router.router.routes]
    api_routes = [
        route
        for route in all_routes
        if isinstance(route, APIRoute) and route.path.startswith("/api/")
    ]
    assert len(api_routes) >= 48
    untyped = [route.path for route in api_routes if route.response_model is None]
    assert untyped == []

    # 2. Живий /openapi.json містить ключові типізовані схеми відповідей
    st_doc, spec, doc_headers = asgi_request_with_headers(
        "GET",
        "/openapi.json",
        headers={"X-Request-ID": "crm-openapi-check-1"},
    )
    assert st_doc == 200
    assert _get_header_values(doc_headers, "x-request-id") == ["crm-openapi-check-1"]
    schemas = spec["components"]["schemas"]
    expected_schemas = {
        "HealthResponse",
        "OperatorLoginResponse",
        "OperatorMeResponse",
        "LogoutResponse",
        "OverviewResponse",
        "CustomersListResponse",
        "Customer360Response",
        "PipelinesListResponse",
        "DealsListResponse",
        "DealDetailResponse",
        "CompaniesListResponse",
        "TasksListResponse",
        "CatalogListResponse",
        "CrmMetaResponse",
        "TagResponse",
    }
    assert expected_schemas.issubset(schemas.keys())

    # 3. /api/v1/health віддає store_public_url та bank_public_url без хардкоду
    st_health, health_body = asgi_request("GET", "/api/v1/health")
    assert st_health == 200
    assert health_body["store_public_url"] == crm_settings.store_public_url
    assert health_body["bank_public_url"] == crm_settings.bank_public_url

    # 4. Перевіряємо ключові операторські маршрути через ASGI + response_model
    st_login, login_body = asgi_request(
        "POST",
        "/api/v1/auth/login",
        payload={
            "email": crm_settings.default_operator_email,
            "password": crm_settings.default_operator_password,
        },
    )
    assert st_login == 200
    auth_headers = {"Authorization": f"Bearer {login_body['access_token']}"}
    try:
        st_me, me_body = asgi_request("GET", "/api/v1/auth/me", headers=auth_headers)
        assert st_me == 200
        assert me_body["store_public_url"] == crm_settings.store_public_url
        assert me_body["bank_public_url"] == crm_settings.bank_public_url
        assert "session_id" in me_body["operator"]

        for endpoint in (
            "/api/v1/crm/overview",
            "/api/v1/crm/customers",
            "/api/v1/crm/pipelines",
            "/api/v1/crm/deals",
            "/api/v1/crm/companies",
            "/api/v1/crm/tasks",
            "/api/v1/crm/catalog",
            "/api/v1/crm/meta",
        ):
            st_ep, _ = asgi_request("GET", endpoint, headers=auth_headers)
            assert st_ep == 200, f"Неочікуваний статус {st_ep} на {endpoint}"
    finally:
        st_out, out_body = asgi_request(
            "POST", "/api/v1/auth/logout", headers=auth_headers
        )
        assert st_out == 200
        assert out_body == {"ok": True}


def test_commerce_service_facade_size_and_domain_package_imports() -> None:
    """Фасад commerce_service.py <= 140 LOC і коректно делегує в пакет commerce/."""
    # 1. Перевіряємо компактність фасаду зворотної сумісності
    facade_path = REPO_ROOT / "src" / "commerce_service.py"
    loc = len(facade_path.read_text(encoding="utf-8").splitlines())
    assert loc <= 140

    # 2. Перевіряємо наявність усіх 6 доменних підмодулів пакета src/commerce/
    submodules = (
        "commerce.common",
        "commerce.pipelines",
        "commerce.deals",
        "commerce.companies_leads",
        "commerce.tasks_activities",
        "commerce.tags_catalog",
    )
    loaded = {name: importlib.import_module(name) for name in submodules}
    assert (
        commerce_service.list_pipelines is loaded["commerce.pipelines"].list_pipelines
    )
    assert commerce_service.list_deals is loaded["commerce.deals"].list_deals
    assert (
        commerce_service.list_companies
        is loaded["commerce.companies_leads"].list_companies
    )
    assert commerce_service.list_tasks is loaded["commerce.tasks_activities"].list_tasks
    assert commerce_service.get_crm_meta is loaded["commerce.tags_catalog"].get_crm_meta
    assert commerce.calculate_deal_item_total is (
        loaded["commerce.common"].calculate_deal_item_total
    )


def test_alembic_baseline_stamped_in_crm_db_and_downgrade_blocked() -> None:
    """Alembic має 0001_baseline у crm_db, а руйнівний downgrade заблоковано."""
    if not crm_db_ready():
        pytest.skip("База crm_db (:5435) недоступна")

    # 1. Перевіряємо конфігурацію Alembic і єдину head-ревізію 0002_crm_orders
    alembic_ini = REPO_ROOT / "alembic.ini"
    assert alembic_ini.is_file()
    env_py = (REPO_ROOT / "alembic" / "env.py").read_text(encoding="utf-8")
    assert "CRM_DATABASE_URL" in env_py
    assert "postgresql+psycopg://" in env_py

    cfg = AlembicConfig(str(alembic_ini))
    cfg.set_main_option("script_location", str(REPO_ROOT / "alembic"))
    script = ScriptDirectory.from_config(cfg)
    assert script.get_heads() == ["0002_crm_orders"]

    # 2. Перевіряємо блокування руйнівного downgrade у baseline-ревізії
    rev_path = REPO_ROOT / "alembic" / "versions" / "0001_baseline_schema.py"
    spec = importlib.util.spec_from_file_location("crm_baseline_rev", rev_path)
    assert spec is not None
    assert spec.loader is not None
    rev_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(rev_mod)
    assert rev_mod.revision == "0001_baseline"
    assert rev_mod.down_revision is None
    with pytest.raises(NotImplementedError):
        rev_mod.downgrade()

    # 3. Перевіряємо запис 0002_crm_orders у живій таблиці alembic_version crm_db
    with get_crm_connection() as conn, conn.cursor() as cur:
        cur.execute("SELECT version_num FROM alembic_version")
        versions = [row["version_num"] for row in cur.fetchall()]
    assert versions == ["0002_crm_orders"]


def test_live_ro_catalog_webp_frontend_hygiene_and_version_immobility() -> None:
    """У crm_catalog_products нуль .png, у фронтенді нуль dead code/портів/XSS."""
    if not crm_db_ready():
        pytest.skip("База crm_db (:5435) недоступна")

    # 1. Перевіряємо відсутність застарілих .png URL у RO-каталозі crm_db
    with get_crm_connection() as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT COUNT(*) AS cnt FROM crm_catalog_products "
            "WHERE image_url LIKE '%.png'"
        )
        png_count = int(cur.fetchone()["cnt"])
        cur.execute(
            "SELECT COUNT(*) AS cnt FROM crm_catalog_products "
            "WHERE image_url LIKE '/static/assets/images/%.webp'"
        )
        webp_count = int(cur.fetchone()["cnt"])
    assert png_count == 0
    assert webp_count >= 15

    # 2. Перевіряємо видалення tryOptionalGet, відсутність 127.0.0.1 та нуль .innerHTML
    api_js = (REPO_ROOT / "src" / "static" / "js" / "api.js").read_text(
        encoding="utf-8"
    )
    index_html = (REPO_ROOT / "src" / "static" / "index.html").read_text(
        encoding="utf-8"
    )
    app_js = (REPO_ROOT / "src" / "static" / "js" / "app.js").read_text(
        encoding="utf-8"
    )
    assert "tryOptionalGet" not in api_js
    assert "127.0.0.1" not in index_html
    assert "login-store-link" in index_html
    assert "bank-back-link" in index_html
    assert "applyExternalLinks" in app_js

    for js_file in (REPO_ROOT / "src" / "static" / "js").rglob("*.js"):
        content = js_file.read_text(encoding="utf-8")
        assert ".innerHTML" not in content
        assert ".outerHTML" not in content
        assert "insertAdjacentHTML" not in content

    # 3. Перевіряємо Version Immobility (версія залишається рівно 0.3.0)
    assert crm_api.app.version == "0.3.0"
    pyproject_text = (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert 'version = "0.3.0"' in pyproject_text
