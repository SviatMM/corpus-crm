/* Живі комерційні розділи CORPUS CRM v0.3.0: Воронки, Угоди, B2B, Задачі, PIM RO, Довідники */

import { crmApi } from "../api.js";
import { el, formatDate, formatMoney, priorityPill, showToast } from "../dom.js";
import { createIcon } from "../icons.js";
import { crmState } from "../state.js";

/* --- 1. ВОРОНКИ Й УГОДИ (КАНБАН + ПОЗИЦІЇ SKU + АУДИТ ЕТАПІВ) --- */

export async function renderDealsView(container, ctx) {
  const [pipesRes, dealsRes] = await Promise.all([
    crmApi.listPipelines(),
    crmApi.listDeals(),
  ]);
  const pipelines = pipesRes.pipelines || [];
  const deals = dealsRes.deals || [];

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
          crmState.selectedDealId = null;
          ctx.reloadView();
        },
      },
    },
    pipelines.map((p) =>
      el("option", {
        text: `${p.name} (${p.open_deals_count})`,
        attrs: { value: p.code, selected: activePipe && p.code === activePipe.code },
      }),
    ),
  );

  const formWrap = el("div", { className: "panel hidden" });
  const detailWrap = el("div", { className: "panel hidden" });

  const createDealBtn = el("button", {
    className: "btn btn--primary btn--sm",
    text: "+ Нова угода",
    attrs: { type: "button" },
    on: {
      click: async () => {
        if (!formWrap.classList.contains("hidden")) {
          formWrap.classList.add("hidden");
          return;
        }
        await mountCreateDealForm(formWrap, activePipe, ctx);
        formWrap.classList.remove("hidden");
      },
    },
  });

  const pipeDeals = deals.filter((d) => !activePipe?.id || d.pipeline_id === activePipe.id);
  const openSum = pipeDeals
    .filter((d) => d.status === "open")
    .reduce((acc, d) => acc + Number(d.amount || 0), 0);

  const toolbar = el("div", { className: "toolbar" }, [
    pipeSelect,
    el("span", {
      className: "pill pill--info tabular",
      text: activePipe
        ? `${activePipe.pipeline_type} · ${(activePipe.stages || []).length} етапів · Відкрито: ${formatMoney(openSum)}`
        : "—",
    }),
    el("span", { className: "toolbar__spacer" }),
    createDealBtn,
  ]);

  const stages = activePipe?.stages || [];

  const board = el(
    "div",
    { className: "kanban-board" },
    stages.map((st) => {
      const stageDeals = pipeDeals.filter((d) => d.stage_id === st.id);
      const stageSum = stageDeals.reduce((acc, d) => acc + Number(d.amount || 0), 0);

      return el("div", { className: "kanban-col" }, [
        el("div", { className: "kanban-col__head" }, [
          el("div", { className: "kanban-col__title" }, [
            el("span", { className: "badge-row" }, [
              el("span", {
                className: "kanban-dot",
                style: { backgroundColor: st.color_hex || "var(--muted)" },
              }),
              st.name,
            ]),
            el("span", { className: "pill tabular", text: String(stageDeals.length) }),
          ]),
          el("div", { className: "kanban-col__sum tabular", text: formatMoney(stageSum) }),
          el("div", { className: "badge-row" }, [
            el("span", { className: "pill", text: `${st.win_probability}% win` }),
            st.sla_hours
              ? el("span", { className: "pill pill--warn", text: `SLA ${st.sla_hours}h` })
              : el("span", { className: "pill", text: st.stage_type }),
          ]),
        ]),
        el(
          "div",
          { className: "kanban-col__body" },
          stageDeals.length
            ? stageDeals.map((d) => buildDealCard(d, stages, detailWrap, ctx))
            : [
                el("div", { className: "empty-state" }, [
                  createIcon("deals", { size: 18 }),
                  el("span", { text: "Угод на етапі немає" }),
                ]),
              ],
        ),
      ]);
    }),
  );

  container.replaceChildren(toolbar, formWrap, detailWrap, board);

  if (crmState.selectedDealId) {
    await mountDealDetailPanel(detailWrap, crmState.selectedDealId, ctx);
  }
}

