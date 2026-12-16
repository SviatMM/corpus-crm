"""Керування B2B-компаніями (crm_companies) та холодними контактами/лідами."""

import psycopg

from commerce_schemas import (
    CompanyCreateRequest,
    CompanyUpdateRequest,
    CustomerCreateRequest,
)
from db import escape_ilike, get_crm_connection, money_float, require_row
from service import CrmError

from .common import require_permission


def list_companies(
    *,
    q: str = "",
    company_type: str | None = None,
    status: str | None = None,
    limit: int = 100,
) -> list[dict]:
    """Повернути список B2B-компаній із пошуком і лічильниками контактів/угод."""
    # 1. Формуємо параметризовані фільтри пошуку за назвою, містом і tax_id
    conditions: list[str] = ["TRUE"]
    params: list[object] = []

    clean_q = q.strip()
    if clean_q:
        pattern = f"%{escape_ilike(clean_q)}%"
        conditions.append(
            r"(comp.name ILIKE %s ESCAPE '\' OR comp.city ILIKE %s ESCAPE '\' "
            r"OR COALESCE(comp.tax_id, '') ILIKE %s ESCAPE '\')"
        )
        params.extend([pattern, pattern, pattern])
    if company_type in (
        "showroom",
        "concept_store",
        "corporate",
        "media_stylist",
        "partner",
    ):
        conditions.append("comp.company_type = %s")
        params.append(company_type)
    if status in ("prospect", "active", "paused", "inactive"):
        conditions.append("comp.status = %s")
        params.append(status)

    params.append(limit)
    where_sql = " AND ".join(conditions)

    # 2. Вибираємо B2B-компанії з підрахунком контактів та відкритих угод
    with get_crm_connection() as conn, conn.cursor() as cur:
        cur.execute(
            f"""
            SELECT comp.id, comp.name, comp.company_type, comp.tax_id, comp.city,
                   comp.website, comp.email, comp.phone, comp.owner_operator_id,
                   op.full_name AS owner_name, comp.status, comp.lifetime_value,
                   comp.created_at, comp.updated_at,
                   (
                       SELECT COUNT(*) FROM crm_customers c
                       WHERE c.company_id = comp.id
                   ) AS contacts_count,
                   (
                       SELECT COUNT(*) FROM crm_deals d
                       WHERE d.company_id = comp.id AND d.status = 'open'
                   ) AS open_deals_count
            FROM crm_companies comp
            LEFT JOIN crm_operators op ON op.id = comp.owner_operator_id
            WHERE {where_sql}
            ORDER BY comp.lifetime_value DESC, comp.id DESC
            LIMIT %s
            """,
            params,
        )
        return [
            {
                "id": r["id"],
                "name": r["name"],
                "company_type": r["company_type"],
                "tax_id": r["tax_id"],
                "city": r["city"],
                "website": r["website"],
                "email": r["email"],
                "phone": r["phone"],
                "owner_operator_id": r["owner_operator_id"],
                "owner_name": r["owner_name"],
                "status": r["status"],
                "lifetime_value": money_float(r["lifetime_value"]),
                "contacts_count": int(r["contacts_count"]),
                "open_deals_count": int(r["open_deals_count"]),
                "created_at": r["created_at"].isoformat(),
                "updated_at": r["updated_at"].isoformat(),
            }
            for r in cur.fetchall()
        ]


