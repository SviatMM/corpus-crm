"""Доменний пакет комерції CORPUS CRM: воронки, угоди, B2B, задачі, теги й PIM."""

from .common import (
    calculate_deal_item_total,
    normalize_tag_slug,
    require_permission,
)
from .companies_leads import (
    create_cold_customer,
    create_company,
    list_companies,
    update_company,
)
from .deals import (
    add_deal_item,
    create_deal,
    delete_deal_item,
    get_deal_detail,
    list_deals,
    move_deal_stage,
    update_deal,
)
from .pipelines import create_pipeline, list_pipelines
from .tags_catalog import (
    create_tag,
    create_template,
    delete_tag,
    fetch_customer_tags_map,
    get_crm_meta,
    list_catalog_products,
    sync_catalog_snapshot,
    sync_customer_tags_in_tx,
    update_template,
)
from .tasks_activities import (
    create_customer_activity,
    create_task,
    escalate_overdue_tasks,
    list_customer_activities,
    list_tasks,
    update_task,
)

__all__ = [
    "add_deal_item",
    "calculate_deal_item_total",
    "create_cold_customer",
    "create_company",
    "create_customer_activity",
    "create_deal",
    "create_pipeline",
    "create_tag",
    "create_task",
    "create_template",
    "delete_deal_item",
    "delete_tag",
    "escalate_overdue_tasks",
    "fetch_customer_tags_map",
    "get_crm_meta",
    "get_deal_detail",
    "list_catalog_products",
    "list_companies",
    "list_customer_activities",
    "list_deals",
    "list_pipelines",
    "list_tasks",
    "move_deal_stage",
    "normalize_tag_slug",
    "require_permission",
    "sync_catalog_snapshot",
    "sync_customer_tags_in_tx",
    "update_company",
    "update_deal",
    "update_task",
    "update_template",
]
