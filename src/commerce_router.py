"""FastAPI-роутер CORPUS CRM v0.3.0: воронки, угоди, B2B, задачі, PIM RO, meta."""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Path, Query

import commerce_service
from auth_deps import CurrentOperator, ServiceAuth, require_permission
from commerce_schemas import (
    ActivityCreateRequest,
    CatalogSyncRequest,
    CompanyCreateRequest,
    CompanyUpdateRequest,
    CustomerCreateRequest,
    DealCreateRequest,
    DealItemCreateRequest,
    DealMoveStageRequest,
    DealUpdateRequest,
    PipelineCreateRequest,
    TagCreateRequest,
    TaskCreateRequest,
    TaskUpdateRequest,
    TemplateCreateRequest,
    TemplateUpdateRequest,
)
from response_schemas import (
    ActivitiesListResponse,
    ActivityCreateResponse,
    CatalogListResponse,
    CatalogSyncResponse,
    CompaniesListResponse,
    CompanyCreateResponse,
    CompanyUpdateResponse,
    CrmMetaResponse,
    CustomerCreateResponse,
    DealDetailResponse,
    DealItemAddedResponse,
    DealMutationResponse,
    DealsListResponse,
    PipelineCreateResponse,
    PipelinesListResponse,
    TagDeletedResponse,
    TagResponse,
    TaskEscalationResponse,
    TaskResponse,
    TasksListResponse,
    TemplateResponse,
)

router = APIRouter()

PipelinesOperator = Annotated[dict, Depends(require_permission("can_manage_pipelines"))]
DealsOperator = Annotated[dict, Depends(require_permission("can_manage_deals"))]
TasksOperator = Annotated[dict, Depends(require_permission("can_manage_tasks"))]
EscalationOperator = Annotated[dict, Depends(require_permission("can_escalate_tasks"))]
TicketsOperator = Annotated[dict, Depends(require_permission("can_manage_tickets"))]


# --- 1. ВОРОНКИ Й ЕТАПИ ---


@router.get(
    "/api/v1/crm/pipelines",
    response_model=PipelinesListResponse,
    tags=["pipelines"],
)
def list_pipelines_route(_operator: CurrentOperator) -> dict[str, Any]:
    """Повернути активні кастомні воронки продажів із етапами та сумами."""
    return {"pipelines": commerce_service.list_pipelines()}


@router.post(
    "/api/v1/crm/pipelines",
    status_code=201,
    response_model=PipelineCreateResponse,
    tags=["pipelines"],
)
def create_pipeline_route(
    body: PipelineCreateRequest,
    operator: PipelinesOperator,
) -> dict[str, Any]:
    """Створити нову кастомну воронку продажів (право can_manage_pipelines)."""
    return commerce_service.create_pipeline(operator, body)


# --- 2. УГОДИ, ПОЗИЦІЇ Й ПЕРЕХОДИ ЕТАПІВ ---


@router.get("/api/v1/crm/deals", response_model=DealsListResponse, tags=["deals"])
def list_deals_route(
    _operator: CurrentOperator,
    pipeline_id: Annotated[int | None, Query(gt=0)] = None,
    pipeline_code: Annotated[str | None, Query(max_length=40)] = None,
    stage_id: Annotated[int | None, Query(gt=0)] = None,
    status: str | None = None,
    customer_id: Annotated[int | None, Query(gt=0)] = None,
    company_id: Annotated[int | None, Query(gt=0)] = None,
) -> dict[str, Any]:
    """Повернути перелік комерційних угод із фільтрацією по воронці й статусу."""
    return {
        "deals": commerce_service.list_deals(
            pipeline_id=pipeline_id,
            pipeline_code=pipeline_code,
            stage_id=stage_id,
            status=status,
            customer_id=customer_id,
            company_id=company_id,
        )
    }


@router.post(
    "/api/v1/crm/deals",
    status_code=201,
    response_model=DealMutationResponse,
    tags=["deals"],
)
def create_deal_route(
    body: DealCreateRequest,
    operator: DealsOperator,
) -> dict[str, Any]:
    """Створити нову комерційну угоду в обраній воронці."""
    return commerce_service.create_deal(operator, body)


@router.get(
    "/api/v1/crm/deals/{deal_id}",
    response_model=DealDetailResponse,
    tags=["deals"],
)
def get_deal_detail_route(
    deal_id: Annotated[int, Path(gt=0)],
    _operator: CurrentOperator,
) -> dict[str, Any]:
    """Повернути повну картку угоди з SKU-позиціями та історією етапів."""
    return commerce_service.get_deal_detail(deal_id)


@router.patch(
    "/api/v1/crm/deals/{deal_id}",
    response_model=DealDetailResponse,
    tags=["deals"],
)
def update_deal_route(
    deal_id: Annotated[int, Path(gt=0)],
    body: DealUpdateRequest,
    operator: DealsOperator,
) -> dict[str, Any]:
    """Оновити реквізити комерційної угоди."""
    return commerce_service.update_deal(deal_id, operator, body)


