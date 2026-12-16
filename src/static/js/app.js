/* Точка входу модульного CORPUS CRM UI: роутер, sidebar, ⌘K Command Palette та auth */

import { crmApi, setUnauthorizedHandler } from "./api.js?v=20261215b";
import {
  closeTopCrmModal,
  el,
  hasOpenCrmModal,
  initials,
  labelOperatorRole,
  setChildren,
  showToast,
  tierPill,
} from "./dom.js?v=20261215b";
import { hydrateStaticIcons } from "./icons.js?v=20261215b";
import { applyTheme, crmState, STORAGE_TOKEN_KEY, VIEW_META } from "./state.js?v=20261215b";
import { renderBackInStockView } from "./views/back_in_stock.js?v=20261215b";
import { renderCommunicationsView } from "./views/communications.js?v=20261215b";
import { openCustomer360Drawer, renderCustomersView } from "./views/customers.js?v=20261215b";
import { renderDashboardView } from "./views/dashboard.js?v=20261215b";
import { openOrderDetailModal, renderOrdersView } from "./views/orders.js?v=20261215b";
import {
  renderCatalogView,
  renderCompaniesView,
  renderDealsView,
  renderSettingsView,
  renderTasksView,
} from "./views/commerce.js?v=20261215b";
import { renderTicketsView } from "./views/tickets.js?v=20261215b";

const VIEW_RENDERERS = {
  dashboard: renderDashboardView,
  orders: renderOrdersView,
  customers: renderCustomersView,
  tickets: renderTicketsView,
  back_in_stock: renderBackInStockView,
  communications: renderCommunicationsView,
  deals: renderDealsView,
  companies: renderCompaniesView,
  tasks: renderTasksView,
  catalog: renderCatalogView,
  settings: renderSettingsView,
};

const ctx = {
  navigate(viewKey) {
    if (!VIEW_RENDERERS[viewKey]) return;
    crmState.activeView = viewKey;
    closeMobileSidebar();
    syncNavHighlight();
    loadCurrentView();
  },
  reloadView() {
    return loadCurrentView();
  },
  openCustomer360(customerId) {
    crmState.drawerTab = "orders";
    return openCustomer360Drawer(customerId, ctx);
  },
  openOrderDetail(storeOrderId) {
    return openOrderDetailModal(storeOrderId, ctx);
  },
  closeCustomer360() {
    document.getElementById("customer-drawer")?.classList.add("hidden");
    crmState.activeCustomerId = null;
  },
};

function renderShell() {
  const loginView = document.getElementById("login-view");
  const appShell = document.getElementById("app-shell");
  const loggedIn = Boolean(crmState.token && crmState.operator);

  loginView?.classList.toggle("hidden", loggedIn);
  appShell?.classList.toggle("hidden", !loggedIn);

  if (loggedIn && crmState.operator) {
    const nameEl = document.getElementById("operator-name");
    const roleEl = document.getElementById("operator-role");
    const avEl = document.getElementById("operator-avatar");
    if (nameEl) nameEl.textContent = crmState.operator.full_name;
    if (roleEl) roleEl.textContent = labelOperatorRole(crmState.operator.role);
    if (avEl) avEl.textContent = initials(crmState.operator.full_name);
    syncNavHighlight();
  }
}

function syncNavHighlight() {
  const meta = VIEW_META[crmState.activeView] || VIEW_META.dashboard;
  const titleEl = document.getElementById("view-title");
  const subEl = document.getElementById("view-subtitle");
  if (titleEl) titleEl.textContent = meta.title;
  if (subEl) subEl.textContent = meta.subtitle;

  for (const btn of document.querySelectorAll(".nav-item[data-view]")) {
    btn.classList.toggle("is-active", btn.dataset.view === crmState.activeView);
  }
}

function applyExternalLinks(cfg) {
  if (!cfg) return;
  const setSafeHref = (id, url) => {
    const node = document.getElementById(id);
    if (node && typeof url === "string" && /^https?:\/\//.test(url)) {
      node.setAttribute("href", url);
    }
  };
  setSafeHref("login-store-link", cfg.store_public_url);
  setSafeHref("store-back-link", cfg.store_public_url);
  setSafeHref("bank-back-link", cfg.bank_public_url);
}

