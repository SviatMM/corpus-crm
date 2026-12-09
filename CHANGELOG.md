# Changelog — CORPUS CRM

Усі помітні зміни сервісу **CORPUS CRM** фіксуються в цьому файлі за стандартом [Semantic Versioning 2.0.0](https://semver.org/) та [Keep a Changelog](https://keepachangelog.com/).

---

## [0.3.0] — 2026-12-09

### Added
- **Модульний комерційний бекенд (`src/auth_deps.py`, `src/commerce_schemas.py`, `src/commerce_service.py`, `src/commerce_router.py` — +24 REST-маршрути, разом 42):**
  - **Воронки й угоди:** `GET/POST /api/v1/crm/pipelines`, `GET/POST /api/v1/crm/deals`, `GET/PATCH /api/v1/crm/deals/{id}`, `PATCH /api/v1/crm/deals/{id}/stage` (захист композитного FK `fk_crm_deals_pipeline_stage`, аудит у `crm_deal_stage_history`, оновлення B2B LTV при `won` та виконання декларативних `auto_actions_json`: авто-задачі `crm_tasks` і шаблонні повідомлення `crm_communications`).
  - **Позиції угод у `Decimal`:** `POST/DELETE /api/v1/crm/deals/{id}/items` із формулою `calculate_deal_item_total()` (1:1 з `chk_crm_deal_items_total_math`) та автоперерахунком `crm_deals.amount`.
  - **B2B-компанії та холодні контакти:** `GET/POST/PATCH /api/v1/crm/companies` (захист унікального `tax_id` → `409`) та `POST /api/v1/crm/customers` (підтримка `external_user_id = NULL` для холодних B2B-лідів).
  - **Задачі, SLA-ескалація та 360° Timeline:** `GET/POST/PATCH /api/v1/crm/tasks`, `POST /api/v1/crm/tasks/escalate-overdue` (використовує `crm_tasks` partial index + RBAC `can_escalate_tasks`), `GET/POST /api/v1/crm/customers/{id}/activities`.
  - **Read-Only проєкція каталогу PIM:** `POST /api/v1/sync/catalog` (`X-Corpus-Crm-Key`) та `GET /api/v1/crm/catalog` (пакетна вибірка `ANY(%s)` без N+1; синхронізовано 15 моделей / 38 SKU з `corpus-store`).
  - **3NF-довідники та метадані:** `GET /api/v1/crm/meta` (команди, 5 ролей `crm_roles`, оператори, 3NF-теги з лічильниками, шаблони), `POST/DELETE /api/v1/crm/tags`, `POST/PATCH /api/v1/crm/templates`.
- **3NF RBAC із `crm_roles`:** `login_operator()` та `authenticate_operator_token()` повертають прапорці прав (`can_manage_pipelines`, `can_manage_deals`, `can_escalate_tasks`, `can_export_pii`, `is_admin`); усі операції запису перевіряються через `require_permission()` (`403`).
- **Переведення тегів клієнтів на 3NF (`crm_tags` + `crm_customer_tags`):** `update_customer` синхронізує M:N таблицю з автоматичною транслітерацією кирилиці у валідний slug, а `list_customers`/`get_customer_360` пакетно повертають `tag_details` (нуль N+1).
- **Повний інтерактивний Zero-XSS UI (`src/static/`):** активовано живі CRUD-форми у `commerce.js`, переміщення карток по етапах канбану, панель деталей/SKU угоди, кнопку SLA-ескалації, пошук по RO-каталогу, 360° Timeline у `customers.js` та динамічні бейджі в сайдбарі.
- **Тестове покриття зросло до 32 `pytest`:** додано `tests/unit/test_crm_commerce.py` та `tests/integration/test_crm_commerce_api.py`.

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
