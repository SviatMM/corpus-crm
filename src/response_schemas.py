"""Типізовані Pydantic v2 моделі відповідей (response_model) мікросервісу CORPUS CRM."""

from typing import Any

from pydantic import BaseModel

# --- 1. СИСТЕМА ТА АВТЕНТИФІКАЦІЯ ОПЕРАТОРІВ ---


class HealthResponse(BaseModel):
    """Стан здоров'я мікросервісу CORPUS CRM, підключення crm_db і публічні URL."""

    status: str
    service: str
    db: str
    store_public_url: str
    bank_public_url: str


class OperatorPermissionsOut(BaseModel):
    """Матриця 3NF-прав доступу поточного оператора CRM."""

    can_manage_pipelines: bool
    can_manage_deals: bool
    can_escalate_tasks: bool
    can_export_pii: bool
    can_manage_tickets: bool
    can_manage_tasks: bool
    is_admin: bool


class OperatorProfileOut(BaseModel):
    """Профіль оператора CORPUS CRM, повернений після успішного входу."""

    id: int
    email: str
    full_name: str
    role: str
    team_id: int | None = None
    manager_operator_id: int | None = None
    permissions: OperatorPermissionsOut


class OperatorSessionProfileOut(OperatorProfileOut):
    """Профіль авторизованого оператора CRM разом із ідентифікатором активної сесії."""

    session_id: int


class OperatorLoginResponse(BaseModel):
    """Відповідь входу оператора CRM із Bearer-токеном та профілем прав."""

    access_token: str
    token_type: str
    expires_at: str
    operator: OperatorProfileOut


class OperatorMeResponse(BaseModel):
    """Відповідь профілю поточного оператора та публічних URL екосистеми."""

    operator: OperatorSessionProfileOut
    store_public_url: str
    bank_public_url: str


class LogoutResponse(BaseModel):
    """Підтвердження відкликання поточної сесії оператора CORPUS CRM."""

    ok: bool


# --- 2. SERVICE-TO-SERVICE: OUTBOX, BACKFILL, BACK-IN-STOCK ТА ТІКЕТИ ---


class EventIngestResponse(BaseModel):
    """Результат ідемпотентної обробки підписаної події від Outbox Relay магазину."""

    ok: bool
    duplicate: bool
    event_id: str
    event_type: str | None = None
    back_in_stock_notified: int | None = None
    communications_created: int | None = None
    vip_promoted: bool | None = None
    vip_webhook_delivered: bool | None = None
    vip_deal_created: bool | None = None


class OutboxDrainResponse(BaseModel):
    """Підсумок одного батчу доставки crm_outbox_events (Vercel Cron / S2S)."""

    ok: bool
    claimed: int
    published: int
    failed: int
    dead_lettered: int
    last_error: str | None = None


class BackfillSyncResponse(BaseModel):
    """Підсумок пакетної синхронізації клієнтів та LTV із store_db."""

    ok: bool
    synced_customers: int
    vip_promoted_count: int
    vip_webhooks_delivered: int


class OrdersBackfillSyncResponse(BaseModel):
    """Підсумок пакетного backfill замовлень у Read-Only проєкцію crm_orders."""

    ok: bool
    synced_orders: int
    linked_customers: int
    vip_deals_created: int


class BackInStockItemOut(BaseModel):
    """Запис підписки Back-in-Stock на конкретний SKU-варіант."""

    id: int
    variant_id: int
    sku: str
    product_id: int
    product_name: str
    size: str
    color: str
    status: str
    created_at: str
    notified_at: str | None = None


class OperatorBackInStockItemOut(BackInStockItemOut):
    """Запис підписки Back-in-Stock у черзі операторів із контактом клієнта."""

    customer_id: int
    customer_email: str
    customer_name: str


class InternalBackInStockSubscribeResponse(BaseModel):
    """Відповідь створення або повторного підтвердження підписки Back-in-Stock."""

    subscribed: bool
    subscription: BackInStockItemOut
    variant_ids: list[int]


class InternalBackInStockListResponse(BaseModel):
    """Список підписок Back-in-Stock конкретного клієнта вітрини."""

    subscriptions: list[BackInStockItemOut]
    variant_ids: list[int]


class InternalBackInStockUnsubscribeResponse(BaseModel):
    """Відповідь скасування активної підписки Back-in-Stock."""

    subscribed: bool
    variant_id: int
    variant_ids: list[int]


