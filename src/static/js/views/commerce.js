/* Живі комерційні розділи CORPUS CRM v0.3.0: Воронки, Угоди, B2B, Задачі, PIM RO, Довідники */

import { crmApi } from "../api.js?v=20261215b";
import {
  catalogStatusPill,
  createCrmDropdown,
  el,
  formatDate,
  formatMoney,
  labelChannel,
  labelCompanyStatus,
  labelCompanyType,
  labelPipelineType,
  labelPriority,
  labelStageType,
  labelTagCategory,
  labelTaskType,
  openCrmModal,
  orderStatusPill,
  priorityPill,
  setChildren,
  showToast,
  supplyStatusPill,
  taskStatusPill,
} from "../dom.js?v=20261215b";
import { createIcon } from "../icons.js?v=20261215b";
import { crmState } from "../state.js?v=20261215b";

/* Обгортка Kanban-дошки з м'яким візуальним індикатором горизонтальної прокрутки */
function wrapKanbanBoard(boardEl) {
  const shell = el("div", { className: "kanban-shell" }, [boardEl]);
  const syncScrollCue = () => {
    const canScrollRight =
      boardEl.scrollWidth - boardEl.clientWidth - boardEl.scrollLeft > 10;
    shell.classList.toggle("has-scroll-right", canScrollRight);
  };
  boardEl.addEventListener("scroll", syncScrollCue, { passive: true });
  window.requestAnimationFrame(syncScrollCue);
  return { shell, syncScrollCue };
}

/* --- 1. ВОРОНКИ Й УГОДИ (ЄДИНИЙ СПИСОК ВОРОНОК: ПРОДАЖІ / ПОСИЛКИ / ПОСТАВКИ) --- */

function buildUnifiedPipelineDropdown(pipelines, ctx) {
  const options = [
    ...pipelines.map((p) => ({
      value: `sales:${p.code}`,
      label: p.name,
      meta: `${p.open_deals_count} угод`,
    })),
    {
      value: "parcels",
      label: "Посилки (Замовлення)",
      meta: "CQRS",
    },
    {
      value: "supply",
      label: "Поставки та Погрузки",
      meta: "PO / TR",
    },
  ];

  const currentValue =
    crmState.pipelineBoardMode === "parcels"
      ? "parcels"
      : crmState.pipelineBoardMode === "supply"
        ? "supply"
        : `sales:${crmState.activePipelineCode}`;

  return createCrmDropdown({
    options,
    value: currentValue,
    placeholder: "Обрати воронку",
    ariaLabel: "Перемикач воронки",
    onChange: (nextVal) => {
      crmState.selectedDealId = null;
      crmState.selectedShipmentId = null;
      if (nextVal === "parcels") {
        crmState.pipelineBoardMode = "parcels";
      } else if (nextVal === "supply") {
        crmState.pipelineBoardMode = "supply";
      } else if (nextVal.startsWith("sales:")) {
        crmState.pipelineBoardMode = "sales";
        crmState.activePipelineCode = nextVal.slice("sales:".length);
      }
      ctx.reloadView();
    },
  });
}

