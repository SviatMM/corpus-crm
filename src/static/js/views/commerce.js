/* Комерційні розділи CORPUS CRM (Воронки, B2B, Задачі, Каталог PIM, Довідники) — автопідхоплення API v0.3.0 */

import { tryOptionalGet } from "../api.js";
import { el, formatDate, formatMoney, priorityPill } from "../dom.js";
import { crmState } from "../state.js";

/* Довідники, вже засіяні в crm_db v0.2.0 — відображаються у прев'ю до запуску REST API v0.3.0 */
const SEEDED_PIPELINES_SCHEMA = [
  {
    code: "vip_styling",
    name: "VIP Concierge & Styling",
    pipeline_type: "b2c_vip",
    stages: [
      { code: "inquiry", name: "Запит клієнта", stage_type: "open", win_probability: 20, sla_hours: 4, color_hex: "#64748b" },
      { code: "curation", name: "Підбір капсули", stage_type: "open", win_probability: 45, sla_hours: 24, color_hex: "#3b82f6" },
      { code: "fitting", name: "Примірка / Бронь", stage_type: "open", win_probability: 75, sla_hours: 48, color_hex: "#8b5cf6" },
      { code: "won", name: "Оплачено", stage_type: "won", win_probability: 100, sla_hours: null, color_hex: "#16a34a" },
      { code: "lost", name: "Відкладено", stage_type: "lost", win_probability: 0, sla_hours: null, color_hex: "#dc2626" },
    ],
  },
  {
    code: "b2b_wholesale",
    name: "B2B Showrooms & Wholesale",
    pipeline_type: "b2b_wholesale",
    stages: [
      { code: "lead", name: "Новий B2B-лід", stage_type: "open", win_probability: 15, sla_hours: 12, color_hex: "#64748b" },
      { code: "qualification", name: "Кваліфікація шоуруму", stage_type: "open", win_probability: 35, sla_hours: 24, color_hex: "#0ea5e9" },
      { code: "samples_sent", name: "Семпли / Лайншит", stage_type: "open", win_probability: 60, sla_hours: 72, color_hex: "#f59e0b" },
      { code: "contract", name: "Контракт", stage_type: "open", win_probability: 85, sla_hours: 48, color_hex: "#8b5cf6" },
      { code: "won", name: "Підписано", stage_type: "won", win_probability: 100, sla_hours: null, color_hex: "#16a34a" },
      { code: "lost", name: "Втрачено", stage_type: "lost", win_probability: 0, sla_hours: null, color_hex: "#dc2626" },
    ],
  },
  {
    code: "preorder_drop",
    name: "Pre-Order LOT 005",
    pipeline_type: "preorder",
    stages: [
      { code: "waitlist", name: "Лист очікування", stage_type: "open", win_probability: 25, sla_hours: 24, color_hex: "#64748b" },
      { code: "size_confirmed", name: "Розмір підтверджено", stage_type: "open", win_probability: 60, sla_hours: 24, color_hex: "#3b82f6" },
      { code: "deposit_paid", name: "Передоплата внесена", stage_type: "open", win_probability: 90, sla_hours: 48, color_hex: "#8b5cf6" },
      { code: "won", name: "Видано з дропу", stage_type: "won", win_probability: 100, sla_hours: null, color_hex: "#16a34a" },
      { code: "lost", name: "Скасовано бронь", stage_type: "lost", win_probability: 0, sla_hours: null, color_hex: "#dc2626" },
    ],
  },
];

