"""Структуроване логування CORPUS CRM, ContextVar SQL-метрик і фільтр /health."""

from __future__ import annotations

import json
import logging
import os
import threading
from contextvars import ContextVar, Token
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

_DEFAULT_SLOW_SQL_MS = 50.0


@dataclass(slots=True)
class RequestLogContext:
    """Метрики одного HTTP-запиту або фонового завдання (безпечні між потоками)."""

    request_id: str
    sql_count: int = 0
    sql_total_ms: float = 0.0
    suppress_sql_info: bool = False
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def record_sql(self, elapsed_ms: float) -> tuple[int, float]:
        """Атомарно додати виконаний SQL-запит до лічильників поточного запиту."""
        with self._lock:
            self.sql_count += 1
            self.sql_total_ms += elapsed_ms
            return self.sql_count, self.sql_total_ms

    def snapshot(self) -> tuple[int, float]:
        """Повернути поточні значення (sql_count, sql_total_ms)."""
        with self._lock:
            return self.sql_count, self.sql_total_ms


_request_ctx_var: ContextVar[RequestLogContext | None] = ContextVar(
    "crm_request_log_ctx",
    default=None,
)


def bind_request_context(
    request_id: str,
    *,
    suppress_sql_info: bool = False,
) -> Token[RequestLogContext | None]:
    """Прив'язати новий контекст логування (request_id + SQL-лічильники) до запиту."""
    return _request_ctx_var.set(
        RequestLogContext(
            request_id=request_id,
            suppress_sql_info=suppress_sql_info,
        )
    )


def is_sql_info_suppressed() -> bool:
    """Повідомити, чи потрібно придушити INFO SQL-логи (наприклад, для /health)."""
    ctx = _request_ctx_var.get()
    return ctx.suppress_sql_info if ctx is not None else False


def reset_request_context(token: Token[RequestLogContext | None]) -> None:
    """Відновити попередній контекст логування після завершення запиту."""
    _request_ctx_var.reset(token)


def get_request_context() -> RequestLogContext | None:
    """Повернути активний RequestLogContext або None поза HTTP/фоновим запитом."""
    return _request_ctx_var.get()


def get_request_id() -> str:
    """Повернути X-Request-ID поточного запиту або '-' поза контекстом запиту."""
    ctx = _request_ctx_var.get()
    return ctx.request_id if ctx is not None else "-"


def record_sql_execution(elapsed_ms: float) -> tuple[str, int, float]:
    """Зафіксувати тривалість SQL-запиту у поточному RequestLogContext."""
    ctx = _request_ctx_var.get()
    if ctx is None:
        return "-", 0, 0.0
    count, total_ms = ctx.record_sql(elapsed_ms)
    return ctx.request_id, count, total_ms


class HealthCheckAccessFilter(logging.Filter):
    """Придушити шумні 200-відповіді /api/v1/health у логері uvicorn.access."""

    def filter(self, record: logging.LogRecord) -> bool:
        """Повернути False для успішних (200) перевірок /api/v1/health."""
        # 1. Спочатку перевіряємо структурований кортеж args uvicorn.access
        args = record.args
        if isinstance(args, tuple) and len(args) >= 5:
            path_part = str(args[2])
            try:
                status_code = int(str(args[4]))
            except (TypeError, ValueError):
                status_code = 0
            path_only = path_part.split("?", 1)[0]
            return not (path_only == "/api/v1/health" and status_code == 200)

        # 2. Fallback для текстового повідомлення LogRecord (напр. у тестах)
        message = record.getMessage()
        is_ok_health_msg = "/api/v1/health" in message and (
            '" 200' in message or "-> 200" in message or " 200 OK" in message
        )
        return not is_ok_health_msg


class PrettyCrmFormatter(logging.Formatter):
    """Читабельний консольний форматер логів CORPUS CRM для розробки."""

    def __init__(self) -> None:
        super().__init__(
            fmt="%(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S"
        )


class JsonCrmFormatter(logging.Formatter):
    """JSON-форматер логів CORPUS CRM для продакшн-агрегаторів (Loki/ELK)."""

    def format(self, record: logging.LogRecord) -> str:
        """Серіалізувати запис логу в один валідний JSON-рядок без PII."""
        payload: dict[str, Any] = {
            "ts": datetime.now(UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "service": "corpus_crm",
            "request_id": getattr(record, "request_id", get_request_id()),
            "message": record.getMessage(),
        }
        for key in (
            "method",
            "path",
            "status_code",
            "elapsed_ms",
            "sql_count",
            "sql_total_ms",
        ):
            value = getattr(record, key, None)
            if value is not None:
                payload[key] = value
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False)


def _install_health_filter() -> None:
    """Ідемпотентно підключити HealthCheckAccessFilter до uvicorn.access."""
    access_logger = logging.getLogger("uvicorn.access")
    if not any(isinstance(f, HealthCheckAccessFilter) for f in access_logger.filters):
        access_logger.addFilter(HealthCheckAccessFilter())


def configure_crm_logging(
    *,
    log_format: str | None = None,
    level: int = logging.INFO,
) -> None:
    """Налаштувати форматер (pretty|json) і фільтр /api/v1/health для CORPUS CRM."""
    # 1. Визначаємо режим форматування логів із аргументу або LOG_FORMAT
    raw_fmt = (
        log_format if log_format is not None else os.getenv("LOG_FORMAT", "pretty")
    )
    fmt_mode = raw_fmt.strip().lower()
    formatter: logging.Formatter = (
        JsonCrmFormatter() if fmt_mode == "json" else PrettyCrmFormatter()
    )

    # 2. Налаштовуємо кореневий хендлер без дублювання при повторному виклику
    root = logging.getLogger()
    if not root.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(formatter)
        root.addHandler(handler)
    else:
        for existing in root.handlers:
            if isinstance(existing, logging.StreamHandler) and not isinstance(
                existing, logging.FileHandler
            ):
                existing.setFormatter(formatter)
    root.setLevel(level)

    # 3. Прибираємо шум 200 /api/v1/health із логів uvicorn.access
    _install_health_filter()


def log_http_summary(
    http_logger: logging.Logger,
    *,
    request_id: str,
    method: str,
    path: str,
    status_code: int,
    elapsed_ms: float,
    sql_count: int,
    sql_total_ms: float,
) -> None:
    """Записати структурований HTTP-рядок із часом запиту та SQL-статистикою."""
    http_logger.info(
        "[CRM HTTP] [req=%s] %s %s -> %s (%.1fms | sql=%d | %.1fms)",
        request_id,
        method,
        path,
        status_code,
        elapsed_ms,
        sql_count,
        sql_total_ms,
        extra={
            "request_id": request_id,
            "method": method,
            "path": path,
            "status_code": status_code,
            "elapsed_ms": round(elapsed_ms, 2),
            "sql_count": sql_count,
            "sql_total_ms": round(sql_total_ms, 2),
        },
    )


def get_slow_sql_threshold_ms() -> float:
    """Повернути поріг повільного SQL-запиту (мс) із CRM_SLOW_SQL_MS."""
    raw = os.getenv("CRM_SLOW_SQL_MS")
    if raw is None:
        return _DEFAULT_SLOW_SQL_MS
    try:
        return max(1.0, float(raw))
    except ValueError:
        return _DEFAULT_SLOW_SQL_MS