class TicketMessageOut(BaseModel):
    """Повідомлення або внутрішня нотатка у треді звернення підтримки CORPUS CRM."""

    id: int
    sender_type: str
    sender_name: str
    body: str
    is_internal_note: bool = False
    created_at: str


class InternalTicketOut(BaseModel):
    """Картка тікета підтримки для клієнтського внутрішнього мосту."""

    id: int
    customer_id: int
    external_user_id: int | None = None
    customer_email: str
    customer_name: str
    customer_tier: str
    external_order_id: int | None = None
    subject: str
    category: str
    priority: str
    status: str
    created_at: str
    updated_at: str
    resolved_at: str | None = None
    messages: list[TicketMessageOut]


class OperatorTicketOut(InternalTicketOut):
    """Картка тікета підтримки в операторській черзі з призначеним виконавцем."""

    assigned_operator_name: str | None = None


class InternalTicketResponse(BaseModel):
    """Відповідь створення тікета підтримки від клієнта вітрини."""

    ticket: InternalTicketOut


class InternalTicketsListResponse(BaseModel):
    """Список звернень підтримки конкретного клієнта вітрини."""

    tickets: list[InternalTicketOut]


class TicketMessageCreatedResponse(BaseModel):
    """Відповідь додавання повідомлення клієнта в тред тікета."""

    message: TicketMessageOut


class CustomerNotificationOut(BaseModel):
    """Персональне сповіщення клієнта зі стрічки crm_communications."""

    id: int
    channel: str
    template_key: str
    subject: str
    body: str
    status: str
    created_at: str


class InternalNotificationsListResponse(BaseModel):
    """Стрічка сповіщень клієнта вітрини (IDOR-safe)."""

    notifications: list[CustomerNotificationOut]


# --- 3. ОПЕРАЦІЙНИЙ CRM: OVERVIEW, КЛІЄНТИ 360°, ТІКЕТИ, КОМУНІКАЦІЇ ---


class OverviewResponse(BaseModel):
    """KPI-дашборд CORPUS CRM для операторської панелі."""

    total_customers: int
    vip_customers: int
    total_ltv: float
    open_tickets: int
    total_tickets: int
    active_back_in_stock: int
    notified_back_in_stock: int
    communications_sent: int
    processed_events_count: int
    open_deals: int
    open_deals_amount: float
    companies_count: int
    open_tasks: int
    overdue_tasks: int
    catalog_products_count: int
    orders_ro_count: int
    vip_ltv_threshold: float
    vip_orders_threshold: int
    store_public_url: str
    bank_public_url: str


class TagDetailOut(BaseModel):
    """Компактний 3NF-тег у картці клієнта CRM."""

    id: int
    slug: str
    name: str
    category: str
    color_hex: str


class CustomerBaseOut(BaseModel):
    """Базове подання клієнта/холодного ліда CRM без розширених JOIN-полів."""

    id: int
    external_user_id: int | None = None
    company_id: int | None = None
    owner_operator_id: int | None = None
    email: str
    full_name: str
    phone: str | None = None
    city: str
    lifecycle_stage: str
    lead_source: str
    preferred_channel: str
    tier: str
    segment: str
    orders_count: int
    paid_orders_count: int
    lifetime_value: float
    avg_order_value: float
    tags: list[str]
    tag_details: list[TagDetailOut]
    last_order_at: str | None = None
    vip_promoted_at: str | None = None
    updated_at: str


class CustomerOut(CustomerBaseOut):
    """Повне подання клієнта CRM із назвою прив'язаної B2B-компанії."""

    company_name: str | None = None


class CustomersListResponse(BaseModel):
    """Перелік клієнтів CRM із LTV, сегментами та 3NF-тегами."""

    customers: list[CustomerOut]


class CustomerCreateResponse(BaseModel):
    """Відповідь створення холодного B2B-ліда або контакту без store_db ID."""

    customer: CustomerBaseOut


class Customer360DealOut(BaseModel):
    """Стисла картка угоди у 360°-профілі клієнта."""

    id: int
    title: str
    amount: float
    currency: str
    priority: str
    status: str
    pipeline_name: str
    stage_name: str
    updated_at: str


class Customer360ActivityOut(BaseModel):
    """Подія активності у 360° Timeline картки клієнта."""

    id: int
    activity_type: str
    direction: str
    subject: str
    details: str
    operator_name: str
    occurred_at: str


