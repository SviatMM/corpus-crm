/* Екран Клієнти 360° + 4-клітинковий KPI Strip та 4-вкладковий Slide-Over 360° Drawer */

import { crmApi } from "../api.js";
import {
  el,
  formatDate,
  formatMoney,
  initials,
  orderStatusPill,
  paymentStatusPill,
  priorityPill,
  segmentPill,
  showToast,
  ticketStatusPill,
  tierPill,
} from "../dom.js";
import { createIcon } from "../icons.js";
import { crmState } from "../state.js";

function sortCustomers(list, sortKey) {
  const copy = [...list];
  if (sortKey === "aov_desc") {
    copy.sort((a, b) => Number(b.avg_order_value) - Number(a.avg_order_value));
  } else if (sortKey === "orders_desc") {
    copy.sort((a, b) => Number(b.paid_orders_count) - Number(a.paid_orders_count));
  } else if (sortKey === "name_asc") {
    copy.sort((a, b) => String(a.full_name).localeCompare(String(b.full_name), "uk"));
  } else {
    copy.sort((a, b) => Number(b.lifetime_value) - Number(a.lifetime_value));
  }
  return copy;
}

export async function renderCustomersView(container, ctx) {
  const res = await crmApi.listCustomers({
    q: crmState.customerQuery,
    tier: crmState.customerTier,
    segment: crmState.customerSegment,
  });
  const rawCustomers = res.customers || [];
  if (!crmState.customerQuery && !crmState.customerTier && !crmState.customerSegment) {
    crmState.cachedCustomers = rawCustomers;
  }
  const customers = sortCustomers(rawCustomers, crmState.customerSort);

  const searchInput = el("input", {
    className: "input",
    attrs: {
      type: "search",
      placeholder: "Пошук за ім'ям, email або телефоном...",
      value: crmState.customerQuery,
    },
    on: {
      keydown: (e) => {
        if (e.key === "Enter") {
          crmState.customerQuery = searchInput.value;
          ctx.reloadView();
        }
      },
    },
  });

  const tierSelect = el(
    "select",
    {
      className: "select",
      on: {
        change: () => {
          crmState.customerTier = tierSelect.value;
          ctx.reloadView();
        },
      },
    },
    [
      ["", "Усі рівні (VIP + Std)"],
      ["vip", "Лише VIP"],
      ["standard", "Standard"],
    ].map(([val, label]) =>
      el("option", {
        text: label,
        attrs: { value: val, selected: crmState.customerTier === val },
      }),
    ),
  );

  const segSelect = el(
    "select",
    {
      className: "select",
      on: {
        change: () => {
          crmState.customerSegment = segSelect.value;
          ctx.reloadView();
        },
      },
    },
    [
      ["", "Усі сегменти"],
      ["vip", "vip"],
      ["active", "active"],
      ["new", "new"],
      ["at_risk", "at_risk"],
    ].map(([val, label]) =>
      el("option", {
        text: label,
        attrs: { value: val, selected: crmState.customerSegment === val },
      }),
    ),
  );

  const sortSelect = el(
    "select",
    {
      className: "select",
      on: {
        change: () => {
          crmState.customerSort = sortSelect.value;
          ctx.reloadView();
        },
      },
    },
    [
      ["ltv_desc", "Сорт: LTV ↓"],
      ["aov_desc", "Сорт: Середній чек ↓"],
      ["orders_desc", "Сорт: Замовлення ↓"],
      ["name_asc", "Сорт: Ім'я А–Я"],
    ].map(([val, label]) =>
      el("option", {
        text: label,
        attrs: { value: val, selected: crmState.customerSort === val },
      }),
    ),
  );

  const searchBtn = el("button", {
    className: "btn btn--primary btn--sm",
    text: "Знайти",
    attrs: { type: "button" },
    on: {
      click: () => {
        crmState.customerQuery = searchInput.value;
        ctx.reloadView();
      },
    },
  });

  const resetBtn = el("button", {
    className: "btn btn--ghost btn--sm",
    text: "Скинути",
    attrs: { type: "button" },
    on: {
      click: () => {
        crmState.customerQuery = "";
        crmState.customerTier = "";
        crmState.customerSegment = "";
        crmState.customerSort = "ltv_desc";
        ctx.reloadView();
      },
    },
  });

  const totalSliceLtv = customers.reduce((acc, c) => acc + Number(c.lifetime_value || 0), 0);
  const summaryPill = el("span", {
    className: "pill pill--info toolbar__spacer tabular",
    text: `Знайдено: ${customers.length} · LTV вибірки: ${formatMoney(totalSliceLtv)}`,
  });

  const toolbar = el("div", { className: "toolbar" }, [
    searchInput,
    tierSelect,
    segSelect,
    sortSelect,
    searchBtn,
    resetBtn,
    summaryPill,
  ]);

  if (!customers.length) {
    container.replaceChildren(
      el("div", { className: "panel" }, [
        toolbar,
        el("div", { className: "empty-state" }, [
          createIcon("customers", { size: 22 }),
          el("span", {
            text: "За цими фільтрами клієнтів не знайдено. Спробуйте очистити пошук або запустіть Backfill у магазині.",
          }),
        ]),
      ]),
    );
    return;
  }

  const tbody = el(
    "tbody",
    {},
    customers.map((c) => {
      const tags = Array.isArray(c.tags) ? c.tags : [];
      return el("tr", {}, [
        el("td", {}, [
          el("div", { className: "customer-cell" }, [
            el("div", {
              className: c.tier === "vip" ? "avatar-sm avatar-sm--vip" : "avatar-sm",
              text: initials(c.full_name || c.email),
            }),
            el("div", {}, [
              el("button", {
                className: "link-btn",
                text: c.full_name,
                attrs: { type: "button" },
                on: { click: () => ctx.openCustomer360(c.id) },
              }),
              el("div", {
                className: "muted",
                text: `${c.email}${c.phone ? ` · ${c.phone}` : ""}`,
              }),
            ]),
          ]),
        ]),
        el("td", {}, [
          el("div", { className: "badge-row" }, [tierPill(c.tier), segmentPill(c.segment)]),
        ]),
        el("td", {}, [
          tags.length
            ? el(
                "div",
                { className: "badge-row" },
                tags.slice(0, 3).map((t) => el("span", { className: "pill", text: t })),
              )
            : el("span", { className: "muted", text: "—" }),
        ]),
        el("td", {
          className: "num-col",
          text: `${c.paid_orders_count} / ${c.orders_count}`,
        }),
        el("td", {
          className: "num-col",
          text: formatMoney(c.lifetime_value),
        }),
        el("td", {
          className: "num-col",
          text: formatMoney(c.avg_order_value),
        }),
        el("td", {
          className: "muted tabular",
          text: formatDate(c.last_order_at),
        }),
        el("td", {}, [
          el("button", {
            className: "btn btn--outline btn--sm",
            text: "Картка 360°",
            attrs: { type: "button" },
            on: { click: () => ctx.openCustomer360(c.id) },
          }),
        ]),
      ]);
    }),
  );

  const table = el("div", { className: "table-wrap" }, [
    el("table", { className: "data-table" }, [
      el("thead", {}, [
        el("tr", {}, [
          el("th", { text: "Клієнт" }),
          el("th", { text: "Рівень / Сегмент" }),
          el("th", { text: "Теги" }),
          el("th", { className: "num-col", text: "Оплачені / Усього" }),
          el("th", { className: "num-col", text: "LTV" }),
          el("th", { className: "num-col", text: "AOV" }),
          el("th", { text: "Останнє зам." }),
          el("th", { text: "Дія" }),
        ]),
      ]),
      tbody,
    ]),
  ]);

  container.replaceChildren(el("div", { className: "panel" }, [toolbar, table]));
}

