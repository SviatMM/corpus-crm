# Changelog — CORPUS CRM

Усі помітні зміни сервісу **CORPUS CRM** фіксуються в цьому файлі за стандартом [Semantic Versioning 2.0.0](https://semver.org/) та [Keep a Changelog](https://keepachangelog.com/).

---

## [0.2.0] — 2026-12-09

### Added
- **Розширення фізичної БД `crm_db` до 25 таблиць і 38 індексів у 6 доменах (3NF, 0 cross-DB FK):**
  - **Домен 1 · Організація, ролі та безпека (4):** `crm_roles`, `crm_teams`, `crm_operators` (`manager_operator_id`, `external_store_user_id`), `crm_sessions`.
  - **Домен 2 · B2B-компанії, Контакти 360° та Теги (4):** `crm_companies`, `crm_customers` (nullable `external_user_id`, `lifecycle_stage`, `lead_source`, `preferred_channel`), `crm_tags`, `crm_customer_tags` (M:N 3NF).
  - **Домен 3 · Read-Only проєкція каталогу PIM (2):** `crm_catalog_products`, `crm_catalog_variants`.
  - **Домен 4 · Кастомні воронки продажів і угоди (5):** `crm_pipelines`, `crm_pipeline_stages` (`sla_hours`, `rotting_days`, `auto_actions_json`), `crm_deals` (композитний FK `fk_crm_deals_pipeline_stage`), `crm_deal_items` (`chk_crm_deal_items_total_math`), `crm_deal_stage_history`.
  - **Домен 5 · Підтримка, Нотатки, Задачі з ескалацією та 360° Timeline (5):** `crm_tickets` (`deal_id`, `sla_due_at`, `first_response_at`), `crm_ticket_messages` (`sender_operator_id`, `is_internal_note`), `crm_notes`, `crm_tasks` (`escalate_to_operator_id`), `crm_activities`.
  - **Домен 6 · Шаблони, Комунікації, Back-in-Stock, Inbox & Outbox (5):** `crm_message_templates`, `crm_communications`, `back_in_stock_subscriptions`, `processed_events`, `crm_outbox_events`.
- **Неруйнівний сідінг довідників (`src/db.py`):** 3 команди (`vip_concierge`, `customer_support`, `b2b_showrooms`), 3 воронки з 16 етапами (`vip_styling`, `b2b_wholesale`, `preorder_drop`), 5 тегів і 4 шаблони повідомлень.
- **Модульний Zero-XSS UI (`CORPUS Editorial Precision`):**
  - 10 ES-модулів (`src/static/js/`), 3 модульні CSS (`tokens.css`, `layout.css`, `components.css`), світла/темна теми, 252px sidebar, `⌘K` Command Palette, 0 `.innerHTML`.
  - 5 живих операційних екранів (Огляд, Клієнти 360°, Тікети, Back-in-Stock, Комунікації) + 5 екранів готовності до API `0.3.0` (Угоди, Компанії, Задачі, Каталог PIM RO, Команда/Шаблони).
- **Автономний репозиторій `corpus-crm`:** винесено у незалежний Git-репозиторій із власним `pyproject.toml`, `uv.lock`, `Dockerfile`, `Makefile` та автономними юніт-тестами `tests/unit/test_crm_service.py`.

### Changed
- Усі `CHECK`-обмеження отримали явні імена `chk_crm_*` (0 безіменних обмежень); додано case-insensitive `UNIQUE INDEX idx_crm_customers_email_lower`.
- Ролі `crm_app` (DML-only) та `crm_readonly` (SELECT-only) в `src/roles.sql` покривають усі 25 таблиць і sequences.

---

## [0.1.0] — 2026-12-08

### Added
- Перший реліз незалежного мікросервісу **CORPUS CRM** (порт `:8102`, БД `crm_db :5435`, 9 базових таблиць).
- Автономна авторизація операторів (`PBKDF2-HMAC-SHA256`, 600 000 ітерацій, `crm_sessions`), Timestamp-bound HMAC-SHA256 (`±300s`), ідемпотентний `processed_events`, LTV/AOV/VIP у `Decimal`, авто-апгрейд VIP через підписаний вебхук, Back-in-Stock і Тікети підтримки.
