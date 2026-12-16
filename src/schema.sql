-- Фізична схема БД незалежного мікросервісу CORPUS CRM (PostgreSQL 18 · 3NF)
-- 25 сутностей у 6 доменах, 100% іменовані CHECK-обмеження (chk_crm_*) і 38 індексів
-- Сувора ізоляція Database-per-Service: нуль фізичних FK на store_db чи bank_db
-- Неруйнівна та ідемпотентна: безпечно запускається як на чистій, так і на живій crm_db

-- ============================================================================
-- ДОМЕН 1 · ОРГАНІЗАЦІЯ, РОЛІ, КОМАНДИ ТА БЕЗПЕКА CRM (4 таблиці)
-- ============================================================================

CREATE TABLE IF NOT EXISTS crm_roles (
    code TEXT PRIMARY KEY
        CONSTRAINT chk_crm_roles_code CHECK (
            code IN ('admin', 'sales_lead', 'manager', 'support', 'analyst')
        ),
    title TEXT NOT NULL
        CONSTRAINT chk_crm_roles_title CHECK (
            btrim(title) <> '' AND char_length(title) <= 80
        ),
    description TEXT NOT NULL DEFAULT ''
        CONSTRAINT chk_crm_roles_desc CHECK (char_length(description) <= 300),
    can_manage_pipelines BOOLEAN NOT NULL DEFAULT FALSE,
    can_manage_deals BOOLEAN NOT NULL DEFAULT TRUE,
    can_escalate_tasks BOOLEAN NOT NULL DEFAULT FALSE,
    can_export_pii BOOLEAN NOT NULL DEFAULT FALSE,
    is_admin BOOLEAN NOT NULL DEFAULT FALSE
);

INSERT INTO crm_roles (
    code, title, description,
    can_manage_pipelines, can_manage_deals, can_escalate_tasks, can_export_pii, is_admin
)
VALUES
    ('admin', 'CRM Адміністратор', 'Повний доступ до воронок, команд, ролей і налаштувань CRM', TRUE, TRUE, TRUE, TRUE, TRUE),
    ('sales_lead', 'Керівник продажів', 'Керує воронками, угодами B2B/VIP та ескалацією задач команди', TRUE, TRUE, TRUE, TRUE, FALSE),
    ('manager', 'Менеджер клієнтів', 'Веде картки клієнтів, B2B-компанії, угоди та задачі', FALSE, TRUE, FALSE, FALSE, FALSE),
    ('support', 'Оператор підтримки', 'Обробляє тікети, Back-in-Stock і комунікації клієнтів', FALSE, FALSE, FALSE, FALSE, FALSE),
    ('analyst', 'CRM Аналітик', 'Перегляд воронок, конверсій і LTV-аналітики (read-only)', FALSE, FALSE, FALSE, FALSE, FALSE)
ON CONFLICT (code) DO NOTHING;