export async function openCustomer360Drawer(customerId, ctx) {
  crmState.activeCustomerId = customerId;
  const drawer = document.getElementById("customer-drawer");
  const title = document.getElementById("drawer-title");
  const body = document.getElementById("drawer-body");
  if (!drawer || !title || !body) return;

  drawer.classList.remove("hidden");
  title.textContent = "Завантаження 360°...";
  body.replaceChildren(el("p", { className: "muted", text: "Отримуємо повний профіль клієнта..." }));

  try {
    const data = await crmApi.getCustomer360(customerId);
    const c = data.customer;
    const orders = data.orders || [];
    const deals = data.deals || [];
    const activities = data.activities || [];
    const notes = data.notes || [];
    const tickets = data.tickets || [];
    const subs = data.subscriptions || [];
    const comms = data.communications || [];

    const extLabel = c.external_user_id ? `Store UID #${c.external_user_id}` : "B2B Lead";
    title.textContent = `${c.full_name} · ${extLabel}`;

    const summaryCard = buildDrawerHeaderCard(c, ctx);
    const kpiStrip = buildDrawerKpiStrip(c);

    const validTabs = new Set(["orders", "timeline", "deals_tickets", "communications"]);
    if (!validTabs.has(crmState.drawerTab)) {
      crmState.drawerTab = "orders";
    }

    const renderBody = () => {
      const tabs = [
        ["orders", `Замовлення (${orders.length})`],
        ["timeline", `Таймлайн і Нотатки (${activities.length + notes.length})`],
        ["deals_tickets", `Тікети й Угоди (${tickets.length + deals.length})`],
        ["communications", `Комунікації (${comms.length + subs.length})`],
      ];

      const subtabBar = el(
        "div",
        { className: "subtabs" },
        tabs.map(([key, label]) =>
          el("button", {
            className: crmState.drawerTab === key ? "subtab is-active" : "subtab",
            text: label,
            attrs: { type: "button" },
            on: {
              click: () => {
                crmState.drawerTab = key;
                renderBody();
              },
            },
          }),
        ),
      );

      let tabNode;
      if (crmState.drawerTab === "orders") {
        tabNode = buildOrdersTab(orders, c, ctx);
      } else if (crmState.drawerTab === "timeline") {
        tabNode = buildTimelineAndNotesTab(c, activities, notes, ctx);
      } else if (crmState.drawerTab === "deals_tickets") {
        tabNode = buildDealsAndTicketsTab(c, deals, tickets, ctx);
      } else {
        tabNode = buildCommunicationsTab(comms, subs);
      }

      body.replaceChildren(summaryCard, kpiStrip, subtabBar, tabNode);
    };

    renderBody();
  } catch (err) {
    body.replaceChildren(
      el("div", { className: "alert-error", text: err.message || "Не вдалося завантажити картку" }),
    );
  }
}

