# ==============================================================================
# CORPUS CRM · 2-й незалежний мікросервіс (порт 8102, окрема БД crm_db :5435)
# ==============================================================================
FROM python:3.12-slim AS builder

COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/

WORKDIR /app

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_PREFERENCE=only-system \
    UV_PYTHON_DOWNLOADS=never

COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

FROM python:3.12-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/src \
    PATH="/app/.venv/bin:$PATH"

RUN groupadd --system --gid 1003 crmuser \
    && useradd --system --uid 1003 --gid crmuser --home-dir /app --shell /usr/sbin/nologin crmuser

WORKDIR /app

COPY --from=builder --chown=crmuser:crmuser /app/.venv /app/.venv
COPY --chown=crmuser:crmuser src/ /app/src/

USER crmuser

EXPOSE 8102

HEALTHCHECK --interval=15s --timeout=5s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import sys, urllib.request; opener = urllib.request.build_opener(urllib.request.ProxyHandler({})); resp = opener.open('http://127.0.0.1:8102/api/v1/health', timeout=3); sys.exit(0 if resp.status == 200 else 1)"]

CMD ["uvicorn", "crm_api:app", "--host", "0.0.0.0", "--port", "8102"]