const SEEDED_META_SCHEMA = {
  teams: [
    { code: "vip_concierge", name: "VIP Concierge & Styling", description: "Персональний супровід VIP-клієнтів, примірки й приватні дропи" },
    { code: "customer_support", name: "Customer Support", description: "Обробка тікетів, доставки, повернень і Back-in-Stock сповіщень" },
    { code: "b2b_showrooms", name: "B2B Showrooms & Wholesale", description: "Партнерства з шоурумами, концепт-сторами та стилістами" },
  ],
  roles: [
    { code: "admin", title: "CRM Адміністратор", perms: "Усі права · воронки · угоди · ескалація · PII" },
    { code: "sales_lead", title: "Керівник продажів", perms: "Воронки · угоди · ескалація · PII" },
    { code: "manager", title: "Менеджер клієнтів", perms: "Клієнти · B2B · угоди · задачі" },
    { code: "support", title: "Оператор підтримки", perms: "Тікети · Back-in-Stock · комунікації" },
    { code: "analyst", title: "CRM Аналітик", perms: "Read-only воронки, конверсія та LTV" },
  ],
  tags: [
    { slug: "vip-client", name: "VIP Client", category: "vip", color_hex: "#7c3aed" },
    { slug: "b2b-showroom", name: "B2B Showroom", category: "b2b", color_hex: "#0284c7" },
    { slug: "outerwear-fan", name: "Outerwear Fan", category: "interest", color_hex: "#0f766e" },
    { slug: "repeat-buyer", name: "Repeat Buyer", category: "segment", color_hex: "#16a34a" },
    { slug: "at-risk", name: "At Risk", category: "risk", color_hex: "#dc2626" },
  ],
  templates: [
    { template_key: "vip_welcome", channel: "email", name: "Вітання в клубі CORPUS TERRAE VIP" },
    { template_key: "back_in_stock", channel: "email", name: "Товар знову в наявності (Back-in-Stock)" },
    { template_key: "ticket_reply", channel: "in_app", name: "Відповідь оператора в тікеті підтримки" },
    { template_key: "deal_followup", channel: "email", name: "Супровід персональної угоди / примірки" },
  ],
};

function releasePendingBanner(endpointSpec, tablesSpec) {
  return el("div", { className: "phase-banner" }, [
    el("div", { className: "phase-banner__text" }, [
      el("strong", { text: "Реліз corpus-crm v0.3.0 · Схема БД готова в v0.2.0. " }),
      `Таблиці (${tablesSpec}) вже мігровано й засіяно в crm_db. Щойно бекенд відкриє ${endpointSpec}, екран автоматично перемкнеться на живі CRUD-дані.`,
    ]),
    el("span", { className: "pill pill--violet", text: "API · v0.3.0" }),
  ]);
}

