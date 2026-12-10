"""Керування кастомними воронками продажів та їхніми етапами (crm_pipelines)."""

import json

import psycopg

from commerce_schemas import PipelineCreateRequest
from db import get_crm_connection, money_float, require_row
from service import CrmError

from .common import _PIPELINE_DEFAULT_LOCK_KEY, require_permission


def list_pipelines() -> list[dict]:
    """Повернути активні воронки з етапами та агрегованою статистикою угод."""
    with get_crm_connection() as conn, conn.cursor() as cur:
        # 1. Завантажуємо воронки та агрегати відкритих угод за воронкою
        cur.execute(
            """
            SELECT p.id, p.code, p.name, p.description, p.pipeline_type,
                   p.is_default, p.is_active, p.created_at,
                   COUNT(d.id) FILTER (WHERE d.status = 'open') AS open_deals_count,
                   COALESCE(
                       SUM(d.amount) FILTER (WHERE d.status = 'open'), 0
                   ) AS open_deals_amount
            FROM crm_pipelines p
            LEFT JOIN crm_deals d ON d.pipeline_id = p.id
            WHERE p.is_active = TRUE
            GROUP BY p.id
            ORDER BY p.is_default DESC, p.id ASC
            """
        )
        pipelines = cur.fetchall()
        if not pipelines:
            return []

        # 2. Пакетно завантажуємо етапи для всіх воронок (нуль N+1)
        pipe_ids = [int(p["id"]) for p in pipelines]
        cur.execute(
            """
            SELECT id, pipeline_id, code, name, sort_order, stage_type,
                   win_probability, sla_hours, rotting_days, color_hex,
                   auto_actions_json
            FROM crm_pipeline_stages
            WHERE pipeline_id = ANY(%s)
            ORDER BY pipeline_id ASC, sort_order ASC
            """,
            (pipe_ids,),
        )
        stages_by_pipe: dict[int, list[dict]] = {pid: [] for pid in pipe_ids}
        for st in cur.fetchall():
            stages_by_pipe[int(st["pipeline_id"])].append(
                {
                    "id": st["id"],
                    "pipeline_id": st["pipeline_id"],
                    "code": st["code"],
                    "name": st["name"],
                    "sort_order": int(st["sort_order"]),
                    "stage_type": st["stage_type"],
                    "win_probability": int(st["win_probability"]),
                    "sla_hours": st["sla_hours"],
                    "rotting_days": st["rotting_days"],
                    "color_hex": st["color_hex"],
                    "auto_actions": list(st["auto_actions_json"] or []),
                }
            )

    return [
        {
            "id": p["id"],
            "code": p["code"],
            "name": p["name"],
            "description": p["description"],
            "pipeline_type": p["pipeline_type"],
            "is_default": bool(p["is_default"]),
            "open_deals_count": int(p["open_deals_count"]),
            "open_deals_amount": money_float(p["open_deals_amount"]),
            "created_at": p["created_at"].isoformat(),
            "stages": stages_by_pipe.get(int(p["id"]), []),
        }
        for p in pipelines
    ]


def create_pipeline(operator: dict, req: PipelineCreateRequest) -> dict:
    """Створити нову кастомну воронку продажів із набором етапів (RBAC)."""
    require_permission(operator, "can_manage_pipelines")
    try:
        with get_crm_connection() as conn, conn.transaction(), conn.cursor() as cur:
            # 1. Серіалізуємо перемикання is_default advisory-локом проти гонок
            if req.is_default:
                cur.execute(
                    "SELECT pg_advisory_xact_lock(%s)",
                    (_PIPELINE_DEFAULT_LOCK_KEY,),
                )
                cur.execute(
                    """
                    UPDATE crm_pipelines
                    SET is_default = FALSE
                    WHERE is_default = TRUE
                    """
                )

            cur.execute(
                """
                INSERT INTO crm_pipelines (
                    code, name, description, pipeline_type,
                    is_default, created_by_operator_id
                )
                VALUES (%s, %s, %s, %s, %s, %s)
                RETURNING id, code, name, description, pipeline_type,
                          is_default, created_at
                """,
                (
                    req.code,
                    req.name,
                    req.description,
                    req.pipeline_type,
                    req.is_default,
                    operator["id"],
                ),
            )
            pipe = require_row(cur.fetchone(), "create_pipeline")

            # 2. Створюємо всі етапи воронки в одній транзакції
            stages: list[dict] = []
            for st in req.stages:
                cur.execute(
                    """
                    INSERT INTO crm_pipeline_stages (
                        pipeline_id, code, name, sort_order, stage_type,
                        win_probability, sla_hours, rotting_days,
                        color_hex, auto_actions_json
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb)
                    RETURNING id, pipeline_id, code, name, sort_order, stage_type,
                              win_probability, sla_hours, rotting_days, color_hex,
                              auto_actions_json
                    """,
                    (
                        pipe["id"],
                        st.code,
                        st.name,
                        st.sort_order,
                        st.stage_type,
                        st.win_probability,
                        st.sla_hours,
                        st.rotting_days,
                        st.color_hex,
                        json.dumps(st.auto_actions, ensure_ascii=False),
                    ),
                )
                row = require_row(cur.fetchone(), "create_pipeline_stage")
                stages.append(
                    {
                        "id": row["id"],
                        "pipeline_id": row["pipeline_id"],
                        "code": row["code"],
                        "name": row["name"],
                        "sort_order": int(row["sort_order"]),
                        "stage_type": row["stage_type"],
                        "win_probability": int(row["win_probability"]),
                        "sla_hours": row["sla_hours"],
                        "rotting_days": row["rotting_days"],
                        "color_hex": row["color_hex"],
                        "auto_actions": list(row["auto_actions_json"] or []),
                    }
                )
    except psycopg.errors.UniqueViolation as exc:
        raise CrmError(f"Воронка з кодом «{req.code}» уже існує", 409) from exc

    return {
        "pipeline": {
            "id": pipe["id"],
            "code": pipe["code"],
            "name": pipe["name"],
            "description": pipe["description"],
            "pipeline_type": pipe["pipeline_type"],
            "is_default": bool(pipe["is_default"]),
            "created_at": pipe["created_at"].isoformat(),
            "stages": stages,
        }
    }
