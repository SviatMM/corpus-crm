/* Екран Комунікацій: журнал листів та in-app сповіщень із фільтрами */

import { crmApi } from "../api.js?v=20261215b";
import {
  commStatusPill,
  el,
  formatDate,
  formatInlineCurrencyNodes,
  labelChannel,
  labelEventOrTemplate,
  setChildren,
} from "../dom.js?v=20261215b";
import { crmState } from "../state.js?v=20261215b";

export async function renderCommunicationsView(container, ctx) {
  const res = await crmApi.listCommunications();
  const allItems = res.communications || [];

  const uniqueTemplates = [...new Set(allItems.map((m) => m.template_key).filter(Boolean))].sort();

  let items = allItems;
  if (crmState.commChannel) {
    items = items.filter((m) => m.channel === crmState.commChannel);
  }
  if (crmState.commTemplate) {
    items = items.filter((m) => m.template_key === crmState.commTemplate);
  }
  const q = crmState.commQuery.trim().toLowerCase();
  if (q) {
    items = items.filter(
      (m) =>
        String(m.subject).toLowerCase().includes(q) ||
        String(m.body).toLowerCase().includes(q) ||
        String(m.customer_name).toLowerCase().includes(q) ||
        String(m.customer_email).toLowerCase().includes(q),
    );
  }

  const searchInput = el("input", {
    className: "input",
    attrs: {
      type: "search",
      placeholder: "Тема, текст або клієнт...",
      value: crmState.commQuery,
    },
    on: {
      input: () => {
        crmState.commQuery = searchInput.value;
      },
      keydown: (e) => {
        if (e.key === "Enter") ctx.reloadView();
      },
    },
  });

  const channelSel = el(
    "select",
    {
      className: "select",
      attrs: { "aria-label": "Фільтр каналу комунікацій" },
      on: {
        change: () => {
          crmState.commChannel = channelSel.value;
          ctx.reloadView();
        },
      },
    },
    ["", "email", "in_app", "sms", "telegram"].map((ch) =>
      el("option", {
        text: ch ? labelChannel(ch) : "Усі канали",
        attrs: { value: ch, selected: crmState.commChannel === ch },
      }),
    ),
  );

  const tplSel = el(
    "select",
    {
      className: "select",
      attrs: { "aria-label": "Фільтр шаблону" },
      on: {
        change: () => {
          crmState.commTemplate = tplSel.value;
          ctx.reloadView();
        },
      },
    },
    ["", ...uniqueTemplates].map((tpl) =>
      el("option", {
        text: tpl ? labelEventOrTemplate(tpl) : "Усі шаблони",
        attrs: { value: tpl, selected: crmState.commTemplate === tpl },
      }),
    ),
  );

  const applyBtn = el("button", {
    className: "btn btn--outline btn--sm",
    text: "Фільтр",
    attrs: { type: "button" },
    on: { click: () => ctx.reloadView() },
  });

  const toolbar = el("div", { className: "toolbar" }, [
    searchInput,
    channelSel,
    tplSel,
    applyBtn,
    el("span", {
      className: "pill pill--info toolbar__spacer tabular",
      text: `Показано: ${items.length} із ${allItems.length}`,
    }),
  ]);

  if (!items.length) {
    setChildren(
      container,
      el("div", { className: "panel" }, [
        toolbar,
        el("div", {
          className: "empty-state",
          text: "Записів комунікацій за цими фільтрами не знайдено.",
        }),
      ]),
    );
    return;
  }

  const table = el("div", { className: "table-wrap" }, [
    el("table", { className: "data-table" }, [
      el("thead", {}, [
        el("tr", {}, [
          el("th", { text: "Дата" }),
          el("th", { text: "Клієнт" }),
          el("th", { text: "Канал / Шаблон" }),
          el("th", { text: "Тема і повідомлення" }),
          el("th", { text: "Статус" }),
        ]),
      ]),
      el(
        "tbody",
        {},
        items.map((m) =>
          el("tr", {}, [
            el("td", { className: "muted tabular nowrap", text: formatDate(m.created_at) }),
            el("td", {}, [
              el("strong", { text: m.customer_name }),
              el("div", { className: "muted", text: m.customer_email }),
            ]),
            el("td", {}, [
              el("div", { className: "badge-row" }, [
                el("span", { className: "pill", text: labelChannel(m.channel) }),
                el("span", {
                  className: "pill pill--info",
                  text: labelEventOrTemplate(m.template_key),
                }),
              ]),
            ]),
            el("td", {}, [
              el("strong", {}, formatInlineCurrencyNodes(m.subject)),
              el("div", { className: "muted" }, formatInlineCurrencyNodes(m.body)),
            ]),
            el("td", {}, [commStatusPill(m.status)]),
          ]),
        ),
      ),
    ]),
  ]);

  setChildren(container, el("div", { className: "panel" }, [toolbar, table]));
}
