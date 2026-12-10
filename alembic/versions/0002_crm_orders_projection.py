"""Міграція 0002: проєкція crm_orders і external_order_id у crm_deals."""

from collections.abc import Sequence

from alembic import op

revision: str = "0002_crm_orders"
down_revision: str | Sequence[str] | None = "0001_baseline"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_UPGRADE_SQL = """
CREATE TABLE IF NOT EXISTS crm_orders (
    id BIGSERIAL PRIMARY KEY,
    external_order_id BIGINT UNIQUE NOT NULL
        CONSTRAINT chk_crm_orders_ext_id CHECK (external_order_id > 0),
    customer_id BIGINT REFERENCES crm_customers(id) ON DELETE SET NULL,
    customer_email TEXT NOT NULL DEFAULT ''
        CONSTRAINT chk_crm_orders_email CHECK (char_length(customer_email) <= 254),
    status TEXT NOT NULL
        CONSTRAINT chk_crm_orders_status CHECK (
            btrim(status) <> '' AND char_length(status) <= 40
        ),
    payment_status TEXT NOT NULL DEFAULT 'pending'
        CONSTRAINT chk_crm_orders_payment_status CHECK (
            payment_status IN (
                'pending', 'paid', 'failed', 'refunded', 'cancelled', 'expired'
            )
        ),
    channel TEXT NOT NULL DEFAULT 'web'
        CONSTRAINT chk_crm_orders_channel CHECK (
            channel IN ('web', 'pos', 'phone', 'storefront', 'showroom', 'b2b', 'other')
        ),
    total NUMERIC(12, 2) NOT NULL DEFAULT 0.00
        CONSTRAINT chk_crm_orders_total CHECK (total >= 0),
    tracking_number TEXT
        CONSTRAINT chk_crm_orders_tracking CHECK (
            tracking_number IS NULL OR char_length(tracking_number) <= 120
        ),
    items_summary JSONB NOT NULL DEFAULT '[]'::jsonb
        CONSTRAINT chk_crm_orders_items_array CHECK (
            jsonb_typeof(items_summary) = 'array'
        ),
    ordered_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_crm_orders_customer
    ON crm_orders (customer_id, ordered_at DESC)
    WHERE customer_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_crm_orders_status
    ON crm_orders (status, ordered_at DESC);
CREATE INDEX IF NOT EXISTS idx_crm_orders_ordered_at
    ON crm_orders (ordered_at DESC, id DESC);

ALTER TABLE crm_deals
    ADD COLUMN IF NOT EXISTS external_order_id BIGINT;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'chk_crm_deals_ext_order'
          AND conrelid = 'public.crm_deals'::regclass
    ) THEN
        ALTER TABLE crm_deals
            ADD CONSTRAINT chk_crm_deals_ext_order
            CHECK (external_order_id IS NULL OR external_order_id > 0);
    END IF;
END
$$;

CREATE UNIQUE INDEX IF NOT EXISTS idx_crm_deals_external_order
    ON crm_deals (external_order_id)
    WHERE external_order_id IS NOT NULL;
"""


def upgrade() -> None:
    """Неруйнівно додати Read-Only таблицю crm_orders і partial UNIQUE для crm_deals."""
    # 1. Виконуємо ідемпотентний DDL через psycopg3 без парсингу :param
    op.get_bind().exec_driver_sql(_UPGRADE_SQL)


def downgrade() -> None:
    """Заблокувати руйнівне видалення Read-Only проєкції замовлень crm_orders."""
    raise NotImplementedError(
        "Руйнівний відкат міграції 0002_crm_orders заборонено "
        "для збереження CQRS-проєкції замовлень і прив'язок VIP-угод."
    )