/* 1. Воронки й Угоди (Канбан продажів CORPUS CRM) */
export async function renderDealsView(container, ctx) {
  const [pipesRes, dealsRes] = await Promise.all([
    tryOptionalGet("/api/v1/crm/pipelines"),
    tryOptionalGet("/api/v1/crm/deals"),
  ]);

  const isLive = pipesRes.live && dealsRes.live;
  const pipelines = isLive ? pipesRes.data.pipelines || [] : SEEDED_PIPELINES_SCHEMA;
  const deals = isLive ? dealsRes.data.deals || [] : [];

  let activePipe = pipelines.find((p) => p.code === crmState.activePipelineCode);
  if (!activePipe && pipelines.length) {
    activePipe = pipelines[0];
    crmState.activePipelineCode = activePipe.code;
  }

  const pipeSelect = el(
    "select",
    {
      className: "select",
      on: {
        change: () => {
          crmState.activePipelineCode = pipeSelect.value;
          ctx.reloadView();
        },
      },
    },
    pipelines.map((p) =>
      el("option", {
        text: p.name,
        attrs: { value: p.code, selected: activePipe && p.code === activePipe.code },
      }),
    ),
  );

  const createDealBtn = el("button", {
    className: "btn btn--primary btn--sm",
    text: "+ Нова угода",
    attrs: {
      type: "button",
      disabled: !isLive,
      title: isLive ? "Створити угоду" : "Буде доступно у релізі corpus-crm v0.3.0",
    },
  });

  const toolbar = el("div", { className: "toolbar" }, [
    pipeSelect,
    el("span", {
      className: "pill pill--info",
      text: activePipe ? `Тип: ${activePipe.pipeline_type} · ${(activePipe.stages || []).length} етапів` : "—",
    }),
    el("span", { className: "toolbar__spacer" }),
    createDealBtn,
  ]);

  const stages = activePipe?.stages || [];
  const pipeDeals = deals.filter((d) => !activePipe?.id || d.pipeline_id === activePipe.id);

  const board = el(
    "div",
    { className: "kanban-board" },
    stages.map((st) => {
      const stageDeals = pipeDeals.filter((d) => d.stage_id === st.id || d.stage_code === st.code);
      const stageSum = stageDeals.reduce((acc, d) => acc + Number(d.amount || 0), 0);

      return el("div", { className: "kanban-col" }, [
        el("div", { className: "kanban-col__head" }, [
          el("div", { className: "kanban-col__title" }, [
            el("span", { className: "badge-row" }, [
              el("span", {
                className: "kanban-dot",
                style: { backgroundColor: st.color_hex || "#64748b" },
              }),
              st.name,
            ]),
            el("span", { className: "pill tabular", text: String(stageDeals.length) }),
          ]),
          el("div", { className: "badge-row" }, [
            el("span", { className: "pill", text: `${st.win_probability}% win` }),
            st.sla_hours
              ? el("span", { className: "pill pill--warn", text: `SLA ${st.sla_hours}h` })
              : el("span", { className: "pill", text: st.stage_type }),
            isLive
              ? el("span", { className: "muted tabular", text: formatMoney(stageSum) })
              : null,
          ]),
        ]),
        el(
          "div",
          { className: "kanban-col__body" },
          stageDeals.length
            ? stageDeals.map((d) =>
                el("div", { className: "deal-card" }, [
                  el("strong", { text: d.title }),
                  el("div", { className: "muted", text: d.customer_name || "Клієнт" }),
                  el("div", { className: "badge-row" }, [
                    el("strong", { className: "tabular", text: formatMoney(d.amount) }),
                    priorityPill(d.priority),
                  ]),
                ]),
              )
            : [
                el("div", {
                  className: "empty-state",
                  text: isLive ? "Угод на етапі немає" : "Колонка готова під угоди",
                }),
              ],
        ),
      ]);
    }),
  );

  container.replaceChildren(
    isLive
      ? null
      : releasePendingBanner(
          "GET /api/v1/crm/pipelines та GET/POST/PATCH /api/v1/crm/deals",
          "crm_pipelines, crm_pipeline_stages, crm_deals, crm_deal_items, crm_deal_stage_history",
        ),
    toolbar,
    board,
  );
}

/* 2. B2B Компанії (Шоуруми, Концепт-стори, Стилісти) */
export async function renderCompaniesView(container) {
  const res = await tryOptionalGet("/api/v1/crm/companies");
  const isLive = res.live;
  const companies = isLive ? res.data.companies || [] : [];

  const toolbar = el("div", { className: "toolbar" }, [
    el("span", {
      className: "pill pill--info",
      text: "Типи: showroom · concept_store · corporate · media_stylist · partner",
    }),
    el("span", { className: "toolbar__spacer" }),
    el("button", {
      className: "btn btn--primary btn--sm",
      text: "+ Нова B2B компанія",
      attrs: {
        type: "button",
        disabled: !isLive,
        title: isLive ? "Додати компанію" : "Буде доступно у релізі corpus-crm v0.3.0",
      },
    }),
  ]);

  const body = companies.length
    ? el("div", { className: "table-wrap" }, [
        el("table", { className: "data-table" }, [
          el("thead", {}, [
            el("tr", {}, [
              el("th", { text: "Компанія" }),
              el("th", { text: "Тип" }),
              el("th", { text: "Місто / Контакт" }),
              el("th", { text: "Статус" }),
              el("th", { text: "LTV" }),
            ]),
          ]),
          el(
            "tbody",
            {},
            companies.map((comp) =>
              el("tr", {}, [
                el("td", {}, [el("strong", { text: comp.name })]),
                el("td", {}, [el("span", { className: "pill", text: comp.company_type })]),
                el("td", { text: `${comp.city || "—"} · ${comp.email || comp.phone || "—"}` }),
                el("td", {}, [el("span", { className: "pill pill--ok", text: comp.status })]),
                el("td", { className: "tabular", text: formatMoney(comp.lifetime_value) }),
              ]),
            ),
          ),
        ]),
      ])
    : el("div", {
        className: "empty-state",
        text: isLive
          ? "B2B-компаній поки немає."
          : "Таблиця crm_companies готова (унікальний tax_id, owner_operator_id, LTV). Тут відображатимуться шоуруми, концепт-стори та оптові партнери CORPUS TERRAE.",
      });

  container.replaceChildren(
    isLive ? null : releasePendingBanner("GET/POST/PATCH /api/v1/crm/companies", "crm_companies"),
    el("div", { className: "panel" }, [toolbar, body]),
  );
}

