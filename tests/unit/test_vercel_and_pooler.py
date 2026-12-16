"""Юніт-тести адаптації CORPUS CRM для Vercel Functions і Supabase Supavisor."""

import importlib.util
import json
import time
from pathlib import Path
from typing import Any

import pytest
from conftest import asgi_request
from fastapi import FastAPI

import crm_api
import db
import outbox_worker
import service
from config import crm_settings
from crypto import sign_timestamped_payload

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_vercel_main_exports_fastapi_app_and_config_files() -> None:
    """Точка входу main.py експортує FastAPI app, а vercel.json/pyproject коректні."""
    # 1. Завантажуємо кореневий main.py і перевіряємо реекспорт FastAPI-застосунку
    main_path = REPO_ROOT / "main.py"
    assert main_path.is_file()
    spec = importlib.util.spec_from_file_location("corpus_crm_vercel_main", main_path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    assert isinstance(module.app, FastAPI)
    assert module.app is crm_api.app

    # 2. Перевіряємо vercel.json, pyproject.toml та абсолютний шлях STATIC_DIR
    vercel_cfg = json.loads((REPO_ROOT / "vercel.json").read_text(encoding="utf-8"))
    assert vercel_cfg["functions"]["main.py"]["maxDuration"] == 30
    assert vercel_cfg["crons"] == [
        {"path": "/api/v1/internal/outbox/drain", "schedule": "0 6 * * *"}
    ]

    pyproject_text = (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert "[tool.vercel]" in pyproject_text
    assert 'entrypoint = "main:app"' in pyproject_text
    assert 'version = "0.3.0"' in pyproject_text
    assert crm_api.STATIC_DIR.is_absolute()
    assert (crm_api.STATIC_DIR / "index.html").is_file()


def test_supavisor_pooler_kwargs_and_vercel_pool_bounds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Supavisor вмикає prepare_threshold=None без options, а Vercel задає пул 0..4."""
    # 1. Пряме локальне підключення зберігає CRM_DB_OPTIONS без prepare_threshold
    monkeypatch.delenv("DB_TRANSACTION_POOLER", raising=False)
    monkeypatch.delenv("VERCEL", raising=False)
    monkeypatch.delenv("CRM_DB_POOL_MIN", raising=False)
    monkeypatch.delenv("CRM_DB_POOL_MAX", raising=False)

    direct_url = "postgresql://crm_admin:pass@127.0.0.1:5435/crm_db"
    direct_kwargs = db._build_connect_kwargs(direct_url)
    assert direct_kwargs["options"] == db.CRM_DB_OPTIONS
    assert "prepare_threshold" not in direct_kwargs
    assert db._resolve_pool_bounds()[:2] == (2, 10)

    # 2. Порт :6543 і хост pooler.supabase.com вимикають prepared statements і options
    for pooler_url in (
        "postgresql://postgres.ref:pass@db.example.com:6543/postgres",
        "postgresql://postgres.ref:pass@aws-0-eu-central-1.pooler.supabase.com:5432/postgres",
    ):
        pooler_kwargs = db._build_connect_kwargs(pooler_url)
        assert pooler_kwargs["prepare_threshold"] is None
        assert "options" not in pooler_kwargs

    # 3. Явний env DB_TRANSACTION_POOLER=1 працює навіть для локального URL
    monkeypatch.setenv("DB_TRANSACTION_POOLER", "1")
    env_kwargs = db._build_connect_kwargs(direct_url)
    assert env_kwargs["prepare_threshold"] is None
    assert "options" not in env_kwargs

    # 4. У середовищі Vercel Functions дефолтні межі пулу стають min_size=0, max_size=4
    monkeypatch.setenv("VERCEL", "1")
    assert db._resolve_pool_bounds()[:2] == (0, 4)


def test_outbox_drain_endpoint_auth_and_typed_response(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """GET/POST /api/v1/internal/outbox/drain fail-closed і приймає CRON/S2S ключі."""
    # 1. Ізолюємо relay_once, щоб перевірити авторизацію і контракт відповіді без БД
    captured_limits: list[int] = []

    def _fake_relay_once(*, limit: int = 50, **_kwargs: Any) -> dict[str, Any]:
        captured_limits.append(limit)
        return {
            "claimed": 3,
            "published": 2,
            "failed": 1,
            "dead_lettered": 0,
            "last_error": "HTTP 503",
        }

    monkeypatch.setattr(outbox_worker, "relay_once", _fake_relay_once)
    monkeypatch.delenv("CRON_SECRET", raising=False)

    # 2. Без ключів або з невірними обліковими даними маршрут повертає 401
    for method in ("GET", "POST"):
        st_anon, _ = asgi_request(method, "/api/v1/internal/outbox/drain")
        assert st_anon == 401

    st_no_secret, _ = asgi_request(
        "GET",
        "/api/v1/internal/outbox/drain",
        headers={"Authorization": "Bearer any-token"},
    )
    assert st_no_secret == 401

    st_bad_key, _ = asgi_request(
        "POST",
        "/api/v1/internal/outbox/drain",
        headers={"X-Corpus-Crm-Key": "invalid-service-key"},
    )
    assert st_bad_key == 401
    assert captured_limits == []

    # 3. Валідний Bearer CRON_SECRET на GET (Vercel Cron) успішно виконує 1 батч
    monkeypatch.setenv("CRON_SECRET", "vercel_cron_secret_2026_strong")
    st_wrong_cron, _ = asgi_request(
        "GET",
        "/api/v1/internal/outbox/drain",
        headers={"Authorization": "Bearer wrong_secret"},
    )
    assert st_wrong_cron == 401

    st_cron, body_cron = asgi_request(
        "GET",
        "/api/v1/internal/outbox/drain",
        headers={"Authorization": "Bearer vercel_cron_secret_2026_strong"},
    )
    assert st_cron == 200
    assert body_cron == {
        "ok": True,
        "claimed": 3,
        "published": 2,
        "failed": 1,
        "dead_lettered": 0,
        "last_error": "HTTP 503",
    }

    # 4. Валідний X-Corpus-Crm-Key на POST прокидає обмежений параметр limit
    st_s2s, body_s2s = asgi_request(
        "POST",
        "/api/v1/internal/outbox/drain?limit=15",
        headers={"X-Corpus-Crm-Key": crm_settings.service_api_key},
    )
    assert st_s2s == 200
    assert body_s2s["ok"] is True
    assert captured_limits == [25, 15]


def test_vercel_inline_outbox_flush_triggers_background_task(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """На Vercel / OUTBOX_INLINE_FLUSH=1 події та відповіді тікетів тригерять flush."""
    # 1. Підміняємо сервісні функції та лічильник фонових запусків flush_outbox_inline
    flush_calls: list[int] = []
    monkeypatch.setattr(
        outbox_worker,
        "flush_outbox_inline",
        lambda limit=20: flush_calls.append(limit) or {"claimed": 0},
    )
    monkeypatch.setattr(
        service,
        "ingest_outbox_event",
        lambda payload: {
            "ok": True,
            "duplicate": False,
            "event_id": str(payload.get("event_id", "evt-1")),
            "event_type": str(payload.get("event_type", "order.paid")),
        },
    )
    monkeypatch.setattr(
        service,
        "authenticate_operator_token",
        lambda _token: {
            "id": 1,
            "email": "crm.lead@corpusterrae.ua",
            "full_name": "CRM Lead",
            "role": "admin",
            "permissions": {"is_admin": True, "can_manage_tickets": True},
        },
    )
    monkeypatch.setattr(
        service,
        "add_operator_ticket_message",
        lambda _tid, _op, body, is_internal_note=False: {
            "message": {
                "id": 10,
                "sender_type": "operator",
                "sender_name": "CRM Lead",
                "body": body,
                "is_internal_note": is_internal_note,
                "created_at": "2026-12-16T00:00:00+00:00",
            },
            "ticket_status": "in_progress",
        },
    )

    # 2. Без VERCEL/OUTBOX_INLINE_FLUSH фоновий flush не викликається
    monkeypatch.delenv("VERCEL", raising=False)
    monkeypatch.delenv("OUTBOX_INLINE_FLUSH", raising=False)

    raw_event = json.dumps(
        {"event_id": "evt-local", "event_type": "order.paid"}
    ).encode("utf-8")
    ts = str(int(time.time()))
    sig = sign_timestamped_payload(raw_event, ts, crm_settings.webhook_secret)
    event_headers = {
        "X-Corpus-Crm-Key": crm_settings.service_api_key,
        "X-Corpus-Crm-Timestamp": ts,
        "X-Corpus-Crm-Signature": sig,
    }
    st_local, _ = asgi_request(
        "POST", "/api/v1/events", headers=event_headers, raw_body=raw_event
    )
    assert st_local == 200
    assert flush_calls == []

    # 3. З VERCEL=1 інгест події запускає BackgroundTasks flush
    monkeypatch.setenv("VERCEL", "1")
    st_vercel, _ = asgi_request(
        "POST", "/api/v1/events", headers=event_headers, raw_body=raw_event
    )
    assert st_vercel == 200
    assert len(flush_calls) == 1

    # 4. З OUTBOX_INLINE_FLUSH=1 відповідь запускає flush, внутрішня нотатка — ні
    monkeypatch.delenv("VERCEL", raising=False)
    monkeypatch.setenv("OUTBOX_INLINE_FLUSH", "1")
    op_headers = {"Authorization": "Bearer crm_test_token"}

    st_note, _ = asgi_request(
        "POST",
        "/api/v1/crm/tickets/1/messages",
        headers=op_headers,
        payload={"body": "Внутрішня нотатка", "is_internal_note": True},
    )
    assert st_note == 201
    assert len(flush_calls) == 1

    st_reply, _ = asgi_request(
        "POST",
        "/api/v1/crm/tickets/1/messages",
        headers=op_headers,
        payload={"body": "Відповідь клієнту", "is_internal_note": False},
    )
    assert st_reply == 201
    assert len(flush_calls) == 2