class CustomerNoteOut(BaseModel):
    """Внутрішня нотатка оператора до картки клієнта."""

    id: int
    body: str
    is_pinned: bool
    author_name: str
    created_at: str


class Customer360TicketOut(BaseModel):
    """Стислий запис тікета підтримки в 360°-профілі клієнта."""

    id: int
    external_order_id: int | None = None
    subject: str
    category: str
    priority: str
    status: str
    created_at: str
    updated_at: str
    resolved_at: str | None = None


class Customer360CommunicationOut(BaseModel):
    """Комунікація клієнта в 360°-профілі."""

    id: int
    channel: str
    template_key: str
    subject: str
    body: str
    status: str
    source_event_id: str | None = None
    created_at: str


class CrmOrderOut(BaseModel):
    """Read-Only запис замовлення з CQRS-проєкції crm_orders."""

    id: int
    external_order_id: int
    customer_id: int | None = None
    customer_name: str | None = None
    customer_email: str
    customer_tier: str | None = None
    status: str
    payment_status: str
    channel: str
    total: float
    tracking_number: str | None = None
    items_summary: list[dict[str, Any]]
    ordered_at: str
    updated_at: str


class CrmOrderDetailOut(CrmOrderOut):
    """Детальна Read-Only картка замовлення з контактами клієнта й підсумками SKU."""

    customer_phone: str | None = None
    customer_city: str | None = None
    fulfillment_label: str
    items_count: int
    total_units: int


class OrderDetailResponse(BaseModel):
    """Відповідь детальної картки одного замовлення з crm_orders."""

    order: CrmOrderDetailOut


class OrdersListResponse(BaseModel):
    """Перелік Read-Only замовлень із фільтрацією та пагінацією."""

    orders: list[CrmOrderOut]
    total: int


class Customer360Response(BaseModel):
    """Повна 360°-картка клієнта з замовленнями, угодами, активностями й тікетами."""

    customer: CustomerOut
    orders: list[CrmOrderOut]
    deals: list[Customer360DealOut]
    activities: list[Customer360ActivityOut]
    notes: list[CustomerNoteOut]
    tickets: list[Customer360TicketOut]
    subscriptions: list[BackInStockItemOut]
    communications: list[Customer360CommunicationOut]


class CustomerUpdateResponse(BaseModel):
    """Відповідь оновлення картки клієнта та статусу доставки VIP-вебхуку."""

    customer: CustomerOut
    vip_webhook_delivered: bool


class CustomerNoteCreatedResponse(BaseModel):
    """Відповідь додавання нотатки оператора до картки клієнта."""

    note: CustomerNoteOut


class TicketsListResponse(BaseModel):
    """Черга тікетів підтримки для операторів CORPUS CRM."""

    tickets: list[OperatorTicketOut]


class TicketSummaryUpdatedOut(BaseModel):
    """Оновлені поля статусу та пріоритету тікета підтримки."""

    id: int
    status: str
    priority: str
    resolved_at: str | None = None
    updated_at: str


class TicketUpdateResponse(BaseModel):
    """Відповідь оновлення реквізитів тікета оператором."""

    ticket: TicketSummaryUpdatedOut


class OperatorTicketReplyResponse(BaseModel):
    """Відповідь оператора в треді тікета разом із новим статусом звернення."""

    message: TicketMessageOut
    ticket_status: str


class BackInStockListResponse(BaseModel):
    """Перелік підписок Back-in-Stock в операторській панелі."""

    subscriptions: list[OperatorBackInStockItemOut]


class OperatorCommunicationOut(Customer360CommunicationOut):
    """Запис журналу комунікацій усіх клієнтів в операторській панелі."""

    customer_id: int
    customer_email: str
    customer_name: str


class CommunicationsListResponse(BaseModel):
    """Журнал надісланих повідомлень клієнтам CORPUS CRM."""

    communications: list[OperatorCommunicationOut]


# --- 4. КОМЕРЦІЯ: ВОРОНКИ, УГОДИ, B2B-КОМПАНІЇ, ЗАДАЧІ, PIM RO ТА META ---


class PipelineStageOut(BaseModel):
    """Етап кастомної воронки продажів із SLA та декларативними авто-діями."""

    id: int
    pipeline_id: int
    code: str
    name: str
    sort_order: int
    stage_type: str
    win_probability: int
    sla_hours: int | None = None
    rotting_days: int | None = None
    color_hex: str
    auto_actions: list[dict[str, Any]]