function buildDrawerHeaderCard(c, ctx) {
  const vipControl =
    c.tier !== "vip"
      ? el("button", {
          className: "btn btn--primary btn--sm",
          text: "Підвищити до VIP",
          attrs: { type: "button" },
          on: {
            click: async () => {
              vipControl.disabled = true;
              try {
                const res = await crmApi.updateCustomer(c.id, { tier: "vip", segment: "vip" });
                showToast(
                  res.vip_webhook_delivered
                    ? "VIP присвоєно та синхронізовано зі store_db"
                    : "VIP присвоєно у CRM (поставлено в Outbox для Store)",
                );
                await ctx.reloadView();
                await openCustomer360Drawer(c.id, ctx);
              } catch (err) {
                showToast(err.message);
                vipControl.disabled = false;
              }
            },
          },
        })
      : el("span", {
          className: "pill pill--vip",
          text: `VIP${c.vip_promoted_at ? ` · ${formatDate(c.vip_promoted_at)}` : ""}`,
        });

  return el("div", { className: "drawer-summary" }, [
    el("div", { className: "badge-row" }, [
      el("div", { style: { flex: "1", minWidth: "0" } }, [
        el("strong", { text: c.email }),
        el("div", {
          className: "muted",
          text: [c.phone || "Телефон не вказано", c.city, c.company_name]
            .filter(Boolean)
            .join(" · "),
        }),
      ]),
      vipControl,
    ]),
    el("div", { className: "badge-row" }, [
      tierPill(c.tier),
      segmentPill(c.segment),
      el("span", { className: "pill", text: c.lifecycle_stage || "customer" }),
      ...(c.tags || []).slice(0, 4).map((t) => el("span", { className: "pill", text: t })),
    ]),
  ]);
}