function buildDealCard(deal, stages, detailWrap, ctx) {
  const stageMover = el(
    "select",
    {
      className: "select",
      attrs: { "aria-label": "Перенести етап угоди" },
      on: {
        change: async () => {
          const targetId = Number(stageMover.value);
          if (targetId === deal.stage_id) return;
          stageMover.disabled = true;
          try {
            const res = await crmApi.moveDealStage(deal.id, targetId);
            const auto = (res.auto_actions_executed || []).join(", ");
            showToast(
              auto
                ? `Етап угоди оновлено (авто-дії: ${auto})`
                : `Угоду «${deal.title}» перенесено на новий етап`,
            );
            await ctx.reloadView();
          } catch (err) {
            showToast(err.message);
            stageMover.disabled = false;
          }
        },
      },
    },
    stages.map((s) =>
      el("option", {
        text: `→ ${s.name}`,
        attrs: { value: String(s.id), selected: s.id === deal.stage_id },
      }),
    ),
  );

  const detailBtn = el("button", {
    className: "btn btn--outline btn--sm",
    text: `Деталі / SKU (${deal.items_count || 0})`,
    attrs: { type: "button" },
    on: {
      click: async () => {
        crmState.selectedDealId = deal.id;
        await mountDealDetailPanel(detailWrap, deal.id, ctx);
      },
    },
  });

  return el("div", { className: "deal-card" }, [
    el("div", { className: "deal-card__title", text: deal.title }),
    el("div", { className: "muted" }, [
      el("button", {
        className: "link-btn",
        text: deal.customer_name,
        attrs: { type: "button" },
        on: { click: () => ctx.openCustomer360(deal.customer_id) },
      }),
      deal.company_name ? ` · ${deal.company_name}` : "",
    ]),
    el("div", { className: "deal-card__amount-row" }, [
      el("strong", { className: "deal-card__amount tabular", text: formatMoney(deal.amount) }),
      el("div", { className: "badge-row" }, [
        deal.external_order_id
          ? el("span", { className: "pill pill--vip mono", text: `#${deal.external_order_id}` })
          : null,
        el("span", { className: "pill tabular", text: `${deal.items_count || 0} SKU` }),
        priorityPill(deal.priority),
      ]),
    ]),
    el("div", { className: "form-stack" }, [stageMover, detailBtn]),
  ]);
}