class PipelineBaseOut(BaseModel):
    """Базове подання кастомної воронки продажів із етапами."""

    id: int
    code: str
    name: str
    description: str
    pipeline_type: str
    is_default: bool
    created_at: str
    stages: list[PipelineStageOut]


class PipelineOut(PipelineBaseOut):
    """Активна воронка продажів із агрегованими лічильниками відкритих угод."""

    open_deals_count: int
    open_deals_amount: float


class PipelinesListResponse(BaseModel):
    """Перелік активних кастомних воронок продажів."""

    pipelines: list[PipelineOut]


class PipelineCreateResponse(BaseModel):
    """Відповідь створення нової кастомної воронки продажів."""

    pipeline: PipelineBaseOut


class DealOut(BaseModel):
    """Картка комерційної угоди з метаданими воронки, етапу, клієнта й компанії."""

    id: int
    pipeline_id: int
    pipeline_code: str
    pipeline_name: str
    stage_id: int
    stage_code: str
    stage_name: str
    stage_type: str
    win_probability: int
    customer_id: int
    customer_name: str
    customer_email: str
    company_id: int | None = None
    company_name: str | None = None
    owner_operator_id: int | None = None
    owner_name: str | None = None
    external_order_id: int | None = None
    title: str
    currency: str
    amount: float
    priority: str
    status: str
    lost_reason: str | None = None
    items_count: int
    expected_close_date: str | None = None
    stage_entered_at: str
    won_at: str | None = None
    lost_at: str | None = None
    created_at: str
    updated_at: str


class DealItemOut(BaseModel):
    """Товарна позиція SKU всередині комерційної угоди."""

    id: int
    crm_variant_id: int | None = None
    sku_snapshot: str
    product_name: str
    quantity: int
    unit_price: float
    discount_percent: float
    line_total: float
    created_at: str


class DealStageHistoryOut(BaseModel):
    """Незмінний запис аудиту переходу угоди між етапами воронки."""

    id: int
    from_stage_id: int | None = None
    from_stage_name: str | None = None
    to_stage_id: int
    to_stage_name: str
    operator_name: str
    note: str | None = None
    changed_at: str


class DealsListResponse(BaseModel):
    """Перелік комерційних угод із фільтрацією по воронці та статусу."""

    deals: list[DealOut]


class DealDetailResponse(BaseModel):
    """Повна картка угоди з позиціями SKU та історією переходів етапів."""

    deal: DealOut
    items: list[DealItemOut]
    history: list[DealStageHistoryOut]


class DealMutationResponse(DealDetailResponse):
    """Картка угоди після створення чи зміни етапу з переліком авто-дій."""

    auto_actions_executed: list[str]


class DealItemAddedResponse(DealDetailResponse):
    """Картка угоди після додавання позиції SKU з ідентифікатором нової позиції."""

    created_item_id: int


class CompanyBaseOut(BaseModel):
    """Базове подання B2B-компанії в crm_companies."""

    id: int
    name: str
    company_type: str
    tax_id: str | None = None
    city: str
    website: str | None = None
    email: str | None = None
    phone: str | None = None
    owner_operator_id: int | None = None
    status: str
    lifetime_value: float
    created_at: str
    updated_at: str


class CompanyOut(CompanyBaseOut):
    """Повне подання B2B-компанії з відповідальним та лічильниками контактів/угод."""

    owner_name: str | None = None
    contacts_count: int
    open_deals_count: int


class CompaniesListResponse(BaseModel):
    """Перелік B2B-компаній (шоуруми, концепт-стори, партнери)."""

    companies: list[CompanyOut]


class CompanyCreateResponse(BaseModel):
    """Відповідь створення нової B2B-компанії."""

    company: CompanyOut


class CompanyUpdateResponse(BaseModel):
    """Відповідь оновлення реквізитів або статусу B2B-компанії."""

    company: CompanyBaseOut


