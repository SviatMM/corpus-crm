/* Екран Тікети підтримки — Split-Pane Support Inbox із швидкими відповідями */

import { crmApi } from "../api.js?v=20261215b";
import {
  el,
  formatDate,
  formatInlineCurrencyNodes,
  labelPriority,
  labelSenderType,
  labelTicketCategory,
  labelTicketStatus,
  priorityPill,
  setChildren,
  showToast,
  ticketStatusPill,
  tierPill,
} from "../dom.js?v=20261215b";
import { createIcon } from "../icons.js?v=20261215b";
import { crmState } from "../state.js?v=20261215b";

const QUICK_REPLIES = [
  {
    label: "Уточнюємо на складі",
    body: "Дякуємо за звернення! Ми вже перевіряємо статус вашого замовлення на складі WH-KYIV-HUB і повернемося з деталями найближчим часом.",
  },
  {
    label: "ТТН оновлено",
    body: "Відправлення передано перевізнику, номер накладної доступний у вашому особистому кабінеті CORPUS TERRAE.",
  },
  {
    label: "Запрошення на примірку",
    body: "Можемо зарезервувати потрібний розмір у найближчому просторі CORPUS TERRAE для персональної примірки. Підкажіть, яке місто вам зручне.",
  },
];

export async function renderTicketsView(container, ctx) {
  const res = await crmApi.listTickets({
    status: crmState.ticketStatus,
    priority: crmState.ticketPriority,
  });
  let tickets = res.tickets || [];

  const q = crmState.ticketSearch.trim().toLowerCase();
  if (q) {
    tickets = tickets.filter(
      (t) =>
        String(t.subject).toLowerCase().includes(q) ||
        String(t.customer_name).toLowerCase().includes(q) ||
        String(t.customer_email).toLowerCase().includes(q) ||
        String(t.id) === q,
    );
  }

  const searchInput = el("input", {
    className: "input",
    attrs: {
      type: "search",
      placeholder: "Тема, #ID або клієнт...",
      value: crmState.ticketSearch,
    },
    on: {
      input: () => {
        crmState.ticketSearch = searchInput.value;
      },
      keydown: (e) => {
        if (e.key === "Enter") ctx.reloadView();
      },
    },
  });

  const statusSel = el(
    "select",
    {
      className: "select",
      attrs: { "aria-label": "Фільтр статусу тікетів" },
      on: {
        change: () => {
          crmState.ticketStatus = statusSel.value;
          ctx.reloadView();
        },
      },
    },
    ["", "open", "in_progress", "waiting_customer", "resolved", "closed"].map((st) =>
      el("option", {
        text: st ? labelTicketStatus(st) : "Усі статуси",
        attrs: { value: st, selected: crmState.ticketStatus === st },
      }),
    ),
  );

  const prioritySel = el(
    "select",
    {
      className: "select",
      attrs: { "aria-label": "Фільтр пріоритету тікетів" },
      on: {
        change: () => {
          crmState.ticketPriority = prioritySel.value;
          ctx.reloadView();
        },
      },
    },
    ["", "urgent", "high", "normal", "low"].map((pr) =>
      el("option", {
        text: pr ? labelPriority(pr) : "Усі пріоритети",
        attrs: { value: pr, selected: crmState.ticketPriority === pr },
      }),
    ),
  );

  const filterBtn = el("button", {
    className: "btn btn--outline btn--sm",
    text: "Фільтр",
    attrs: { type: "button" },
    on: { click: () => ctx.reloadView() },
  });

  const toolbar = el("div", { className: "toolbar" }, [
    searchInput,
    statusSel,
    prioritySel,
    filterBtn,
    el("span", {
      className: "pill pill--info toolbar__spacer tabular",
      text: `У черзі: ${tickets.length}`,
    }),
  ]);

  if (!tickets.length) {
    setChildren(
      container,
      el("div", { className: "panel" }, [
        toolbar,
        el("div", {
          className: "empty-state",
          text: "Тікетів підтримки за цими фільтрами немає.",
        }),
      ]),
    );
    return;
  }

  // Визначаємо активний тікет у правій панелі
  let activeTicket = tickets.find((t) => t.id === crmState.selectedTicketId);
  if (!activeTicket) {
    activeTicket = tickets[0];
    crmState.selectedTicketId = activeTicket.id;
  }

  const leftList = el(
    "div",
    { className: "inbox-list" },
    tickets.map((t) =>
      el(
        "button",
        {
          className:
            t.id === activeTicket.id ? "inbox-item is-selected" : "inbox-item",
          attrs: { type: "button" },
          on: {
            click: () => {
              crmState.selectedTicketId = t.id;
              ctx.reloadView();
            },
          },
        },
        [
          el("div", { className: "badge-row" }, [
            el("strong", { text: `#${t.id}` }),
            ticketStatusPill(t.status),
            priorityPill(t.priority),
            t.customer_tier === "vip" ? tierPill("vip") : null,
          ]),
          el("div", { text: t.subject }),
          el("div", {
            className: "muted",
            text: `${t.customer_name} · ${(t.messages || []).length} повід. · ${formatDate(t.updated_at)}`,
          }),
        ],
      ),
    ),
  );

  const rightDetail = buildTicketDetail(activeTicket, ctx);

  setChildren(
    container,
    toolbar,
    el("div", { className: "split-inbox" }, [leftList, rightDetail]),
  );
}

