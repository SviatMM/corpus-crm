# CORPUS CRM — Repository Contract (`corpus-crm/AGENTS.md`)

> Незалежний репозиторій мікросервісу **CORPUS CRM** (`v0.3.0`, порт `:8102`, окрема БД `crm_db :5435`, 25 таблиць у 6 доменах, 38 індексів, 42 маршрути FastAPI).
> Спільна оркестрація екосистеми (`corpus-store` + `corpus-bank` + `corpus-crm`) живе в `../corpus-infra/`.

---

## 1. Сувора ізоляція мікросервісу (Database-per-Service)
- **НУЛЬ імпортів із `../corpus-store` або `../corpus-bank`** і **НУЛЬ підключень до `store_db`/`bank_db`** — `corpus-crm` є повністю автономним сервісом.
- Єдиний контракт взаємодії з магазином:
  - вхідні доменні події від `Outbox Relay` (`POST /api/v1/events`) із `X-Corpus-Crm-Key` + **Timestamp-bound HMAC-SHA256** (`X-Corpus-Crm-Timestamp` + `X-Corpus-Crm-Signature`, вікно `±300s`);
  - внутрішні service-to-service мости для Back-in-Stock / Tickets / Backfill (`X-Corpus-Crm-Key`);
  - вихідний підписаний HMAC-вебхук у магазин (`POST /api/v1/webhooks/corpus-crm`) при авто-апгрейді клієнта до `vip`.

## 2. Безпека, Авторизація та Least Privilege
- **Жодних відкритих адмін/UI-ендпоінтів:** усі маршрути `/api/v1/crm/*` вимагають валідний Bearer-токен оператора (`crm_sessions`), виданий через `POST /api/v1/auth/login` (`PBKDF2-HMAC-SHA256`, 600 000 ітерацій, нуль спільного `JWT_SECRET` із магазином).
- Порівняння ключів і HMAC-підписів — виключно через `hmac.compare_digest()` (`src/crypto.py`).
- У Docker-контейнері `crm` працює під непривілейованою роллю БД **`crm_app`** (`NOSUPERUSER`, лише DML) із `SKIP_STARTUP_DDL=1`.
- У модульному фронтенді `src/static/js/` — **НУЛЬ `.innerHTML`** (лише `createElement` / `textContent` / `replaceChildren`) + суворий `Content-Security-Policy`.
- **Чистий неймінг UI:** жодних згадок сторонніх брендів (`HubSpot`) або не-SemVer ярликів (`v1`/`v2`/`Фаза 3`) — у версіонуванні використовується виключно SemVer 2.0.0 (`v0.2.0`, `0.3.0`).

## 3. Фінансові й ідемпотентні інваріанти
- Усі грошові метрики (`lifetime_value`, `avg_order_value`, `amount`, VIP-поріг `25000.00`) — виключно `Decimal`, жодних `float` у розрахунках.
- Кожна вхідна подія `event_id` фіксується в `processed_events` (`ON CONFLICT DO NOTHING`) — повторна доставка ніколи не подвоює LTV і не дублює повідомлення.
- Час — тільки timezone-aware `datetime.now(UTC)`.

## 4. Перевірка після змін
```bash
uv run ruff format --check
uv run ruff check
node --check src/static/js/*.js src/static/js/views/*.js
PYTHONPATH=src uv run pytest -v
```