function buildDrawerKpiStrip(c) {
  const lastDate = c.last_order_at
    ? new Date(c.last_order_at).toLocaleDateString("uk-UA", {
        day: "2-digit",
        month: "2-digit",
        year: "numeric",
      })
    : "—";

  const cells = [
    { label: "LTV", value: formatMoney(c.lifetime_value) },
    { label: "Оплачених", value: `${c.paid_orders_count} / ${c.orders_count}` },
    { label: "Середній чек", value: formatMoney(c.avg_order_value) },
    { label: "Останнє зам.", value: lastDate },
  ];

  return el(
    "div",
    { className: "drawer-kpi-strip" },
    cells.map((cell) =>
      el("div", { className: "drawer-kpi-cell" }, [
        el("span", { className: "drawer-kpi-cell__label", text: cell.label }),
        el("span", {
          className: "drawer-kpi-cell__value tabular",
          text: cell.value,
          attrs: { title: cell.value },
        }),
      ]),
    ),
  );
}

function buildOrdersTab(orders, c, ctx) {
  const profileEditor = buildCompactProfileEditor(c, ctx);

  if (!orders.length) {
    return el("div", { className: "form-stack" }, [
      el("div", { className: "empty-state" }, [
        createIcon("orders", { size: 20 }),
        el("span", {
          text: "У Read-Only проєкції crm_orders для цього клієнта ще немає замовлень.",
        }),
      ]),
      profileEditor,
    ]);
  }

  return el("div", { className: "form-stack" }, [
    el(
      "div",
      { className: "mini-list" },
      orders.map((ord) => {
        const itemsText =
          Array.isArray(ord.items_summary) && ord.items_summary.length
            ? `${ord.items_summary.length} поз.`
            : null;
        return el("div", { className: "mini-row" }, [
          el("div", {}, [
            el("div", { className: "badge-row" }, [
              el("strong", { className: "mono", text: `#${ord.external_order_id}` }),
              orderStatusPill(ord.status),
              paymentStatusPill(ord.payment_status),
              el("span", { className: "pill", text: ord.channel }),
            ]),
            el("div", {
              className: "muted tabular",
              text: [
                formatDate(ord.ordered_at),
                ord.tracking_number ? `ТТН ${ord.tracking_number}` : null,
                itemsText,
              ]
                .filter(Boolean)
                .join(" · "),
            }),
          ]),
          el("strong", { className: "tabular", text: formatMoney(ord.total) }),
        ]);
      }),
    ),
    profileEditor,
  ]);
}

function buildCompactProfileEditor(c, ctx) {
  const segSelect = el(
    "select",
    { className: "select" },
    ["new", "active", "vip", "at_risk"].map((seg) =>
      el("option", { text: seg, attrs: { value: seg, selected: c.segment === seg } }),
    ),
  );

  const saveSegBtn = el("button", {
    className: "btn btn--outline btn--sm",
    text: "Сегмент",
    attrs: { type: "button" },
    on: {
      click: async () => {
        saveSegBtn.disabled = true;
        try {
          await crmApi.updateCustomer(c.id, { segment: segSelect.value });
          showToast(`Сегмент клієнта оновлено на ${segSelect.value}`);
          await ctx.reloadView();
          await openCustomer360Drawer(c.id, ctx);
        } catch (err) {
          showToast(err.message);
          saveSegBtn.disabled = false;
        }
      },
    },
  });

  const tagsInput = el("input", {
    className: "input",
    attrs: {
      type: "text",
      placeholder: "vip-client, outerwear-fan, repeat-buyer",
      value: (c.tags || []).join(", "),
    },
  });

  const saveTagsBtn = el("button", {
    className: "btn btn--outline btn--sm",
    text: "Теги",
    attrs: { type: "button" },
    on: {
      click: async () => {
        const tags = tagsInput.value
          .split(",")
          .map((t) => t.trim())
          .filter(Boolean);
        saveTagsBtn.disabled = true;
        try {
          await crmApi.updateCustomer(c.id, { tags });
          showToast("Теги клієнта збережено");
          await ctx.reloadView();
          await openCustomer360Drawer(c.id, ctx);
        } catch (err) {
          showToast(err.message);
          saveTagsBtn.disabled = false;
        }
      },
    },
  });

  return el("div", { className: "panel form-stack" }, [
    el("h3", { className: "section-heading", text: "Сегментація і 3NF теги" }),
    el("div", { className: "reply-bar" }, [segSelect, saveSegBtn]),
    el("div", { className: "reply-bar" }, [tagsInput, saveTagsBtn]),
  ]);
}