async function mountCreateDealForm(formWrap, activePipe, ctx) {
  const [custRes, compRes] = await Promise.all([
    crmApi.listCustomers(),
    crmApi.listCompanies(),
  ]);
  const customers = custRes.customers || [];
  const companies = compRes.companies || [];

  const titleInput = el("input", {
    className: "input",
    attrs: { type: "text", placeholder: "Назва угоди (напр. Капсула LOT 004 · Примірка)" },
  });
  const custSelect = el(
    "select",
    { className: "select" },
    customers.map((c) =>
      el("option", { text: `${c.full_name} (${c.email})`, attrs: { value: String(c.id) } }),
    ),
  );
  const compSelect = el(
    "select",
    { className: "select" },
    [
      el("option", { text: "Без B2B-компанії (B2C)", attrs: { value: "" } }),
      ...companies.map((c) =>
        el("option", { text: `${c.name} (${c.city || c.company_type})`, attrs: { value: String(c.id) } }),
      ),
    ],
  );
  const amountInput = el("input", {
    className: "input",
    attrs: { type: "number", min: "0", step: "0.01", value: "0", placeholder: "Сума UAH" },
  });
  const prioSelect = el(
    "select",
    { className: "select" },
    ["low", "normal", "high", "urgent"].map((p) =>
      el("option", { text: `Пріоритет: ${p}`, attrs: { value: p, selected: p === "normal" } }),
    ),
  );

  const submitBtn = el("button", {
    className: "btn btn--primary btn--sm",
    text: "Створити угоду",
    attrs: { type: "button" },
    on: {
      click: async () => {
        const title = titleInput.value.trim();
        if (title.length < 2 || !custSelect.value || !activePipe) {
          showToast("Вкажіть назву угоди та клієнта");
          return;
        }
        submitBtn.disabled = true;
        try {
          const payload = {
            pipeline_id: activePipe.id,
            customer_id: Number(custSelect.value),
            company_id: compSelect.value ? Number(compSelect.value) : null,
            title,
            amount: String(Number(amountInput.value || 0).toFixed(2)),
            priority: prioSelect.value,
          };
          const res = await crmApi.createDeal(payload);
          const auto = (res.auto_actions_executed || []).join(", ");
          showToast(
            auto ? `Угоду створено (авто-дії: ${auto})` : "Нову угоду створено",
          );
          await ctx.reloadView();
        } catch (err) {
          showToast(err.message);
          submitBtn.disabled = false;
        }
      },
    },
  });

  const cancelBtn = el("button", {
    className: "btn btn--ghost btn--sm",
    text: "Скасувати",
    attrs: { type: "button" },
    on: { click: () => formWrap.classList.add("hidden") },
  });

  formWrap.replaceChildren(
    el("div", { className: "form-stack" }, [
      el("h3", {
        className: "section-heading",
        text: `Нова угода у воронці «${activePipe ? activePipe.name : "CRM"}»`,
      }),
      el("div", { className: "toolbar" }, [titleInput, custSelect, compSelect, amountInput, prioSelect]),
      el("div", { className: "badge-row" }, [submitBtn, cancelBtn]),
    ]),
  );
}

