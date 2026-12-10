"""3NF-теги, шаблони повідомлень, довідники CRM (meta) та RO-каталог PIM."""

from decimal import ROUND_HALF_UP, Decimal

import psycopg

from commerce_schemas import (
    CatalogSyncRequest,
    TagCreateRequest,
    TemplateCreateRequest,
    TemplateUpdateRequest,
)
from db import escape_ilike, get_crm_connection, money_float, require_row
from service import CrmError

from .common import _TWO_DP, normalize_tag_slug, require_permission


def sync_customer_tags_in_tx(
    cur,
    *,
    customer_id: int,
    raw_tags: list[str],
    operator_id: int | None = None,
) -> list[str]:
    """Синхронізувати теги клієнта в 3NF таблицях crm_tags та crm_customer_tags."""
    # 1. Гарантуємо наявність кожного тегу в довіднику crm_tags і збираємо id
    tag_ids: list[int] = []
    slugs: list[str] = []
    seen_slugs: set[str] = set()
    for raw in raw_tags:
        clean_name = raw.strip()[:80]
        if not clean_name:
            continue
        slug = normalize_tag_slug(clean_name)
        if slug in seen_slugs:
            continue
        seen_slugs.add(slug)
        cur.execute(
            """
            INSERT INTO crm_tags (slug, name, category, color_hex)
            VALUES (%s, %s, 'segment', '#6b7280')
            ON CONFLICT (slug) DO NOTHING
            """,
            (slug, clean_name),
        )
        cur.execute("SELECT id, slug FROM crm_tags WHERE slug = %s", (slug,))
        row = cur.fetchone()
        tag_ids.append(int(row["id"]))
        slugs.append(row["slug"])

    # 2. Атомарно оновлюємо зв'язки M:N у crm_customer_tags
    cur.execute(
        "DELETE FROM crm_customer_tags WHERE customer_id = %s",
        (customer_id,),
    )
    for tag_id in tag_ids:
        cur.execute(
            """
            INSERT INTO crm_customer_tags (
                customer_id, tag_id, assigned_by_operator_id
            )
            VALUES (%s, %s, %s)
            ON CONFLICT (customer_id, tag_id) DO NOTHING
            """,
            (customer_id, tag_id, operator_id),
        )
    return slugs


def fetch_customer_tags_map(
    cur,
    customer_ids: list[int],
) -> dict[int, list[dict]]:
    """Пакетно завантажити 3NF-теги для списку клієнтів без N+1 запитів."""
    if not customer_ids:
        return {}
    cur.execute(
        """
        SELECT ct.customer_id, t.id, t.slug, t.name, t.category, t.color_hex
        FROM crm_customer_tags ct
        JOIN crm_tags t ON t.id = ct.tag_id
        WHERE ct.customer_id = ANY(%s)
        ORDER BY t.name ASC
        """,
        (customer_ids,),
    )
    result: dict[int, list[dict]] = {cid: [] for cid in customer_ids}
    for row in cur.fetchall():
        result[int(row["customer_id"])].append(
            {
                "id": row["id"],
                "slug": row["slug"],
                "name": row["name"],
                "category": row["category"],
                "color_hex": row["color_hex"],
            }
        )
    return result


def sync_catalog_snapshot(req: CatalogSyncRequest) -> dict:
    """Ідемпотентно оновити Read-Only проєкцію каталогу PIM у crm_db."""
    products_synced = 0
    variants_synced = 0

    with get_crm_connection() as conn, conn.transaction(), conn.cursor() as cur:
        for prod in req.products:
            # 1. Upsert моделі в crm_catalog_products
            cur.execute(
                """
                INSERT INTO crm_catalog_products (
                    external_product_id, slug, name, brand, category_name,
                    collection_code, status, image_url, synced_at
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, now())
                ON CONFLICT (external_product_id) DO UPDATE
                SET slug = EXCLUDED.slug,
                    name = EXCLUDED.name,
                    brand = EXCLUDED.brand,
                    category_name = EXCLUDED.category_name,
                    collection_code = EXCLUDED.collection_code,
                    status = EXCLUDED.status,
                    image_url = EXCLUDED.image_url,
                    synced_at = now()
                RETURNING id
                """,
                (
                    prod.external_product_id,
                    prod.slug,
                    prod.name,
                    prod.brand,
                    prod.category_name,
                    prod.collection_code,
                    prod.status,
                    prod.image_url,
                ),
            )
            crm_prod_id = int(require_row(cur.fetchone(), "sync_catalog_product")["id"])
            products_synced += 1

            # 2. Upsert усіх SKU-варіантів у crm_catalog_variants
            for var in prod.variants:
                unit_price = Decimal(str(var.unit_price)).quantize(
                    _TWO_DP, rounding=ROUND_HALF_UP
                )
                cur.execute(
                    """
                    INSERT INTO crm_catalog_variants (
                        crm_product_id, external_variant_id, sku, size, color,
                        unit_price, total_available_qty, is_active, synced_at
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, now())
                    ON CONFLICT (external_variant_id) DO UPDATE
                    SET crm_product_id = EXCLUDED.crm_product_id,
                        sku = EXCLUDED.sku,
                        size = EXCLUDED.size,
                        color = EXCLUDED.color,
                        unit_price = EXCLUDED.unit_price,
                        total_available_qty = EXCLUDED.total_available_qty,
                        is_active = EXCLUDED.is_active,
                        synced_at = now()
                    """,
                    (
                        crm_prod_id,
                        var.external_variant_id,
                        var.sku,
                        var.size,
                        var.color,
                        unit_price,
                        var.total_available_qty,
                        var.is_active,
                    ),
                )
                variants_synced += 1

    return {
        "ok": True,
        "products_synced": products_synced,
        "variants_synced": variants_synced,
    }