export async function renderDealsView(container, ctx) {
  const pipesRes = await crmApi.listPipelines();
  const pipelines = pipesRes.pipelines || [];

  let activePipe = pipelines.find((p) => p.code === crmState.activePipelineCode);
  if (!activePipe && pipelines.length) {
    activePipe = pipelines[0];
    crmState.activePipelineCode = activePipe.code;
  }

  const pipelineDropdown = buildUnifiedPipelineDropdown(pipelines, ctx);

  if (crmState.pipelineBoardMode === "parcels") {
    await renderParcelsPipelineBoard(container, pipelineDropdown, ctx);
    return;
  }

  if (crmState.pipelineBoardMode === "supply") {
    await renderSupplyPipelineBoard(container, pipelineDropdown, ctx);
    return;
  }

  const dealsRes = await crmApi.listDeals();
  const deals = dealsRes.deals || [];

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
    pipelineDropdown,
    el("span", {
      className: "pill pill--info tabular",
      text: activePipe
        ? `${labelPipelineType(activePipe.pipeline_type)} · ${(activePipe.stages || []).length} етапів · Відкрито: ${formatMoney(openSum)}`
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
          el("div", { className: "kanban-col__sum money", text: formatMoney(stageSum) }),
          el("div", { className: "badge-row" }, [
            el("span", { className: "pill", text: `${st.win_probability}% ймов.` }),
            st.sla_hours
              ? el("span", { className: "pill pill--warn", text: `SLA ${st.sla_hours} год` })
              : el("span", { className: "pill", text: labelStageType(st.stage_type) }),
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

  const { shell: boardShell } = wrapKanbanBoard(board);
  setChildren(container, toolbar, formWrap, detailWrap, boardShell);

  if (crmState.selectedDealId) {
    await mountDealDetailPanel(detailWrap, crmState.selectedDealId, ctx);
  }
}

/* --- 1B. ВОРОНКА ПОСИЛОК (ЗАМОВЛЕННЯ КЛІЄНТІВ · READ-ONLY CQRS) --- */

async function renderParcelsPipelineBoard(container, pipelineDropdown, ctx) {
  const res = await crmApi.listOrders({ limit: 200, offset: 0 });
  const allOrders = res.orders || [];

  const columns = [
    {
      key: "new_paid",
      name: "Нові / Оплачені",
      color: "var(--accent-bronze)",
      statuses: ["pending", "paid"],
    },
    {
      key: "packing",
      name: "Пакування",
      color: "var(--warn)",
      statuses: ["packing"],
    },
    {
      key: "shipped",
      name: "Відправлено (ТТН)",
      color: "var(--info)",
      statuses: ["shipped"],
    },
    {
      key: "delivered",
      name: "Доставлено",
      color: "var(--ok)",
      statuses: ["delivered"],
    },
    {
      key: "closed_alt",
      name: "Скасовано / Повернення",
      color: "var(--danger)",
      statuses: ["cancelled", "refunded", "expired"],
    },
  ];

  const channelDropdown = createCrmDropdown({
    value: crmState.parcelChannel,
    ariaLabel: "Фільтр каналу посилок",
    options: [
      { value: "", label: "Усі канали" },
      ...["web", "pos", "phone", "storefront", "showroom", "b2b"].map((ch) => ({
        value: ch,
        label: labelChannel(ch),
      })),
    ],
    onChange: (val) => {
      crmState.parcelChannel = val;
      ctx.reloadView();
    },
  });

  const summaryPill = el("span", { className: "pill pill--info tabular" });
  const boardWrap = el("div", { className: "kanban-board" });
  const { shell: boardShell, syncScrollCue } = wrapKanbanBoard(boardWrap);

  const renderParcelColumns = () => {
    const q = crmState.parcelQuery.trim().toLowerCase();
    const orders = allOrders.filter((o) => {
      if (crmState.parcelChannel && o.channel !== crmState.parcelChannel) {
        return false;
      }
      if (!q) return true;
      const hay = `#${o.external_order_id} ${o.customer_name || ""} ${o.customer_email || ""} ${o.tracking_number || ""}`.toLowerCase();
      return hay.includes(q);
    });
    const totalSum = orders.reduce((acc, o) => acc + Number(o.total || 0), 0);
    summaryPill.textContent = `Посилок: ${orders.length} · Сума: ${formatMoney(totalSum)}`;

    setChildren(
      boardWrap,
      columns.map((col) => {
        const colOrders = orders.filter((o) => col.statuses.includes(o.status));
        const colSum = colOrders.reduce((acc, o) => acc + Number(o.total || 0), 0);
        return el("div", { className: "kanban-col" }, [
          el("div", { className: "kanban-col__head" }, [
            el("div", { className: "kanban-col__title" }, [
              el("span", { className: "badge-row" }, [
                el("span", {
                  className: "kanban-dot",
                  style: { backgroundColor: col.color },
                }),
                col.name,
              ]),
              el("span", { className: "pill tabular", text: String(colOrders.length) }),
            ]),
            el("div", { className: "kanban-col__sum money", text: formatMoney(colSum) }),
          ]),
          el(
            "div",
            { className: "kanban-col__body" },
            colOrders.length
              ? colOrders.map((o) => buildParcelCard(o, ctx))
              : [
                  el("div", { className: "empty-state" }, [
                    createIcon("orders", { size: 18 }),
                    el("span", { text: "Посилок на етапі немає" }),
                  ]),
                ],
          ),
        ]);
      }),
    );
    window.requestAnimationFrame(syncScrollCue);
  };

  const searchInput = el("input", {
    className: "input",
    attrs: {
      type: "search",
      placeholder: "#ID, email або ТТН...",
      value: crmState.parcelQuery,
    },
    on: {
      input: () => {
        crmState.parcelQuery = searchInput.value;
        resetBtn.classList.toggle(
          "hidden",
          !(crmState.parcelQuery || crmState.parcelChannel),
        );
        renderParcelColumns();
      },
    },
  });

  const resetBtn = el("button", {
    className:
      crmState.parcelQuery || crmState.parcelChannel
        ? "btn btn--outline btn--sm"
        : "btn btn--outline btn--sm hidden",
    text: "Скинути",
    attrs: { type: "button" },
    on: {
      click: () => {
        crmState.parcelQuery = "";
        crmState.parcelChannel = "";
        ctx.reloadView();
      },
    },
  });

  const toolbar = el("div", { className: "toolbar" }, [
    pipelineDropdown,
    channelDropdown,
    searchInput,
    resetBtn,
    summaryPill,
  ]);

  renderParcelColumns();
  setChildren(container, toolbar, boardShell);
}

function buildParcelCard(order, ctx) {
  const items = Array.isArray(order.items_summary) ? order.items_summary : [];
  const firstItemNode = items.length
    ? el("div", { className: "muted parcel-item-line" }, [
        el("span", { text: items[0].product_name || items[0].sku || "SKU" }),
        " ",
        el("span", {
          className: "nowrap tabular",
          text: `×\u00a0${items[0].quantity || 1}`,
        }),
        items.length > 1
          ? el("span", { className: "nowrap", text: ` (+${items.length - 1})` })
          : null,
      ])
    : el("div", { className: "muted", text: "Без деталізації SKU" });

  const cardChildren = [
    el("div", { className: "deal-card__title" }, [
      el("button", {
        className: "link-btn mono",
        text: `#${order.external_order_id}`,
        attrs: { type: "button" },
        on: { click: () => ctx.openOrderDetail(order.external_order_id) },
      }),
      " · ",
      order.customer_name || order.customer_email || "Клієнт",
    ]),
    el("div", { className: "deal-card__amount money", text: formatMoney(order.total) }),
    firstItemNode,
    el("div", { className: "badge-row" }, [
      orderStatusPill(order.status),
      el("span", { className: "pill", text: labelChannel(order.channel || "web") }),
      order.tracking_number
        ? el("span", { className: "pill pill--info mono", text: `ТТН ${order.tracking_number}` })
        : null,
    ]),
    el("div", { className: "muted tabular", text: formatDate(order.ordered_at) }),
  ];

  if (order.customer_id) {
    cardChildren.push(
      el("button", {
        className: "btn btn--outline btn--sm",
        text: "Картка клієнта 360°",
        attrs: { type: "button" },
        on: { click: () => ctx.openCustomer360(order.customer_id) },
      }),
    );
  }

  return el("div", { className: "deal-card" }, cardChildren);
}

/* --- 1C. ВОРОНКА ПОСТАВОК І ПОГРУЗОК (ФАБРИКИ -> СКЛАД -> 4 МАГАЗИНИ) --- */

function formatUsd(val) {
  const num = Number(val || 0);
  return `$${num.toLocaleString("en-US", {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  })}`;
}

async function renderSupplyPipelineBoard(container, pipelineDropdown, ctx) {
  const res = await crmApi.listSupplyShipments({ limit: 500 });
  const allShipments = res.shipments || [];

  const destOptions = Array.from(
    new Set(allShipments.map((s) => s.destination_name).filter(Boolean)),
  ).sort((a, b) => a.localeCompare(b, "uk"));

  const stageMatches = (st, filterKey) => {
    if (!filterKey) return true;
    if (filterKey === "planned") return ["draft", "ordered", "created"].includes(st);
    return st === filterKey;
  };

  const kindDropdown = createCrmDropdown({
    value: crmState.supplyKindFilter,
    ariaLabel: "Фільтр потоку поставок",
    options: [
      { value: "", label: "Усі потоки" },
      { value: "purchase_order", label: "Фабрика → Склад (PO)" },
      { value: "stock_transfer", label: "Склад → Магазини (TR)" },
    ],
    onChange: (val) => {
      crmState.supplyKindFilter = val;
      crmState.selectedShipmentId = null;
      ctx.reloadView();
    },
  });

  const statusDropdown = createCrmDropdown({
    value: crmState.supplyStatusFilter,
    ariaLabel: "Фільтр етапу поставок",
    options: [
      { value: "", label: "Усі етапи" },
      { value: "planned", label: "Заплановано / Створено" },
      { value: "in_transit", label: "В дорозі (Погрузка)" },
      { value: "received", label: "Прийнято на локації" },
      { value: "cancelled", label: "Скасовано" },
    ],
    onChange: (val) => {
      crmState.supplyStatusFilter = val;
      crmState.selectedShipmentId = null;
      ctx.reloadView();
    },
  });

  const destDropdown = createCrmDropdown({
    value: crmState.supplyDestFilter,
    ariaLabel: "Фільтр локації призначення",
    options: [
      { value: "", label: "Усі локації" },
      ...destOptions.map((name) => ({ value: name, label: name })),
    ],
    onChange: (val) => {
      crmState.supplyDestFilter = val;
      crmState.selectedShipmentId = null;
      ctx.reloadView();
    },
  });

  const columns = [
    {
      key: "planned",
      name: "Заплановано / Створено",
      color: "var(--accent-bronze)",
      statuses: ["draft", "ordered", "created"],
    },
    {
      key: "in_transit",
      name: "В дорозі (Погрузка)",
      color: "var(--info)",
      statuses: ["in_transit"],
    },
    {
      key: "received",
      name: "Прийнято на локації",
      color: "var(--ok)",
      statuses: ["received"],
    },
    {
      key: "cancelled",
      name: "Скасовано",
      color: "var(--danger)",
      statuses: ["cancelled"],
    },
  ];

  const summaryPill = el("span", { className: "pill pill--info tabular" });
  const boardWrap = el("div", { className: "kanban-board" });
  const { shell: boardShell, syncScrollCue } = wrapKanbanBoard(boardWrap);

  const hasSupplyFilters = () =>
    Boolean(
      crmState.supplyKindFilter ||
        crmState.supplyStatusFilter ||
        crmState.supplyDestFilter ||
        crmState.supplyQuery,
    );

  const renderSupplyColumns = () => {
    const q = crmState.supplyQuery.trim().toLowerCase();
    const shipments = allShipments.filter((s) => {
      if (crmState.supplyKindFilter && s.shipment_kind !== crmState.supplyKindFilter) {
        return false;
      }
      if (!stageMatches(s.status, crmState.supplyStatusFilter)) return false;
      if (crmState.supplyDestFilter && s.destination_name !== crmState.supplyDestFilter) {
        return false;
      }
      if (!q) return true;
      const itemsText = Array.isArray(s.items_summary)
        ? s.items_summary
            .map((i) => `${i.sku || ""} ${i.product_name || ""}`)
            .join(" ")
        : "";
      const hay = `${s.reference_code} ${s.origin_name} ${s.destination_name} ${s.destination_city || ""} ${s.notes || ""} ${itemsText}`.toLowerCase();
      return hay.includes(q);
    });

    const totalUnits = shipments.reduce((acc, s) => acc + Number(s.total_units || 0), 0);
    const totalUsd = shipments
      .filter((s) => s.shipment_kind === "purchase_order")
      .reduce((acc, s) => acc + Number(s.total_cost_usd || 0), 0);
    summaryPill.textContent = `Поставок: ${shipments.length} · ${totalUnits}\u00a0шт.${totalUsd > 0 ? ` · Закупівлі: ${formatUsd(totalUsd)}` : ""}`;

    setChildren(
      boardWrap,
      columns.map((col) => {
        const colItems = shipments.filter((s) => col.statuses.includes(s.status));
        const colUnits = colItems.reduce((acc, s) => acc + Number(s.total_units || 0), 0);
        return el("div", { className: "kanban-col" }, [
          el("div", { className: "kanban-col__head" }, [
            el("div", { className: "kanban-col__title" }, [
              el("span", { className: "badge-row" }, [
                el("span", {
                  className: "kanban-dot",
                  style: { backgroundColor: col.color },
                }),
                col.name,
              ]),
              el("span", { className: "pill tabular", text: String(colItems.length) }),
            ]),
            el("div", { className: "kanban-col__sum tabular", text: `${colUnits}\u00a0шт.` }),
          ]),
          el(
            "div",
            { className: "kanban-col__body" },
            colItems.length
              ? colItems.map((s) => buildShipmentCard(s))
              : [
                  el("div", { className: "empty-state" }, [
                    createIcon("orders", { size: 18 }),
                    el("span", { text: "Поставок на етапі немає" }),
                  ]),
                ],
          ),
        ]);
      }),
    );
    window.requestAnimationFrame(syncScrollCue);
  };

  const resetBtn = el("button", {
    className: hasSupplyFilters()
      ? "btn btn--outline btn--sm"
      : "btn btn--outline btn--sm hidden",
    text: "Скинути",
    attrs: { type: "button" },
    on: {
      click: () => {
        crmState.supplyKindFilter = "";
        crmState.supplyStatusFilter = "";
        crmState.supplyDestFilter = "";
        crmState.supplyQuery = "";
        crmState.selectedShipmentId = null;
        ctx.reloadView();
      },
    },
  });

  const searchInput = el("input", {
    className: "input",
    attrs: {
      type: "search",
      placeholder: "PO-0001, Львів, SKU...",
      value: crmState.supplyQuery,
    },
    on: {
      input: () => {
        crmState.supplyQuery = searchInput.value;
        resetBtn.classList.toggle("hidden", !hasSupplyFilters());
        renderSupplyColumns();
      },
    },
  });

  const toolbar = el("div", { className: "toolbar" }, [
    pipelineDropdown,
    kindDropdown,
    statusDropdown,
    destDropdown,
    searchInput,
    resetBtn,
    summaryPill,
  ]);

  renderSupplyColumns();
  setChildren(container, toolbar, boardShell);

  if (crmState.selectedShipmentId) {
    await openShipmentModal(crmState.selectedShipmentId);
  }
}

function buildShipmentCard(shipment) {
  const isPo = shipment.shipment_kind === "purchase_order";
  const kindLabel = isPo ? "Фабрика → Склад" : "Склад → Магазин";
  const destText = shipment.destination_city
    ? `${shipment.destination_name} (${shipment.destination_city})`
    : shipment.destination_name;

  const dateLine = shipment.received_at
    ? `Прийнято: ${formatDate(shipment.received_at)}`
    : shipment.expected_arrival_at
      ? `Очікується: ${formatDate(shipment.expected_arrival_at)}`
      : `Створено: ${formatDate(shipment.ordered_at)}`;

  const itemsCount = Number(
    shipment.items_count ||
      (Array.isArray(shipment.items_summary) ? shipment.items_summary.length : 0),
  );

  const openCard = () => {
    crmState.selectedShipmentId = shipment.id;
    openShipmentModal(shipment.id);
  };

  return el(
    "div",
    {
      className: "deal-card deal-card--clickable",
      attrs: { role: "button", tabindex: "0" },
      on: {
        click: openCard,
        keydown: (e) => {
          if (e.key === "Enter" || e.key === " ") {
            e.preventDefault();
            openCard();
          }
        },
      },
    },
    [
      el("div", { className: "badge-row" }, [
        el("span", {
          className: isPo ? "pill pill--info mono" : "pill mono",
          text: shipment.reference_code,
        }),
        el("span", { className: "pill", text: kindLabel }),
      ]),
      el("div", {
        className: "deal-card__title",
        text: `${shipment.origin_name} → ${destText}`,
      }),
      el("div", {
        className: "deal-card__amount tabular",
        text: isPo
          ? `${itemsCount} SKU · ${shipment.total_units}\u00a0шт. · ${formatUsd(shipment.total_cost_usd)}`
          : `${itemsCount} SKU · ${shipment.total_units}\u00a0шт.`,
      }),
      shipment.notes ? el("div", { className: "muted", text: shipment.notes }) : null,
      el("div", { className: "muted tabular", text: dateLine }),
    ],
  );
}

let activeShipmentModalCleanup = null;

function closeShipmentModal() {
  if (typeof activeShipmentModalCleanup === "function") {
    activeShipmentModalCleanup();
    activeShipmentModalCleanup = null;
  }
  crmState.selectedShipmentId = null;
}

async function openShipmentModal(shipmentId) {
  closeShipmentModal();
  crmState.selectedShipmentId = shipmentId;

  const modalBox = el("div", {
    className: "shipment-modal",
    attrs: { role: "dialog", "aria-modal": "true" },
    on: { click: (e) => e.stopPropagation() },
  });

  const backdrop = el(
    "div",
    {
      className: "shipment-modal-backdrop",
      on: { click: () => closeShipmentModal() },
    },
    [modalBox],
  );

  const onKeyDown = (e) => {
    if (e.key === "Escape") closeShipmentModal();
  };
  document.addEventListener("keydown", onKeyDown);
  document.body.appendChild(backdrop);

  activeShipmentModalCleanup = () => {
    document.removeEventListener("keydown", onKeyDown);
    backdrop.remove();
  };

  setChildren(
    modalBox,
    el("div", { className: "shipment-modal__head" }, [
      el("div", {}, [
        el("p", { className: "eyebrow", text: "КАРТКА ПОСТАВКИ" }),
        el("h2", { className: "shipment-modal__title", text: "Завантаження..." }),
      ]),
      el("button", {
        className: "btn btn--ghost btn--sm",
        text: "Закрити",
        attrs: { type: "button" },
        on: { click: () => closeShipmentModal() },
      }),
    ]),
  );

  try {
    const res = await crmApi.getSupplyShipment(shipmentId);
    const s = res.shipment;
    const isPo = s.shipment_kind === "purchase_order";
    const items = Array.isArray(s.items_summary) ? s.items_summary : [];

    const closeBtn = el("button", {
      className: "btn btn--outline btn--sm",
      text: "Закрити (Esc)",
      attrs: { type: "button" },
      on: { click: () => closeShipmentModal() },
    });

    const routeText = `${s.origin_name}${s.origin_country ? ` (${s.origin_country})` : ""} → ${s.destination_name}${s.destination_city ? ` (${s.destination_city})` : ""}`;

    const head = el("div", { className: "shipment-modal__head" }, [
      el("div", {}, [
        el("div", { className: "badge-row" }, [
          el("span", {
            className: isPo ? "pill pill--info mono" : "pill mono",
            text: s.reference_code,
          }),
          el("span", {
            className: "pill",
            text: isPo ? "Зовнішня поставка (Фабрика → Склад)" : "Внутрішня погрузка (Склад → Магазин)",
          }),
          supplyStatusPill(s.status),
        ]),
        el("h2", { className: "shipment-modal__title", text: routeText }),
        s.notes ? el("p", { className: "muted", text: s.notes }) : null,
      ]),
      closeBtn,
    ]);

    const kpiCards = [
      ["Позицій (SKU)", String(items.length)],
      ["Усього одиниць", `${s.total_units}\u00a0шт.`],
      isPo ? ["Собівартість", formatUsd(s.total_cost_usd)] : ["Тип", "Переміщення"],
      ["Створено", formatDate(s.ordered_at)],
      [
        s.received_at ? "Прийнято" : "Очікується (ETA)",
        s.received_at
          ? formatDate(s.received_at)
          : s.expected_arrival_at
            ? formatDate(s.expected_arrival_at)
            : "—",
      ],
    ];
    if (s.created_by_name) {
      kpiCards.push(["Відповідальний", s.created_by_name]);
    }

    const kpiGrid = el(
      "div",
      { className: "shipment-modal__kpi-grid" },
      kpiCards.map(([label, val]) =>
        el("div", { className: "shipment-modal__kpi" }, [
          el("span", { className: "shipment-modal__kpi-label", text: label }),
          el("span", { className: "shipment-modal__kpi-value", text: val }),
        ]),
      ),
    );

    const tbody = el("tbody", {});
    const countPill = el("span", {
      className: "pill tabular",
      text: `Показано: ${items.length} із ${items.length}`,
    });

    const renderRows = (queryText = "") => {
      const q = queryText.trim().toLowerCase();
      const filtered = q
        ? items.filter((it) =>
            `${it.sku || ""} ${it.product_name || ""} ${it.size || ""} ${it.color || ""}`
              .toLowerCase()
              .includes(q),
          )
        : items;
      countPill.textContent = `Показано: ${filtered.length} із ${items.length}`;
      setChildren(
        tbody,
        filtered.map((item, idx) => {
          const unitCost = item.unit_cost_usd ? Number(item.unit_cost_usd) : null;
          const lineTotal =
            unitCost !== null ? formatUsd(unitCost * Number(item.quantity || 0)) : "—";
          return el("tr", {}, [
            el("td", { className: "muted tabular", text: String(idx + 1) }),
            el("td", { className: "mono nowrap", text: item.sku || "—" }),
            el("td", { text: item.product_name || "—" }),
            el("td", { text: item.size || "—" }),
            el("td", { text: item.color || "—" }),
            el("td", { className: "tabular nowrap", text: `${item.quantity || 0}\u00a0шт.` }),
            el("td", {
              className: "tabular nowrap",
              text: unitCost !== null ? formatUsd(unitCost) : "—",
            }),
            el("td", { className: "tabular nowrap", text: lineTotal }),
          ]);
        }),
      );
    };

    const modalSearch = el("input", {
      className: "input",
      attrs: {
        type: "search",
        placeholder: "Пошук SKU, моделі, розміру або кольору...",
      },
      on: {
        input: () => renderRows(modalSearch.value),
      },
    });

    const controls = el("div", { className: "shipment-modal__controls" }, [
      modalSearch,
      countPill,
    ]);

    const itemsTable = el("table", { className: "data-table" }, [
      el("thead", {}, [
        el("tr", {}, [
          el("th", { text: "#" }),
          el("th", { text: "SKU" }),
          el("th", { text: "Модель" }),
          el("th", { text: "Розмір" }),
          el("th", { text: "Колір" }),
          el("th", { text: "Кількість" }),
          el("th", { text: "Ціна закупки" }),
          el("th", { text: "Сума" }),
        ]),
      ]),
      tbody,
    ]);

    renderRows("");

    const body = el("div", { className: "shipment-modal__body" }, [itemsTable]);
    setChildren(modalBox, head, kpiGrid, controls, body);
  } catch (err) {
    setChildren(
      modalBox,
      el("div", { className: "shipment-modal__head" }, [
        el("div", { className: "alert-error", text: err.message }),
        el("button", {
          className: "btn btn--outline btn--sm",
          text: "Закрити",
          attrs: { type: "button" },
          on: { click: () => closeShipmentModal() },
        }),
      ]),
    );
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

  const editBtn = el(
    "button",
    {
      className: "btn btn--ghost btn--sm",
      attrs: {
        type: "button",
        title: "Редагувати угоду",
        "aria-label": `Редагувати угоду ${deal.title}`,
      },
      on: { click: () => openEditDealModal(deal, ctx) },
    },
    [createIcon("edit", { size: 13 }), "Редагувати"],
  );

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
      el("strong", { className: "deal-card__amount money", text: formatMoney(deal.amount) }),
      el("div", { className: "badge-row" }, [
        deal.external_order_id
          ? el("span", { className: "pill pill--vip mono", text: `#${deal.external_order_id}` })
          : null,
        el("span", { className: "pill tabular", text: `${deal.items_count || 0} SKU` }),
        priorityPill(deal.priority),
      ]),
    ]),
    el("div", { className: "form-stack" }, [
      stageMover,
      el("div", { className: "deal-card__actions" }, [detailBtn, editBtn]),
    ]),
  ]);
}

function openEditDealModal(deal, ctx) {
  const titleInput = el("input", {
    className: "input",
    attrs: {
      type: "text",
      required: true,
      minlength: "2",
      maxlength: "200",
      value: deal.title || "",
    },
  });

  const amountInput = el("input", {
    className: "input",
    attrs: {
      type: "number",
      min: "0",
      step: "0.01",
      value: Number(deal.amount || 0).toFixed(2),
    },
  });

  const prioSelect = el(
    "select",
    { className: "select", attrs: { "aria-label": "Пріоритет угоди" } },
    ["low", "normal", "high", "urgent"].map((p) =>
      el("option", {
        text: labelPriority(p),
        attrs: { value: p, selected: deal.priority === p },
      }),
    ),
  );

  const closeDateInput = el("input", {
    className: "input",
    attrs: {
      type: "date",
      value: deal.expected_close_date || "",
    },
  });

  const noteInput = el("textarea", {
    className: "textarea",
    attrs: {
      rows: "3",
      maxlength: "500",
      placeholder: "Наступний крок, домовленість із клієнтом або коментар (збережеться в 360° Timeline)...",
    },
  });

  const lostReasonInput =
    deal.status === "lost"
      ? el("input", {
          className: "input",
          attrs: {
            type: "text",
            maxlength: "300",
            value: deal.lost_reason || "",
            placeholder: "Причина відмови / закриття угоди",
          },
        })
      : null;

  const errorBox = el("div", { className: "alert-error hidden" });
  const saveBtn = el("button", {
    className: "btn btn--primary btn--sm",
    text: "Зберегти зміни",
    attrs: { type: "submit" },
  });

  let modal;

  const form = el(
    "form",
    {
      className: "form-stack",
      on: {
        submit: async (e) => {
          e.preventDefault();
          errorBox.classList.add("hidden");
          const cleanTitle = titleInput.value.trim();
          if (cleanTitle.length < 2) {
            errorBox.textContent = "Назва угоди має містити щонайменше 2 символи.";
            errorBox.classList.remove("hidden");
            titleInput.focus();
            return;
          }
          const numAmount = Number(amountInput.value);
          if (!Number.isFinite(numAmount) || numAmount < 0) {
            errorBox.textContent = "Сума угоди має бути невід'ємним числом.";
            errorBox.classList.remove("hidden");
            amountInput.focus();
            return;
          }

          saveBtn.disabled = true;
          try {
            const payload = {
              title: cleanTitle,
              amount: numAmount.toFixed(2),
              priority: prioSelect.value,
            };
            if (closeDateInput.value) {
              payload.expected_close_date = closeDateInput.value;
            }
            const cleanNote = noteInput.value.trim();
            if (cleanNote) {
              payload.note = cleanNote;
            }
            if (lostReasonInput && lostReasonInput.value.trim()) {
              payload.lost_reason = lostReasonInput.value.trim();
            }

            await crmApi.updateDeal(deal.id, payload);
            showToast(`Угоду «${cleanTitle}» оновлено`);
            modal.close();
            await ctx.reloadView();
          } catch (err) {
            errorBox.textContent = err.message || "Не вдалося оновити угоду";
            errorBox.classList.remove("hidden");
            saveBtn.disabled = false;
          }
        },
      },
    },
    [
      el("label", { className: "field" }, [el("span", { text: "Назва угоди *" }), titleInput]),
      el("div", { className: "form-grid-2" }, [
        el("label", { className: "field" }, [
          el("span", { text: `Очікувана сума (${deal.currency || "UAH"})` }),
          amountInput,
        ]),
        el("label", { className: "field" }, [el("span", { text: "Пріоритет" }), prioSelect]),
      ]),
      el("label", { className: "field" }, [
        el("span", { text: "Очікувана дата закриття" }),
        closeDateInput,
      ]),
      lostReasonInput
        ? el("label", { className: "field" }, [
            el("span", { text: "Причина втрати" }),
            lostReasonInput,
          ])
        : null,
      el("label", { className: "field" }, [
        el("span", { text: "Нотатка / Наступний крок" }),
        noteInput,
      ]),
      errorBox,
      el("div", { className: "badge-row" }, [
        el("span", { className: "toolbar__spacer" }),
        el("button", {
          className: "btn btn--ghost btn--sm",
          text: "Скасувати",
          attrs: { type: "button" },
          on: { click: () => modal.close() },
        }),
        saveBtn,
      ]),
    ],
  );

  modal = openCrmModal({
    eyebrow: `УГОДА #${deal.id} · ${deal.pipeline_name || "CRM"}`,
    title: "Редагувати угоду",
    subtitle: `${deal.customer_name}${deal.stage_name ? ` · Етап: ${deal.stage_name}` : ""}`,
    size: "md",
    body: form,
  });
  titleInput.focus();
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
    attrs: { type: "text", placeholder: "Назва угоди (напр. Капсула LOT 004)" },
  });
  const custSelect = el(
    "select",
    { className: "select", attrs: { "aria-label": "Клієнт угоди" } },
    customers.map((c) =>
      el("option", { text: `${c.full_name} (${c.email})`, attrs: { value: String(c.id) } }),
    ),
  );
  const compSelect = el(
    "select",
    { className: "select", attrs: { "aria-label": "B2B-компанія" } },
    [
      el("option", { text: "Без B2B-компанії (B2C)", attrs: { value: "" } }),
      ...companies.map((c) =>
        el("option", {
          text: `${c.name} (${c.city || labelCompanyType(c.company_type)})`,
          attrs: { value: String(c.id) },
        }),
      ),
    ],
  );
  const amountInput = el("input", {
    className: "input",
    attrs: { type: "number", min: "0", step: "0.01", value: "0", placeholder: "Сума, ₴" },
  });
  const prioSelect = el(
    "select",
    { className: "select", attrs: { "aria-label": "Пріоритет угоди" } },
    ["low", "normal", "high", "urgent"].map((p) =>
      el("option", {
        text: `Пріоритет: ${labelPriority(p)}`,
        attrs: { value: p, selected: p === "normal" },
      }),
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

  setChildren(
    formWrap,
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
  setChildren(detailWrap, el("p", { className: "muted", text: "Завантаження картки угоди..." }));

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
      { className: "select", attrs: { "aria-label": "Варіант SKU" } },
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
      attrs: {
        type: "number",
        min: "0",
        max: "100",
        step: "0.5",
        value: "0",
        style: "max-width:96px",
        title: "Знижка %",
      },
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

    setChildren(
      detailWrap,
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
                  el("div", { className: "mini-row__main" }, [
                    el("strong", {}, [
                      el("span", { text: it.product_name }),
                      " ",
                      el("span", { className: "nowrap tabular", text: `×\u00a0${it.quantity}` }),
                    ]),
                    el("div", {
                      className: "muted mono",
                      text: `${it.sku_snapshot} · ${formatMoney(it.unit_price)} · знижка ${it.discount_percent}%`,
                    }),
                  ]),
                  el("div", { className: "badge-row badge-row--nowrap" }, [
                    el("strong", { className: "money", text: formatMoney(it.line_total) }),
                    el(
                      "button",
                      {
                        className: "btn btn--ghost btn--sm",
                        attrs: {
                          type: "button",
                          title: "Видалити позицію",
                          "aria-label": "Видалити позицію",
                        },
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
              el("span", {
                className: "muted tabular nowrap",
                text: `${h.operator_name} · ${formatDate(h.changed_at)}`,
              }),
            ]),
          ),
        ),
      ]),
    );
  } catch (err) {
    setChildren(
      detailWrap,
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
      placeholder: "Назва, місто або ЄДРПОУ...",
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
    { className: "select", attrs: { "aria-label": "Тип B2B-компанії" } },
    ["showroom", "concept_store", "corporate", "media_stylist", "partner"].map((t) =>
      el("option", { text: labelCompanyType(t), attrs: { value: t } }),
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

  setChildren(
    formWrap,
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
              el("th", { className: "num-col", text: "LTV" }),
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
                  attrs: { "aria-label": `Статус компанії ${comp.name}` },
                  on: {
                    change: async () => {
                      try {
                        await crmApi.updateCompany(comp.id, { status: stSel.value });
                        showToast(`Статус «${comp.name}»: ${labelCompanyStatus(stSel.value)}`);
                      } catch (err) {
                        showToast(err.message);
                        await ctx.reloadView();
                      }
                    },
                  },
                },
                ["prospect", "active", "paused", "inactive"].map((s) =>
                  el("option", {
                    text: labelCompanyStatus(s),
                    attrs: { value: s, selected: comp.status === s },
                  }),
                ),
              );

              return el("tr", {}, [
                el("td", {}, [
                  el("strong", { text: comp.name }),
                  comp.tax_id
                    ? el("div", { className: "muted mono", text: `ID: ${comp.tax_id}` })
                    : null,
                ]),
                el("td", {}, [
                  el("span", { className: "pill", text: labelCompanyType(comp.company_type) }),
                ]),
                el("td", { text: `${comp.city || "—"} · ${comp.email || comp.phone || "—"}` }),
                el("td", {
                  className: "tabular nowrap",
                  text: `${comp.contacts_count} конт. / ${comp.open_deals_count} угод`,
                }),
                el("td", {}, [stSel]),
                el("td", { className: "num-col money", text: formatMoney(comp.lifetime_value) }),
              ]);
            }),
          ),
        ]),
      ])
    : el("div", {
        className: "empty-state",
        text: "B2B-компаній поки немає. Натисніть «+ Нова B2B компанія», щоб додати шоурум або концепт-стор.",
      });

  setChildren(container, formWrap, el("div", { className: "panel" }, [toolbar, body]));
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
      attrs: { "aria-label": "Фільтр статусу задач" },
      on: {
        change: () => {
          crmState.taskFilter = filterSel.value;
          ctx.reloadView();
        },
      },
    },
    [
      ["", "Усі задачі"],
      ["todo", "До виконання"],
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
    { className: "select", attrs: { "aria-label": "Тип задачі" } },
    ["follow_up", "call", "email", "fitting", "b2b_proposal", "escalation", "other"].map((t) =>
      el("option", { text: labelTaskType(t), attrs: { value: t } }),
    ),
  );
  const prioSel = el(
    "select",
    { className: "select", attrs: { "aria-label": "Пріоритет задачі" } },
    ["low", "normal", "high", "urgent"].map((p) =>
      el("option", { text: labelPriority(p), attrs: { value: p, selected: p === "normal" } }),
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

  setChildren(
    formWrap,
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
              el("th", { text: "Дедлайн" }),
              el("th", { text: "Статус" }),
              el("th", { text: "Дія" }),
            ]),
          ]),
          el(
            "tbody",
            {},
            tasks.map((task) => {
              const isOverdue = Boolean(task.is_overdue && task.status !== "done");
              return el("tr", {}, [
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
                    el("span", { className: "pill", text: labelTaskType(task.task_type) }),
                    priorityPill(task.priority),
                  ]),
                ]),
                el("td", { text: task.assignee_name || `#${task.assigned_operator_id}` }),
                el("td", {
                  className: isOverdue ? "tabular nowrap text-danger" : "tabular nowrap",
                  text: formatDate(task.due_at),
                }),
                el("td", {}, [taskStatusPill(task.status, isOverdue)]),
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
                    : el("span", {
                        className: "muted tabular nowrap",
                        text: formatDate(task.completed_at),
                      }),
                ]),
              ]);
            }),
          ),
        ]),
      ])
    : el("div", {
        className: "empty-state",
        text: "Задач за цим фільтром немає. Вони створюються вручну або автоматично при переходах угод по етапах.",
      });

  setChildren(container, formWrap, el("div", { className: "panel" }, [toolbar, body]));
}