@router.patch(
    "/api/v1/crm/deals/{deal_id}/stage",
    response_model=DealMutationResponse,
    tags=["deals"],
)
def move_deal_stage_route(
    deal_id: Annotated[int, Path(gt=0)],
    body: DealMoveStageRequest,
    operator: DealsOperator,
) -> dict[str, Any]:
    """Перемістити угоду на інший етап із аудитом та виконанням авто-дій."""
    return commerce_service.move_deal_stage(deal_id, operator, body)


@router.post(
    "/api/v1/crm/deals/{deal_id}/items",
    status_code=201,
    response_model=DealItemAddedResponse,
    tags=["deals"],
)
def add_deal_item_route(
    deal_id: Annotated[int, Path(gt=0)],
    body: DealItemCreateRequest,
    operator: DealsOperator,
) -> dict[str, Any]:
    """Додати SKU-позицію в угоду з автоматичним перерахунком суми."""
    return commerce_service.add_deal_item(deal_id, operator, body)


@router.delete(
    "/api/v1/crm/deals/{deal_id}/items/{item_id}",
    response_model=DealDetailResponse,
    tags=["deals"],
)
def delete_deal_item_route(
    deal_id: Annotated[int, Path(gt=0)],
    item_id: Annotated[int, Path(gt=0)],
    operator: DealsOperator,
) -> dict[str, Any]:
    """Видалити позицію з угоди та перерахувати її загальну суму."""
    return commerce_service.delete_deal_item(deal_id, item_id, operator)


# --- 3. B2B-КОМПАНІЇ ТА ХОЛОДНІ КОНТАКТИ ---


@router.get(
    "/api/v1/crm/companies",
    response_model=CompaniesListResponse,
    tags=["companies"],
)
def list_companies_route(
    _operator: CurrentOperator,
    q: Annotated[str, Query(max_length=120)] = "",
    company_type: str | None = None,
    status: str | None = None,
) -> dict[str, Any]:
    """Повернути список B2B-компаній (шоуруми, концепт-стори, партнери)."""
    return {
        "companies": commerce_service.list_companies(
            q=q, company_type=company_type, status=status
        )
    }


@router.post(
    "/api/v1/crm/companies",
    status_code=201,
    response_model=CompanyCreateResponse,
    tags=["companies"],
)
def create_company_route(
    body: CompanyCreateRequest,
    operator: DealsOperator,
) -> dict[str, Any]:
    """Створити нову B2B-компанію в crm_companies."""
    return commerce_service.create_company(operator, body)


@router.patch(
    "/api/v1/crm/companies/{company_id}",
    response_model=CompanyUpdateResponse,
    tags=["companies"],
)
def update_company_route(
    company_id: Annotated[int, Path(gt=0)],
    body: CompanyUpdateRequest,
    operator: DealsOperator,
) -> dict[str, Any]:
    """Оновити реквізити або статус B2B-компанії."""
    return commerce_service.update_company(company_id, operator, body)


@router.post(
    "/api/v1/crm/customers",
    status_code=201,
    response_model=CustomerCreateResponse,
    tags=["crm"],
)
def create_cold_customer_route(
    body: CustomerCreateRequest,
    operator: DealsOperator,
) -> dict[str, Any]:
    """Створити холодного B2B-ліда або контакт у crm_customers без store_db ID."""
    return commerce_service.create_cold_customer(operator, body)


# --- 4. ЗАДАЧІ, ЕСКАЛАЦІЯ SLA ТА 360° АКТИВНОСТІ ---


@router.get("/api/v1/crm/tasks", response_model=TasksListResponse, tags=["tasks"])
def list_tasks_route(
    _operator: CurrentOperator,
    status: str | None = None,
    priority: str | None = None,
    assigned_operator_id: Annotated[int | None, Query(gt=0)] = None,
    only_overdue: bool = False,
) -> dict[str, Any]:
    """Повернути чергу задач операторів із фільтрацією за статусом і SLA."""
    return {
        "tasks": commerce_service.list_tasks(
            status=status,
            priority=priority,
            assigned_operator_id=assigned_operator_id,
            only_overdue=only_overdue,
        )
    }


@router.post(
    "/api/v1/crm/tasks",
    status_code=201,
    response_model=TaskResponse,
    tags=["tasks"],
)
def create_task_route(
    body: TaskCreateRequest,
    operator: TasksOperator,
) -> dict[str, Any]:
    """Створити нову задачу оператора з дедлайном і ескалацією."""
    return commerce_service.create_task(operator, body)