function updateSidebarBadges(ov) {
  if (!ov) return;
  const setBadge = (id, count) => {
    const node = document.getElementById(id);
    if (!node) return;
    const n = Number(count || 0);
    node.textContent = String(n);
    node.classList.toggle("hidden", n <= 0);
  };
  setBadge("nav-count-orders", ov.orders_ro_count);
  setBadge("nav-count-customers", ov.total_customers);
  setBadge("nav-count-tickets", ov.open_tickets);
  setBadge("nav-count-bis", ov.active_back_in_stock);
  setBadge("nav-count-deals", ov.open_deals);
  setBadge("nav-count-companies", ov.companies_count);
  setBadge("nav-count-tasks", ov.open_tasks);
  setBadge("nav-count-catalog", ov.catalog_products_count);
  applyExternalLinks(ov);
}

async function loadCurrentView() {
  const seq = ++crmState.loadSeq;
  const body = document.getElementById("workspace-body");
  if (!body) return;
  setChildren(body, el("p", { className: "muted", text: "Завантаження даних CORPUS CRM..." }));

  try {
    const ov = await crmApi.getOverview();
    if (seq !== crmState.loadSeq) return;
    crmState.overview = ov;
    updateSidebarBadges(ov);

    const renderer = VIEW_RENDERERS[crmState.activeView] || renderDashboardView;
    await renderer(body, ctx);
  } catch (err) {
    if (seq !== crmState.loadSeq) return;
    setChildren(
      body,
      el("div", { className: "alert-error", text: err.message || "Помилка завантаження розділу" }),
    );
  }
}

/* --- Mobile Sidebar --- */
function openMobileSidebar() {
  document.getElementById("crm-sidebar")?.classList.add("is-open");
  document.getElementById("sidebar-backdrop")?.classList.add("is-open");
}

function closeMobileSidebar() {
  document.getElementById("crm-sidebar")?.classList.remove("is-open");
  document.getElementById("sidebar-backdrop")?.classList.remove("is-open");
}

/* --- Command Palette (Cmd+K / Ctrl+K) --- */
function openCmdModal() {
  const modal = document.getElementById("cmd-modal");
  const input = document.getElementById("cmd-input");
  if (!modal || !input) return;
  modal.classList.remove("hidden");
  input.value = "";
  renderCmdResults("");
  input.focus();
}

function closeCmdModal() {
  document.getElementById("cmd-modal")?.classList.add("hidden");
}

function renderCmdResults(rawQuery) {
  const list = document.getElementById("cmd-results");
  if (!list) return;
  const q = rawQuery.trim().toLowerCase();

  const items = [];

  // 1. Збіги по розділах навігації
  for (const [key, meta] of Object.entries(VIEW_META)) {
    if (!q || meta.title.toLowerCase().includes(q) || meta.subtitle.toLowerCase().includes(q)) {
      items.push(
        el(
          "button",
          {
            className: "cmd-item",
            attrs: { type: "button" },
            on: {
              click: () => {
                closeCmdModal();
                ctx.navigate(key);
              },
            },
          },
          [
            el("span", {}, [el("strong", { text: meta.title }), " · ", el("span", { className: "muted", text: meta.subtitle })]),
            el("span", { className: "pill", text: "Розділ" }),
          ],
        ),
      );
    }
  }

  // 2. Збіги по закешованих клієнтах CRM
  const matchedCustomers = (crmState.cachedCustomers || [])
    .filter(
      (c) =>
        !q ||
        String(c.full_name).toLowerCase().includes(q) ||
        String(c.email).toLowerCase().includes(q) ||
        String(c.phone || "").toLowerCase().includes(q),
    )
    .slice(0, 6);

  for (const c of matchedCustomers) {
    items.push(
      el(
        "button",
        {
          className: "cmd-item",
          attrs: { type: "button" },
          on: {
            click: () => {
              closeCmdModal();
              ctx.openCustomer360(c.id);
            },
          },
        },
        [
          el("span", {}, [el("strong", { text: c.full_name }), " · ", el("span", { className: "muted", text: c.email })]),
          tierPill(c.tier),
        ],
      ),
    );
  }

  setChildren(
    list,
    items.length
      ? items
      : [el("div", { className: "empty-state", text: "Нічого не знайдено." })],
  );
}

