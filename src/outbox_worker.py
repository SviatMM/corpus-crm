"""Фоновий 2-TX воркер доставки вихідних подій crm_outbox_events → CORPUS TERRAE."""

import json
import logging
import os
import signal
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import service
from config import crm_settings
from db import close_crm_pool, get_crm_connection
from logging_setup import (
    bind_request_context,
    configure_crm_logging,
    reset_request_context,
)

logger = logging.getLogger("corpus_crm.outbox_worker")

DEFAULT_HEARTBEAT_PATH = "/tmp/corpus-crm-outbox.heartbeat"
DEFAULT_MAX_ATTEMPTS = 10
DEFAULT_LEASE_SECONDS = 60
DEFAULT_POLL_INTERVAL = 3.0
DEFAULT_HTTP_TIMEOUT = 5.0

DispatchFn = Callable[[str, dict[str, Any]], tuple[bool, str | None]]
_STOP_REQUESTED = False


def _handle_stop_signal(_signum: int, _frame: object) -> None:
    """Коректно зупинити цикл воркера crm_outbox_events при SIGTERM / SIGINT."""
    global _STOP_REQUESTED
    _STOP_REQUESTED = True


def write_heartbeat(path: str | Path | None = None) -> Path:
    """Записати свіжий UNIX-timestamp у heartbeat-файл для Docker healthcheck."""
    # 1. Визначаємо цільовий шлях файлу пульсу воркера
    target = Path(
        path
        if path is not None
        else os.getenv("CRM_OUTBOX_HEARTBEAT_PATH", DEFAULT_HEARTBEAT_PATH)
    )

    # 2. Записуємо поточну UNIX-мітку часу для моніторингу живості циклу
    target.write_text(f"{time.time():.3f}\n", encoding="utf-8")
    return target


def _default_dispatch(
    target_url: str,
    payload: dict[str, Any],
) -> tuple[bool, str | None]:
    """Надіслати Timestamp-HMAC вебхук через service.deliver_outbox_webhook."""
    return service.deliver_outbox_webhook(
        target_url,
        payload,
        timeout=DEFAULT_HTTP_TIMEOUT,
    )


def relay_pending_outbox_events(
    dispatch_fn: DispatchFn | None = None,
    *,
    limit: int = 50,
    max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    lease_seconds: int = DEFAULT_LEASE_SECONDS,
) -> dict[str, Any]:
    """Доставити pending-події crm_outbox_events у 2-TX (без HTTP під локом)."""
    sender = _default_dispatch if dispatch_fn is None else dispatch_fn
    safe_limit = max(1, int(limit))
    safe_lease = max(5, int(lease_seconds))
    safe_max_attempts = max(1, min(int(max_attempts), 20))

    claimed_rows: list[dict[str, Any]] = []
    claimed_ids: list[str] = []

    # 1. Коротка TX #1: захоплюємо готові події FOR UPDATE SKIP LOCKED і ставимо lease
    with get_crm_connection() as conn, conn.transaction(), conn.cursor() as cur:
        cur.execute(
            """
            SELECT id, aggregate_type, aggregate_id, event_type,
                   target_url, payload_json, attempts
            FROM crm_outbox_events
            WHERE status = 'pending'
              AND (next_retry_at IS NULL OR next_retry_at <= NOW())
            ORDER BY next_retry_at NULLS FIRST, created_at ASC, id ASC
            LIMIT %s
            FOR UPDATE SKIP LOCKED
            """,
            (safe_limit,),
        )
        rows = cur.fetchall()
        if not rows:
            return {
                "claimed": 0,
                "published": 0,
                "failed": 0,
                "dead_lettered": 0,
                "last_error": None,
            }

        for row in rows:
            event_id = str(row["id"])
            raw_payload = row["payload_json"]
            payload = (
                dict(raw_payload)
                if isinstance(raw_payload, dict)
                else json.loads(str(raw_payload))
            )
            claimed_ids.append(event_id)
            claimed_rows.append(
                {
                    "id": event_id,
                    "target_url": str(row["target_url"]),
                    "payload": payload,
                }
            )

        cur.execute(
            """
            UPDATE crm_outbox_events
            SET next_retry_at = NOW() + make_interval(secs => %s)
            WHERE id = ANY(%s::uuid[])
            """,
            (safe_lease, claimed_ids),
        )

    # 2. Поза межами транзакції БД: виконуємо HTTP-доставку кожної події незалежно
    delivered_ids: list[str] = []
    failed_items: list[tuple[str, str]] = []
    last_error: str | None = None

    for item in claimed_rows:
        req_token = bind_request_context(f"outbox-{item['id'][:12]}")
        try:
            ok, err_msg = sender(item["target_url"], item["payload"])
        except Exception as exc:  # noqa: BLE001
            ok = False
            err_msg = str(exc).strip() or type(exc).__name__
        finally:
            reset_request_context(req_token)

        if ok:
            delivered_ids.append(item["id"])
        else:
            safe_err = (err_msg or "Помилка доставки вебхуку")[:900]
            failed_items.append((item["id"], safe_err))
            last_error = safe_err

    # 3. Коротка TX #2: фіксуємо published або експоненційний backoff / DLQ ('failed')
    dead_lettered = 0
    with get_crm_connection() as conn, conn.transaction(), conn.cursor() as cur:
        if delivered_ids:
            cur.execute(
                """
                UPDATE crm_outbox_events
                SET status = 'published',
                    published_at = NOW(),
                    last_error = NULL,
                    next_retry_at = NULL
                WHERE id = ANY(%s::uuid[])
                  AND status = 'pending'
                """,
                (delivered_ids,),
            )

        for event_id, err_msg in failed_items:
            cur.execute(
                """
                UPDATE crm_outbox_events
                SET attempts = LEAST(20, attempts + 1),
                    last_error = %s,
                    status = CASE
                        WHEN attempts + 1 >= %s THEN 'failed'
                        ELSE 'pending'
                    END,
                    next_retry_at = CASE
                        WHEN attempts + 1 >= %s THEN NULL
                        ELSE NOW() + make_interval(
                            secs => LEAST(300, 5 * POWER(2, LEAST(attempts, 6))::int)
                        )
                    END
                WHERE id = %s::uuid
                  AND status = 'pending'
                RETURNING status
                """,
                (err_msg, safe_max_attempts, safe_max_attempts, event_id),
            )
            updated = cur.fetchone()
            if updated is not None and updated["status"] == "failed":
                dead_lettered += 1

    return {
        "claimed": len(claimed_ids),
        "published": len(delivered_ids),
        "failed": len(failed_items),
        "dead_lettered": dead_lettered,
        "last_error": last_error,
    }