/* 3. Задачі та Ескалація SLA */
export async function renderTasksView(container) {
  const res = await tryOptionalGet("/api/v1/crm/tasks");
  const isLive = res.live;
  const tasks = isLive ? res.data.tasks || [] : [];

  const toolbar = el("div", { className: "toolbar" }, [
    el("span", {
      className: "pill pill--warn",
      text: "Авто-ескалація: due_at + reminder_at -> escalate_to_operator_id",
    }),
    el("span", { className: "toolbar__spacer" }),
    el("button", {
      className: "btn btn--primary btn--sm",
      text: "+ Нова задача",
      attrs: {
        type: "button",
        disabled: !isLive,
        title: isLive ? "Створити задачу" : "Буде доступно у релізі corpus-crm v0.3.0",
      },
    }),
  ]);

  const body = tasks.length
    ? el("div", { className: "table-wrap" }, [
        el("table", { className: "data-table" }, [
          el("thead", {}, [
            el("tr", {}, [
              el("th", { text: "Задача" }),
              el("th", { text: "Тип / Пріоритет" }),
              el("th", { text: "Виконавець" }),
              el("th", { text: "Дедлайн (due_at)" }),
              el("th", { text: "Статус" }),
            ]),
          ]),
          el(
            "tbody",
            {},
            tasks.map((task) =>
              el("tr", {}, [
                el("td", {}, [el("strong", { text: task.title })]),
                el("td", {}, [
                  el("div", { className: "badge-row" }, [
                    el("span", { className: "pill", text: task.task_type }),
                    priorityPill(task.priority),
                  ]),
                ]),
                el("td", { text: task.assignee_name || `#${task.assigned_operator_id}` }),
                el("td", { className: "tabular", text: formatDate(task.due_at) }),
                el("td", {}, [el("span", { className: "pill", text: task.status })]),
              ]),
            ),
          ),
        ]),
      ])
    : el("div", {
        className: "empty-state",
        text: isLive
          ? "Активних задач зараз немає."
          : "Таблиця crm_tasks + partial index idx_crm_tasks_overdue_escalation готові в crm_db. У v0.3.0 тут з'явиться черга дзвінків, примірок і прострочених ескалацій.",
      });

  container.replaceChildren(
    isLive ? null : releasePendingBanner("GET/POST/PATCH /api/v1/crm/tasks", "crm_tasks, crm_activities"),
    el("div", { className: "panel" }, [toolbar, body]),
  );
}