async function mountDealDetailPanel(detailWrap, dealId, ctx) {
  detailWrap.classList.remove("hidden");
  detailWrap.replaceChildren(el("p", { className: "muted", text: "Завантаження картки угоди..." }));

  try {
    const [detail, catRes] = await Promise.all([
      crmApi.getDeal(dealId),
      crmApi.listCatalog(),
    ]);
    const deal = detail.deal;
    const items = detail.items || [];
    const history = detail.history || [];
    const variants = (catRes.products || []).flatMap((p) =>
      (p.variants || []).map((v) => ({
        ...v,
        label: `${v.sku} · ${p.name} (${v.size}, ${v.color}) · ${formatMoney(v.unit_price)}`,
      })),
    );

    const varSelect = el(
      "select",
      { className: "select" },
      variants.length
        ? variants.map((v) => el("option", { text: v.label, attrs: { value: String(v.id) } }))
        : [el("option", { text: "RO-каталог порожній (синхронізуйте PIM)", attrs: { value: "" } })],
    );
    const qtyInput = el("input", {
      className: "input",
      attrs: { type: "number", min: "1", max: "500", value: "1", style: "max-width:84px" },
    });
    const discInput = el("input", {
      className: "input",
      attrs: { type: "number", min: "0", max: "100", step: "0.5", value: "0", style: "max-width:96px", title: "Знижка %" },
    });
    const addItemBtn = el("button", {
      className: "btn btn--primary btn--sm",
      text: "+ Додати SKU",
      attrs: { type: "button", disabled: !variants.length },
      on: {
        click: async () => {
          if (!varSelect.value) return;
          addItemBtn.disabled = true;
          try {
            await crmApi.addDealItem(deal.id, {
              crm_variant_id: Number(varSelect.value),
              quantity: Math.max(1, Number(qtyInput.value || 1)),
              discount_percent: String(Number(discInput.value || 0).toFixed(2)),
            });
            showToast("SKU додано в угоду, суму перераховано");
            await ctx.reloadView();
          } catch (err) {
            showToast(err.message);
            addItemBtn.disabled = false;
          }
        },
      },
    });

    const closeBtn = el(
      "button",
      {
        className: "btn btn--ghost btn--sm",
        attrs: { type: "button" },
        on: {
          click: () => {
            crmState.selectedDealId = null;
            detailWrap.classList.add("hidden");
          },
        },
      },
      ["Закрити", createIcon("close", { size: 13 })],
    );

    detailWrap.replaceChildren(
      el("div", { className: "form-stack" }, [
        el("div", { className: "panel-head" }, [
          el("div", {}, [
            el("strong", { text: `Угода #${deal.id} · ${deal.title}` }),
            el("div", {
              className: "muted",
              text: `${deal.customer_name} · Етап: ${deal.stage_name} · Сума: ${formatMoney(deal.amount)}`,
            }),
          ]),
          closeBtn,
        ]),
        el("div", { className: "toolbar" }, [varSelect, qtyInput, discInput, addItemBtn]),
        items.length
          ? el(
              "div",
              { className: "mini-list" },
              items.map((it) =>
                el("div", { className: "mini-row" }, [
                  el("div", {}, [
                    el("strong", { text: `${it.product_name} × ${it.quantity}` }),
                    el("div", {
                      className: "muted mono",
                      text: `${it.sku_snapshot} · ${formatMoney(it.unit_price)} · знижка ${it.discount_percent}%`,
                    }),
                  ]),
                  el("div", { className: "badge-row" }, [
                    el("strong", { className: "tabular", text: formatMoney(it.line_total) }),
                    el(
                      "button",
                      {
                        className: "btn btn--ghost btn--sm",
                        attrs: { type: "button", title: "Видалити позицію", "aria-label": "Видалити позицію" },
                        on: {
                          click: async () => {
                            await crmApi.deleteDealItem(deal.id, it.id);
                            showToast("Позицію видалено");
                            await ctx.reloadView();
                          },
                        },
                      },
                      [createIcon("close", { size: 13 })],
                    ),
                  ]),
                ]),
              ),
            )
          : el("div", { className: "muted", text: "Товарних позицій у цій угоді поки немає." }),
        el("h4", { className: "section-heading", text: `Історія переходів (${history.length})` }),
        el(
          "div",
          { className: "mini-list" },
          history.slice(0, 6).map((h) =>
            el("div", { className: "mini-row" }, [
              el("span", {
                text: `${h.from_stage_name || "Старт"} → ${h.to_stage_name}${h.note ? ` (${h.note})` : ""}`,
              }),
              el("span", { className: "muted tabular", text: `${h.operator_name} · ${formatDate(h.changed_at)}` }),
            ]),
          ),
        ),
      ]),
    );
  } catch (err) {
    detailWrap.replaceChildren(
      el("div", { className: "alert-error", text: err.message || "Помилка завантаження угоди" }),
    );
  }
}

/* --- 2. B2B КОМПАНІЇ (ШОУРУМИ, КОНЦЕПТ-СТОРИ, СТИЛІСТИ) --- */

