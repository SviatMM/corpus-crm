/* Безпечний DOM-білдер CORPUS CRM (Zero DOM XSS), українські форматери і бейджі */

import { createIcon } from "./icons.js?v=20261215b";

export const ASSET_VERSION = "20261215b";

export function el(tag, opts = {}, children = []) {
  const node = document.createElement(tag);
  if (opts.className) node.className = opts.className;
  if (opts.text !== undefined && opts.text !== null) {
    node.textContent = String(opts.text);
  }
  if (opts.style && typeof opts.style === "object") {
    for (const [prop, val] of Object.entries(opts.style)) {
      node.style[prop] = val;
    }
  }
  if (opts.attrs) {
    for (const [key, val] of Object.entries(opts.attrs)) {
      if (val === undefined || val === null || val === false) continue;
      if (val === true) node.setAttribute(key, "");
      else node.setAttribute(key, String(val));
    }
  }
  if (opts.on) {
    for (const [ev, handler] of Object.entries(opts.on)) {
      node.addEventListener(ev, handler);
    }
  }
  for (const child of Array.isArray(children) ? children : [children]) {
    if (child === null || child === undefined || child === false) continue;
    node.appendChild(
      typeof child === "string" || typeof child === "number"
        ? document.createTextNode(String(child))
        : child,
    );
  }
  return node;
}

export function setChildren(parent, ...items) {
  if (!parent) return;
  const flat = [];
  for (const item of items) {
    if (Array.isArray(item)) {
      for (const sub of item) {
        if (sub !== null && sub !== undefined && sub !== false) flat.push(sub);
      }
    } else if (item !== null && item !== undefined && item !== false) {
      flat.push(item);
    }
  }
  parent.replaceChildren(...flat);
}

export function formatMoney(amount) {
  const num = Number(amount || 0);
  const formatted = num
    .toLocaleString("uk-UA", {
      minimumFractionDigits: 2,
      maximumFractionDigits: 2,
    })
    .replace(/ /g, "\u00a0");
  return `${formatted}\u00a0₴`;
}