/* --- Bootstrap --- */
async function bootstrap() {
  hydrateStaticIcons(document);
  applyTheme(crmState.theme);
  setUnauthorizedHandler(() => renderShell());
  crmApi
    .health()
    .then(applyExternalLinks)
    .catch(() => {});

  const toggleTheme = () => applyTheme(crmState.theme === "dark" ? "light" : "dark");
  document.getElementById("btn-theme-toggle")?.addEventListener("click", toggleTheme);
  document.getElementById("login-theme-toggle")?.addEventListener("click", toggleTheme);

  document.getElementById("mobile-menu-open")?.addEventListener("click", openMobileSidebar);
  document.getElementById("sidebar-close")?.addEventListener("click", closeMobileSidebar);
  document.getElementById("sidebar-backdrop")?.addEventListener("click", closeMobileSidebar);

  document.getElementById("drawer-close")?.addEventListener("click", ctx.closeCustomer360);
  document.getElementById("drawer-backdrop")?.addEventListener("click", ctx.closeCustomer360);

  document.getElementById("btn-cmd-open")?.addEventListener("click", openCmdModal);
  document.getElementById("cmd-backdrop")?.addEventListener("click", closeCmdModal);
  document.getElementById("cmd-input")?.addEventListener("input", (e) => {
    renderCmdResults(e.target.value);
  });

  document.getElementById("btn-refresh")?.addEventListener("click", () => {
    loadCurrentView();
    showToast("Дані CORPUS CRM оновлено");
  });

  for (const btn of document.querySelectorAll(".nav-item[data-view]")) {
    btn.addEventListener("click", () => ctx.navigate(btn.dataset.view));
  }

  // Клавіатурні шорткати (Cmd/Ctrl+K для швидкого пошуку, Escape для закриття модалок)
  document.addEventListener("keydown", (e) => {
    if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
      if (crmState.token && crmState.operator) {
        e.preventDefault();
        openCmdModal();
      }
    } else if (e.key === "Escape") {
      if (hasOpenCrmModal()) {
        closeTopCrmModal();
        return;
      }
      const cmdModal = document.getElementById("cmd-modal");
      if (cmdModal && !cmdModal.classList.contains("hidden")) {
        closeCmdModal();
        return;
      }
      ctx.closeCustomer360();
      closeMobileSidebar();
    }
  });

  // Авторизація оператора
  document.getElementById("login-form")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const errBox = document.getElementById("login-error");
    const submitBtn = document.getElementById("login-submit");
    errBox?.classList.add("hidden");
    if (submitBtn) submitBtn.disabled = true;

    try {
      const email = document.getElementById("login-email").value.trim();
      const password = document.getElementById("login-password").value;
      const res = await crmApi.login(email, password);
      crmState.token = res.access_token;
      crmState.operator = res.operator;
      localStorage.setItem(STORAGE_TOKEN_KEY, res.access_token);
      document.getElementById("login-password").value = "";
      renderShell();
      await loadCurrentView();
    } catch (err) {
      if (errBox) {
        errBox.textContent = err.message || "Помилка входу";
        errBox.classList.remove("hidden");
      }
    } finally {
      if (submitBtn) submitBtn.disabled = false;
    }
  });

  document.getElementById("btn-logout")?.addEventListener("click", async () => {
    try {
      await crmApi.logout();
    } catch {
      // Локально очищаємо сесію незалежно від відповіді мережі
    }
    crmState.token = "";
    crmState.operator = null;
    localStorage.removeItem(STORAGE_TOKEN_KEY);
    ctx.closeCustomer360();
    renderShell();
  });

  if (crmState.token) {
    try {
      const me = await crmApi.me();
      crmState.operator = me.operator;
      applyExternalLinks(me);
      renderShell();
      await loadCurrentView();
      return;
    } catch {
      crmState.token = "";
      crmState.operator = null;
      localStorage.removeItem(STORAGE_TOKEN_KEY);
    }
  }
  renderShell();
}

bootstrap();