export async function renderCompaniesView(container, ctx) {
  const res = await crmApi.listCompanies({ q: crmState.companyQuery });
  const companies = res.companies || [];

  const searchInput = el("input", {
    className: "input",
    attrs: {
      type: "search",
      placeholder: "Пошук компанії за назвою, містом або ЄДРПОУ...",
      value: crmState.companyQuery,
    },
    on: {
      keydown: (e) => {
        if (e.key === "Enter") {
          crmState.companyQuery = searchInput.value;
          ctx.reloadView();
        }
      },
    },
  });

  const formWrap = el("div", { className: "panel hidden" });
  const nameIn = el("input", { className: "input", attrs: { placeholder: "Назва шоуруму / компанії *" } });
  const typeSel = el(
    "select",
    { className: "select" },
    ["showroom", "concept_store", "corporate", "media_stylist", "partner"].map((t) =>
      el("option", { text: t, attrs: { value: t } }),
    ),
  );
  const cityIn = el("input", { className: "input", attrs: { placeholder: "Місто (напр. Київ)" } });
  const taxIn = el("input", { className: "input", attrs: { placeholder: "ЄДРПОУ / ІПН (опційно)" } });
  const emailIn = el("input", { className: "input", attrs: { type: "email", placeholder: "Email" } });
  const phoneIn = el("input", { className: "input", attrs: { placeholder: "Телефон" } });

  const saveCompBtn = el("button", {
    className: "btn btn--primary btn--sm",
    text: "Зберегти компанію",
    attrs: { type: "button" },
    on: {
      click: async () => {
        if (nameIn.value.trim().length < 2) {
          showToast("Введіть назву компанії (мін. 2 символи)");
          return;
        }
        saveCompBtn.disabled = true;
        try {
          await crmApi.createCompany({
            name: nameIn.value.trim(),
            company_type: typeSel.value,
            city: cityIn.value.trim(),
            tax_id: taxIn.value.trim() || null,
            email: emailIn.value.trim() || null,
            phone: phoneIn.value.trim() || null,
          });
          showToast("B2B-компанію створено");
          await ctx.reloadView();
        } catch (err) {
          showToast(err.message);
          saveCompBtn.disabled = false;
        }
      },
    },
  });

  formWrap.replaceChildren(
    el("div", { className: "form-stack" }, [
      el("h3", { className: "section-heading", text: "Нова B2B-компанія" }),
      el("div", { className: "toolbar" }, [nameIn, typeSel, cityIn, taxIn, emailIn, phoneIn]),
      el("div", { className: "badge-row" }, [
        saveCompBtn,
        el("button", {
          className: "btn btn--ghost btn--sm",
          text: "Скасувати",
          attrs: { type: "button" },
          on: { click: () => formWrap.classList.add("hidden") },
        }),
      ]),
    ]),
  );

  const toolbar = el("div", { className: "toolbar" }, [
    searchInput,
    el("button", {
      className: "btn btn--outline btn--sm",
      text: "Знайти",
      attrs: { type: "button" },
      on: {
        click: () => {
          crmState.companyQuery = searchInput.value;
          ctx.reloadView();
        },
      },
    }),
    el("span", { className: "toolbar__spacer" }),
    el("button", {
      className: "btn btn--primary btn--sm",
      text: "+ Нова B2B компанія",
      attrs: { type: "button" },
      on: { click: () => formWrap.classList.toggle("hidden") },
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
              el("th", { text: "Контакти / Угоди" }),
              el("th", { text: "Статус" }),
              el("th", { text: "LTV" }),
            ]),
          ]),
          el(
            "tbody",
            {},
            companies.map((comp) => {
              const stSel = el(
                "select",
                {
                  className: "select",
                  on: {
                    change: async () => {
                      try {
                        await crmApi.updateCompany(comp.id, { status: stSel.value });
                        showToast(`Статус «${comp.name}» оновлено`);
                      } catch (err) {
                        showToast(err.message);
                        await ctx.reloadView();
                      }
                    },
                  },
                },
                ["prospect", "active", "paused", "inactive"].map((s) =>
                  el("option", { text: s, attrs: { value: s, selected: comp.status === s } }),
                ),
              );

              return el("tr", {}, [
                el("td", {}, [
                  el("strong", { text: comp.name }),
                  comp.tax_id
                    ? el("div", { className: "muted mono", text: `ID: ${comp.tax_id}` })
                    : null,
                ]),
                el("td", {}, [el("span", { className: "pill", text: comp.company_type })]),
                el("td", { text: `${comp.city || "—"} · ${comp.email || comp.phone || "—"}` }),
                el("td", {
                  className: "tabular",
                  text: `${comp.contacts_count} конт. / ${comp.open_deals_count} угод`,
                }),
                el("td", {}, [stSel]),
                el("td", { className: "tabular", text: formatMoney(comp.lifetime_value) }),
              ]);
            }),
          ),
        ]),
      ])
    : el("div", {
        className: "empty-state",
        text: "B2B-компаній поки немає. Натисніть «+ Нова B2B компанія», щоб додати шоурум або концепт-стор.",
      });

  container.replaceChildren(formWrap, el("div", { className: "panel" }, [toolbar, body]));
}