def list_catalog_products(
    *,
    q: str = "",
    collection_code: str | None = None,
    status: str | None = None,
    limit: int = 100,
) -> list[dict]:
    """Повернути Read-Only проєкцію каталогу PIM із вкладеними SKU (без N+1)."""
    # 1. Формуємо параметризовані фільтри пошуку по товарах і SKU
    conditions: list[str] = ["TRUE"]
    params: list[object] = []

    clean_q = q.strip()
    if clean_q:
        pattern = f"%{escape_ilike(clean_q)}%"
        conditions.append(
            r"(p.name ILIKE %s ESCAPE '\' OR p.slug ILIKE %s ESCAPE '\' "
            r"OR p.category_name ILIKE %s ESCAPE '\' "
            r"OR EXISTS (SELECT 1 FROM crm_catalog_variants v "
            r"WHERE v.crm_product_id = p.id AND v.sku ILIKE %s ESCAPE '\'))"
        )
        params.extend([pattern, pattern, pattern, pattern])
    if collection_code:
        conditions.append("p.collection_code = %s")
        params.append(collection_code.strip())
    if status in ("draft", "in_review", "published", "archived"):
        conditions.append("p.status = %s")
        params.append(status)

    params.append(limit)
    where_sql = " AND ".join(conditions)

    # 2. Завантажуємо товари й пакетно приєднуємо їхні варіанти (нуль N+1)
    with get_crm_connection() as conn, conn.cursor() as cur:
        cur.execute(
            f"""
            SELECT p.id, p.external_product_id, p.slug, p.name, p.brand,
                   p.category_name, p.collection_code, p.status, p.image_url,
                   p.synced_at
            FROM crm_catalog_products p
            WHERE {where_sql}
            ORDER BY p.name ASC
            LIMIT %s
            """,
            params,
        )
        products = cur.fetchall()
        if not products:
            return []

        prod_ids = [int(p["id"]) for p in products]
        cur.execute(
            """
            SELECT id, crm_product_id, external_variant_id, sku, size, color,
                   unit_price, total_available_qty, is_active, synced_at
            FROM crm_catalog_variants
            WHERE crm_product_id = ANY(%s)
            ORDER BY crm_product_id ASC, sku ASC
            """,
            (prod_ids,),
        )
        variants_by_prod: dict[int, list[dict]] = {pid: [] for pid in prod_ids}
        for v in cur.fetchall():
            variants_by_prod[int(v["crm_product_id"])].append(
                {
                    "id": v["id"],
                    "external_variant_id": v["external_variant_id"],
                    "sku": v["sku"],
                    "size": v["size"],
                    "color": v["color"],
                    "unit_price": money_float(v["unit_price"]),
                    "total_available_qty": int(v["total_available_qty"]),
                    "is_active": bool(v["is_active"]),
                }
            )

    return [
        {
            "id": p["id"],
            "external_product_id": p["external_product_id"],
            "slug": p["slug"],
            "name": p["name"],
            "brand": p["brand"],
            "category_name": p["category_name"],
            "collection_code": p["collection_code"],
            "status": p["status"],
            "image_url": p["image_url"],
            "synced_at": p["synced_at"].isoformat(),
            "variants": variants_by_prod.get(int(p["id"]), []),
        }
        for p in products
    ]