/* --- 4. READ-ONLY ПРОЄКЦІЯ КАТАЛОГУ PIM У CRM --- */

export async function renderCatalogView(container, ctx) {
  const res = await crmApi.listCatalog({ q: crmState.catalogQuery });
  const products = res.products || [];

  const searchInput = el("input", {
    className: "input",
    attrs: {
      type: "search",
      placeholder: "Назва, категорія або SKU...",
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
              catalogStatusPill(p.status),
            ]),
            el("strong", { text: p.name }),
            el("div", { className: "muted", text: `${p.category_name} · ${p.brand}` }),
            el(
              "div",
              { className: "mini-list" },
              (p.variants || []).slice(0, 6).map((v) =>
                el("div", { className: "mini-row mini-row--sku" }, [
                  el("span", { className: "mono catalog-sku-code", text: `${v.sku} (${v.size})` }),
                  el("span", {
                    className: "tabular muted catalog-sku-meta",
                    text: `${formatMoney(v.unit_price)} · ${v.total_available_qty}\u00a0шт`,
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

  setChildren(container, el("div", { className: "panel" }, [toolbar, body]));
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
    {
      className: "subtabs",
      attrs: { role: "tablist", "aria-label": "Розділи довідників CRM" },
    },
    tabs.map(([key, label], idx) => {
      const isActive = crmState.settingsTab === key;
      return el("button", {
        className: isActive ? "subtab is-active" : "subtab",
        text: label,
        attrs: {
          type: "button",
          role: "tab",
          id: `settings-tab-${key}`,
          "aria-selected": isActive ? "true" : "false",
          "aria-controls": `settings-panel-${key}`,
        },
        on: {
          click: () => {
            crmState.settingsTab = key;
            ctx.reloadView();
          },
          keydown: (e) => {
            if (e.key !== "ArrowRight" && e.key !== "ArrowLeft") return;
            e.preventDefault();
            const dir = e.key === "ArrowRight" ? 1 : -1;
            const nextKey = tabs[(idx + dir + tabs.length) % tabs.length][0];
            crmState.settingsTab = nextKey;
            ctx.reloadView();
          },
        },
      });
    }),
  );

  let content;
  if (crmState.settingsTab === "teams") {
    content = el(
      "div",
      { className: "mini-list" },
      (meta.teams || []).map((t) =>
        el("div", { className: "mini-row" }, [
          el("div", { className: "mini-row__main" }, [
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
          el("div", { className: "mini-row__main" }, [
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
      { className: "select", attrs: { "aria-label": "Категорія тегу" } },
      ["segment", "interest", "risk", "b2b", "vip", "campaign"].map((c) =>
        el("option", { text: labelTagCategory(c), attrs: { value: c } }),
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
              el("span", { className: "pill", text: labelTagCategory(tg.category) }),
              el(
                "button",
                {
                  className: "btn btn--ghost btn--sm btn--danger-ghost",
                  attrs: {
                    type: "button",
                    title: `Видалити тег ${tg.name}`,
                    "aria-label": `Видалити тег ${tg.name}`,
                  },
                  on: { click: () => openDeleteTagModal(tg, ctx) },
                },
                [createIcon("trash", { size: 13 })],
              ),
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
          el("div", { className: "mini-row__main" }, [
            el("strong", { text: tpl.name }),
            el("div", {
              className: "muted mono",
              text: `${tpl.template_key} · ${tpl.subject_template}`,
            }),
          ]),
          el("span", { className: "pill pill--ok", text: labelChannel(tpl.channel) }),
        ]),
      ),
    );
  }

  const tabPanel = el(
    "div",
    {
      attrs: {
        role: "tabpanel",
        id: `settings-panel-${crmState.settingsTab}`,
        "aria-labelledby": `settings-tab-${crmState.settingsTab}`,
      },
    },
    [content],
  );

  setChildren(container, el("div", { className: "panel" }, [tabBar, tabPanel]));
}

function openDeleteTagModal(tag, ctx) {
  const errorBox = el("div", { className: "alert-error hidden" });
  const confirmBtn = el(
    "button",
    {
      className: "btn btn--danger btn--sm",
      attrs: { type: "button" },
    },
    [createIcon("trash", { size: 13 }), "Видалити тег"],
  );

  let modal;

  confirmBtn.addEventListener("click", async () => {
    errorBox.classList.add("hidden");
    confirmBtn.disabled = true;
    try {
      await crmApi.deleteTag(tag.id);
      showToast(`Тег «${tag.name}» видалено`);
      modal.close();
      await ctx.reloadView();
    } catch (err) {
      errorBox.textContent = err.message || "Не вдалося видалити тег";
      errorBox.classList.remove("hidden");
      confirmBtn.disabled = false;
    }
  });

  const usageNote =
    Number(tag.usage_count || 0) > 0
      ? `Тег зараз прив'язано до ${tag.usage_count} клієнт(ів) — зв'язки буде автоматично знято з усіх карток.`
      : "Тег не прив'язано до жодного клієнта.";

  modal = openCrmModal({
    eyebrow: "ДОВІДНИК ТЕГІВ 3NF · ПІДТВЕРДЖЕННЯ",
    title: `Видалити тег «${tag.name}»?`,
    size: "sm",
    body: el("div", { className: "form-stack" }, [
      el("p", {
        className: "muted",
        text: `Slug: #${tag.slug} · Категорія: ${labelTagCategory(tag.category)}. ${usageNote}`,
      }),
      errorBox,
    ]),
    footer: [
      el("span", { className: "toolbar__spacer" }),
      el("button", {
        className: "btn btn--ghost btn--sm",
        text: "Скасувати",
        attrs: { type: "button" },
        on: { click: () => modal.close() },
      }),
      confirmBtn,
    ],
  });
}