/* --- 3. ЗАДАЧІ ТА ЕСКАЛАЦІЯ SLA --- */

export async function renderTasksView(container, ctx) {
  const onlyOverdue = crmState.taskFilter === "overdue_only";
  const statusFilter = onlyOverdue ? "" : crmState.taskFilter;
  const res = await crmApi.listTasks({ status: statusFilter, onlyOverdue });
  const tasks = res.tasks || [];

  const filterSel = el(
    "select",
    {
      className: "select",
      on: {
        change: () => {
          crmState.taskFilter = filterSel.value;
          ctx.reloadView();
        },
      },
    },
    [
      ["", "Усі задачі"],
      ["todo", "До виконання (todo)"],
      ["in_progress", "У роботі"],
      ["overdue_only", "Лише прострочені (SLA)"],
      ["done", "Виконані"],
    ].map(([val, label]) =>
      el("option", { text: label, attrs: { value: val, selected: crmState.taskFilter === val } }),
    ),
  );

  const escalateBtn = el(
    "button",
    {
      className: "btn btn--outline btn--sm",
      attrs: { type: "button" },
      on: {
        click: async () => {
          escalateBtn.disabled = true;
          try {
            const out = await crmApi.escalateOverdueTasks();
            showToast(`Ескаловано прострочених задач: ${out.escalated_count}`);
            await ctx.reloadView();
          } catch (err) {
            showToast(err.message);
            escalateBtn.disabled = false;
          }
        },
      },
    },
    [createIcon("bolt", { size: 14 }), "Ескалувати прострочені"],
  );

  const formWrap = el("div", { className: "panel hidden" });
  const titleIn = el("input", { className: "input", attrs: { placeholder: "Назва задачі *" } });
  const typeSel = el(
    "select",
    { className: "select" },
    ["follow_up", "call", "email", "fitting", "b2b_proposal", "escalation", "other"].map((t) =>
      el("option", { text: t, attrs: { value: t } }),
    ),
  );
  const prioSel = el(
    "select",
    { className: "select" },
    ["low", "normal", "high", "urgent"].map((p) =>
      el("option", { text: p, attrs: { value: p, selected: p === "normal" } }),
    ),
  );
  const defaultDue = new Date(Date.now() + 24 * 3600 * 1000).toISOString().slice(0, 16);
  const dueIn = el("input", {
    className: "input",
    attrs: { type: "datetime-local", value: defaultDue },
  });

  const saveTaskBtn = el("button", {
    className: "btn btn--primary btn--sm",
    text: "Створити задачу",
    attrs: { type: "button" },
    on: {
      click: async () => {
        if (titleIn.value.trim().length < 2 || !dueIn.value) {
          showToast("Вкажіть назву задачі та дедлайн");
          return;
        }
        saveTaskBtn.disabled = true;
        try {
          await crmApi.createTask({
            title: titleIn.value.trim(),
            task_type: typeSel.value,
            priority: prioSel.value,
            due_at: new Date(dueIn.value).toISOString(),
          });
          showToast("Задачу створено");
          await ctx.reloadView();
        } catch (err) {
          showToast(err.message);
          saveTaskBtn.disabled = false;
        }
      },
    },
  });

  formWrap.replaceChildren(
    el("div", { className: "form-stack" }, [
      el("h3", { className: "section-heading", text: "Нова задача оператора" }),
      el("div", { className: "toolbar" }, [titleIn, typeSel, prioSel, dueIn]),
      el("div", { className: "badge-row" }, [
        saveTaskBtn,
        el("button", {
          className: "btn btn--ghost btn--sm",
          text: "Скасувати",
          attrs: { type: "button" },
          on: { click: () => formWrap.classList.add("hidden") },
        }),
      ]),
    ]),
  );

  const toolbar = el("div", { className: "toolbar" }, [
    filterSel,
    escalateBtn,
    el("span", { className: "toolbar__spacer" }),
    el("button", {
      className: "btn btn--primary btn--sm",
      text: "+ Нова задача",
      attrs: { type: "button" },
      on: { click: () => formWrap.classList.toggle("hidden") },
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
              el("th", { text: "Дія" }),
            ]),
          ]),
          el(
            "tbody",
            {},
            tasks.map((task) =>
              el("tr", {}, [
                el("td", {}, [
                  el("strong", { text: task.title }),
                  task.customer_name || task.deal_title
                    ? el("div", {
                        className: "muted",
                        text: [task.customer_name, task.deal_title].filter(Boolean).join(" · "),
                      })
                    : null,
                ]),
                el("td", {}, [
                  el("div", { className: "badge-row" }, [
                    el("span", { className: "pill", text: task.task_type }),
                    priorityPill(task.priority),
                  ]),
                ]),
                el("td", { text: task.assignee_name || `#${task.assigned_operator_id}` }),
                el("td", { className: "tabular" }, [
                  el("span", { text: formatDate(task.due_at) }),
                  task.is_overdue
                    ? el("span", { className: "pill pill--danger", text: "OVERDUE" })
                    : null,
                ]),
                el("td", {}, [
                  el("span", {
                    className:
                      task.status === "done"
                        ? "pill pill--ok"
                        : task.status === "overdue"
                          ? "pill pill--danger"
                          : "pill",
                    text: task.status,
                  }),
                ]),
                el("td", {}, [
                  task.status !== "done"
                    ? el(
                        "button",
                        {
                          className: "btn btn--outline btn--sm",
                          attrs: { type: "button" },
                          on: {
                            click: async () => {
                              await crmApi.updateTask(task.id, { status: "done" });
                              showToast("Задачу виконано");
                              await ctx.reloadView();
                            },
                          },
                        },
                        [createIcon("check", { size: 13 }), "Виконати"],
                      )
                    : el("span", { className: "muted tabular", text: formatDate(task.completed_at) }),
                ]),
              ]),
            ),
          ),
        ]),
      ])
    : el("div", {
        className: "empty-state",
        text: "Задач за цим фільтром немає. Вони створюються вручну або автоматично при переходах угод по етапах.",
      });

  container.replaceChildren(formWrap, el("div", { className: "panel" }, [toolbar, body]));
}

