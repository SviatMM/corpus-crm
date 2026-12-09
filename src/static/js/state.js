/* Централізований стан автономного інтерфейсу CORPUS CRM */

export const STORAGE_TOKEN_KEY = "cc_operator_token";
export const STORAGE_THEME_KEY = "cc_theme";

export const VIEW_META = {
  dashboard: {
    title: "Дашборд",
    subtitle: "Операційний центр · Живі KPI та пріоритетні черги",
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
    title: "Воронки й Угоди",
    subtitle: "Канбан продажів · 3 кастомні воронки CORPUS CRM",
  },
  companies: {
    title: "B2B Компанії",
    subtitle: "Шоуруми, концепт-стори, стилісти та оптові партнери",
  },
  tasks: {
    title: "Задачі й SLA",
    subtitle: "Нагадування, дедлайни та ескалація керівнику",
  },
  catalog: {
    title: "Каталог PIM (Read-Only)",
    subtitle: "Локальна проєкція товарів і SKU з corpus-store",
  },
  settings: {
    title: "Команди, Ролі й Шаблони",
    subtitle: "3NF довідники, команди CRM, 5 ролей і шаблони листів",
  },
};

export const crmState = {
  token: localStorage.getItem(STORAGE_TOKEN_KEY) || "",
  theme: localStorage.getItem(STORAGE_THEME_KEY) || "light",
  operator: null,
  overview: null,
  activeView: "dashboard",
  loadSeq: 0,

  // Фільтри операційних екранів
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
  drawerTab: "profile",

  // Комерція й довідники
  activePipelineCode: "vip_styling",
  selectedDealId: null,
  companyQuery: "",
  taskFilter: "",
  catalogQuery: "",
  settingsTab: "teams",
};

export function applyTheme(theme) {
  const next = theme === "dark" ? "dark" : "light";
  crmState.theme = next;
  localStorage.setItem(STORAGE_THEME_KEY, next);
  document.documentElement.setAttribute("data-theme", next);

  const label = next === "dark" ? "Світла" : "Темна";
  const topBtn = document.getElementById("btn-theme-toggle");
  const loginBtn = document.getElementById("login-theme-toggle");
  if (topBtn) topBtn.textContent = label;
  if (loginBtn) loginBtn.textContent = label;
}