export function formatDate(iso) {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return String(iso);
  return d.toLocaleString("uk-UA", {
    day: "2-digit",
    month: "2-digit",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

export function initials(nameOrEmail) {
  const clean = String(nameOrEmail || "CR").trim();
  const parts = clean.split(/\s+/).filter(Boolean);
  if (parts.length >= 2) {
    return (parts[0][0] + parts[1][0]).toUpperCase();
  }
  return clean.slice(0, 2).toUpperCase();
}

/* --- Централізований словник українських назв статусів, типів та подій --- */

const ORDER_STATUS_LABELS = {
  pending: "Очікує",
  paid: "Оплачено",
  packing: "Пакується",
  shipped: "Відправлено",
  delivered: "Доставлено",
  cancelled: "Скасовано",
  refunded: "Повернено",
  expired: "Прострочено",
  failed: "Помилка",
};

const PAYMENT_STATUS_LABELS = {
  paid: "Оплачено",
  pending: "Очікує оплати",
  failed: "Помилка оплати",
  refunded: "Повернення",
  cancelled: "Скасовано",
  expired: "Прострочено",
};

const CHANNEL_LABELS = {
  web: "Сайт",
  storefront: "Вітрина",
  pos: "Магазин (POS)",
  showroom: "Шоурум",
  phone: "Телефон",
  b2b: "B2B",
  email: "Email",
  in_app: "У кабінеті",
  sms: "SMS",
  telegram: "Telegram",
};

const TIER_LABELS = {
  vip: "VIP",
  standard: "Стандарт",
};

const SEGMENT_LABELS = {
  vip: "VIP",
  active: "Активний",
  at_risk: "У зоні ризику",
  new: "Новий",
};

const LIFECYCLE_LABELS = {
  lead: "Лід",
  prospect: "Потенційний",
  customer: "Покупець",
  vip: "VIP",
  evangelist: "Амбасадор",
  churned: "Неактивний",
};

const TICKET_STATUS_LABELS = {
  open: "Відкритий",
  in_progress: "У роботі",
  waiting_customer: "Очікує клієнта",
  resolved: "Вирішено",
  closed: "Закрито",
};

const PRIORITY_LABELS = {
  urgent: "Терміновий",
  high: "Високий",
  normal: "Звичайний",
  low: "Низький",
};

const TICKET_CATEGORY_LABELS = {
  order: "Замовлення",
  delivery: "Доставка",
  sizing: "Розмір / Посадка",
  payment: "Оплата",
  return: "Повернення",
  other: "Інше",
};

const SENDER_TYPE_LABELS = {
  customer: "Клієнт",
  operator: "Оператор",
  system: "Система",
};

const EVENT_TEMPLATE_LABELS = {
  order_created: "Замовлення створено",
  payment_succeeded: "Оплату підтверджено",
  order_refunded: "Повернення коштів",
  order_status_updated: "Оновлення статусу",
  receipt_issued: "Фіскальний чек",
  vip_welcome: "Вітання VIP",
  vip_upgrade: "Підвищення до VIP",
  back_in_stock: "Знову в наявності",
  ticket_reply: "Відповідь у тікеті",
  deal_followup: "Супровід угоди",
};

const ACTIVITY_TYPE_LABELS = {
  order_event: "Подія замовлення",
  stage_change: "Зміна етапу",
  vip_upgrade: "VIP-статус",
  call: "Дзвінок",
  meeting: "Зустріч",
  fitting: "Примірка",
  email: "Лист",
  system: "Система",
};

const COMM_STATUS_LABELS = {
  sent: "Надіслано",
  queued: "У черзі",
  pending: "Очікує",
  failed: "Помилка",
  delivered: "Доставлено",
};

const BIS_STATUS_LABELS = {
  active: "Очікує",
  notified: "Сповіщено",
  cancelled: "Скасовано",
};

const COMPANY_TYPE_LABELS = {
  concept_store: "Концепт-стор",
  showroom: "Шоурум",
  corporate: "Корпоративний",
  media_stylist: "Медіа / Стиліст",
  partner: "Партнер",
};

const COMPANY_STATUS_LABELS = {
  prospect: "Потенційний",
  active: "Активний",
  paused: "Призупинено",
  inactive: "Неактивний",
};

const TASK_STATUS_LABELS = {
  todo: "До виконання",
  in_progress: "У роботі",
  overdue: "Прострочено",
  done: "Виконано",
  cancelled: "Скасовано",
};

const TASK_TYPE_LABELS = {
  follow_up: "Повторний контакт",
  call: "Дзвінок",
  email: "Лист",
  fitting: "Примірка",
  b2b_proposal: "B2B-пропозиція",
  escalation: "Ескалація",
  other: "Інше",
};

const PIPELINE_TYPE_LABELS = {
  b2c_vip: "B2C VIP",
  b2b_wholesale: "B2B Опт",
  preorder: "Передзамовлення",
  retention: "Утримання",
  custom: "Кастомна",
};

const STAGE_TYPE_LABELS = {
  open: "Відкритий",
  won: "Успішний",
  lost: "Закритий",
};

const SUPPLY_STATUS_LABELS = {
  draft: "Чернетка",
  ordered: "Замовлено",
  created: "Створено",
  in_transit: "У дорозі",
  received: "Прийнято",
  cancelled: "Скасовано",
};

const CATALOG_STATUS_LABELS = {
  published: "Опубліковано",
  draft: "Чернетка",
  in_review: "На перевірці",
  archived: "В архіві",
};

const TAG_CATEGORY_LABELS = {
  segment: "Сегмент",
  interest: "Інтерес",
  risk: "Ризик",
  b2b: "B2B",
  vip: "VIP",
  campaign: "Кампанія",
};

const OPERATOR_ROLE_LABELS = {
  admin: "Адміністратор",
  sales_lead: "Керівник продажів",
  lead: "Керівник",
  manager: "Менеджер",
  support: "Підтримка",
  analyst: "Аналітик",
};

const LEAD_SOURCE_LABELS = {
  storefront: "Вітрина",
  pos: "Магазин (POS)",
  instagram: "Instagram",
  showroom: "Шоурум",
  referral: "Рекомендація",
  b2b: "B2B",
  other: "Інше",
};

function lookupLabel(map, raw, fallback = "—") {
  if (!raw) return fallback;
  const key = String(raw).trim().toLowerCase();
  return map[key] || String(raw);
}

export function labelOrderStatus(v) {
  return lookupLabel(ORDER_STATUS_LABELS, v, "Очікує");
}
export function labelPaymentStatus(v) {
  return lookupLabel(PAYMENT_STATUS_LABELS, v, "Очікує оплати");
}
export function labelChannel(v) {
  return lookupLabel(CHANNEL_LABELS, v, "Сайт");
}
export function labelTier(v) {
  return lookupLabel(TIER_LABELS, v, "Стандарт");
}
export function labelSegment(v) {
  return lookupLabel(SEGMENT_LABELS, v, "Новий");
}
export function labelLifecycleStage(v) {
  return lookupLabel(LIFECYCLE_LABELS, v, "Покупець");
}
export function labelTicketStatus(v) {
  return lookupLabel(TICKET_STATUS_LABELS, v, "Відкритий");
}
export function labelPriority(v) {
  return lookupLabel(PRIORITY_LABELS, v, "Звичайний");
}
export function labelTicketCategory(v) {
  return lookupLabel(TICKET_CATEGORY_LABELS, v, "Інше");
}
export function labelSenderType(v) {
  return lookupLabel(SENDER_TYPE_LABELS, v, "Система");
}
export function labelEventOrTemplate(v) {
  return lookupLabel(EVENT_TEMPLATE_LABELS, v, "Подія");
}
export function labelActivityType(v) {
  return lookupLabel(ACTIVITY_TYPE_LABELS, v, "Подія");
}
export function labelCommStatus(v) {
  return lookupLabel(COMM_STATUS_LABELS, v, "Надіслано");
}
export function labelBisStatus(v) {
  return lookupLabel(BIS_STATUS_LABELS, v, "Очікує");
}
export function labelCompanyType(v) {
  return lookupLabel(COMPANY_TYPE_LABELS, v, "Шоурум");
}
export function labelCompanyStatus(v) {
  return lookupLabel(COMPANY_STATUS_LABELS, v, "Активний");
}
export function labelTaskStatus(v) {
  return lookupLabel(TASK_STATUS_LABELS, v, "До виконання");
}
export function labelTaskType(v) {
  return lookupLabel(TASK_TYPE_LABELS, v, "Задача");
}
export function labelPipelineType(v) {
  return lookupLabel(PIPELINE_TYPE_LABELS, v, "Воронка");
}
export function labelStageType(v) {
  return lookupLabel(STAGE_TYPE_LABELS, v, "Відкритий");
}
export function labelSupplyStatus(v) {
  return lookupLabel(SUPPLY_STATUS_LABELS, v, "Створено");
}
export function labelCatalogStatus(v) {
  return lookupLabel(CATALOG_STATUS_LABELS, v, "Опубліковано");
}
export function labelTagCategory(v) {
  return lookupLabel(TAG_CATEGORY_LABELS, v, "Тег");
}
export function labelOperatorRole(v) {
  return lookupLabel(OPERATOR_ROLE_LABELS, v, "Оператор");
}
export function labelLeadSource(v) {
  return lookupLabel(LEAD_SOURCE_LABELS, v, "B2B");
}

/* Форматування сирих сум виду "45400.00 UAH" і статусів у тексті таймлайну / комунікацій */
const UAH_AMOUNT_RE = /(\d+(?:[\s\u00a0]\d{3})*(?:[.,]\d{1,2})?)\s*UAH\b/gi;
const QUOTED_STATUS_RE = /«(pending|paid|packing|shipped|delivered|cancelled|refunded|expired|failed)»/gi;
const COLON_STATUS_RE = /(:\s*)(pending|paid|packing|shipped|delivered|cancelled|refunded|expired|failed)\b/gi;

export function normalizeSystemText(rawText) {
  if (rawText === null || rawText === undefined) return "";
  return String(rawText)
    .replace(QUOTED_STATUS_RE, (_, st) => `«${labelOrderStatus(st)}»`)
    .replace(COLON_STATUS_RE, (_, prefix, st) => `${prefix}${labelOrderStatus(st)}`);
}

export function formatInlineCurrencyNodes(rawText) {
  const text = normalizeSystemText(rawText);
  if (!text) return [];
  const nodes = [];
  let lastIndex = 0;
  UAH_AMOUNT_RE.lastIndex = 0;

  let match;
  while ((match = UAH_AMOUNT_RE.exec(text)) !== null) {
    if (match.index > lastIndex) {
      nodes.push(document.createTextNode(text.slice(lastIndex, match.index)));
    }
    const numeric = Number(match[1].replace(/[\s\u00a0]/g, "").replace(",", "."));
    if (Number.isFinite(numeric)) {
      nodes.push(
        el("span", {
          className: "money-inline",
          text: formatMoney(numeric),
        }),
      );
    } else {
      nodes.push(document.createTextNode(match[0]));
    }
    lastIndex = match.index + match[0].length;
  }

  if (lastIndex < text.length) {
    nodes.push(document.createTextNode(text.slice(lastIndex)));
  }
  return nodes;
}

/* --- Бейджі / Pills --- */

export function tierPill(tier) {
  const isVip = tier === "vip";
  return el("span", {
    className: isVip ? "pill pill--vip" : "pill",
    text: labelTier(tier),
  });
}

export function segmentPill(segment) {
  const map = {
    vip: "pill pill--vip",
    active: "pill pill--ok",
    at_risk: "pill pill--danger",
    new: "pill pill--info",
  };
  return el("span", {
    className: map[segment] || "pill",
    text: labelSegment(segment),
  });
}

export function customerStatusPills(customer) {
  const pills = [];
  const seen = new Set();
  const addOnce = (key, node) => {
    const norm = String(key || "").trim().toLowerCase();
    if (!norm || seen.has(norm)) return;
    seen.add(norm);
    pills.push(node);
  };

  addOnce(labelTier(customer.tier), tierPill(customer.tier));
  if (customer.segment) {
    addOnce(labelSegment(customer.segment), segmentPill(customer.segment));
  }
  return pills;
}

export function ticketStatusPill(status) {
  const cls =
    status === "open"
      ? "pill pill--danger"
      : status === "in_progress" || status === "waiting_customer"
        ? "pill pill--warn"
        : "pill pill--ok";
  return el("span", { className: cls, text: labelTicketStatus(status) });
}

export function priorityPill(priority) {
  const cls =
    priority === "urgent"
      ? "pill pill--danger"
      : priority === "high"
        ? "pill pill--warn"
        : priority === "low"
          ? "pill"
          : "pill pill--info";
  return el("span", { className: cls, text: labelPriority(priority) });
}

export function orderStatusPill(status) {
  const map = {
    delivered: "pill pill--ok",
    paid: "pill pill--ok",
    shipped: "pill pill--info",
    packing: "pill pill--warn",
    pending: "pill pill--warn",
    cancelled: "pill pill--danger",
    refunded: "pill pill--danger",
    failed: "pill pill--danger",
    expired: "pill",
  };
  return el("span", {
    className: map[status] || "pill",
    text: labelOrderStatus(status),
  });
}

export function paymentStatusPill(paymentStatus) {
  const map = {
    paid: "pill pill--ok",
    pending: "pill pill--warn",
    failed: "pill pill--danger",
    refunded: "pill pill--danger",
    cancelled: "pill",
    expired: "pill",
  };
  return el("span", {
    className: map[paymentStatus] || "pill",
    text: labelPaymentStatus(paymentStatus),
  });
}

export function orderAndPaymentPills(orderStatus, paymentStatus) {
  const pills = [orderStatusPill(orderStatus)];
  if (!paymentStatus) return pills;
  const orderLabel = labelOrderStatus(orderStatus).toLowerCase();
  const payLabel = labelPaymentStatus(paymentStatus).toLowerCase();
  if (orderLabel !== payLabel) {
    pills.push(paymentStatusPill(paymentStatus));
  }
  return pills;
}

export function taskStatusPill(status, isOverdue = false) {
  const effective = isOverdue && status !== "done" ? "overdue" : status;
  const cls =
    effective === "done"
      ? "pill pill--ok"
      : effective === "overdue"
        ? "pill pill--danger"
        : effective === "in_progress"
          ? "pill pill--warn"
          : "pill";
  return el("span", { className: cls, text: labelTaskStatus(effective) });
}

export function bisStatusPill(status) {
  const cls =
    status === "notified"
      ? "pill pill--ok"
      : status === "active"
        ? "pill pill--warn"
        : "pill";
  return el("span", { className: cls, text: labelBisStatus(status) });
}

export function commStatusPill(status) {
  const cls =
    status === "sent" || status === "delivered"
      ? "pill pill--ok"
      : status === "failed"
        ? "pill pill--danger"
        : "pill pill--warn";
  return el("span", { className: cls, text: labelCommStatus(status) });
}

export function catalogStatusPill(status) {
  const cls =
    status === "published"
      ? "pill pill--ok"
      : status === "in_review"
        ? "pill pill--warn"
        : "pill";
  return el("span", { className: cls, text: labelCatalogStatus(status) });
}

export function supplyStatusPill(status) {
  const cls =
    status === "received"
      ? "pill pill--ok"
      : status === "in_transit"
        ? "pill pill--info"
        : status === "cancelled"
          ? "pill pill--danger"
          : "pill pill--warn";
  return el("span", { className: cls, text: labelSupplyStatus(status) });
}

let toastTimer = null;
export function showToast(message) {
  const box = document.getElementById("toast");
  if (!box) return;
  box.textContent = String(message || "");
  box.classList.remove("hidden");
  if (toastTimer) window.clearTimeout(toastTimer);
  toastTimer = window.setTimeout(() => box.classList.add("hidden"), 3400);
}

/* Кастомний дропдаун у стилі CORPUS TERRAE (0px, Dark/Light parity, без нативного select) */
let activeDropdownClose = null;

export function createCrmDropdown({
  options = [],
  value = "",
  placeholder = "Обрати...",
  ariaLabel = "Вибір зі списку",
  onChange = () => {},
} = {}) {
  const current = options.find((opt) => String(opt.value) === String(value));
  const labelSpan = el("span", {
    className: "crm-dropdown__label",
    text: current ? current.label : placeholder,
  });
  const chevron = el(
    "span",
    { className: "crm-dropdown__chevron" },
    [createIcon("chevron-down", { size: 13 })],
  );

  const trigger = el(
    "button",
    {
      className: "crm-dropdown__trigger",
      attrs: {
        type: "button",
        "aria-haspopup": "listbox",
        "aria-expanded": "false",
        "aria-label": ariaLabel,
      },
    },
    [labelSpan, chevron],
  );

  const menu = el("div", {
    className: "crm-dropdown__menu hidden",
    attrs: { role: "listbox" },
  });

  const wrap = el("div", { className: "crm-dropdown" }, [trigger, menu]);

  const closeMenu = () => {
    menu.classList.add("hidden");
    wrap.classList.remove("is-open");
    trigger.setAttribute("aria-expanded", "false");
    document.removeEventListener("click", onOutsideClick);
    document.removeEventListener("keydown", onEscKey);
    if (activeDropdownClose === closeMenu) {
      activeDropdownClose = null;
    }
  };

  const onOutsideClick = (ev) => {
    if (!wrap.contains(ev.target)) closeMenu();
  };

  const onEscKey = (ev) => {
    if (ev.key === "Escape") closeMenu();
  };

  for (const opt of options) {
    const isSelected = String(opt.value) === String(value);
    const itemBtn = el(
      "button",
      {
        className: isSelected
          ? "crm-dropdown__item is-selected"
          : "crm-dropdown__item",
        attrs: {
          type: "button",
          role: "option",
          "aria-selected": isSelected ? "true" : "false",
        },
        on: {
          click: (ev) => {
            ev.stopPropagation();
            closeMenu();
            if (String(opt.value) !== String(value)) {
              onChange(opt.value);
            }
          },
        },
      },
      [
        el("span", { className: "crm-dropdown__item-text", text: opt.label }),
        opt.meta
          ? el("span", { className: "crm-dropdown__item-meta tabular", text: opt.meta })
          : null,
      ],
    );
    menu.appendChild(itemBtn);
  }

  trigger.addEventListener("click", (ev) => {
    ev.stopPropagation();
    const isOpen = !menu.classList.contains("hidden");
    if (activeDropdownClose && activeDropdownClose !== closeMenu) {
      activeDropdownClose();
    }
    if (isOpen) {
      closeMenu();
      return;
    }
    menu.classList.remove("hidden");
    wrap.classList.add("is-open");
    trigger.setAttribute("aria-expanded", "true");
    activeDropdownClose = closeMenu;
    document.addEventListener("click", onOutsideClick);
    document.addEventListener("keydown", onEscKey);
  });

  return wrap;
}

/* Централізований Zero-XSS стек CENERE-модалок (Escape, backdrop, focus restore) */
const openModalStack = [];

export function hasOpenCrmModal() {
  return openModalStack.length > 0;
}

export function closeTopCrmModal() {
  const top = openModalStack[openModalStack.length - 1];
  if (top) top.close();
}

export function openCrmModal({
  eyebrow = "",
  title = "",
  subtitle = "",
  badges = [],
  size = "md",
  body = null,
  footer = null,
  onClose = null,
} = {}) {
  const previousFocus =
    document.activeElement instanceof HTMLElement ? document.activeElement : null;

  const titleNode = el("h2", { className: "crm-modal__title", text: title });
  const subNode = subtitle
    ? el("p", { className: "crm-modal__subtitle muted", text: subtitle })
    : null;
  const badgesRow = el("div", { className: "badge-row" }, badges);

  const headLeft = el("div", { className: "crm-modal__head-main" }, [
    eyebrow ? el("p", { className: "eyebrow", text: eyebrow }) : null,
    titleNode,
    subNode,
    badges.length ? badgesRow : null,
  ]);

  let closed = false;
  const entry = { close: () => {} };

  const closeBtn = el(
    "button",
    {
      className: "btn btn--ghost btn--sm",
      attrs: { type: "button", "aria-label": "Закрити вікно" },
      on: { click: () => entry.close() },
    },
    [createIcon("close", { size: 16 })],
  );

  const headEl = el("div", { className: "crm-modal__head" }, [headLeft, closeBtn]);
  const bodyEl = el(
    "div",
    { className: "crm-modal__body" },
    body ? (Array.isArray(body) ? body : [body]) : [],
  );
  const footEl = el(
    "div",
    { className: footer ? "crm-modal__foot" : "crm-modal__foot hidden" },
    footer ? (Array.isArray(footer) ? footer : [footer]) : [],
  );

  const sizeClass =
    size === "sm"
      ? "crm-modal crm-modal--sm"
      : size === "lg"
        ? "crm-modal crm-modal--lg"
        : "crm-modal";

  const dialogEl = el(
    "div",
    {
      className: sizeClass,
      attrs: {
        role: "dialog",
        "aria-modal": "true",
        "aria-label": title || eyebrow || "Діалогове вікно CORPUS CRM",
        tabindex: "-1",
      },
      on: { click: (e) => e.stopPropagation() },
    },
    [headEl, bodyEl, footEl],
  );

  const backdropEl = el(
    "div",
    {
      className: "crm-modal-backdrop",
      on: { click: () => entry.close() },
    },
    [dialogEl],
  );

  entry.close = () => {
    if (closed) return;
    closed = true;
    const idx = openModalStack.indexOf(entry);
    if (idx !== -1) openModalStack.splice(idx, 1);
    backdropEl.remove();
    if (typeof onClose === "function") onClose();
    if (previousFocus && document.contains(previousFocus)) {
      previousFocus.focus();
    }
  };

  openModalStack.push(entry);
  document.body.appendChild(backdropEl);
  dialogEl.focus();

  return {
    close: entry.close,
    dialogEl,
    setTitle(nextTitle) {
      titleNode.textContent = String(nextTitle || "");
      dialogEl.setAttribute("aria-label", String(nextTitle || "Діалогове вікно CORPUS CRM"));
    },
    setBadges(nextBadges) {
      const list = Array.isArray(nextBadges) ? nextBadges.filter(Boolean) : [];
      setChildren(badgesRow, list);
      if (list.length && !badgesRow.parentElement) {
        headLeft.appendChild(badgesRow);
      } else if (!list.length && badgesRow.parentElement) {
        badgesRow.remove();
      }
    },
    setBody(...nodes) {
      setChildren(bodyEl, ...nodes);
    },
    setFooter(...nodes) {
      const flat = nodes.flat().filter(Boolean);
      setChildren(footEl, flat);
      footEl.classList.toggle("hidden", flat.length === 0);
    },
  };
}