/* --- 4. READ-ONLY ПРОЄКЦІЯ КАТАЛОГУ PIM У CRM --- */

export async function renderCatalogView(container, ctx) {
  const res = await crmApi.listCatalog({ q: crmState.catalogQuery });
  const products = res.products || [];

  const searchInput = el("input", {
    className: "input",
    attrs: {
      type: "search",
      placeholder: "Пошук по назві, категорії або SKU...",
      value: crmState.catalogQuery,
    },
    on: {
      keydown: (e) => {
        if (e.key === "Enter") {
          crmState.catalogQuery = searchInput.value;
          ctx.reloadView();
        }
      },
    },
  });

  const totalVariants = products.reduce((acc, p) => acc + (p.variants || []).length, 0);
  const toolbar = el("div", { className: "toolbar" }, [
    searchInput,
    el("button", {
      className: "btn btn--outline btn--sm",
      text: "Знайти",
      attrs: { type: "button" },
      on: {
        click: () => {
          crmState.catalogQuery = searchInput.value;
          ctx.reloadView();
        },
      },
    }),
    el("span", {
      className: "pill pill--info toolbar__spacer tabular",
      text: `Read-Only знімок PIM: ${products.length} моделей · ${totalVariants} SKU`,
    }),
  ]);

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
            el(
              "div",
              { className: "mini-list" },
              (p.variants || []).slice(0, 6).map((v) =>
                el("div", { className: "mini-row" }, [
                  el("span", { className: "mono", text: `${v.sku} (${v.size})` }),
                  el("span", {
                    className: "tabular muted",
                    text: `${formatMoney(v.unit_price)} · ${v.total_available_qty} шт`,
                  }),
                ]),
              ),
            ),
          ]),
        ),
      )
    : el("div", {
        className: "empty-state",
        text: "Read-Only проєкція каталогу порожня. Виконайте синхронізацію POST /api/v1/sync/catalog із corpus-store.",
      });

  container.replaceChildren(el("div", { className: "panel" }, [toolbar, body]));
}

