/* Екран Тікети підтримки — Split-Pane Support Inbox із швидкими відповідями */

import { crmApi } from "../api.js";
import {
  el,
  formatDate,
  priorityPill,
  showToast,
  ticketStatusPill,
  tierPill,
} from "../dom.js";
import { crmState } from "../state.js";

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
      placeholder: "Пошук тікета за темою, #ID або клієнтом...",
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
      on: {
        change: () => {
          crmState.ticketStatus = statusSel.value;
          ctx.reloadView();
        },
      },
    },
    ["", "open", "in_progress", "waiting_customer", "resolved", "closed"].map((st) =>
      el("option", {
        text: st || "Усі статуси",
        attrs: { value: st, selected: crmState.ticketStatus === st },
      }),
    ),
  );

  const prioritySel = el(
    "select",
    {
      className: "select",
      on: {
        change: () => {
          crmState.ticketPriority = prioritySel.value;
          ctx.reloadView();
        },
      },
    },
    ["", "urgent", "high", "normal", "low"].map((pr) =>
      el("option", {
        text: pr || "Усі пріоритети",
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
    container.replaceChildren(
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

  container.replaceChildren(
    toolbar,
    el("div", { className: "split-inbox" }, [leftList, rightDetail]),
  );
}

function buildTicketDetail(t, ctx) {
  const statusSelect = el(
    "select",
    {
      className: "select",
      on: {
        change: async () => {
          try {
            await crmApi.updateTicket(t.id, {
              status: statusSelect.value,
              assign_to_me: true,
            });
            showToast(`Статус тікета #${t.id} → ${statusSelect.value}`);
            ctx.reloadView();
          } catch (err) {
            showToast(err.message);
          }
        },
      },
    },
    ["open", "in_progress", "waiting_customer", "resolved", "closed"].map((st) =>
      el("option", { text: st, attrs: { value: st, selected: t.status === st } }),
    ),
  );

  const prioritySelect = el(
    "select",
    {
      className: "select",
      on: {
        change: async () => {
          try {
            await crmApi.updateTicket(t.id, { priority: prioritySelect.value });
            showToast(`Пріоритет тікета #${t.id} → ${prioritySelect.value}`);
            ctx.reloadView();
          } catch (err) {
            showToast(err.message);
          }
        },
      },
    },
    ["low", "normal", "high", "urgent"].map((pr) =>
      el("option", { text: pr, attrs: { value: pr, selected: t.priority === pr } }),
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
    attrs: { rows: "3", placeholder: "Напишіть відповідь клієнту (потрапить у кабінет і crm_communications)..." },
  });

  const sendBtn = el("button", {
    className: "btn btn--primary",
    text: "Надіслати відповідь",
    attrs: { type: "button" },
    on: {
      click: async () => {
        const text = replyInput.value.trim();
        if (!text) return;
        sendBtn.disabled = true;
        try {
          await crmApi.replyTicket(t.id, text);
          showToast(`Відповідь у тікет #${t.id} надіслано`);
          ctx.reloadView();
        } catch (err) {
          showToast(err.message);
          sendBtn.disabled = false;
        }
      },
    },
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
          t.external_order_id ? ` · Замовлення №${t.external_order_id}` : "",
        ]),
      ]),
      el("div", { className: "badge-row" }, [
        tierPill(t.customer_tier),
        el("span", { className: "pill", text: t.category }),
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
      (t.messages || []).map((m) =>
        el("div", { className: `msg-bubble msg-bubble--${m.sender_type}` }, [
          el("div", { className: "msg-bubble__meta" }, [
            el("span", { text: `${m.sender_name} (${m.sender_type})` }),
            el("span", { text: formatDate(m.created_at) }),
          ]),
          el("div", { text: m.body }),
        ]),
      ),
    ),
    quickReplyRow,
    el("div", { className: "form-stack" }, [
      replyInput,
      el("div", { className: "badge-row" }, [
        el("span", {
          className: "muted",
          text: "Відповідь автоматично переводить тікет у waiting_customer і логується в комунікаціях.",
        }),
        el("span", { className: "toolbar__spacer" }),
        sendBtn,
      ]),
    ]),
  ]);
}
