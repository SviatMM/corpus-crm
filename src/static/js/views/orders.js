/* Екран Замовлення (Read-Only): CQRS-проєкція crm_orders із фільтрами й 360° переходом */

import { crmApi } from "../api.js?v=20261215b";
import {
  el,
  formatDate,
  formatMoney,
  labelChannel,
  labelOrderStatus,
  openCrmModal,
  orderAndPaymentPills,
  setChildren,
  tierPill,
} from "../dom.js?v=20261215b";
import { createIcon } from "../icons.js?v=20261215b";
import { crmState } from "../state.js?v=20261215b";

function renderOrderItemsSummary(items) {
  if (!Array.isArray(items) || !items.length) {
    return el("span", { className: "muted", text: "—" });
  }
  const first = items[0];
  const label = first.product_name || first.name || first.sku || "Позиція #1";
  const qty = Number(first.quantity || 1);
  return el("span", { className: "muted" }, [
    el("span", { text: label }),
    qty > 1 || items.length === 1
      ? el("span", {
          className: "nowrap tabular",
          text: qty > 1 ? `\u00a0×\u00a0${qty}` : "",
        })
      : null,
    items.length > 1
      ? el("span", { className: "nowrap", text: ` (+ ще ${items.length - 1})` })
      : null,
  ]);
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
      placeholder: "Пошук: #ID, клієнт, ТТН...",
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
      attrs: { "aria-label": "Фільтр статусу замовлень" },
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
      ...["pending", "paid", "packing", "shipped", "delivered", "cancelled", "refunded", "expired"].map(
        (st) => [st, labelOrderStatus(st)],
      ),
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
      attrs: { "aria-label": "Фільтр каналу замовлень" },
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
      ...["web", "pos", "phone", "storefront", "showroom", "b2b"].map((ch) => [
        ch,
        labelChannel(ch),
      ]),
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
    el("div", { className: "toolbar__actions" }, [searchBtn, resetBtn]),
    summaryPill,
  ]);

  if (!orders.length) {
    setChildren(
      container,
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
        ? el("div", { className: "customer-cell__meta" }, [
            el("div", { className: "badge-row" }, [
              el("button", {
                className: "link-btn",
                text: ord.customer_name || ord.customer_email || `Клієнт #${ord.customer_id}`,
                attrs: { type: "button" },
                on: { click: () => ctx.openCustomer360(ord.customer_id) },
              }),
              ord.customer_tier === "vip" ? tierPill("vip") : null,
            ]),
            el("div", {
              className: "muted customer-cell__sub",
              text: ord.customer_email || "—",
              attrs: { title: ord.customer_email || "" },
            }),
          ])
        : el("div", {}, [
            el("span", { text: ord.customer_email || "Гість / Не прив'язано" }),
          ]);

      return el(
        "tr",
        {
          className: "data-table__row--clickable",
          attrs: {
            tabindex: "0",
            "aria-label": `Відкрити деталі замовлення #${ord.external_order_id}`,
          },
          on: {
            click: (e) => {
              if (e.target.closest("button, a, input, select, textarea, label")) return;
              ctx.openOrderDetail(ord.external_order_id);
            },
            keydown: (e) => {
              if ((e.key === "Enter" || e.key === " ") && e.target === e.currentTarget) {
                e.preventDefault();
                ctx.openOrderDetail(ord.external_order_id);
              }
            },
          },
        },
        [
          el("td", { className: "mono nowrap" }, [
            el("button", {
              className: "link-btn mono",
              text: `#${ord.external_order_id}`,
              attrs: { type: "button" },
              on: { click: () => ctx.openOrderDetail(ord.external_order_id) },
            }),
          ]),
          el("td", {}, [custNode]),
          el("td", {}, [renderOrderItemsSummary(ord.items_summary)]),
          el("td", {}, [el("span", { className: "pill", text: labelChannel(ord.channel) })]),
          el("td", {}, [
            el("div", { className: "badge-row" }, orderAndPaymentPills(ord.status, ord.payment_status)),
          ]),
          el("td", {
            className: "mono muted nowrap",
            text: ord.tracking_number || "—",
          }),
          el("td", {
            className: "num-col money",
            text: formatMoney(ord.total),
          }),
          el("td", {
            className: "muted tabular nowrap",
            text: formatDate(ord.ordered_at),
          }),
        ],
      );
    }),
  );

  const table = el("div", { className: "table-wrap" }, [
    el("table", { className: "data-table data-table--compact" }, [
      el("thead", {}, [
        el("tr", {}, [
          el("th", { text: "Зам." }),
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

  setChildren(
    container,
    el("div", { className: "panel" }, [toolbar, table, pagination]),
  );
}

export async function openOrderDetailModal(storeOrderId, ctx) {
  const modal = openCrmModal({
    eyebrow: "ЗАМОВЛЕННЯ · READ-ONLY CQRS",
    title: `Замовлення #${storeOrderId}`,
    size: "lg",
    body: el("p", { className: "muted", text: "Завантаження деталей замовлення..." }),
    footer: [
      el("span", { className: "toolbar__spacer" }),
      el("button", {
        className: "btn btn--outline btn--sm",
        text: "Закрити",
        attrs: { type: "button" },
        on: { click: () => modal.close() },
      }),
    ],
  });

  try {
    const res = await crmApi.getOrder(storeOrderId);
    const ord = res.order;
    const items = Array.isArray(ord.items_summary) ? ord.items_summary : [];

    modal.setTitle(`Замовлення #${ord.external_order_id}`);
    modal.setBadges([
      ...orderAndPaymentPills(ord.status, ord.payment_status),
      el("span", { className: "pill", text: labelChannel(ord.channel) }),
      ord.customer_tier === "vip" ? tierPill("vip") : null,
    ]);

    const customerContactLine = [ord.customer_email, ord.customer_phone, ord.customer_city]
      .filter(Boolean)
      .join(" · ");

    const metaGrid = el("div", { className: "order-modal__meta-grid" }, [
      el("div", { className: "order-modal__meta-cell" }, [
        el("span", { className: "order-modal__meta-label", text: "Дата оформлення" }),
        el("span", {
          className: "order-modal__meta-value tabular",
          text: formatDate(ord.ordered_at),
        }),
      ]),
      el("div", { className: "order-modal__meta-cell" }, [
        el("span", { className: "order-modal__meta-label", text: "ТТН / Відправлення" }),
        el("span", {
          className: "order-modal__meta-value mono",
          text: ord.tracking_number || "Не присвоєно",
        }),
      ]),
      el("div", { className: "order-modal__meta-cell" }, [
        el("span", { className: "order-modal__meta-label", text: "Логістика / Локація" }),
        el("span", {
          className: "order-modal__meta-value",
          text: ord.fulfillment_label || labelChannel(ord.channel),
        }),
      ]),
      el("div", { className: "order-modal__meta-cell" }, [
        el("span", { className: "order-modal__meta-label", text: "Клієнт" }),
        el("span", {
          className: "order-modal__meta-value",
          text: ord.customer_name || ord.customer_email || "Гість / Не прив'язано",
        }),
        customerContactLine
          ? el("span", {
              className: "order-modal__meta-sub muted",
              text: customerContactLine,
              attrs: { title: customerContactLine },
            })
          : null,
      ]),
    ]);

    let computedUnits = 0;
    const itemsSection = items.length
      ? el("div", { className: "table-wrap" }, [
          el("table", { className: "data-table data-table--compact" }, [
            el("thead", {}, [
              el("tr", {}, [
                el("th", { text: "Товар" }),
                el("th", { text: "SKU / Розмір" }),
                el("th", { className: "num-col", text: "К-сть" }),
                el("th", { className: "num-col", text: "Ціна" }),
                el("th", { className: "num-col", text: "Сума" }),
              ]),
            ]),
            el(
              "tbody",
              {},
              items.map((item, idx) => {
                const qty = Math.max(1, Number(item.quantity || 1));
                computedUnits += qty;
                const rawUnitPrice = item.unit_price ?? item.price;
                const parsedUnit =
                  rawUnitPrice !== undefined && rawUnitPrice !== null && rawUnitPrice !== ""
                    ? Number(rawUnitPrice)
                    : null;
                const hasPrice = parsedUnit !== null && Number.isFinite(parsedUnit);
                const rawLine = item.line_total ?? item.subtotal;
                const parsedLine =
                  rawLine !== undefined && rawLine !== null && rawLine !== ""
                    ? Number(rawLine)
                    : hasPrice
                      ? parsedUnit * qty
                      : null;
                const skuSize = [item.sku, item.size].filter(Boolean).join(" · ") || "—";

                return el("tr", {}, [
                  el("td", {}, [
                    el("strong", {
                      text: item.product_name || item.name || item.sku || `Позиція #${idx + 1}`,
                    }),
                    item.color
                      ? el("div", { className: "muted", text: item.color })
                      : null,
                  ]),
                  el("td", { className: "mono nowrap", text: skuSize }),
                  el("td", {
                    className: "num-col tabular",
                    text: `${qty}\u00a0шт.`,
                  }),
                  el("td", {
                    className: "num-col money",
                    text: hasPrice ? formatMoney(parsedUnit) : "—",
                  }),
                  el("td", {
                    className: "num-col money",
                    text:
                      parsedLine !== null && Number.isFinite(parsedLine)
                        ? formatMoney(parsedLine)
                        : "—",
                  }),
                ]);
              }),
            ),
          ]),
        ])
      : el("div", { className: "empty-state" }, [
          createIcon("orders", { size: 18 }),
          el("span", { text: "Деталізація товарних позицій для цього замовлення відсутня." }),
        ]);

    const itemsCount = Number(ord.items_count ?? items.length);
    const totalUnits = Number(ord.total_units ?? computedUnits);
    const summaryStrip = el("div", { className: "order-modal__summary" }, [
      el("span", {
        className: "muted tabular",
        text: `Позицій: ${itemsCount} · Одиниць: ${totalUnits}\u00a0шт.`,
      }),
      el("div", { className: "order-modal__total-group" }, [
        el("span", { className: "order-modal__total-label", text: "Разом" }),
        el("strong", {
          className: "order-modal__total money",
          text: formatMoney(ord.total),
        }),
      ]),
    ]);

    modal.setBody(
      el("div", { className: "form-stack" }, [
        metaGrid,
        el("h3", { className: "section-heading", text: `Склад замовлення (${itemsCount})` }),
        itemsSection,
        summaryStrip,
      ]),
    );

    const footerActions = [];
    if (ord.customer_id) {
      footerActions.push(
        el(
          "button",
          {
            className: "btn btn--primary btn--sm",
            attrs: { type: "button" },
            on: {
              click: () => {
                modal.close();
                ctx.openCustomer360(ord.customer_id);
              },
            },
          },
          [createIcon("customers", { size: 14 }), "Відкрити клієнта 360°"],
        ),
      );
    }
    footerActions.push(
      el("span", { className: "toolbar__spacer" }),
      el("button", {
        className: "btn btn--outline btn--sm",
        text: "Закрити",
        attrs: { type: "button" },
        on: { click: () => modal.close() },
      }),
    );
    modal.setFooter(footerActions);
  } catch (err) {
    modal.setBody(
      el("div", {
        className: "alert-error",
        text: err.message || "Не вдалося завантажити деталі замовлення",
      }),
    );
  }
}