def get_crm_meta() -> dict:
    """Повернути всі 3NF-довідники CRM: команди, ролі, оператори, теги й шаблони."""
    with get_crm_connection() as conn, conn.cursor() as cur:
        # 1. Команди й ролі з 3NF-матрицею прав доступу
        cur.execute(
            """
            SELECT t.id, t.code, t.name, t.description, t.is_active,
                   COUNT(o.id) AS operators_count
            FROM crm_teams t
            LEFT JOIN crm_operators o ON o.team_id = t.id AND o.is_active = TRUE
            GROUP BY t.id
            ORDER BY t.id ASC
            """
        )
        teams = [
            {
                "id": r["id"],
                "code": r["code"],
                "name": r["name"],
                "description": r["description"],
                "is_active": bool(r["is_active"]),
                "operators_count": int(r["operators_count"]),
            }
            for r in cur.fetchall()
        ]

        cur.execute(
            """
            SELECT code, title, description,
                   can_manage_pipelines, can_manage_deals,
                   can_escalate_tasks, can_export_pii, is_admin
            FROM crm_roles
            ORDER BY is_admin DESC, can_manage_pipelines DESC, code ASC
            """
        )
        roles = []
        for r in cur.fetchall():
            flags = [
                label
                for key, label in (
                    ("is_admin", "Адмін"),
                    ("can_manage_pipelines", "Воронки"),
                    ("can_manage_deals", "Угоди"),
                    ("can_escalate_tasks", "Ескалація"),
                    ("can_export_pii", "Експорт PII"),
                )
                if r[key]
            ]
            roles.append(
                {
                    "code": r["code"],
                    "title": r["title"],
                    "description": r["description"],
                    "perms": " · ".join(flags) if flags else "Read-only / Базові права",
                    "can_manage_pipelines": bool(r["can_manage_pipelines"]),
                    "can_manage_deals": bool(r["can_manage_deals"]),
                    "can_escalate_tasks": bool(r["can_escalate_tasks"]),
                    "can_export_pii": bool(r["can_export_pii"]),
                    "is_admin": bool(r["is_admin"]),
                }
            )

        # 2. Активні оператори, 3NF-теги з лічильником та шаблони комунікацій
        cur.execute(
            """
            SELECT o.id, o.email, o.full_name, o.role, o.team_id,
                   t.name AS team_name, o.manager_operator_id, o.is_active
            FROM crm_operators o
            LEFT JOIN crm_teams t ON t.id = o.team_id
            WHERE o.is_active = TRUE
            ORDER BY o.id ASC
            """
        )
        operators = [
            {
                "id": r["id"],
                "email": r["email"],
                "full_name": r["full_name"],
                "role": r["role"],
                "team_id": r["team_id"],
                "team_name": r["team_name"],
                "manager_operator_id": r["manager_operator_id"],
            }
            for r in cur.fetchall()
        ]

        cur.execute(
            """
            SELECT t.id, t.slug, t.name, t.category, t.color_hex,
                   COUNT(ct.customer_id) AS usage_count
            FROM crm_tags t
            LEFT JOIN crm_customer_tags ct ON ct.tag_id = t.id
            GROUP BY t.id
            ORDER BY usage_count DESC, t.name ASC
            """
        )
        tags = [
            {
                "id": r["id"],
                "slug": r["slug"],
                "name": r["name"],
                "category": r["category"],
                "color_hex": r["color_hex"],
                "usage_count": int(r["usage_count"]),
            }
            for r in cur.fetchall()
        ]

        cur.execute(
            """
            SELECT id, template_key, channel, name, subject_template,
                   body_template, is_active, updated_at
            FROM crm_message_templates
            ORDER BY id ASC
            """
        )
        templates = [
            {
                "id": r["id"],
                "template_key": r["template_key"],
                "channel": r["channel"],
                "name": r["name"],
                "subject_template": r["subject_template"],
                "body_template": r["body_template"],
                "is_active": bool(r["is_active"]),
                "updated_at": r["updated_at"].isoformat(),
            }
            for r in cur.fetchall()
        ]

    return {
        "teams": teams,
        "roles": roles,
        "operators": operators,
        "tags": tags,
        "templates": templates,
    }


