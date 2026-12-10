/* Екран Замовлення (Read-Only): CQRS-проєкція crm_orders із фільтрами й 360° переходом */

import { crmApi } from "../api.js";
import {
  el,
  formatDate,
  formatMoney,
  orderStatusPill,
  paymentStatusPill,
  tierPill,
} from "../dom.js";
import { createIcon } from "../icons.js";
import { crmState } from "../state.js";

function summarizeOrderItems(items) {
  if (!Array.isArray(items) || !items.length) return "—";
  const first = items[0];
  const label =
    first.product_name || first.name || first.sku || `Позиція #1`;
  const qty = Number(first.quantity || 1);
  if (items.length === 1) {
    return `${label}${qty > 1 ? ` × ${qty}` : ""}`;
  }
  return `${label} (+ ще ${items.length - 1})`;
}

export async function renderOrdersView(container, ctx) {
  const res = await crmApi.listOrders({
    q: crmState.orderQuery,
    status: crmState.orderStatus,
    channel: crmState.orderChannel,
    limit: crmState.orderLimit,
    offset: crmState.orderOffset,
  });
  const orders = res.orders || [];
  const total = Number(res.total || 0);

  const searchInput = el("input", {
    className: "input",
    attrs: {
      type: "search",
      placeholder: "Пошук за #ID, email, клієнтом або ТТН...",
      value: crmState.orderQuery,
    },
    on: {
      keydown: (e) => {
        if (e.key === "Enter") {
          crmState.orderQuery = searchInput.value;
          crmState.orderOffset = 0;
          ctx.reloadView();
        }
      },
    },
  });

  const statusSel = el(
    "select",
    {
      className: "select",
      on: {
        change: () => {
          crmState.orderStatus = statusSel.value;
          crmState.orderOffset = 0;
          ctx.reloadView();
        },
      },
    },
    [
      ["", "Усі статуси"],
      ["pending", "pending"],
      ["paid", "paid"],
      ["packing", "packing"],
      ["shipped", "shipped"],
      ["delivered", "delivered"],
      ["cancelled", "cancelled"],
      ["refunded", "refunded"],
      ["expired", "expired"],
    ].map(([val, label]) =>
      el("option", {
        text: label,
        attrs: { value: val, selected: crmState.orderStatus === val },
      }),
    ),
  );

  const channelSel = el(
    "select",
    {
      className: "select",
      on: {
        change: () => {
          crmState.orderChannel = channelSel.value;
          crmState.orderOffset = 0;
          ctx.reloadView();
        },
      },
    },
    [
      ["", "Усі канали"],
      ["web", "web"],
      ["pos", "pos"],
      ["phone", "phone"],
      ["storefront", "storefront"],
      ["showroom", "showroom"],
      ["b2b", "b2b"],
    ].map(([val, label]) =>
      el("option", {
        text: label,
        attrs: { value: val, selected: crmState.orderChannel === val },
      }),
    ),
  );

  const searchBtn = el("button", {
    className: "btn btn--primary btn--sm",
    text: "Знайти",
    attrs: { type: "button" },
    on: {
      click: () => {
        crmState.orderQuery = searchInput.value;
        crmState.orderOffset = 0;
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
        crmState.orderQuery = "";
        crmState.orderStatus = "";
        crmState.orderChannel = "";
        crmState.orderOffset = 0;
        ctx.reloadView();
      },
    },
  });

  const pageTotalSum = orders.reduce((acc, o) => acc + Number(o.total || 0), 0);
  const summaryPill = el("span", {
    className: "pill pill--info toolbar__spacer tabular",
    text: `Усього: ${total} · Сума сторінки: ${formatMoney(pageTotalSum)}`,
  });

  const toolbar = el("div", { className: "toolbar" }, [
    searchInput,
    statusSel,
    channelSel,
    searchBtn,
    resetBtn,
    summaryPill,
  ]);

  if (!orders.length) {
    container.replaceChildren(
      el("div", { className: "panel" }, [
        toolbar,
        el("div", { className: "empty-state" }, [
          createIcon("orders", { size: 22 }),
          el("span", {
            text: "Read-Only замовлень за цими фільтрами поки немає. Вони синхронізуються автоматично через Outbox Relay або POST /api/v1/sync/orders.",
          }),
        ]),
      ]),
    );
    return;
  }

  const tbody = el(
    "tbody",
    {},
    orders.map((ord) => {
      const custNode = ord.customer_id
        ? el("div", {}, [
            el("div", { className: "badge-row" }, [
              el("button", {
                className: "link-btn",
                text: ord.customer_name || ord.customer_email || `Клієнт #${ord.customer_id}`,
                attrs: { type: "button" },
                on: { click: () => ctx.openCustomer360(ord.customer_id) },
              }),
              ord.customer_tier === "vip" ? tierPill("vip") : null,
            ]),
            el("div", { className: "muted", text: ord.customer_email || "—" }),
          ])
        : el("div", {}, [
            el("span", { text: ord.customer_email || "Гість / Не прив'язано" }),
          ]);

      return el("tr", {}, [
        el("td", { className: "mono", text: `#${ord.external_order_id}` }),
        el("td", {}, [custNode]),
        el("td", {
          className: "muted",
          text: summarizeOrderItems(ord.items_summary),
        }),
        el("td", {}, [el("span", { className: "pill", text: ord.channel })]),
        el("td", {}, [
          el("div", { className: "badge-row" }, [
            orderStatusPill(ord.status),
            paymentStatusPill(ord.payment_status),
          ]),
        ]),
        el("td", {
          className: "mono muted",
          text: ord.tracking_number || "—",
        }),
        el("td", {
          className: "num-col",
          text: formatMoney(ord.total),
        }),
        el("td", {
          className: "muted tabular",
          text: formatDate(ord.ordered_at),
        }),
      ]);
    }),
  );

  const table = el("div", { className: "table-wrap" }, [
    el("table", { className: "data-table" }, [
      el("thead", {}, [
        el("tr", {}, [
          el("th", { text: "Замовлення" }),
          el("th", { text: "Клієнт (360°)" }),
          el("th", { text: "Позиції" }),
          el("th", { text: "Канал" }),
          el("th", { text: "Статус / Оплата" }),
          el("th", { text: "ТТН" }),
          el("th", { className: "num-col", text: "Сума" }),
          el("th", { text: "Дата" }),
        ]),
      ]),
      tbody,
    ]),
  ]);

  const hasPrev = crmState.orderOffset > 0;
  const hasNext = crmState.orderOffset + orders.length < total;
  const pagination =
    total > crmState.orderLimit
      ? el("div", { className: "pagination-bar" }, [
          el("span", {
            className: "tabular",
            text: `Показано ${crmState.orderOffset + 1}–${crmState.orderOffset + orders.length} із ${total}`,
          }),
          el("div", { className: "badge-row" }, [
            el("button", {
              className: "btn btn--outline btn--sm",
              text: "Назад",
              attrs: { type: "button", disabled: !hasPrev },
              on: {
                click: () => {
                  crmState.orderOffset = Math.max(
                    0,
                    crmState.orderOffset - crmState.orderLimit,
                  );
                  ctx.reloadView();
                },
              },
            }),
            el("button", {
              className: "btn btn--outline btn--sm",
              text: "Далі",
              attrs: { type: "button", disabled: !hasNext },
              on: {
                click: () => {
                  crmState.orderOffset += crmState.orderLimit;
                  ctx.reloadView();
                },
              },
            }),
          ]),
        ])
      : null;

  container.replaceChildren(
    el("div", { className: "panel" }, [toolbar, table, pagination]),
  );
}