def create_company(operator: dict, req: CompanyCreateRequest) -> dict:
    """Створити нову B2B-компанію (шоурум, концепт-стор, партнер)."""
    # 1. Перевіряємо право керування угодами та визначаємо власника
    require_permission(operator, "can_manage_deals")
    owner_id = req.owner_operator_id or operator["id"]

    # 2. Вставляємо запис у crm_companies із захистом від дубліката tax_id
    try:
        with get_crm_connection() as conn, conn.transaction(), conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO crm_companies (
                    name, company_type, tax_id, city, website,
                    email, phone, owner_operator_id, status
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING id, name, company_type, tax_id, city, website,
                          email, phone, owner_operator_id, status,
                          lifetime_value, created_at, updated_at
                """,
                (
                    req.name,
                    req.company_type,
                    req.tax_id,
                    req.city.strip(),
                    req.website,
                    req.email,
                    req.phone,
                    owner_id,
                    req.status,
                ),
            )
            r = require_row(cur.fetchone(), "create_company")
    except psycopg.errors.UniqueViolation as exc:
        raise CrmError(
            "Компанія з таким податковим номером (tax_id) уже існує", 409
        ) from exc

    return {
        "company": {
            "id": r["id"],
            "name": r["name"],
            "company_type": r["company_type"],
            "tax_id": r["tax_id"],
            "city": r["city"],
            "website": r["website"],
            "email": r["email"],
            "phone": r["phone"],
            "owner_operator_id": r["owner_operator_id"],
            "owner_name": operator["full_name"],
            "status": r["status"],
            "lifetime_value": money_float(r["lifetime_value"]),
            "contacts_count": 0,
            "open_deals_count": 0,
            "created_at": r["created_at"].isoformat(),
            "updated_at": r["updated_at"].isoformat(),
        }
    }


def update_company(
    company_id: int,
    operator: dict,
    req: CompanyUpdateRequest,
) -> dict:
    """Оновити реквізити або статус B2B-компанії."""
    require_permission(operator, "can_manage_deals")
    try:
        with get_crm_connection() as conn, conn.transaction(), conn.cursor() as cur:
            # 1. Блокуємо запис компанії FOR UPDATE перед частковим оновленням
            cur.execute(
                """
                SELECT id, name, company_type, tax_id, city, website,
                       email, phone, owner_operator_id, status
                FROM crm_companies
                WHERE id = %s
                FOR UPDATE
                """,
                (company_id,),
            )
            comp = cur.fetchone()
            if comp is None:
                raise CrmError("B2B-компанію не знайдено", 404)

            # 2. Застосовуємо передані поля без затирання решти реквізитів
            cur.execute(
                """
                UPDATE crm_companies
                SET name = %s,
                    company_type = %s,
                    tax_id = %s,
                    city = %s,
                    website = %s,
                    email = %s,
                    phone = %s,
                    owner_operator_id = %s,
                    status = %s,
                    updated_at = now()
                WHERE id = %s
                RETURNING id, name, company_type, tax_id, city, website,
                          email, phone, owner_operator_id, status,
                          lifetime_value, created_at, updated_at
                """,
                (
                    req.name if req.name is not None else comp["name"],
                    (
                        req.company_type
                        if req.company_type is not None
                        else comp["company_type"]
                    ),
                    req.tax_id if req.tax_id is not None else comp["tax_id"],
                    req.city.strip() if req.city is not None else comp["city"],
                    req.website if req.website is not None else comp["website"],
                    req.email if req.email is not None else comp["email"],
                    req.phone if req.phone is not None else comp["phone"],
                    (
                        req.owner_operator_id
                        if req.owner_operator_id is not None
                        else comp["owner_operator_id"]
                    ),
                    req.status if req.status is not None else comp["status"],
                    company_id,
                ),
            )
            r = require_row(cur.fetchone(), "update_company")
    except psycopg.errors.UniqueViolation as exc:
        raise CrmError(
            "Компанія з таким податковим номером (tax_id) уже існує", 409
        ) from exc

    return {
        "company": {
            "id": r["id"],
            "name": r["name"],
            "company_type": r["company_type"],
            "tax_id": r["tax_id"],
            "city": r["city"],
            "website": r["website"],
            "email": r["email"],
            "phone": r["phone"],
            "owner_operator_id": r["owner_operator_id"],
            "status": r["status"],
            "lifetime_value": money_float(r["lifetime_value"]),
            "created_at": r["created_at"].isoformat(),
            "updated_at": r["updated_at"].isoformat(),
        }
    }


def create_cold_customer(operator: dict, req: CustomerCreateRequest) -> dict:
    """Створити холодного B2B-ліда або контакт у crm_customers без store_db ID."""
    require_permission(operator, "can_manage_deals")
    owner_id = req.owner_operator_id or operator["id"]
    try:
        with get_crm_connection() as conn, conn.transaction(), conn.cursor() as cur:
            # 1. За наявності company_id перевіряємо існування B2B-компанії
            if req.company_id is not None:
                cur.execute(
                    "SELECT id FROM crm_companies WHERE id = %s", (req.company_id,)
                )
                if cur.fetchone() is None:
                    raise CrmError("B2B-компанію не знайдено", 404)

            # 2. Створюємо холодний контакт із external_user_id = NULL
            effective_segment = (
                req.segment
                if req.segment is not None
                else ("vip" if req.tier == "vip" else "new")
            )
            effective_lifecycle = (
                "vip"
                if req.tier == "vip" and req.lifecycle_stage == "lead"
                else req.lifecycle_stage
            )
            cur.execute(
                """
                INSERT INTO crm_customers (
                    external_user_id, company_id, owner_operator_id,
                    email, full_name, phone, city,
                    lifecycle_stage, lead_source, preferred_channel,
                    tier, segment
                )
                VALUES (
                    NULL, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s
                )
                RETURNING id, external_user_id, company_id, owner_operator_id,
                          email, full_name, phone, city, lifecycle_stage,
                          lead_source, preferred_channel, tier, segment,
                          orders_count, paid_orders_count, lifetime_value,
                          avg_order_value, tags, last_order_at,
                          vip_promoted_at, updated_at
                """,
                (
                    req.company_id,
                    owner_id,
                    req.email,
                    req.full_name,
                    req.phone,
                    req.city.strip(),
                    effective_lifecycle,
                    req.lead_source,
                    req.preferred_channel,
                    req.tier,
                    effective_segment,
                ),
            )
            r = require_row(cur.fetchone(), "create_cold_customer")
    except psycopg.errors.UniqueViolation as exc:
        raise CrmError(
            f"Клієнт із email «{req.email}» уже існує в CORPUS CRM", 409
        ) from exc

    return {
        "customer": {
            "id": r["id"],
            "external_user_id": r["external_user_id"],
            "company_id": r["company_id"],
            "owner_operator_id": r["owner_operator_id"],
            "email": r["email"],
            "full_name": r["full_name"],
            "phone": r["phone"],
            "city": r["city"],
            "lifecycle_stage": r["lifecycle_stage"],
            "lead_source": r["lead_source"],
            "preferred_channel": r["preferred_channel"],
            "tier": r["tier"],
            "segment": r["segment"],
            "orders_count": 0,
            "paid_orders_count": 0,
            "lifetime_value": 0.0,
            "avg_order_value": 0.0,
            "tags": [],
            "tag_details": [],
            "last_order_at": None,
            "vip_promoted_at": None,
            "updated_at": r["updated_at"].isoformat(),
        }
    }