def create_tag(operator: dict, req: TagCreateRequest) -> dict:
    """Створити новий 3NF-тег у довіднику crm_tags."""
    require_permission(operator, "can_manage_deals")
    try:
        with get_crm_connection() as conn, conn.transaction(), conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO crm_tags (slug, name, category, color_hex)
                VALUES (%s, %s, %s, %s)
                RETURNING id, slug, name, category, color_hex
                """,
                (req.slug, req.name, req.category, req.color_hex),
            )
            r = require_row(cur.fetchone(), "create_tag")
    except psycopg.errors.UniqueViolation as exc:
        raise CrmError(f"Тег із slug «{req.slug}» уже існує", 409) from exc

    return {
        "tag": {
            "id": r["id"],
            "slug": r["slug"],
            "name": r["name"],
            "category": r["category"],
            "color_hex": r["color_hex"],
            "usage_count": 0,
        }
    }


def delete_tag(tag_id: int, operator: dict) -> dict:
    """Видалити 3NF-тег із crm_tags і синхронно очистити legacy JSONB tags."""
    require_permission(operator, "can_manage_pipelines")
    with get_crm_connection() as conn, conn.transaction(), conn.cursor() as cur:
        # 1. Видаляємо 3NF-тег (каскад очищає crm_customer_tags) і беремо його slug
        cur.execute(
            "DELETE FROM crm_tags WHERE id = %s RETURNING id, slug",
            (tag_id,),
        )
        deleted = cur.fetchone()
        if deleted is None:
            raise CrmError("Тег не знайдено", 404)

        # 2. Видаляємо slug із legacy JSONB-масиву crm_customers.tags
        slug = deleted["slug"]
        cur.execute(
            """
            UPDATE crm_customers
            SET tags = COALESCE(
                    (
                        SELECT jsonb_agg(elem)
                        FROM jsonb_array_elements_text(tags) AS elem
                        WHERE elem <> %s
                    ),
                    '[]'::jsonb
                ),
                updated_at = now()
            WHERE jsonb_typeof(tags) = 'array' AND tags ? %s
            """,
            (slug, slug),
        )
    return {"deleted": True, "tag_id": tag_id}


def create_template(operator: dict, req: TemplateCreateRequest) -> dict:
    """Створити шаблон повідомлення у crm_message_templates (RBAC)."""
    require_permission(operator, "can_manage_pipelines")
    try:
        with get_crm_connection() as conn, conn.transaction(), conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO crm_message_templates (
                    template_key, channel, name, subject_template, body_template
                )
                VALUES (%s, %s, %s, %s, %s)
                RETURNING id, template_key, channel, name, subject_template,
                          body_template, is_active, updated_at
                """,
                (
                    req.template_key,
                    req.channel,
                    req.name,
                    req.subject_template,
                    req.body_template,
                ),
            )
            r = require_row(cur.fetchone(), "create_template")
    except psycopg.errors.UniqueViolation as exc:
        raise CrmError(f"Шаблон із ключем «{req.template_key}» уже існує", 409) from exc

    return {
        "template": {
            "id": r["id"],
            "template_key": r["template_key"],
            "channel": r["channel"],
            "name": r["name"],
            "subject_template": r["subject_template"],
            "body_template": r["body_template"],
            "is_active": bool(r["is_active"]),
            "updated_at": r["updated_at"].isoformat(),
        }
    }


def update_template(
    template_id: int,
    operator: dict,
    req: TemplateUpdateRequest,
) -> dict:
    """Оновити шаблон повідомлення у crm_message_templates (RBAC)."""
    require_permission(operator, "can_manage_pipelines")
    with get_crm_connection() as conn, conn.transaction(), conn.cursor() as cur:
        # 1. Блокуємо шаблон FOR UPDATE перед частковим оновленням
        cur.execute(
            """
            SELECT id, channel, name, subject_template, body_template, is_active
            FROM crm_message_templates
            WHERE id = %s
            FOR UPDATE
            """,
            (template_id,),
        )
        tpl = cur.fetchone()
        if tpl is None:
            raise CrmError("Шаблон повідомлення не знайдено", 404)

        # 2. Застосовуємо передані зміни шаблону
        cur.execute(
            """
            UPDATE crm_message_templates
            SET channel = %s,
                name = %s,
                subject_template = %s,
                body_template = %s,
                is_active = %s,
                updated_at = now()
            WHERE id = %s
            RETURNING id, template_key, channel, name, subject_template,
                      body_template, is_active, updated_at
            """,
            (
                req.channel if req.channel is not None else tpl["channel"],
                req.name if req.name is not None else tpl["name"],
                (
                    req.subject_template
                    if req.subject_template is not None
                    else tpl["subject_template"]
                ),
                (
                    req.body_template
                    if req.body_template is not None
                    else tpl["body_template"]
                ),
                req.is_active if req.is_active is not None else tpl["is_active"],
                template_id,
            ),
        )
        r = require_row(cur.fetchone(), "update_template")

    return {
        "template": {
            "id": r["id"],
            "template_key": r["template_key"],
            "channel": r["channel"],
            "name": r["name"],
            "subject_template": r["subject_template"],
            "body_template": r["body_template"],
            "is_active": bool(r["is_active"]),
            "updated_at": r["updated_at"].isoformat(),
        }
    }
