/* Екран Back-in-Stock: агрегація попиту по SKU + повний журнал підписок */

import { crmApi } from "../api.js";
import { el, formatDate } from "../dom.js";
import { crmState } from "../state.js";

export async function renderBackInStockView(container, ctx) {
  const res = await crmApi.listBackInStock({ status: crmState.bisStatus });
  const subs = res.subscriptions || [];

  // Жива агрегація попиту по SKU
  const demandBySku = new Map();
  for (const s of subs) {
    const key = s.sku;
    const entry = demandBySku.get(key) || {
      sku: s.sku,
      product_name: s.product_name,
      size: s.size,
      color: s.color,
      active: 0,
      notified: 0,
    };
    if (s.status === "active") entry.active += 1;
    if (s.status === "notified") entry.notified += 1;
    demandBySku.set(key, entry);
  }
  const topDemand = [...demandBySku.values()]
    .sort((a, b) => b.active - a.active || b.notified - a.notified)
    .slice(0, 4);

  const statusSel = el(
    "select",
    {
      className: "select",
      on: {
        change: () => {
          crmState.bisStatus = statusSel.value;
          ctx.reloadView();
        },
      },
    },
    ["", "active", "notified", "cancelled"].map((st) =>
      el("option", {
        text: st || "Усі статуси",
        attrs: { value: st, selected: crmState.bisStatus === st },
      }),
    ),
  );

  const toolbar = el("div", { className: "toolbar" }, [
    statusSel,
    el("span", {
      className: "pill pill--info toolbar__spacer tabular",
      text: `Усього підписок: ${subs.length}`,
    }),
  ]);

  const demandCards = topDemand.length
    ? el(
        "div",
        { className: "kpi-grid" },
        topDemand.map((d) =>
          el("div", { className: "kpi-card" }, [
            el("span", { className: "kpi-card__label mono", text: d.sku }),
            el("span", { className: "kpi-card__value tabular", text: `${d.active} чекають` }),
            el("span", {
              className: "kpi-card__sub",
              text: `${d.product_name} (${d.size}) · сповіщено: ${d.notified}`,
            }),
          ]),
        ),
      )
    : null;

  if (!subs.length) {
    container.replaceChildren(
      el("div", { className: "panel" }, [
        toolbar,
        el("div", {
          className: "empty-state",
          text: "Підписок Back-in-Stock за цим статусом поки немає.",
        }),
      ]),
    );
    return;
  }

  const table = el("div", { className: "table-wrap" }, [
    el("table", { className: "data-table" }, [
      el("thead", {}, [
        el("tr", {}, [
          el("th", { text: "Клієнт" }),
          el("th", { text: "Модель / SKU" }),
          el("th", { text: "Розмір · Колір" }),
          el("th", { text: "Статус" }),
          el("th", { text: "Створено → Сповіщено" }),
        ]),
      ]),
      el(
        "tbody",
        {},
        subs.map((s) =>
          el("tr", {}, [
            el("td", {}, [
              el("strong", { text: s.customer_name }),
              el("div", { className: "muted", text: s.customer_email }),
            ]),
            el("td", {}, [
              el("strong", { text: s.product_name }),
              el("div", { className: "muted mono", text: s.sku }),
            ]),
            el("td", { text: `${s.size} · ${s.color}` }),
            el("td", {}, [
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
            el("td", {
              className: "tabular muted",
              text: `${formatDate(s.created_at)}${s.notified_at ? ` → ${formatDate(s.notified_at)}` : ""}`,
            }),
          ]),
        ),
      ),
    ]),
  ]);

  container.replaceChildren(
    demandCards,
    el("div", { className: "panel" }, [toolbar, table]),
  );
}