/* 4. Read-Only проєкція каталогу PIM у CRM */
export async function renderCatalogView(container) {
  const res = await tryOptionalGet("/api/v1/crm/catalog");
  const isLive = res.live;
  const products = isLive ? res.data.products || [] : [];

  const body = products.length
    ? el(
        "div",
        { className: "catalog-grid" },
        products.map((p) =>
          el("div", { className: "deal-card" }, [
            el("div", { className: "badge-row" }, [
              el("span", { className: "pill pill--info", text: p.collection_code || "CATALOG" }),
              el("span", { className: "pill", text: p.status }),
            ]),
            el("strong", { text: p.name }),
            el("div", { className: "muted", text: `${p.category_name} · ${p.brand}` }),
            el("div", {
              className: "muted tabular",
              text: `SKU варіантів: ${(p.variants || []).length}`,
            }),
          ]),
        ),
      )
    : el("div", {
        className: "empty-state",
        text: isLive
          ? "Read-Only проєкція каталогу ще не синхронізована."
          : "Таблиці crm_catalog_products і crm_catalog_variants готові (Read Model без редагування PIM у CRM). Після синхронізації у v0.3.0 оператори зможуть додавати SKU прямо в позиції угод crm_deal_items.",
      });

  container.replaceChildren(
    isLive
      ? null
      : releasePendingBanner("GET /api/v1/crm/catalog та POST /api/v1/sync/catalog", "crm_catalog_products, crm_catalog_variants"),
    el("div", { className: "panel" }, [body]),
  );
}

/* 5. Довідники CRM: Команди, Ролі (3NF), Теги (3NF) і Шаблони повідомлень */
export async function renderSettingsView(container, ctx) {
  const res = await tryOptionalGet("/api/v1/crm/meta");
  const isLive = res.live;
  const meta = isLive ? res.data : SEEDED_META_SCHEMA;

  const tabs = [
    ["teams", `Команди (${(meta.teams || []).length})`],
    ["roles", `Ролі 3NF (${(meta.roles || []).length})`],
    ["tags", `Теги 3NF (${(meta.tags || []).length})`],
    ["templates", `Шаблони (${(meta.templates || []).length})`],
  ];

  const tabBar = el(
    "div",
    { className: "subtabs" },
    tabs.map(([key, label]) =>
      el("button", {
        className: crmState.settingsTab === key ? "subtab is-active" : "subtab",
        text: label,
        attrs: { type: "button" },
        on: {
          click: () => {
            crmState.settingsTab = key;
            ctx.reloadView();
          },
        },
      }),
    ),
  );

  let content;
  if (crmState.settingsTab === "teams") {
    content = el("div", { className: "mini-list" }, (meta.teams || []).map((t) =>
      el("div", { className: "mini-row" }, [
        el("div", {}, [
          el("strong", { text: t.name }),
          el("div", { className: "muted", text: t.description }),
        ]),
        el("span", { className: "pill mono", text: t.code }),
      ]),
    ));
  } else if (crmState.settingsTab === "roles") {
    content = el("div", { className: "mini-list" }, (meta.roles || []).map((r) =>
      el("div", { className: "mini-row" }, [
        el("div", {}, [
          el("strong", { text: r.title }),
          el("div", { className: "muted", text: r.perms || r.description || "" }),
        ]),
        el("span", { className: "pill pill--info mono", text: r.code }),
      ]),
    ));
  } else if (crmState.settingsTab === "tags") {
    content = el("div", { className: "mini-list" }, (meta.tags || []).map((tg) =>
      el("div", { className: "mini-row" }, [
        el("div", { className: "badge-row" }, [
          el("span", {
            className: "kanban-dot",
            style: { backgroundColor: tg.color_hex || "#6b7280" },
          }),
          el("strong", { text: tg.name }),
          el("span", { className: "muted mono", text: `#${tg.slug}` }),
        ]),
        el("span", { className: "pill", text: tg.category }),
      ]),
    ));
  } else {
    content = el("div", { className: "mini-list" }, (meta.templates || []).map((tpl) =>
      el("div", { className: "mini-row" }, [
        el("div", {}, [
          el("strong", { text: tpl.name }),
          el("div", { className: "muted mono", text: tpl.template_key }),
        ]),
        el("span", { className: "pill pill--ok", text: tpl.channel }),
      ]),
    ));
  }

  container.replaceChildren(
    isLive
      ? null
      : releasePendingBanner("GET /api/v1/crm/meta та CRUD довідників", "crm_teams, crm_roles, crm_tags, crm_message_templates"),
    el("div", { className: "panel" }, [tabBar, content]),
  );
}