class TaskOut(BaseModel):
    """Задача оператора з SLA-дедлайном, прапорцем прострочення й ескалацією."""

    id: int
    title: str
    description: str
    task_type: str
    priority: str
    status: str
    is_overdue: bool
    assigned_operator_id: int
    assignee_name: str
    escalate_to_operator_id: int | None = None
    escalate_to_name: str | None = None
    customer_id: int | None = None
    customer_name: str | None = None
    company_id: int | None = None
    deal_id: int | None = None
    deal_title: str | None = None
    ticket_id: int | None = None
    due_at: str
    reminder_at: str | None = None
    escalated_at: str | None = None
    completed_at: str | None = None
    created_at: str
    updated_at: str


class TasksListResponse(BaseModel):
    """Черга задач операторів із SLA-фільтрацією."""

    tasks: list[TaskOut]


class TaskResponse(BaseModel):
    """Відповідь створення або оновлення задачі оператора."""

    task: TaskOut


class TaskEscalationResponse(BaseModel):
    """Підсумок SLA-ескалації прострочених задач."""

    escalated_count: int
    escalated_task_ids: list[int]


class ActivityCreatedOut(BaseModel):
    """Запис створеної активності в 360° Timeline клієнта."""

    id: int
    customer_id: int
    operator_name: str
    activity_type: str
    direction: str
    subject: str
    details: str
    duration_seconds: int | None = None
    occurred_at: str


class ActivityOut(ActivityCreatedOut):
    """Повний запис активності у 360° Timeline з B2B-компанією та угодою."""

    company_id: int | None = None
    deal_id: int | None = None


class ActivitiesListResponse(BaseModel):
    """Хронологічний 360° Timeline активностей клієнта."""

    activities: list[ActivityOut]


class ActivityCreateResponse(BaseModel):
    """Відповідь створення нової активності у 360° Timeline клієнта."""

    activity: ActivityCreatedOut


class CatalogVariantOut(BaseModel):
    """SKU-варіант у Read-Only проєкції каталогу PIM."""

    id: int
    external_variant_id: int
    sku: str
    size: str
    color: str
    unit_price: float
    total_available_qty: int
    is_active: bool


class CatalogProductOut(BaseModel):
    """Модель товару в Read-Only проєкції каталогу PIM із вкладеними SKU."""

    id: int
    external_product_id: int
    slug: str
    name: str
    brand: str
    category_name: str
    collection_code: str | None = None
    status: str
    image_url: str | None = None
    synced_at: str
    variants: list[CatalogVariantOut]


class CatalogListResponse(BaseModel):
    """Перелік товарів Read-Only проєкції каталогу PIM."""

    products: list[CatalogProductOut]


class CatalogSyncResponse(BaseModel):
    """Підсумок ідемпотентної синхронізації знімка каталогу PIM."""

    ok: bool
    products_synced: int
    variants_synced: int


class TeamOut(BaseModel):
    """Команда відділу CRM у довіднику meta."""

    id: int
    code: str
    name: str
    description: str
    is_active: bool
    operators_count: int


class RoleOut(BaseModel):
    """3NF-роль оператора CRM із прапорцями повноважень."""

    code: str
    title: str
    description: str
    perms: str
    can_manage_pipelines: bool
    can_manage_deals: bool
    can_escalate_tasks: bool
    can_export_pii: bool
    is_admin: bool


class MetaOperatorOut(BaseModel):
    """Активний оператор CRM у довіднику meta."""

    id: int
    email: str
    full_name: str
    role: str
    team_id: int | None = None
    team_name: str | None = None
    manager_operator_id: int | None = None


class TagOut(TagDetailOut):
    """3NF-тег довідника crm_tags із кількістю прив'язаних клієнтів."""

    usage_count: int


class TemplateOut(BaseModel):
    """Шаблон повідомлення у довіднику crm_message_templates."""

    id: int
    template_key: str
    channel: str
    name: str
    subject_template: str
    body_template: str
    is_active: bool
    updated_at: str


class CrmMetaResponse(BaseModel):
    """Повний 3NF-довідник CRM: команди, ролі, оператори, теги та шаблони."""

    teams: list[TeamOut]
    roles: list[RoleOut]
    operators: list[MetaOperatorOut]
    tags: list[TagOut]
    templates: list[TemplateOut]


class TagResponse(BaseModel):
    """Відповідь створення нового 3NF-тегу в crm_tags."""

    tag: TagOut


class TagDeletedResponse(BaseModel):
    """Підтвердження видалення 3NF-тегу з crm_tags."""

    deleted: bool
    tag_id: int


class TemplateResponse(BaseModel):
    """Відповідь створення або оновлення шаблону повідомлення."""

    template: TemplateOut
