/* Екран Дашборду (Command Center): живі KPI + пріоритетні черги */

import { crmApi } from "../api.js?v=20261215b";
import {
  bisStatusPill,
  el,
  formatDate,
  formatInlineCurrencyNodes,
  formatMoney,
  labelChannel,
  labelEventOrTemplate,
  priorityPill,
  setChildren,
  ticketStatusPill,
  tierPill,
} from "../dom.js?v=20261215b";
import { createIcon } from "../icons.js?v=20261215b";
import { crmState } from "../state.js?v=20261215b";

export async function renderDashboardView(container, ctx) {
  const [customersRes, ticketsRes, bisRes, commRes] = await Promise.all([
    crmApi.listCustomers(),
    crmApi.listTickets(),
    crmApi.listBackInStock(),
    crmApi.listCommunications(),
  ]);

  const ov = crmState.overview || {};
  const customers = customersRes.customers || [];
  crmState.cachedCustomers = customers;
  const tickets = ticketsRes.tickets || [];
  const subs = bisRes.subscriptions || [];
  const comms = commRes.communications || [];

  const vipShare = ov.total_customers
    ? Math.round((Number(ov.vip_customers || 0) / Number(ov.total_customers)) * 100)
    : 0;

  const kpis = [
    {
      label: "Замовлення (RO)",
      value: String(ov.orders_ro_count ?? 0),
      sub: "CQRS-проєкція store_db + POS",
      target: "orders",
    },
    {
      label: "Клієнти у CRM",
      value: String(ov.total_customers ?? customers.length),
      sub: `VIP: ${ov.vip_customers ?? 0} (${vipShare}%)`,
      target: "customers",
    },
    {
      label: "Сумарний LTV",
      value: formatMoney(ov.total_ltv),
      sub: `Поріг VIP: ${formatMoney(ov.vip_ltv_threshold)} або ${ov.vip_orders_threshold}+ зам.`,
      target: "customers",
      isMoney: true,
    },
    {
      label: "Воронка угод",
      value: formatMoney(ov.open_deals_amount),
      sub: `Відкритих угод: ${ov.open_deals ?? 0} · B2B: ${ov.companies_count ?? 0}`,
      target: "deals",
      isMoney: true,
    },
    {
      label: "Відкриті тікети",
      value: String(ov.open_tickets ?? 0),
      sub: `Усього звернень: ${ov.total_tickets ?? tickets.length}`,
      target: "tickets",
    },
    {
      label: "Задачі й SLA",
      value: String(ov.open_tasks ?? 0),
      sub: `Прострочено SLA: ${ov.overdue_tasks ?? 0} · Комунік.: ${ov.communications_sent ?? comms.length}`,
      target: "tasks",
    },
  ];

  const kpiStrip = el(
    "div",
    { className: "kpi-grid kpi-grid--dashboard" },
    kpis.map((item) =>
      el(
        "button",
        {
          className: "kpi-card",
          attrs: { type: "button" },
          on: { click: () => ctx.navigate(item.target) },
        },
        [
          el("span", { className: "kpi-card__label", text: item.label }),
          el("span", {
            className: item.isMoney
              ? "kpi-card__value money"
              : "kpi-card__value tabular",
            text: item.value,
          }),
          el("span", { className: "kpi-card__sub", text: item.sub }),
        ],
      ),
    ),
  );

  // Топ-5 клієнтів за LTV
  const topCustomers = customers.slice(0, 5);
  const topCustomersPanel = el("section", { className: "panel" }, [
    el("div", { className: "panel-head" }, [
      el("h3", { text: "Топ клієнтів за LTV" }),
      el(
        "button",
        {
          className: "btn btn--ghost btn--sm",
          attrs: { type: "button" },
          on: { click: () => ctx.navigate("customers") },
        },
        [el("span", { text: "Усі клієнти" }), createIcon("arrow-right", { size: 13 })],
      ),
    ]),
    topCustomers.length
      ? el(
          "div",
          { className: "mini-list" },
          topCustomers.map((c) =>
            el(
              "button",
              {
                className: "mini-row",
                attrs: { type: "button" },
                on: { click: () => ctx.openCustomer360(c.id) },
              },
              [
                el("div", { className: "mini-row__main" }, [
                  el("strong", { text: c.full_name }),
                  el("div", {
                    className: "muted mini-row__sub",
                    text: `${c.email} · ${c.paid_orders_count} оплач.`,
                  }),
                ]),
                el("div", { className: "badge-row badge-row--nowrap" }, [
                  tierPill(c.tier),
                  el("strong", {
                    className: "money",
                    text: formatMoney(c.lifetime_value),
                  }),
                ]),
              ],
            ),
          ),
        )
      : el("div", { className: "empty-state", text: "Клієнтів ще немає." }),
  ]);

  // Черга відкритих тікетів
  const openTickets = tickets
    .filter((t) => ["open", "in_progress", "waiting_customer"].includes(t.status))
    .slice(0, 5);
  const ticketsPanel = el("section", { className: "panel" }, [
    el("div", { className: "panel-head" }, [
      el("h3", { text: `Активні тікети (${openTickets.length})` }),
      el(
        "button",
        {
          className: "btn btn--ghost btn--sm",
          attrs: { type: "button" },
          on: { click: () => ctx.navigate("tickets") },
        },
        [el("span", { text: "Усі тікети" }), createIcon("arrow-right", { size: 13 })],
      ),
    ]),
    openTickets.length
      ? el(
          "div",
          { className: "mini-list" },
          openTickets.map((t) =>
            el(
              "button",
              {
                className: "mini-row",
                attrs: { type: "button" },
                on: {
                  click: () => {
                    crmState.selectedTicketId = t.id;
                    ctx.navigate("tickets");
                  },
                },
              },
              [
                el("div", { className: "mini-row__main" }, [
                  el("strong", { text: `#${t.id} · ${t.subject}` }),
                  el("div", {
                    className: "muted mini-row__sub",
                    text: `${t.customer_name} · ${formatDate(t.updated_at)}`,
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
      : el("div", {
          className: "empty-state",
          text: "Немає відкритих тікетів — черга підтримки чиста.",
        }),
  ]);

  // Активний попит Back-in-Stock
  const activeBis = subs.filter((s) => s.status === "active").slice(0, 5);
  const bisPanel = el("section", { className: "panel" }, [
    el("div", { className: "panel-head" }, [
      el("h3", { text: "Активний попит Back-in-Stock" }),
      el(
        "button",
        {
          className: "btn btn--ghost btn--sm",
          attrs: { type: "button" },
          on: { click: () => ctx.navigate("back_in_stock") },
        },
        [el("span", { text: "Усі підписки" }), createIcon("arrow-right", { size: 13 })],
      ),
    ]),
    activeBis.length
      ? el(
          "div",
          { className: "mini-list" },
          activeBis.map((s) =>
            el("div", { className: "mini-row" }, [
              el("div", { className: "mini-row__main" }, [
                el("strong", { text: `${s.product_name} (${s.size})` }),
                el("div", {
                  className: "muted mini-row__sub",
                  text: `${s.customer_name} · ${s.sku}`,
                }),
              ]),
              bisStatusPill(s.status),
            ]),
          ),
        )
      : el("div", {
          className: "empty-state",
          text: "Активних заявок очікування SKU зараз немає.",
        }),
  ]);

  // Останні комунікації
  const recentComms = comms.slice(0, 5);
  const commsPanel = el("section", { className: "panel" }, [
    el("div", { className: "panel-head" }, [
      el("h3", { text: "Останні комунікації" }),
      el(
        "button",
        {
          className: "btn btn--ghost btn--sm",
          attrs: { type: "button" },
          on: { click: () => ctx.navigate("communications") },
        },
        [el("span", { text: "Весь журнал" }), createIcon("arrow-right", { size: 13 })],
      ),
    ]),
    recentComms.length
      ? el(
          "div",
          { className: "mini-list" },
          recentComms.map((m) =>
            el("div", { className: "mini-row" }, [
              el("div", { className: "mini-row__main" }, [
                el("strong", {}, formatInlineCurrencyNodes(m.subject)),
                el("div", {
                  className: "muted mini-row__sub",
                  text: `${m.customer_name} · ${formatDate(m.created_at)}`,
                }),
              ]),
              el("div", { className: "badge-row" }, [
                el("span", { className: "pill", text: labelChannel(m.channel) }),
                el("span", {
                  className: "pill pill--info",
                  text: labelEventOrTemplate(m.template_key),
                }),
              ]),
            ]),
          ),
        )
      : el("div", {
          className: "empty-state",
          text: "Журнал комунікацій поки порожній.",
        }),
  ]);

  setChildren(
    container,
    kpiStrip,
    el("div", { className: "dashboard-grid" }, [
      topCustomersPanel,
      ticketsPanel,
      bisPanel,
      commsPanel,
    ]),
  );
}
