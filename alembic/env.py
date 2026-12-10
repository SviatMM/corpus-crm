"""Середовище Alembic для версіонованих міграцій незалежної БД crm_db."""

import os
from logging.config import fileConfig

from alembic import context
from sqlalchemy import create_engine, pool

DEFAULT_CRM_DATABASE_URL = "postgresql://crm_admin:crm_dev_super@127.0.0.1:5435/crm_db"
target_metadata = None


def normalize_database_url(raw_url: str) -> str:
    """Перетворити рядок підключення PostgreSQL на драйвер SQLAlchemy psycopg3."""
    # 1. Приводимо схеми postgresql:// та postgres:// до postgresql+psycopg://
    clean = raw_url.strip()
    if clean.startswith("postgresql+psycopg://"):
        return clean
    if clean.startswith("postgresql://"):
        return "postgresql+psycopg://" + clean.removeprefix("postgresql://")
    if clean.startswith("postgres://"):
        return "postgresql+psycopg://" + clean.removeprefix("postgres://")
    return clean


def resolve_database_url() -> str:
    """Зчитати CRM_DATABASE_URL зі змінних середовища та привести до psycopg3."""
    # 1. Використовуємо CRM_DATABASE_URL або локальний dev-дефолт crm_db
    raw_url = os.getenv("CRM_DATABASE_URL") or DEFAULT_CRM_DATABASE_URL
    return normalize_database_url(raw_url)


def run_migrations_offline() -> None:
    """Запустити міграції Alembic у offline-режимі (генерація SQL без БД)."""
    # 1. Конфігуруємо контекст Alembic напряму з нормалізованим URL crm_db
    url = resolve_database_url()
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )

    # 2. Виконуємо ревізії в межах транзакційного блоку
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Запустити міграції Alembic у online-режимі проти живої crm_db."""
    # 1. Створюємо короткоживучий NullPool-рушій SQLAlchemy поверх psycopg3
    url = resolve_database_url()
    connectable = create_engine(url, poolclass=pool.NullPool)

    # 2. Підключаємося до crm_db та виконуємо ревізії у транзакції
    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
        )
        with context.begin_transaction():
            context.run_migrations()


config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