/* --- 5. ДОВІДНИКИ CRM: КОМАНДИ, РОЛІ 3NF, ТЕГИ 3NF І ШАБЛОНИ --- */

export async function renderSettingsView(container, ctx) {
  const meta = await crmApi.getMeta();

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
    content = el(
      "div",
      { className: "mini-list" },
      (meta.teams || []).map((t) =>
        el("div", { className: "mini-row" }, [
          el("div", {}, [
            el("strong", { text: t.name }),
            el("div", { className: "muted", text: t.description }),
          ]),
          el("div", { className: "badge-row" }, [
            el("span", { className: "pill tabular", text: `${t.operators_count || 0} оп.` }),
            el("span", { className: "pill mono", text: t.code }),
          ]),
        ]),
      ),
    );
  } else if (crmState.settingsTab === "roles") {
    content = el(
      "div",
      { className: "mini-list" },
      (meta.roles || []).map((r) =>
        el("div", { className: "mini-row" }, [
          el("div", {}, [
            el("strong", { text: r.title }),
            el("div", { className: "muted", text: `${r.description} · ${r.perms}` }),
          ]),
          el("span", { className: "pill pill--info mono", text: r.code }),
        ]),
      ),
    );
  } else if (crmState.settingsTab === "tags") {
    const slugIn = el("input", { className: "input", attrs: { placeholder: "slug (напр. spring-vip)" } });
    const nameIn = el("input", { className: "input", attrs: { placeholder: "Назва тегу" } });
    const catSel = el(
      "select",
      { className: "select" },
      ["segment", "interest", "risk", "b2b", "vip", "campaign"].map((c) =>
        el("option", { text: c, attrs: { value: c } }),
      ),
    );
    const addTagBtn = el("button", {
      className: "btn btn--primary btn--sm",
      text: "+ Тег 3NF",
      attrs: { type: "button" },
      on: {
        click: async () => {
          if (!slugIn.value.trim() || !nameIn.value.trim()) {
            showToast("Вкажіть slug і назву тегу");
            return;
          }
          addTagBtn.disabled = true;
          try {
            await crmApi.createTag({
              slug: slugIn.value.trim().toLowerCase(),
              name: nameIn.value.trim(),
              category: catSel.value,
            });
            showToast("Новий 3NF-тег створено");
            await ctx.reloadView();
          } catch (err) {
            showToast(err.message);
            addTagBtn.disabled = false;
          }
        },
      },
    });

    content = el("div", { className: "form-stack" }, [
      el("div", { className: "toolbar" }, [slugIn, nameIn, catSel, addTagBtn]),
      el(
        "div",
        { className: "mini-list" },
        (meta.tags || []).map((tg) =>
          el("div", { className: "mini-row" }, [
            el("div", { className: "badge-row" }, [
              el("span", {
                className: "kanban-dot",
                style: { backgroundColor: tg.color_hex || "var(--muted)" },
              }),
              el("strong", { text: tg.name }),
              el("span", { className: "muted mono", text: `#${tg.slug}` }),
            ]),
            el("div", { className: "badge-row" }, [
              el("span", { className: "pill tabular", text: `${tg.usage_count || 0} клієнтів` }),
              el("span", { className: "pill", text: tg.category }),
            ]),
          ]),
        ),
      ),
    ]);
  } else {
    content = el(
      "div",
      { className: "mini-list" },
      (meta.templates || []).map((tpl) =>
        el("div", { className: "mini-row" }, [
          el("div", {}, [
            el("strong", { text: tpl.name }),
            el("div", { className: "muted mono", text: `${tpl.template_key} · ${tpl.subject_template}` }),
          ]),
          el("span", { className: "pill pill--ok", text: tpl.channel }),
        ]),
      ),
    );
  }

  container.replaceChildren(el("div", { className: "panel" }, [tabBar, content]));
}