function buildTimelineAndNotesTab(c, activities, notes, ctx) {
  const noteInput = el("textarea", {
    className: "textarea",
    attrs: { rows: "2", placeholder: "Додайте внутрішню нотатку оператора про клієнта..." },
  });
  const pinCheckbox = el("input", { attrs: { type: "checkbox" } });
  const addNoteBtn = el("button", {
    className: "btn btn--primary btn--sm",
    text: "Зберегти нотатку",
    attrs: { type: "button" },
    on: {
      click: async () => {
        const text = noteInput.value.trim();
        if (!text) return;
        addNoteBtn.disabled = true;
        try {
          await crmApi.addCustomerNote(c.id, text, pinCheckbox.checked);
          showToast("Нотатку додано в картку 360°");
          await openCustomer360Drawer(c.id, ctx);
        } catch (err) {
          showToast(err.message);
          addNoteBtn.disabled = false;
        }
      },
    },
  });

  const actType = el(
    "select",
    { className: "select" },
    ["call", "fitting", "meeting", "email"].map((t) =>
      el("option", { text: t, attrs: { value: t } }),
    ),
  );
  const actSubject = el("input", {
    className: "input",
    attrs: { placeholder: "Записати активність (напр. Примірка в ST-KYIV)..." },
  });
  const addActBtn = el("button", {
    className: "btn btn--outline btn--sm",
    text: "+ Активність",
    attrs: { type: "button" },
    on: {
      click: async () => {
        if (actSubject.value.trim().length < 2) return;
        addActBtn.disabled = true;
        try {
          await crmApi.addCustomerActivity(c.id, {
            activity_type: actType.value,
            direction: "outbound",
            subject: actSubject.value.trim(),
          });
          showToast("Активність додано у 360° Timeline");
          await openCustomer360Drawer(c.id, ctx);
        } catch (err) {
          showToast(err.message);
          addActBtn.disabled = false;
        }
      },
    },
  });

  return el("div", { className: "form-stack" }, [
    el("div", { className: "panel form-stack" }, [
      el("h3", { className: "section-heading", text: "Нова нотатка оператора" }),
      noteInput,
      el("div", { className: "badge-row" }, [
        el("label", { className: "checkbox-row" }, [pinCheckbox, "Закріпити зверху (Pin)"]),
        el("span", { className: "toolbar__spacer" }),
        addNoteBtn,
      ]),
    ]),
    notes.length
      ? el("div", { className: "form-stack" }, [
          el("h3", { className: "section-heading", text: `Нотатки (${notes.length})` }),
          ...notes.map((n) =>
            el("div", { className: "msg-bubble msg-bubble--operator" }, [
              el("div", { className: "msg-bubble__meta" }, [
                el("span", { className: "msg-bubble__author" }, [
                  n.is_pinned ? createIcon("star", { size: 12 }) : null,
                  n.is_pinned ? "PINNED · " : "",
                  n.author_name,
                ]),
                el("span", { className: "tabular", text: formatDate(n.created_at) }),
              ]),
              el("div", { text: n.body }),
            ]),
          ),
        ])
      : null,
    el("div", { className: "panel form-stack" }, [
      el("h3", { className: "section-heading", text: "Додати подію в Timeline" }),
      el("div", { className: "reply-bar" }, [actType, actSubject, addActBtn]),
    ]),
    activities.length
      ? el("div", { className: "form-stack" }, [
          el("h3", { className: "section-heading", text: `Хронологія (${activities.length})` }),
          ...activities.slice(0, 15).map((a) =>
            el("div", { className: "msg-bubble msg-bubble--system" }, [
              el("div", { className: "msg-bubble__meta" }, [
                el("span", { text: `${a.activity_type} · ${a.operator_name}` }),
                el("span", { className: "tabular", text: formatDate(a.occurred_at) }),
              ]),
              el("strong", { text: a.subject }),
              a.details ? el("div", { className: "muted", text: a.details }) : null,
            ]),
          ),
        ])
      : el("div", { className: "empty-state", text: "Подій у таймлайні цього клієнта ще немає." }),
  ]);
}