function buildTicketDetail(t, ctx) {
  const statusSelect = el(
    "select",
    {
      className: "select",
      attrs: { "aria-label": "Статус тікета" },
      on: {
        change: async () => {
          try {
            await crmApi.updateTicket(t.id, {
              status: statusSelect.value,
              assign_to_me: true,
            });
            showToast(`Статус тікета #${t.id}: ${labelTicketStatus(statusSelect.value)}`);
            ctx.reloadView();
          } catch (err) {
            showToast(err.message);
          }
        },
      },
    },
    ["open", "in_progress", "waiting_customer", "resolved", "closed"].map((st) =>
      el("option", {
        text: labelTicketStatus(st),
        attrs: { value: st, selected: t.status === st },
      }),
    ),
  );

  const prioritySelect = el(
    "select",
    {
      className: "select",
      attrs: { "aria-label": "Пріоритет тікета" },
      on: {
        change: async () => {
          try {
            await crmApi.updateTicket(t.id, { priority: prioritySelect.value });
            showToast(`Пріоритет тікета #${t.id}: ${labelPriority(prioritySelect.value)}`);
            ctx.reloadView();
          } catch (err) {
            showToast(err.message);
          }
        },
      },
    },
    ["low", "normal", "high", "urgent"].map((pr) =>
      el("option", {
        text: labelPriority(pr),
        attrs: { value: pr, selected: t.priority === pr },
      }),
    ),
  );

  const claimBtn = el("button", {
    className: "btn btn--outline btn--sm",
    text: "Взяти на себе",
    attrs: { type: "button" },
    on: {
      click: async () => {
        try {
          await crmApi.updateTicket(t.id, { assign_to_me: true });
          showToast(`Тікет #${t.id} призначено на вас`);
          ctx.reloadView();
        } catch (err) {
          showToast(err.message);
        }
      },
    },
  });

  const replyInput = el("textarea", {
    className: "textarea",
    attrs: {
      rows: "3",
      placeholder: "Напишіть відповідь клієнту (потрапить у кабінет і журнал комунікацій)...",
    },
  });

  const internalCheckbox = el("input", {
    className: "internal-note-toggle__input",
    attrs: { type: "checkbox" },
  });

  const replyHint = el("span", {
    className: "muted",
    text: "Відповідь автоматично переводить тікет у статус «Очікує клієнта» і логується в комунікаціях.",
  });

  const sendBtn = el("button", {
    className: "btn btn--primary",
    text: "Надіслати відповідь",
    attrs: { type: "button" },
    on: {
      click: async () => {
        const text = replyInput.value.trim();
        if (!text) return;
        const isInternal = internalCheckbox.checked;
        sendBtn.disabled = true;
        try {
          await crmApi.replyTicket(t.id, text, { isInternalNote: isInternal });
          showToast(
            isInternal
              ? `Внутрішню нотатку в тікеті #${t.id} збережено`
              : `Відповідь у тікет #${t.id} надіслано`,
          );
          ctx.reloadView();
        } catch (err) {
          showToast(err.message);
          sendBtn.disabled = false;
        }
      },
    },
  });

  const internalToggleLabel = el("label", { className: "internal-note-toggle" }, [
    internalCheckbox,
    el("span", { className: "internal-note-toggle__track", attrs: { "aria-hidden": "true" } }),
    createIcon("lock", { size: 13 }),
    el("span", { text: "Внутрішня нотатка (лише для команди)" }),
  ]);

  internalCheckbox.addEventListener("change", () => {
    const isInternal = internalCheckbox.checked;
    internalToggleLabel.classList.toggle("is-active", isInternal);
    replyInput.classList.toggle("textarea--internal", isInternal);
    replyInput.setAttribute(
      "placeholder",
      isInternal
        ? "Напишіть внутрішню нотатку для команди CRM (клієнт її не побачить)..."
        : "Напишіть відповідь клієнту (потрапить у кабінет і журнал комунікацій)...",
    );
    replyHint.textContent = isInternal
      ? "Внутрішня нотатка видима лише операторам CRM — не надсилається клієнту і не змінює статус тікета."
      : "Відповідь автоматично переводить тікет у статус «Очікує клієнта» і логується в комунікаціях.";
    sendBtn.textContent = isInternal ? "Зберегти нотатку" : "Надіслати відповідь";
  });

  const quickReplyRow = el(
    "div",
    { className: "quick-replies" },
    QUICK_REPLIES.map((qr) =>
      el("button", {
        className: "btn btn--ghost btn--sm",
        text: `+ ${qr.label}`,
        attrs: { type: "button" },
        on: {
          click: () => {
            replyInput.value = qr.body;
            replyInput.focus();
          },
        },
      }),
    ),
  );

  return el("section", { className: "inbox-detail" }, [
    el("div", { className: "panel-head" }, [
      el("div", {}, [
        el("h3", { text: `#${t.id} · ${t.subject}` }),
        el("div", { className: "muted" }, [
          el("button", {
            className: "btn btn--ghost btn--sm",
            text: `${t.customer_name} (${t.customer_email})`,
            attrs: { type: "button" },
            on: { click: () => ctx.openCustomer360(t.customer_id) },
          }),
          t.external_order_id ? " · " : null,
          t.external_order_id
            ? el("button", {
                className: "link-btn mono",
                text: `Замовлення №${t.external_order_id}`,
                attrs: { type: "button" },
                on: { click: () => ctx.openOrderDetail(t.external_order_id) },
              })
            : null,
        ]),
      ]),
      el("div", { className: "badge-row" }, [
        tierPill(t.customer_tier),
        el("span", { className: "pill", text: labelTicketCategory(t.category) }),
        el("span", {
          className: "pill",
          text: `Відп.: ${t.assigned_operator_name || "не призначено"}`,
        }),
      ]),
    ]),
    el("div", { className: "toolbar" }, [statusSelect, prioritySelect, claimBtn]),
    el(
      "div",
      { className: "thread-box" },
      (t.messages || []).map((m) => {
        const isInternal = Boolean(m.is_internal_note);
        return el(
          "div",
          {
            className: isInternal
              ? "msg-bubble msg-bubble--internal"
              : `msg-bubble msg-bubble--${m.sender_type}`,
          },
          [
            el("div", { className: "msg-bubble__meta" }, [
              el("span", { className: "msg-bubble__author" }, [
                el("span", { text: `${m.sender_name} · ${labelSenderType(m.sender_type)}` }),
                isInternal
                  ? el("span", { className: "pill pill--vip" }, [
                      createIcon("lock", { size: 11 }),
                      el("span", { text: "Внутрішня нотатка" }),
                    ])
                  : null,
              ]),
              el("span", { className: "tabular", text: formatDate(m.created_at) }),
            ]),
            el("div", {}, formatInlineCurrencyNodes(m.body)),
          ],
        );
      }),
    ),
    quickReplyRow,
    el("div", { className: "form-stack" }, [
      el("div", { className: "badge-row" }, [internalToggleLabel]),
      replyInput,
      el("div", { className: "badge-row" }, [
        replyHint,
        el("span", { className: "toolbar__spacer" }),
        sendBtn,
      ]),
    ]),
  ]);
}
