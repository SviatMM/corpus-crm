# ==============================================================================
# CORPUS CRM · Makefile для локальної розробки, міграцій і перевірок (v0.3.0)
# Оркестрація 7-контейнерного Docker-стеку живе в ../corpus-infra/Makefile
# ==============================================================================

.DEFAULT_GOAL := help

.PHONY: help dev migrate alembic-current alembic-stamp lint format test

help: ## Показати список доступних команд corpus-crm
	@echo "CORPUS CRM (v0.3.0) — доступні команди:"
	@grep -E '^[a-zA-Z0-9_-]+:.*##' $(MAKEFILE_LIST) \
		| awk 'BEGIN {FS = ":.*## "}; {printf "  \033[36m%-16s\033[0m %s\n", $$1, $$2}'

dev: ## Запустити локальний FastAPI-сервер CORPUS CRM (:8102) із hot-reload
	env -u HTTP_PROXY -u HTTPS_PROXY -u http_proxy -u https_proxy \
		-u ALL_PROXY -u all_proxy -u SSL_CERT_FILE \
		PYTHONPATH=src uv run uvicorn crm_api:app --host 127.0.0.1 --port 8102 --reload

migrate: ## Застосувати схему crm_db (25 табл.), довідники й ролі crm_app / crm_readonly
	PYTHONPATH=src uv run python -c "from pathlib import Path; from db import close_crm_pool, get_crm_connection, init_crm_db; init_crm_db(); sql_text = Path('src/roles.sql').read_text(encoding='utf-8'); conn_ctx = get_crm_connection(); conn = conn_ctx.__enter__(); conn.execute(sql_text); conn_ctx.__exit__(None, None, None); close_crm_pool(); print('OK: схему crm_db, довідники і ролі застосовано.')"

alembic-current: ## Показати поточну ревізію Alembic у crm_db
	uv run alembic current

alembic-stamp: ## Зафіксувати поточну схему crm_db на ревізії 0001_baseline
	uv run alembic stamp 0001_baseline

lint: ## Перевірити стиль і форматування Python (ruff) та синтаксис JS (node --check)
	uv run ruff check
	uv run ruff format --check
	@for f in src/static/js/*.js src/static/js/views/*.js; do \
		node --check "$$f" || exit 1; \
	done

format: ## Автоматично виправити імпорти та відформатувати код через ruff
	uv run ruff check --fix
	uv run ruff format

test: ## Запустити автономні юніт-тести corpus-crm через pytest
	PYTHONPATH=src uv run pytest -v