function buildDealsAndTicketsTab(_c, deals, tickets, ctx) {
  return el("div", { className: "form-stack" }, [
    el("div", { className: "form-stack" }, [
      el("h3", { className: "section-heading", text: `Угоди клієнта (${deals.length})` }),
      deals.length
        ? el(
            "div",
            { className: "mini-list" },
            deals.map((d) =>
              el(
                "button",
                {
                  className: "mini-row",
                  attrs: { type: "button" },
                  on: {
                    click: () => {
                      crmState.selectedDealId = d.id;
                      ctx.closeCustomer360();
                      ctx.navigate("deals");
                    },
                  },
                },
                [
                  el("div", {}, [
                    el("strong", { text: d.title }),
                    el("div", { className: "muted", text: `${d.pipeline_name} · ${d.stage_name}` }),
                  ]),
                  el("div", { className: "badge-row" }, [
                    priorityPill(d.priority),
                    el("strong", { className: "tabular", text: formatMoney(d.amount) }),
                  ]),
                ],
              ),
            ),
          )
        : el("div", { className: "empty-state", text: "Комерційних угод для цього клієнта ще немає." }),
    ]),
    el("div", { className: "form-stack" }, [
      el("h3", { className: "section-heading", text: `Тікети підтримки (${tickets.length})` }),
      tickets.length
        ? el(
            "div",
            { className: "mini-list" },
            tickets.map((t) =>
              el(
                "button",
                {
                  className: "mini-row",
                  attrs: { type: "button" },
                  on: {
                    click: () => {
                      crmState.selectedTicketId = t.id;
                      ctx.closeCustomer360();
                      ctx.navigate("tickets");
                    },
                  },
                },
                [
                  el("div", {}, [
                    el("strong", { text: `#${t.id} · ${t.subject}` }),
                    el("div", {
                      className: "muted",
                      text: `${t.category}${t.external_order_id ? ` · Зам. #${t.external_order_id}` : ""} · ${formatDate(t.updated_at)}`,
                    }),
                  ]),
                  el("div", { className: "badge-row" }, [
                    priorityPill(t.priority),
                    ticketStatusPill(t.status),
                  ]),
                ],
              ),
            ),
          )
        : el("div", { className: "empty-state", text: "У клієнта ще немає тікетів підтримки." }),
    ]),
  ]);
}

function buildCommunicationsTab(comms, subs) {
  return el("div", { className: "form-stack" }, [
    el("div", { className: "form-stack" }, [
      el("h3", { className: "section-heading", text: `Історія комунікацій (${comms.length})` }),
      comms.length
        ? el(
            "div",
            { className: "form-stack" },
            comms.slice(0, 20).map((m) =>
              el("div", { className: "msg-bubble msg-bubble--system" }, [
                el("div", { className: "msg-bubble__meta" }, [
                  el("span", { text: `${m.channel} · ${m.template_key}` }),
                  el("span", { className: "tabular", text: formatDate(m.created_at) }),
                ]),
                el("strong", { text: m.subject }),
                el("div", { className: "muted", text: m.body }),
              ]),
            ),
          )
        : el("div", { className: "empty-state", text: "Комунікацій ще не надсилалось." }),
    ]),
    el("div", { className: "form-stack" }, [
      el("h3", { className: "section-heading", text: `Підписки Back-in-Stock (${subs.length})` }),
      subs.length
        ? el(
            "div",
            { className: "mini-list" },
            subs.map((s) =>
              el("div", { className: "mini-row" }, [
                el("div", {}, [
                  el("strong", { text: `${s.product_name} (${s.size}, ${s.color})` }),
                  el("div", { className: "muted mono", text: s.sku }),
                ]),
                el("span", {
                  className:
                    s.status === "notified"
                      ? "pill pill--ok"
                      : s.status === "active"
                        ? "pill pill--warn"
                        : "pill",
                  text: s.status,
                }),
              ]),
            ),
          )
        : el("div", { className: "empty-state", text: "Підписок Back-in-Stock немає." }),
    ]),
  ]);
}