def relay_once(
    *,
    limit: int = 50,
    max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    lease_seconds: int = DEFAULT_LEASE_SECONDS,
) -> dict[str, Any]:
    """Прогнати один батч pending-подій із crm_outbox_events."""
    return relay_pending_outbox_events(
        limit=limit,
        max_attempts=max_attempts,
        lease_seconds=lease_seconds,
    )


def should_inline_flush_outbox() -> bool:
    """Перевірити, чи активовано inline-доставку crm_outbox_events (Vercel/env)."""
    return (
        os.getenv("VERCEL", "").strip() == "1"
        or os.getenv("OUTBOX_INLINE_FLUSH", "").strip() == "1"
    )


def flush_outbox_inline(limit: int = 20) -> dict[str, Any] | None:
    """Безпечно прогнати обмежений батч crm_outbox_events у BackgroundTasks."""
    # 1. Виконуємо 1 обмежений цикл 2-TX доставки без зриву основної HTTP-відповіді
    try:
        return relay_once(limit=limit)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[CRM-OUTBOX] Помилка inline-доставки фонової задачі: %s", exc)
        return None


def main() -> None:
    """Запустити безперервний цикл воркера crm_outbox_events із graceful shutdown."""
    # 1. Налаштовуємо логування та обробники SIGTERM/SIGINT для чистої зупинки
    configure_crm_logging(log_format=crm_settings.log_format)
    signal.signal(signal.SIGTERM, _handle_stop_signal)
    signal.signal(signal.SIGINT, _handle_stop_signal)

    poll_interval = float(
        os.getenv("CRM_OUTBOX_POLL_INTERVAL", str(DEFAULT_POLL_INTERVAL))
    )
    backoff = poll_interval
    write_heartbeat()
    logger.info(
        "CORPUS CRM Outbox Worker запущено (інтервал %.1f с)...",
        poll_interval,
    )

    # 2. Опитуємо crm_outbox_events батчами, оновлюючи heartbeat і backoff
    try:
        while not _STOP_REQUESTED:
            try:
                stats = relay_once(limit=50)
                write_heartbeat()
                if stats["published"] > 0:
                    logger.info(
                        "[CRM-OUTBOX] Доставлено %s/%s подій у CORPUS TERRAE",
                        stats["published"],
                        stats["claimed"],
                    )
                if stats["dead_lettered"] > 0:
                    logger.error(
                        "[CRM-OUTBOX] Переведено в DLQ (failed): %s подій",
                        stats["dead_lettered"],
                    )
                if stats["failed"] > 0:
                    logger.warning(
                        "[CRM-OUTBOX] Помилка доставки (%s), пауза %.1f с",
                        stats["last_error"],
                        backoff,
                    )
                    time.sleep(backoff)
                    backoff = min(backoff * 2.0, 30.0)
                else:
                    backoff = poll_interval
                    if stats["claimed"] < 50:
                        time.sleep(poll_interval)
            except Exception as exc:  # noqa: BLE001
                logger.warning("[CRM-OUTBOX] Збій циклу опитування: %s", exc)
                time.sleep(backoff)
                backoff = min(backoff * 2.0, 30.0)
    finally:
        # 3. Звільняємо пул PostgreSQL перед виходом процесу
        close_crm_pool()
        logger.info("CORPUS CRM Outbox Worker коректно зупинено.")


if __name__ == "__main__":
    main()