@router.post(
    "/api/v1/crm/tasks/escalate-overdue",
    response_model=TaskEscalationResponse,
    tags=["tasks"],
)
def escalate_overdue_tasks_route(operator: EscalationOperator) -> dict[str, Any]:
    """Ескалувати всі прострочені задачі (право can_escalate_tasks)."""
    return commerce_service.escalate_overdue_tasks(operator)


@router.patch(
    "/api/v1/crm/tasks/{task_id}",
    response_model=TaskResponse,
    tags=["tasks"],
)
def update_task_route(
    task_id: Annotated[int, Path(gt=0)],
    body: TaskUpdateRequest,
    operator: TasksOperator,
) -> dict[str, Any]:
    """Оновити статус, пріоритет, дедлайн або виконавця задачі."""
    return commerce_service.update_task(task_id, operator, body)


@router.get(
    "/api/v1/crm/customers/{customer_id}/activities",
    response_model=ActivitiesListResponse,
    tags=["activities"],
)
def list_customer_activities_route(
    customer_id: Annotated[int, Path(gt=0)],
    _operator: CurrentOperator,
) -> dict[str, Any]:
    """Повернути хронологічний 360° Timeline активностей клієнта."""
    return {"activities": commerce_service.list_customer_activities(customer_id)}


@router.post(
    "/api/v1/crm/customers/{customer_id}/activities",
    status_code=201,
    response_model=ActivityCreateResponse,
    tags=["activities"],
)
def create_customer_activity_route(
    customer_id: Annotated[int, Path(gt=0)],
    body: ActivityCreateRequest,
    operator: TicketsOperator,
) -> dict[str, Any]:
    """Додати дзвінок, примірку або зустріч у 360° Timeline клієнта."""
    return commerce_service.create_customer_activity(customer_id, operator, body)


# --- 5. READ-ONLY ПРОЄКЦІЯ КАТАЛОГУ PIM ---


@router.get(
    "/api/v1/crm/catalog",
    response_model=CatalogListResponse,
    tags=["catalog"],
)
def list_catalog_route(
    _operator: CurrentOperator,
    q: Annotated[str, Query(max_length=120)] = "",
    collection_code: Annotated[str | None, Query(max_length=40)] = None,
    status: str | None = None,
) -> dict[str, Any]:
    """Повернути Read-Only проєкцію каталогу PIM із вкладеними SKU."""
    return {
        "products": commerce_service.list_catalog_products(
            q=q, collection_code=collection_code, status=status
        )
    }


@router.post(
    "/api/v1/sync/catalog",
    response_model=CatalogSyncResponse,
    tags=["service-to-service"],
)
def sync_catalog_route(
    body: CatalogSyncRequest,
    _auth: ServiceAuth,
) -> dict[str, Any]:
    """Прийняти Read-Only знімок каталогу PIM із corpus-store (X-Corpus-Crm-Key)."""
    return commerce_service.sync_catalog_snapshot(body)


# --- 6. ДОВІДНИКИ CRM: META, 3NF ТЕГИ ТА ШАБЛОНИ ---


@router.get("/api/v1/crm/meta", response_model=CrmMetaResponse, tags=["meta"])
def get_meta_route(_operator: CurrentOperator) -> dict[str, Any]:
    """Повернути команди, 3NF ролі, операторів, 3NF теги й шаблони листів."""
    return commerce_service.get_crm_meta()


@router.post(
    "/api/v1/crm/tags",
    status_code=201,
    response_model=TagResponse,
    tags=["meta"],
)
def create_tag_route(
    body: TagCreateRequest,
    operator: DealsOperator,
) -> dict[str, Any]:
    """Створити новий 3NF-тег у довіднику crm_tags."""
    return commerce_service.create_tag(operator, body)


@router.delete(
    "/api/v1/crm/tags/{tag_id}",
    response_model=TagDeletedResponse,
    tags=["meta"],
)
def delete_tag_route(
    tag_id: Annotated[int, Path(gt=0)],
    operator: PipelinesOperator,
) -> dict[str, Any]:
    """Видалити 3NF-тег із crm_tags."""
    return commerce_service.delete_tag(tag_id, operator)


@router.post(
    "/api/v1/crm/templates",
    status_code=201,
    response_model=TemplateResponse,
    tags=["meta"],
)
def create_template_route(
    body: TemplateCreateRequest,
    operator: PipelinesOperator,
) -> dict[str, Any]:
    """Створити шаблон повідомлення у crm_message_templates."""
    return commerce_service.create_template(operator, body)


@router.patch(
    "/api/v1/crm/templates/{template_id}",
    response_model=TemplateResponse,
    tags=["meta"],
)
def update_template_route(
    template_id: Annotated[int, Path(gt=0)],
    body: TemplateUpdateRequest,
    operator: PipelinesOperator,
) -> dict[str, Any]:
    """Оновити шаблон повідомлення у crm_message_templates."""
    return commerce_service.update_template(template_id, operator, body)
