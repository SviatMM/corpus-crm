/* Централізований стан автономного інтерфейсу CORPUS CRM */

import { createIcon } from "./icons.js?v=20261215b";

export const STORAGE_TOKEN_KEY = "cc_operator_token";
export const STORAGE_THEME_KEY = "corpus_crm_theme";

function readInitialTheme() {
  const saved =
    localStorage.getItem(STORAGE_THEME_KEY) || localStorage.getItem("cc_theme");
  return saved === "light" ? "light" : "dark";
}

export const VIEW_META = {
  dashboard: {
    title: "Огляд",
    subtitle: "Операційний центр · Живі KPI, замовлення та пріоритетні черги",
  },
  orders: {
    title: "Замовлення",
    subtitle: "Read-Only CQRS-проєкція замовлень із вітрини та POS CORPUS TERRAE",
  },
  customers: {
    title: "Клієнти 360°",
    subtitle: "База контактів, LTV/AOV, VIP-лояльність, теги й нотатки",
  },
  tickets: {
    title: "Тікети підтримки",
    subtitle: "Split-Pane Inbox звернень покупців із вітрини CORPUS TERRAE",
  },
  back_in_stock: {
    title: "Back-in-Stock",
    subtitle: "Попит клієнтів на відсутні SKU та автоматичні сповіщення",
  },
  communications: {
    title: "Комунікації",
    subtitle: "Журнал автоматичних і ручних листів / in-app сповіщень",
  },
  deals: {
    title: "Воронки",
    subtitle:
      "Перемикач воронок · Продажі, Посилки (Замовлення) та Поставки / Погрузки",
  },
  companies: {
    title: "Компанії B2B",
    subtitle: "Шоуруми, концепт-стори, стилісти та оптові партнери",
  },
  tasks: {
    title: "Задачі й SLA",
    subtitle: "Нагадування, дедлайни та ескалація керівнику",
  },
  catalog: {
    title: "Каталог (Read-Only)",
    subtitle: "Локальна проєкція товарів і SKU з corpus-store",
  },
  settings: {
    title: "Команди, Ролі й Шаблони",
    subtitle: "3NF довідники, команди CRM, 5 ролей і шаблони листів",
  },
};

export const crmState = {
  token: localStorage.getItem(STORAGE_TOKEN_KEY) || "",
  theme: readInitialTheme(),
  operator: null,
  overview: null,
  activeView: "dashboard",
  loadSeq: 0,

  // Фільтри операційних екранів
  orderQuery: "",
  orderStatus: "",
  orderChannel: "",
  orderOffset: 0,
  orderLimit: 50,

  customerQuery: "",
  customerTier: "",
  customerSegment: "",
  customerSort: "ltv_desc",
  cachedCustomers: [],

  ticketStatus: "",
  ticketPriority: "",
  ticketSearch: "",
  selectedTicketId: null,

  bisStatus: "",

  commChannel: "",
  commTemplate: "",
  commQuery: "",

  // 360° Drawer
  activeCustomerId: null,
  drawerTab: "orders",

  // Комерція й довідники
  pipelineBoardMode: "sales",
  activePipelineCode: "vip_styling",
  selectedDealId: null,
  parcelQuery: "",
  parcelChannel: "",
  supplyKindFilter: "",
  supplyStatusFilter: "",
  supplyDestFilter: "",
  supplyQuery: "",
  selectedShipmentId: null,
  companyQuery: "",
  taskFilter: "",
  catalogQuery: "",
  settingsTab: "teams",
};

export function applyTheme(theme) {
  const next = theme === "light" ? "light" : "dark";
  crmState.theme = next;
  localStorage.setItem(STORAGE_THEME_KEY, next);
  document.documentElement.setAttribute("data-theme", next);

  const label = next === "dark" ? "Світла" : "Темна";
  const iconName = next === "dark" ? "sun" : "moon";
  for (const btnId of ["btn-theme-toggle", "login-theme-toggle"]) {
    const btn = document.getElementById(btnId);
    if (!btn) continue;
    btn.replaceChildren(
      createIcon(iconName, { size: 14 }),
      document.createTextNode(label),
    );
  }
}