CREATE TABLE IF NOT EXISTS crm_teams (
    id BIGSERIAL PRIMARY KEY,
    code TEXT UNIQUE NOT NULL
        CONSTRAINT chk_crm_teams_code CHECK (
            code ~ '^[a-z0-9][a-z0-9_-]*$' AND char_length(code) BETWEEN 2 AND 40
        ),
    name TEXT NOT NULL
        CONSTRAINT chk_crm_teams_name CHECK (
            btrim(name) <> '' AND char_length(name) <= 120
        ),
    description TEXT NOT NULL DEFAULT ''
        CONSTRAINT chk_crm_teams_desc CHECK (char_length(description) <= 300),
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS crm_operators (
    id BIGSERIAL PRIMARY KEY,
    email TEXT UNIQUE NOT NULL
        CONSTRAINT chk_crm_operators_email CHECK (
            char_length(email) BETWEEN 5 AND 254 AND position('@' IN email) > 1
        ),
    password_hash TEXT NOT NULL
        CONSTRAINT chk_crm_operators_pwd CHECK (
            char_length(password_hash) BETWEEN 40 AND 512
        ),
    full_name TEXT NOT NULL
        CONSTRAINT chk_crm_operators_name CHECK (
            btrim(full_name) <> '' AND char_length(full_name) <= 160
        ),
    phone TEXT
        CONSTRAINT chk_crm_operators_phone CHECK (
            phone IS NULL OR char_length(phone) <= 32
        ),
    role TEXT NOT NULL DEFAULT 'support' REFERENCES crm_roles(code)
        CONSTRAINT chk_crm_operators_role CHECK (
            role IN ('admin', 'sales_lead', 'manager', 'support', 'analyst')
        ),
    team_id BIGINT REFERENCES crm_teams(id) ON DELETE SET NULL,
    manager_operator_id BIGINT REFERENCES crm_operators(id) ON DELETE SET NULL,
    external_store_user_id BIGINT
        CONSTRAINT chk_crm_operators_ext_uid CHECK (
            external_store_user_id IS NULL OR external_store_user_id > 0
        ),
    max_active_deals INTEGER NOT NULL DEFAULT 50
        CONSTRAINT chk_crm_operators_max_deals CHECK (max_active_deals BETWEEN 1 AND 500),
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    failed_login_attempts INTEGER NOT NULL DEFAULT 0
        CONSTRAINT chk_crm_operators_failed_logins CHECK (failed_login_attempts >= 0),
    locked_until TIMESTAMPTZ,
    last_login_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT chk_crm_operators_not_self CHECK (
        manager_operator_id IS NULL OR manager_operator_id <> id
    )
);

CREATE TABLE IF NOT EXISTS crm_sessions (
    id BIGSERIAL PRIMARY KEY,
    operator_id BIGINT NOT NULL REFERENCES crm_operators(id) ON DELETE CASCADE,
    token_hash TEXT UNIQUE NOT NULL
        CONSTRAINT chk_crm_sessions_hash CHECK (char_length(token_hash) = 64),
    ip_address TEXT
        CONSTRAINT chk_crm_sessions_ip CHECK (
            ip_address IS NULL OR char_length(ip_address) <= 64
        ),
    user_agent TEXT
        CONSTRAINT chk_crm_sessions_ua CHECK (
            user_agent IS NULL OR char_length(user_agent) <= 300
        ),
    expires_at TIMESTAMPTZ NOT NULL,
    revoked_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- ============================================================================
-- ДОМЕН 2 · B2B-КОМПАНІЇ, КОНТАКТИ 360° ТА ТЕГИ (4 таблиці + crm_notes нижче)
-- ============================================================================

CREATE TABLE IF NOT EXISTS crm_companies (
    id BIGSERIAL PRIMARY KEY,
    name TEXT NOT NULL
        CONSTRAINT chk_crm_companies_name CHECK (
            btrim(name) <> '' AND char_length(name) <= 200
        ),
    company_type TEXT NOT NULL DEFAULT 'showroom'
        CONSTRAINT chk_crm_companies_type CHECK (
            company_type IN (
                'showroom', 'concept_store', 'corporate', 'media_stylist', 'partner'
            )
        ),
    tax_id TEXT UNIQUE
        CONSTRAINT chk_crm_companies_tax_id CHECK (
            tax_id IS NULL OR char_length(tax_id) BETWEEN 4 AND 32
        ),
    city TEXT NOT NULL DEFAULT ''
        CONSTRAINT chk_crm_companies_city CHECK (char_length(city) <= 120),
    website TEXT
        CONSTRAINT chk_crm_companies_website CHECK (
            website IS NULL OR (char_length(website) <= 300 AND website LIKE 'http%')
        ),
    email TEXT
        CONSTRAINT chk_crm_companies_email CHECK (
            email IS NULL
            OR (char_length(email) BETWEEN 5 AND 254 AND position('@' IN email) > 1)
        ),
    phone TEXT
        CONSTRAINT chk_crm_companies_phone CHECK (
            phone IS NULL OR char_length(phone) <= 32
        ),
    owner_operator_id BIGINT REFERENCES crm_operators(id) ON DELETE SET NULL,
    status TEXT NOT NULL DEFAULT 'prospect'
        CONSTRAINT chk_crm_companies_status CHECK (
            status IN ('prospect', 'active', 'paused', 'inactive')
        ),
    lifetime_value NUMERIC(14, 2) NOT NULL DEFAULT 0.00
        CONSTRAINT chk_crm_companies_ltv CHECK (lifetime_value >= 0),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS crm_customers (
    id BIGSERIAL PRIMARY KEY,
    external_user_id BIGINT UNIQUE
        CONSTRAINT chk_crm_customers_ext_id CHECK (
            external_user_id IS NULL OR external_user_id > 0
        ),
    company_id BIGINT REFERENCES crm_companies(id) ON DELETE SET NULL,
    owner_operator_id BIGINT REFERENCES crm_operators(id) ON DELETE SET NULL,
    email TEXT NOT NULL
        CONSTRAINT chk_crm_customers_email CHECK (
            char_length(email) BETWEEN 5 AND 254 AND position('@' IN email) > 1
        ),
    full_name TEXT NOT NULL
        CONSTRAINT chk_crm_customers_name CHECK (
            btrim(full_name) <> '' AND char_length(full_name) <= 200
        ),
    phone TEXT
        CONSTRAINT chk_crm_customers_phone CHECK (
            phone IS NULL OR char_length(phone) <= 32
        ),
    city TEXT NOT NULL DEFAULT ''
        CONSTRAINT chk_crm_customers_city CHECK (char_length(city) <= 120),
    lifecycle_stage TEXT NOT NULL DEFAULT 'lead'
        CONSTRAINT chk_crm_customers_lifecycle CHECK (
            lifecycle_stage IN (
                'lead', 'prospect', 'customer', 'vip', 'evangelist', 'churned'
            )
        ),
    lead_source TEXT NOT NULL DEFAULT 'storefront'
        CONSTRAINT chk_crm_customers_source CHECK (
            lead_source IN (
                'storefront', 'pos', 'instagram', 'showroom', 'referral', 'b2b', 'other'
            )
        ),
    preferred_channel TEXT NOT NULL DEFAULT 'email'
        CONSTRAINT chk_crm_customers_pref_ch CHECK (
            preferred_channel IN ('email', 'telegram', 'phone', 'in_app', 'sms')
        ),
    tier TEXT NOT NULL DEFAULT 'standard'
        CONSTRAINT chk_crm_customers_tier CHECK (tier IN ('standard', 'vip')),
    segment TEXT NOT NULL DEFAULT 'new'
        CONSTRAINT chk_crm_customers_segment CHECK (
            segment IN ('new', 'active', 'vip', 'at_risk')
        ),
    orders_count INTEGER NOT NULL DEFAULT 0
        CONSTRAINT chk_crm_customers_orders_cnt CHECK (orders_count >= 0),
    paid_orders_count INTEGER NOT NULL DEFAULT 0
        CONSTRAINT chk_crm_customers_paid_cnt CHECK (paid_orders_count >= 0),
    lifetime_value NUMERIC(12, 2) NOT NULL DEFAULT 0.00
        CONSTRAINT chk_crm_customers_ltv CHECK (lifetime_value >= 0),
    avg_order_value NUMERIC(10, 2) NOT NULL DEFAULT 0.00
        CONSTRAINT chk_crm_customers_aov CHECK (avg_order_value >= 0),
    -- DEPRECATED (v1 compat до Фази 3; 3NF-джерело тегів: crm_tags + crm_customer_tags)
    tags JSONB NOT NULL DEFAULT '[]'::jsonb,
    last_order_at TIMESTAMPTZ,
    vip_promoted_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS crm_tags (
    id BIGSERIAL PRIMARY KEY,
    slug TEXT UNIQUE NOT NULL
        CONSTRAINT chk_crm_tags_slug CHECK (
            slug ~ '^[a-z0-9][a-z0-9_-]*$' AND char_length(slug) BETWEEN 2 AND 60
        ),
    name TEXT NOT NULL
        CONSTRAINT chk_crm_tags_name CHECK (
            btrim(name) <> '' AND char_length(name) <= 80
        ),
    category TEXT NOT NULL DEFAULT 'segment'
        CONSTRAINT chk_crm_tags_category CHECK (
            category IN ('segment', 'interest', 'risk', 'b2b', 'vip', 'campaign')
        ),
    color_hex TEXT NOT NULL DEFAULT '#6b7280'
        CONSTRAINT chk_crm_tags_color CHECK (color_hex ~ '^#[0-9a-fA-F]{6}$'),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS crm_customer_tags (
    customer_id BIGINT NOT NULL REFERENCES crm_customers(id) ON DELETE CASCADE,
    tag_id BIGINT NOT NULL REFERENCES crm_tags(id) ON DELETE CASCADE,
    assigned_by_operator_id BIGINT REFERENCES crm_operators(id) ON DELETE SET NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (customer_id, tag_id)
);

-- ============================================================================
-- ДОМЕН 3 · READ-ONLY ПРОЄКЦІЯ КАТАЛОГУ В CRM (ДЗЕРКАЛО PIM, 2 таблиці)
-- Джерелом істини PIM залишається store_db; CRM отримує лише read-only знімки
-- ============================================================================

CREATE TABLE IF NOT EXISTS crm_catalog_products (
    id BIGSERIAL PRIMARY KEY,
    external_product_id BIGINT UNIQUE NOT NULL
        CONSTRAINT chk_crm_cat_prod_ext_id CHECK (external_product_id > 0),
    slug TEXT UNIQUE NOT NULL
        CONSTRAINT chk_crm_cat_prod_slug CHECK (
            btrim(slug) <> '' AND char_length(slug) BETWEEN 2 AND 120
        ),
    name TEXT NOT NULL
        CONSTRAINT chk_crm_cat_prod_name CHECK (
            btrim(name) <> '' AND char_length(name) <= 200
        ),
    brand TEXT NOT NULL DEFAULT 'CORPUS TERRAE'
        CONSTRAINT chk_crm_cat_prod_brand CHECK (
            btrim(brand) <> '' AND char_length(brand) <= 120
        ),
    category_name TEXT NOT NULL DEFAULT ''
        CONSTRAINT chk_crm_cat_prod_cat CHECK (char_length(category_name) <= 120),
    collection_code TEXT
        CONSTRAINT chk_crm_cat_prod_col CHECK (
            collection_code IS NULL OR char_length(collection_code) <= 40
        ),
    status TEXT NOT NULL DEFAULT 'published'
        CONSTRAINT chk_crm_cat_prod_status CHECK (
            status IN ('draft', 'in_review', 'published', 'archived')
        ),
    image_url TEXT
        CONSTRAINT chk_crm_cat_prod_img CHECK (
            image_url IS NULL OR char_length(image_url) <= 500
        ),
    synced_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS crm_catalog_variants (
    id BIGSERIAL PRIMARY KEY,
    crm_product_id BIGINT NOT NULL REFERENCES crm_catalog_products(id) ON DELETE CASCADE,
    external_variant_id BIGINT UNIQUE NOT NULL
        CONSTRAINT chk_crm_cat_var_ext_id CHECK (external_variant_id > 0),
    sku TEXT UNIQUE NOT NULL
        CONSTRAINT chk_crm_cat_var_sku CHECK (
            btrim(sku) <> '' AND char_length(sku) <= 64
        ),
    size TEXT NOT NULL
        CONSTRAINT chk_crm_cat_var_size CHECK (
            btrim(size) <> '' AND char_length(size) <= 40
        ),
    color TEXT NOT NULL
        CONSTRAINT chk_crm_cat_var_color CHECK (
            btrim(color) <> '' AND char_length(color) <= 80
        ),
    unit_price NUMERIC(10, 2) NOT NULL
        CONSTRAINT chk_crm_cat_var_price CHECK (unit_price > 0),
    total_available_qty INTEGER NOT NULL DEFAULT 0
        CONSTRAINT chk_crm_cat_var_qty CHECK (total_available_qty >= 0),
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    synced_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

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

CREATE TABLE IF NOT EXISTS crm_supply_shipments (
    id BIGSERIAL PRIMARY KEY,
    shipment_kind TEXT NOT NULL
        CONSTRAINT chk_crm_supply_kind CHECK (
            shipment_kind IN ('purchase_order', 'stock_transfer')
        ),
    external_id BIGINT NOT NULL
        CONSTRAINT chk_crm_supply_ext_id CHECK (external_id > 0),
    reference_code TEXT NOT NULL
        CONSTRAINT chk_crm_supply_ref_code CHECK (
            btrim(reference_code) <> '' AND char_length(reference_code) <= 40
        ),
    status TEXT NOT NULL
        CONSTRAINT chk_crm_supply_status CHECK (
            status IN ('draft', 'ordered', 'created', 'in_transit', 'received', 'cancelled')
        ),
    origin_name TEXT NOT NULL
        CONSTRAINT chk_crm_supply_origin CHECK (
            btrim(origin_name) <> '' AND char_length(origin_name) <= 200
        ),
    origin_country TEXT NOT NULL DEFAULT ''
        CONSTRAINT chk_crm_supply_origin_country CHECK (char_length(origin_country) <= 120),
    destination_name TEXT NOT NULL
        CONSTRAINT chk_crm_supply_dest CHECK (
            btrim(destination_name) <> '' AND char_length(destination_name) <= 200
        ),
    destination_city TEXT NOT NULL DEFAULT ''
        CONSTRAINT chk_crm_supply_dest_city CHECK (char_length(destination_city) <= 120),
    total_units INTEGER NOT NULL DEFAULT 0
        CONSTRAINT chk_crm_supply_units CHECK (total_units >= 0),
    total_cost_usd NUMERIC(12, 2) NOT NULL DEFAULT 0.00
        CONSTRAINT chk_crm_supply_cost CHECK (total_cost_usd >= 0),
    currency TEXT NOT NULL DEFAULT 'USD'
        CONSTRAINT chk_crm_supply_currency CHECK (currency IN ('USD', 'EUR', 'UAH')),
    notes TEXT NOT NULL DEFAULT ''
        CONSTRAINT chk_crm_supply_notes CHECK (char_length(notes) <= 500),
    created_by_name TEXT NOT NULL DEFAULT ''
        CONSTRAINT chk_crm_supply_creator CHECK (char_length(created_by_name) <= 200),
    items_summary JSONB NOT NULL DEFAULT '[]'::jsonb
        CONSTRAINT chk_crm_supply_items_array CHECK (
            jsonb_typeof(items_summary) = 'array'
        ),
    ordered_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    expected_arrival_at TIMESTAMPTZ,
    received_at TIMESTAMPTZ,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (shipment_kind, external_id)
);

-- ============================================================================
-- ДОМЕН 4 · КАСТОМНІ ВОРОНКИ ПРОДАЖІВ І УГОДИ (HUBSPOT PIPELINES, 5 таблиць)
-- ============================================================================

CREATE TABLE IF NOT EXISTS crm_pipelines (
    id BIGSERIAL PRIMARY KEY,
    code TEXT UNIQUE NOT NULL
        CONSTRAINT chk_crm_pipelines_code CHECK (
            code ~ '^[a-z0-9][a-z0-9_-]*$' AND char_length(code) BETWEEN 2 AND 40
        ),
    name TEXT NOT NULL
        CONSTRAINT chk_crm_pipelines_name CHECK (
            btrim(name) <> '' AND char_length(name) <= 120
        ),
    description TEXT NOT NULL DEFAULT ''
        CONSTRAINT chk_crm_pipelines_desc CHECK (char_length(description) <= 400),
    pipeline_type TEXT NOT NULL DEFAULT 'custom'
        CONSTRAINT chk_crm_pipelines_type CHECK (
            pipeline_type IN ('b2c_vip', 'b2b_wholesale', 'preorder', 'retention', 'custom')
        ),
    is_default BOOLEAN NOT NULL DEFAULT FALSE,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    created_by_operator_id BIGINT REFERENCES crm_operators(id) ON DELETE SET NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS crm_pipeline_stages (
    id BIGSERIAL PRIMARY KEY,
    pipeline_id BIGINT NOT NULL REFERENCES crm_pipelines(id) ON DELETE CASCADE,
    code TEXT NOT NULL
        CONSTRAINT chk_crm_stages_code CHECK (
            code ~ '^[a-z0-9][a-z0-9_-]*$' AND char_length(code) BETWEEN 2 AND 40
        ),
    name TEXT NOT NULL
        CONSTRAINT chk_crm_stages_name CHECK (
            btrim(name) <> '' AND char_length(name) <= 120
        ),
    sort_order INTEGER NOT NULL
        CONSTRAINT chk_crm_stages_order CHECK (sort_order > 0),
    stage_type TEXT NOT NULL DEFAULT 'open'
        CONSTRAINT chk_crm_stages_type CHECK (stage_type IN ('open', 'won', 'lost')),
    win_probability INTEGER NOT NULL DEFAULT 0
        CONSTRAINT chk_crm_stages_prob CHECK (win_probability BETWEEN 0 AND 100),
    sla_hours INTEGER
        CONSTRAINT chk_crm_stages_sla CHECK (sla_hours IS NULL OR sla_hours > 0),
    rotting_days INTEGER
        CONSTRAINT chk_crm_stages_rotting CHECK (rotting_days IS NULL OR rotting_days > 0),
    color_hex TEXT NOT NULL DEFAULT '#475569'
        CONSTRAINT chk_crm_stages_color CHECK (color_hex ~ '^#[0-9a-fA-F]{6}$'),
    auto_actions_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    CONSTRAINT uq_crm_stages_pipeline_id UNIQUE (pipeline_id, id),
    UNIQUE (pipeline_id, code),
    UNIQUE (pipeline_id, sort_order)
);

CREATE TABLE IF NOT EXISTS crm_deals (
    id BIGSERIAL PRIMARY KEY,
    pipeline_id BIGINT NOT NULL REFERENCES crm_pipelines(id),
    stage_id BIGINT NOT NULL,
    customer_id BIGINT NOT NULL REFERENCES crm_customers(id) ON DELETE CASCADE,
    company_id BIGINT REFERENCES crm_companies(id) ON DELETE SET NULL,
    owner_operator_id BIGINT REFERENCES crm_operators(id) ON DELETE SET NULL,
    external_order_id BIGINT
        CONSTRAINT chk_crm_deals_ext_order CHECK (
            external_order_id IS NULL OR external_order_id > 0
        ),
    title TEXT NOT NULL
        CONSTRAINT chk_crm_deals_title CHECK (
            btrim(title) <> '' AND char_length(title) <= 200
        ),
    currency TEXT NOT NULL DEFAULT 'UAH'
        CONSTRAINT chk_crm_deals_currency CHECK (currency IN ('UAH', 'USD', 'EUR')),
    amount NUMERIC(12, 2) NOT NULL DEFAULT 0.00
        CONSTRAINT chk_crm_deals_amount CHECK (amount >= 0),
    priority TEXT NOT NULL DEFAULT 'normal'
        CONSTRAINT chk_crm_deals_priority CHECK (
            priority IN ('low', 'normal', 'high', 'urgent')
        ),
    status TEXT NOT NULL DEFAULT 'open'
        CONSTRAINT chk_crm_deals_status CHECK (status IN ('open', 'won', 'lost')),
    lost_reason TEXT
        CONSTRAINT chk_crm_deals_lost_reason CHECK (
            lost_reason IS NULL OR char_length(lost_reason) <= 300
        ),
    expected_close_date DATE,
    stage_entered_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    won_at TIMESTAMPTZ,
    lost_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT fk_crm_deals_pipeline_stage
        FOREIGN KEY (pipeline_id, stage_id)
        REFERENCES crm_pipeline_stages(pipeline_id, id)
);

CREATE TABLE IF NOT EXISTS crm_deal_items (
    id BIGSERIAL PRIMARY KEY,
    deal_id BIGINT NOT NULL REFERENCES crm_deals(id) ON DELETE CASCADE,
    crm_variant_id BIGINT REFERENCES crm_catalog_variants(id) ON DELETE SET NULL,
    sku_snapshot TEXT NOT NULL
        CONSTRAINT chk_crm_deal_items_sku CHECK (
            btrim(sku_snapshot) <> '' AND char_length(sku_snapshot) <= 64
        ),
    product_name TEXT NOT NULL
        CONSTRAINT chk_crm_deal_items_name CHECK (
            btrim(product_name) <> '' AND char_length(product_name) <= 200
        ),
    quantity INTEGER NOT NULL DEFAULT 1
        CONSTRAINT chk_crm_deal_items_qty CHECK (quantity BETWEEN 1 AND 500),
    unit_price NUMERIC(10, 2) NOT NULL
        CONSTRAINT chk_crm_deal_items_price CHECK (unit_price > 0),
    discount_percent NUMERIC(5, 2) NOT NULL DEFAULT 0.00
        CONSTRAINT chk_crm_deal_items_disc CHECK (discount_percent BETWEEN 0 AND 100),
    line_total NUMERIC(12, 2) NOT NULL
        CONSTRAINT chk_crm_deal_items_total CHECK (line_total >= 0),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT chk_crm_deal_items_total_math CHECK (
        line_total = ROUND(unit_price * quantity * (1 - discount_percent / 100.0), 2)
    )
);

CREATE TABLE IF NOT EXISTS crm_deal_stage_history (
    id BIGSERIAL PRIMARY KEY,
    deal_id BIGINT NOT NULL REFERENCES crm_deals(id) ON DELETE CASCADE,
    from_stage_id BIGINT REFERENCES crm_pipeline_stages(id) ON DELETE SET NULL,
    to_stage_id BIGINT NOT NULL REFERENCES crm_pipeline_stages(id),
    changed_by_operator_id BIGINT REFERENCES crm_operators(id) ON DELETE SET NULL,
    note TEXT
        CONSTRAINT chk_crm_dsh_note CHECK (note IS NULL OR char_length(note) <= 500),
    changed_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- ============================================================================
-- ДОМЕН 5 · ПІДТРИМКА (ТІКЕТИ), НОТАТКИ, ЗАДАЧІ З ЕСКАЛАЦІЄЮ ТА TIMELINE (5 табл.)
-- ============================================================================

CREATE TABLE IF NOT EXISTS crm_tickets (
    id BIGSERIAL PRIMARY KEY,
    customer_id BIGINT NOT NULL REFERENCES crm_customers(id) ON DELETE CASCADE,
    deal_id BIGINT REFERENCES crm_deals(id) ON DELETE SET NULL,
    external_order_id BIGINT
        CONSTRAINT chk_crm_tickets_order_id CHECK (
            external_order_id IS NULL OR external_order_id > 0
        ),
    subject TEXT NOT NULL
        CONSTRAINT chk_crm_tickets_subject CHECK (
            btrim(subject) <> '' AND char_length(subject) <= 200
        ),
    category TEXT NOT NULL DEFAULT 'order'
        CONSTRAINT chk_crm_tickets_category CHECK (
            category IN ('order', 'delivery', 'sizing', 'payment', 'return', 'other')
        ),
    priority TEXT NOT NULL DEFAULT 'normal'
        CONSTRAINT chk_crm_tickets_priority CHECK (
            priority IN ('low', 'normal', 'high', 'urgent')
        ),
    status TEXT NOT NULL DEFAULT 'open'
        CONSTRAINT chk_crm_tickets_status CHECK (
            status IN ('open', 'in_progress', 'waiting_customer', 'resolved', 'closed')
        ),
    assigned_operator_id BIGINT REFERENCES crm_operators(id) ON DELETE SET NULL,
    sla_due_at TIMESTAMPTZ,
    first_response_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    resolved_at TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS crm_ticket_messages (
    id BIGSERIAL PRIMARY KEY,
    ticket_id BIGINT NOT NULL REFERENCES crm_tickets(id) ON DELETE CASCADE,
    sender_type TEXT NOT NULL
        CONSTRAINT chk_crm_tmsg_sender_type CHECK (
            sender_type IN ('customer', 'operator', 'system')
        ),
    sender_operator_id BIGINT REFERENCES crm_operators(id) ON DELETE SET NULL,
    sender_name TEXT NOT NULL
        CONSTRAINT chk_crm_tmsg_sender_name CHECK (
            btrim(sender_name) <> '' AND char_length(sender_name) <= 160
        ),
    body TEXT NOT NULL
        CONSTRAINT chk_crm_tmsg_body CHECK (
            btrim(body) <> '' AND char_length(body) <= 3000
        ),
    is_internal_note BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS crm_notes (
    id BIGSERIAL PRIMARY KEY,
    customer_id BIGINT NOT NULL REFERENCES crm_customers(id) ON DELETE CASCADE,
    company_id BIGINT REFERENCES crm_companies(id) ON DELETE SET NULL,
    deal_id BIGINT REFERENCES crm_deals(id) ON DELETE SET NULL,
    ticket_id BIGINT REFERENCES crm_tickets(id) ON DELETE SET NULL,
    author_operator_id BIGINT REFERENCES crm_operators(id) ON DELETE SET NULL,
    body TEXT NOT NULL
        CONSTRAINT chk_crm_notes_body CHECK (
            btrim(body) <> '' AND char_length(body) <= 2000
        ),
    is_pinned BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS crm_tasks (
    id BIGSERIAL PRIMARY KEY,
    title TEXT NOT NULL
        CONSTRAINT chk_crm_tasks_title CHECK (
            btrim(title) <> '' AND char_length(title) <= 200
        ),
    description TEXT NOT NULL DEFAULT ''
        CONSTRAINT chk_crm_tasks_desc CHECK (char_length(description) <= 2000),
    task_type TEXT NOT NULL DEFAULT 'follow_up'
        CONSTRAINT chk_crm_tasks_type CHECK (
            task_type IN (
                'call', 'email', 'follow_up', 'fitting', 'b2b_proposal', 'escalation', 'other'
            )
        ),
    priority TEXT NOT NULL DEFAULT 'normal'
        CONSTRAINT chk_crm_tasks_priority CHECK (
            priority IN ('low', 'normal', 'high', 'urgent')
        ),
    status TEXT NOT NULL DEFAULT 'todo'
        CONSTRAINT chk_crm_tasks_status CHECK (
            status IN ('todo', 'in_progress', 'overdue', 'done', 'cancelled')
        ),
    assigned_operator_id BIGINT NOT NULL REFERENCES crm_operators(id),
    created_by_operator_id BIGINT REFERENCES crm_operators(id) ON DELETE SET NULL,
    escalate_to_operator_id BIGINT REFERENCES crm_operators(id) ON DELETE SET NULL,
    customer_id BIGINT REFERENCES crm_customers(id) ON DELETE CASCADE,
    company_id BIGINT REFERENCES crm_companies(id) ON DELETE SET NULL,
    deal_id BIGINT REFERENCES crm_deals(id) ON DELETE SET NULL,
    ticket_id BIGINT REFERENCES crm_tickets(id) ON DELETE SET NULL,
    due_at TIMESTAMPTZ NOT NULL,
    reminder_at TIMESTAMPTZ,
    escalated_at TIMESTAMPTZ,
    completed_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT chk_crm_tasks_reminder_le_due CHECK (
        reminder_at IS NULL OR reminder_at <= due_at
    )
);

CREATE TABLE IF NOT EXISTS crm_activities (
    id BIGSERIAL PRIMARY KEY,
    customer_id BIGINT NOT NULL REFERENCES crm_customers(id) ON DELETE CASCADE,
    company_id BIGINT REFERENCES crm_companies(id) ON DELETE SET NULL,
    deal_id BIGINT REFERENCES crm_deals(id) ON DELETE SET NULL,
    operator_id BIGINT REFERENCES crm_operators(id) ON DELETE SET NULL,
    activity_type TEXT NOT NULL
        CONSTRAINT chk_crm_act_type CHECK (
            activity_type IN (
                'call',
                'meeting',
                'fitting',
                'order_event',
                'stage_change',
                'vip_upgrade',
                'email',
                'system'
            )
        ),
    direction TEXT NOT NULL DEFAULT 'internal'
        CONSTRAINT chk_crm_act_direction CHECK (
            direction IN ('inbound', 'outbound', 'internal')
        ),
    subject TEXT NOT NULL
        CONSTRAINT chk_crm_act_subject CHECK (
            btrim(subject) <> '' AND char_length(subject) <= 200
        ),
    details TEXT NOT NULL DEFAULT ''
        CONSTRAINT chk_crm_act_details CHECK (char_length(details) <= 2000),
    duration_seconds INTEGER
        CONSTRAINT chk_crm_act_duration CHECK (
            duration_seconds IS NULL OR duration_seconds >= 0
        ),
    occurred_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- ============================================================================
-- ДОМЕН 6 · ШАБЛОНИ, КОМУНІКАЦІЇ, BACK-IN-STOCK, INBOX ТА OUTBOX (5 таблиць)
-- ============================================================================

CREATE TABLE IF NOT EXISTS crm_message_templates (
    id BIGSERIAL PRIMARY KEY,
    template_key TEXT UNIQUE NOT NULL
        CONSTRAINT chk_crm_tpl_key CHECK (
            template_key ~ '^[a-z0-9][a-z0-9_.-]*$'
            AND char_length(template_key) BETWEEN 2 AND 80
        ),
    channel TEXT NOT NULL DEFAULT 'email'
        CONSTRAINT chk_crm_tpl_channel CHECK (channel IN ('email', 'in_app', 'sms', 'telegram')),
    name TEXT NOT NULL
        CONSTRAINT chk_crm_tpl_name CHECK (
            btrim(name) <> '' AND char_length(name) <= 120
        ),
    subject_template TEXT NOT NULL
        CONSTRAINT chk_crm_tpl_subject CHECK (
            btrim(subject_template) <> '' AND char_length(subject_template) <= 240
        ),
    body_template TEXT NOT NULL
        CONSTRAINT chk_crm_tpl_body CHECK (
            btrim(body_template) <> '' AND char_length(body_template) <= 4000
        ),
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS crm_communications (
    id BIGSERIAL PRIMARY KEY,
    customer_id BIGINT NOT NULL REFERENCES crm_customers(id) ON DELETE CASCADE,
    deal_id BIGINT REFERENCES crm_deals(id) ON DELETE SET NULL,
    ticket_id BIGINT REFERENCES crm_tickets(id) ON DELETE SET NULL,
    template_id BIGINT REFERENCES crm_message_templates(id) ON DELETE SET NULL,
    channel TEXT NOT NULL DEFAULT 'email'
        CONSTRAINT chk_crm_comm_channel CHECK (channel IN ('email', 'in_app', 'sms', 'telegram')),
    template_key TEXT NOT NULL
        CONSTRAINT chk_crm_comm_template CHECK (
            btrim(template_key) <> '' AND char_length(template_key) <= 80
        ),
    subject TEXT NOT NULL
        CONSTRAINT chk_crm_comm_subject CHECK (
            btrim(subject) <> '' AND char_length(subject) <= 240
        ),
    body TEXT NOT NULL
        CONSTRAINT chk_crm_comm_body CHECK (
            btrim(body) <> '' AND char_length(body) <= 4000
        ),
    status TEXT NOT NULL DEFAULT 'sent'
        CONSTRAINT chk_crm_comm_status CHECK (status IN ('queued', 'sent', 'failed')),
    source_event_id TEXT
        CONSTRAINT chk_crm_comm_source_event CHECK (
            source_event_id IS NULL OR char_length(source_event_id) <= 80
        ),
    sent_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS back_in_stock_subscriptions (
    id BIGSERIAL PRIMARY KEY,
    customer_id BIGINT NOT NULL REFERENCES crm_customers(id) ON DELETE CASCADE,
    external_user_id BIGINT NOT NULL
        CONSTRAINT chk_crm_bis_user_id CHECK (external_user_id > 0),
    variant_id BIGINT NOT NULL
        CONSTRAINT chk_crm_bis_variant_id CHECK (variant_id > 0),
    crm_variant_id BIGINT REFERENCES crm_catalog_variants(id) ON DELETE SET NULL,
    sku TEXT NOT NULL
        CONSTRAINT chk_crm_bis_sku CHECK (
            btrim(sku) <> '' AND char_length(sku) <= 64
        ),
    product_id BIGINT NOT NULL
        CONSTRAINT chk_crm_bis_product_id CHECK (product_id > 0),
    product_name TEXT NOT NULL
        CONSTRAINT chk_crm_bis_product_name CHECK (
            btrim(product_name) <> '' AND char_length(product_name) <= 200
        ),
    size TEXT NOT NULL
        CONSTRAINT chk_crm_bis_size CHECK (
            btrim(size) <> '' AND char_length(size) <= 40
        ),
    color TEXT NOT NULL
        CONSTRAINT chk_crm_bis_color CHECK (
            btrim(color) <> '' AND char_length(color) <= 80
        ),
    status TEXT NOT NULL DEFAULT 'active'
        CONSTRAINT chk_crm_bis_status CHECK (
            status IN ('active', 'notified', 'cancelled')
        ),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    notified_at TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS processed_events (
    event_id UUID PRIMARY KEY,
    event_type TEXT NOT NULL
        CONSTRAINT chk_crm_proc_event_type CHECK (
            btrim(event_type) <> '' AND char_length(event_type) <= 80
        ),
    source_service TEXT NOT NULL DEFAULT 'corpus_terrae'
        CONSTRAINT chk_crm_proc_source CHECK (
            btrim(source_service) <> '' AND char_length(source_service) <= 80
        ),
    processed_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS crm_outbox_events (
    id UUID PRIMARY KEY,
    aggregate_type TEXT NOT NULL
        CONSTRAINT chk_crm_outbox_agg_type CHECK (
            btrim(aggregate_type) <> '' AND char_length(aggregate_type) <= 80
        ),
    aggregate_id BIGINT NOT NULL,
    event_type TEXT NOT NULL
        CONSTRAINT chk_crm_outbox_event_type CHECK (
            btrim(event_type) <> '' AND char_length(event_type) <= 80
        ),
    target_url TEXT NOT NULL
        CONSTRAINT chk_crm_outbox_url CHECK (
            char_length(target_url) <= 500 AND target_url LIKE 'http%'
        ),
    payload_json JSONB NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending'
        CONSTRAINT chk_crm_outbox_status CHECK (
            status IN ('pending', 'published', 'failed')
        ),
    attempts INTEGER NOT NULL DEFAULT 0
        CONSTRAINT chk_crm_outbox_attempts CHECK (attempts >= 0 AND attempts <= 20),
    next_retry_at TIMESTAMPTZ,
    last_error TEXT
        CONSTRAINT chk_crm_outbox_error CHECK (
            last_error IS NULL OR char_length(last_error) <= 1000
        ),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    published_at TIMESTAMPTZ
);

-- ============================================================================
-- НЕРУЙНІВНІ МІГРАЦІЇ ДЛЯ ЖИВОЇ crm_db (апгрейд v1 9 таблиць -> v2 25 таблиць)
-- ============================================================================

ALTER TABLE crm_operators
    ADD COLUMN IF NOT EXISTS phone TEXT,
    ADD COLUMN IF NOT EXISTS team_id BIGINT REFERENCES crm_teams(id) ON DELETE SET NULL,
    ADD COLUMN IF NOT EXISTS manager_operator_id BIGINT REFERENCES crm_operators(id) ON DELETE SET NULL,
    ADD COLUMN IF NOT EXISTS external_store_user_id BIGINT,
    ADD COLUMN IF NOT EXISTS max_active_deals INTEGER NOT NULL DEFAULT 50,
    ADD COLUMN IF NOT EXISTS failed_login_attempts INTEGER NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS locked_until TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS last_login_at TIMESTAMPTZ;

ALTER TABLE crm_sessions
    ADD COLUMN IF NOT EXISTS ip_address TEXT,
    ADD COLUMN IF NOT EXISTS user_agent TEXT;

ALTER TABLE crm_customers
    ALTER COLUMN external_user_id DROP NOT NULL,
    ADD COLUMN IF NOT EXISTS company_id BIGINT REFERENCES crm_companies(id) ON DELETE SET NULL,
    ADD COLUMN IF NOT EXISTS owner_operator_id BIGINT REFERENCES crm_operators(id) ON DELETE SET NULL,
    ADD COLUMN IF NOT EXISTS city TEXT NOT NULL DEFAULT '',
    ADD COLUMN IF NOT EXISTS lifecycle_stage TEXT NOT NULL DEFAULT 'lead',
    ADD COLUMN IF NOT EXISTS lead_source TEXT NOT NULL DEFAULT 'storefront',
    ADD COLUMN IF NOT EXISTS preferred_channel TEXT NOT NULL DEFAULT 'email';

ALTER TABLE crm_customers
    ALTER COLUMN lifecycle_stage SET DEFAULT 'lead';

ALTER TABLE crm_notes
    ADD COLUMN IF NOT EXISTS company_id BIGINT REFERENCES crm_companies(id) ON DELETE SET NULL,
    ADD COLUMN IF NOT EXISTS deal_id BIGINT REFERENCES crm_deals(id) ON DELETE SET NULL,
    ADD COLUMN IF NOT EXISTS ticket_id BIGINT REFERENCES crm_tickets(id) ON DELETE SET NULL;

ALTER TABLE crm_tickets
    ADD COLUMN IF NOT EXISTS deal_id BIGINT REFERENCES crm_deals(id) ON DELETE SET NULL,
    ADD COLUMN IF NOT EXISTS sla_due_at TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS first_response_at TIMESTAMPTZ;

ALTER TABLE crm_ticket_messages
    ADD COLUMN IF NOT EXISTS sender_operator_id BIGINT REFERENCES crm_operators(id) ON DELETE SET NULL,
    ADD COLUMN IF NOT EXISTS is_internal_note BOOLEAN NOT NULL DEFAULT FALSE;

ALTER TABLE crm_communications
    ADD COLUMN IF NOT EXISTS deal_id BIGINT REFERENCES crm_deals(id) ON DELETE SET NULL,
    ADD COLUMN IF NOT EXISTS ticket_id BIGINT REFERENCES crm_tickets(id) ON DELETE SET NULL,
    ADD COLUMN IF NOT EXISTS template_id BIGINT REFERENCES crm_message_templates(id) ON DELETE SET NULL,
    ADD COLUMN IF NOT EXISTS sent_at TIMESTAMPTZ;

ALTER TABLE back_in_stock_subscriptions
    ADD COLUMN IF NOT EXISTS crm_variant_id BIGINT REFERENCES crm_catalog_variants(id) ON DELETE SET NULL;

ALTER TABLE crm_deals
    ADD COLUMN IF NOT EXISTS external_order_id BIGINT;

DO $$
BEGIN
    -- Розширюємо дозволені ролі операторів і додаємо FK на crm_roles
    IF EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'chk_crm_operators_role'
          AND conrelid = 'public.crm_operators'::regclass
    ) THEN
        ALTER TABLE crm_operators DROP CONSTRAINT chk_crm_operators_role;
    END IF;
    ALTER TABLE crm_operators
        ADD CONSTRAINT chk_crm_operators_role
        CHECK (role IN ('admin', 'sales_lead', 'manager', 'support', 'analyst'));

    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'fk_crm_operators_role'
          AND conrelid = 'public.crm_operators'::regclass
    ) THEN
        ALTER TABLE crm_operators
            ADD CONSTRAINT fk_crm_operators_role
            FOREIGN KEY (role) REFERENCES crm_roles(code);
    END IF;

    -- Розширюємо external_user_id CHECK для підтримки B2B-лідів без акаунту в store_db
    IF EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'chk_crm_customers_ext_id'
          AND conrelid = 'public.crm_customers'::regclass
    ) THEN
        ALTER TABLE crm_customers DROP CONSTRAINT chk_crm_customers_ext_id;
    END IF;
    ALTER TABLE crm_customers
        ADD CONSTRAINT chk_crm_customers_ext_id
        CHECK (external_user_id IS NULL OR external_user_id > 0);

    -- Розширюємо канали комунікацій (додаємо telegram)
    IF EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'chk_crm_comm_channel'
          AND conrelid = 'public.crm_communications'::regclass
    ) THEN
        ALTER TABLE crm_communications DROP CONSTRAINT chk_crm_comm_channel;
    END IF;
    ALTER TABLE crm_communications
        ADD CONSTRAINT chk_crm_comm_channel
        CHECK (channel IN ('email', 'in_app', 'sms', 'telegram'));

    -- Прибираємо дублюючий UNIQUE на crm_operators.external_store_user_id (працює partial index)
    ALTER TABLE crm_operators
        DROP CONSTRAINT IF EXISTS crm_operators_external_store_user_id_key;

    -- Ідемпотентно додаємо CHECK-обмеження для нових колонок v2 на живій БД
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'chk_crm_operators_phone'
          AND conrelid = 'public.crm_operators'::regclass
    ) THEN
        ALTER TABLE crm_operators
            ADD CONSTRAINT chk_crm_operators_phone
            CHECK (phone IS NULL OR char_length(phone) <= 32);
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'chk_crm_operators_ext_uid'
          AND conrelid = 'public.crm_operators'::regclass
    ) THEN
        ALTER TABLE crm_operators
            ADD CONSTRAINT chk_crm_operators_ext_uid
            CHECK (external_store_user_id IS NULL OR external_store_user_id > 0);
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'chk_crm_operators_max_deals'
          AND conrelid = 'public.crm_operators'::regclass
    ) THEN
        ALTER TABLE crm_operators
            ADD CONSTRAINT chk_crm_operators_max_deals
            CHECK (max_active_deals BETWEEN 1 AND 500);
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'chk_crm_operators_not_self'
          AND conrelid = 'public.crm_operators'::regclass
    ) THEN
        ALTER TABLE crm_operators
            ADD CONSTRAINT chk_crm_operators_not_self
            CHECK (manager_operator_id IS NULL OR manager_operator_id <> id);
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'chk_crm_operators_failed_logins'
          AND conrelid = 'public.crm_operators'::regclass
    ) THEN
        ALTER TABLE crm_operators
            ADD CONSTRAINT chk_crm_operators_failed_logins
            CHECK (failed_login_attempts >= 0);
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'chk_crm_sessions_ip'
          AND conrelid = 'public.crm_sessions'::regclass
    ) THEN
        ALTER TABLE crm_sessions
            ADD CONSTRAINT chk_crm_sessions_ip
            CHECK (ip_address IS NULL OR char_length(ip_address) <= 64);
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'chk_crm_sessions_ua'
          AND conrelid = 'public.crm_sessions'::regclass
    ) THEN
        ALTER TABLE crm_sessions
            ADD CONSTRAINT chk_crm_sessions_ua
            CHECK (user_agent IS NULL OR char_length(user_agent) <= 300);
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'chk_crm_customers_city'
          AND conrelid = 'public.crm_customers'::regclass
    ) THEN
        ALTER TABLE crm_customers
            ADD CONSTRAINT chk_crm_customers_city
            CHECK (char_length(city) <= 120);
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'chk_crm_customers_lifecycle'
          AND conrelid = 'public.crm_customers'::regclass
    ) THEN
        ALTER TABLE crm_customers
            ADD CONSTRAINT chk_crm_customers_lifecycle
            CHECK (
                lifecycle_stage IN (
                    'lead', 'prospect', 'customer', 'vip', 'evangelist', 'churned'
                )
            );
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'chk_crm_customers_source'
          AND conrelid = 'public.crm_customers'::regclass
    ) THEN
        ALTER TABLE crm_customers
            ADD CONSTRAINT chk_crm_customers_source
            CHECK (
                lead_source IN (
                    'storefront', 'pos', 'instagram', 'showroom', 'referral', 'b2b', 'other'
                )
            );
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'chk_crm_customers_pref_ch'
          AND conrelid = 'public.crm_customers'::regclass
    ) THEN
        ALTER TABLE crm_customers
            ADD CONSTRAINT chk_crm_customers_pref_ch
            CHECK (preferred_channel IN ('email', 'telegram', 'phone', 'in_app', 'sms'));
    END IF;

    -- Синхронізуємо lifecycle_stage для наявних клієнтів із v1 (VIP / оплачені замовлення)
    UPDATE crm_customers
    SET lifecycle_stage = CASE
        WHEN tier = 'vip' THEN 'vip'
        WHEN paid_orders_count > 0 THEN 'customer'
        ELSE lifecycle_stage
    END
    WHERE lifecycle_stage = 'lead'
      AND (tier = 'vip' OR paid_orders_count > 0);

    -- Оновлюємо старий неунікальний індекс email у crm_customers на UNIQUE
    IF EXISTS (
        SELECT 1
        FROM pg_class c
        JOIN pg_index i ON i.indexrelid = c.oid
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = 'public'
          AND c.relname = 'idx_crm_customers_email_lower'
          AND i.indisunique = FALSE
    ) THEN
        DROP INDEX public.idx_crm_customers_email_lower;
    END IF;
END
$$;

-- ============================================================================
-- ІНДЕКСИ ПРОДАКШЕН-ЗАПИТІВ CORPUS CRM (38 індексів)
-- ============================================================================

CREATE UNIQUE INDEX IF NOT EXISTS idx_crm_operators_email_lower
    ON crm_operators (LOWER(email));
CREATE INDEX IF NOT EXISTS idx_crm_operators_team_role
    ON crm_operators (team_id, role) WHERE is_active = TRUE;
CREATE INDEX IF NOT EXISTS idx_crm_operators_manager
    ON crm_operators (manager_operator_id) WHERE manager_operator_id IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS idx_crm_operators_ext_store_uid
    ON crm_operators (external_store_user_id) WHERE external_store_user_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_crm_sessions_operator
    ON crm_sessions (operator_id, revoked_at);

CREATE INDEX IF NOT EXISTS idx_crm_companies_owner_status
    ON crm_companies (owner_operator_id, status);
CREATE INDEX IF NOT EXISTS idx_crm_companies_name_lower
    ON crm_companies (LOWER(name));

CREATE INDEX IF NOT EXISTS idx_crm_customers_tier_ltv
    ON crm_customers (tier, lifetime_value DESC);
CREATE UNIQUE INDEX IF NOT EXISTS idx_crm_customers_email_lower
    ON crm_customers (LOWER(email));
CREATE INDEX IF NOT EXISTS idx_crm_customers_company
    ON crm_customers (company_id) WHERE company_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_crm_customers_owner_lifecycle
    ON crm_customers (owner_operator_id, lifecycle_stage);
CREATE INDEX IF NOT EXISTS idx_crm_customer_tags_tag
    ON crm_customer_tags (tag_id, customer_id);

CREATE INDEX IF NOT EXISTS idx_crm_cat_prod_status_col
    ON crm_catalog_products (status, collection_code);
CREATE INDEX IF NOT EXISTS idx_crm_cat_var_product
    ON crm_catalog_variants (crm_product_id, is_active);

CREATE INDEX IF NOT EXISTS idx_crm_stages_pipeline_order
    ON crm_pipeline_stages (pipeline_id, sort_order);
CREATE INDEX IF NOT EXISTS idx_crm_deals_pipeline_stage
    ON crm_deals (pipeline_id, stage_id, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_crm_deals_owner_status
    ON crm_deals (owner_operator_id, status, expected_close_date);
CREATE INDEX IF NOT EXISTS idx_crm_deals_customer
    ON crm_deals (customer_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_crm_deals_company
    ON crm_deals (company_id) WHERE company_id IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS idx_crm_deals_external_order
    ON crm_deals (external_order_id) WHERE external_order_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_crm_orders_customer
    ON crm_orders (customer_id, ordered_at DESC)
    WHERE customer_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_crm_orders_status
    ON crm_orders (status, ordered_at DESC);
CREATE INDEX IF NOT EXISTS idx_crm_orders_ordered_at
    ON crm_orders (ordered_at DESC, id DESC);
CREATE INDEX IF NOT EXISTS idx_crm_supply_kind_status
    ON crm_supply_shipments (shipment_kind, status, ordered_at DESC);
CREATE INDEX IF NOT EXISTS idx_crm_supply_updated_at
    ON crm_supply_shipments (updated_at DESC, id DESC);
CREATE INDEX IF NOT EXISTS idx_crm_deal_items_deal
    ON crm_deal_items (deal_id);
CREATE INDEX IF NOT EXISTS idx_crm_deal_items_variant
    ON crm_deal_items (crm_variant_id) WHERE crm_variant_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_crm_dsh_deal_changed
    ON crm_deal_stage_history (deal_id, changed_at DESC);

CREATE INDEX IF NOT EXISTS idx_crm_notes_customer_created
    ON crm_notes (customer_id, is_pinned DESC, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_crm_notes_deal
    ON crm_notes (deal_id, created_at DESC) WHERE deal_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_crm_tickets_customer_created
    ON crm_tickets (customer_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_crm_tickets_status_priority
    ON crm_tickets (status, priority, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_crm_tickets_sla_open
    ON crm_tickets (sla_due_at)
    WHERE status IN ('open', 'in_progress') AND sla_due_at IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_crm_ticket_messages_ticket
    ON crm_ticket_messages (ticket_id, created_at ASC);

CREATE INDEX IF NOT EXISTS idx_crm_tasks_assignee_due
    ON crm_tasks (assigned_operator_id, status, due_at ASC);
CREATE INDEX IF NOT EXISTS idx_crm_tasks_overdue_escalation
    ON crm_tasks (due_at ASC)
    WHERE status IN ('todo', 'in_progress') AND escalated_at IS NULL;
CREATE INDEX IF NOT EXISTS idx_crm_tasks_deal
    ON crm_tasks (deal_id) WHERE deal_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_crm_activities_customer_time
    ON crm_activities (customer_id, occurred_at DESC);
CREATE INDEX IF NOT EXISTS idx_crm_activities_deal_time
    ON crm_activities (deal_id, occurred_at DESC) WHERE deal_id IS NOT NULL;

CREATE UNIQUE INDEX IF NOT EXISTS idx_crm_bis_active_unique
    ON back_in_stock_subscriptions (external_user_id, variant_id)
    WHERE status = 'active';
CREATE INDEX IF NOT EXISTS idx_crm_bis_sku_active
    ON back_in_stock_subscriptions (UPPER(sku))
    WHERE status = 'active';
CREATE INDEX IF NOT EXISTS idx_crm_comm_customer_created
    ON crm_communications (customer_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_crm_outbox_pending_retry
    ON crm_outbox_events (next_retry_at NULLS FIRST, created_at ASC)
    WHERE status = 'pending';
