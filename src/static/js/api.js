/* Тонкий HTTP-клієнт CORPUS CRM (:8102) із автодетекцією майбутніх маршрутів v0.3.0 */

import { crmState, STORAGE_TOKEN_KEY } from "./state.js";

let unauthorizedHandler = null;

export function setUnauthorizedHandler(fn) {
  unauthorizedHandler = fn;
}

export async function apiRequest(
  path,
  { method = "GET", body = null, auth = true } = {},
) {
  const headers = {};
  if (body !== null) headers["Content-Type"] = "application/json";
  if (auth && crmState.token) {
    headers.Authorization = `Bearer ${crmState.token}`;
  }

  const resp = await fetch(path, {
    method,
    headers,
    body: body !== null ? JSON.stringify(body) : undefined,
  });

  let data = null;
  try {
    data = await resp.json();
  } catch {
    data = null;
  }

  if (resp.status === 401 && auth) {
    crmState.token = "";
    crmState.operator = null;
    localStorage.removeItem(STORAGE_TOKEN_KEY);
    if (unauthorizedHandler) unauthorizedHandler();
    throw new Error(data?.detail || "Сесія CRM завершилась. Увійдіть повторно.");
  }

  if (!resp.ok) {
    const err = new Error(data?.detail || `Помилка CRM (${resp.status})`);
    err.status = resp.status;
    throw err;
  }

  return data;
}

/* Автоматично підхоплює REST-маршрути релізу v0.3.0; при 404 повертає live=false */
export async function tryOptionalGet(path) {
  try {
    const data = await apiRequest(path);
    return { live: true, data };
  } catch (err) {
    if (err?.status === 404 || err?.status === 405 || err?.status === 501) {
      return { live: false, data: null };
    }
    throw err;
  }
}

export const crmApi = {
  login(email, password) {
    return apiRequest("/api/v1/auth/login", {
      method: "POST",
      body: { email, password },
      auth: false,
    });
  },
  me() {
    return apiRequest("/api/v1/auth/me");
  },
  logout() {
    return apiRequest("/api/v1/auth/logout", { method: "POST" });
  },
  getOverview() {
    return apiRequest("/api/v1/crm/overview");
  },
  listCustomers({ q = "", tier = "", segment = "" } = {}) {
    const qs = new URLSearchParams();
    if (q.trim()) qs.set("q", q.trim());
    if (tier) qs.set("tier", tier);
    if (segment) qs.set("segment", segment);
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return apiRequest(`/api/v1/crm/customers${suffix}`);
  },
  getCustomer360(customerId) {
    return apiRequest(`/api/v1/crm/customers/${customerId}`);
  },
  updateCustomer(customerId, payload) {
    return apiRequest(`/api/v1/crm/customers/${customerId}`, {
      method: "PATCH",
      body: payload,
    });
  },
  addCustomerNote(customerId, body, isPinned = false) {
    return apiRequest(`/api/v1/crm/customers/${customerId}/notes`, {
      method: "POST",
      body: { body, is_pinned: Boolean(isPinned) },
    });
  },
  listTickets({ status = "", priority = "" } = {}) {
    const qs = new URLSearchParams();
    if (status) qs.set("status", status);
    if (priority) qs.set("priority", priority);
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return apiRequest(`/api/v1/crm/tickets${suffix}`);
  },
  updateTicket(ticketId, payload) {
    return apiRequest(`/api/v1/crm/tickets/${ticketId}`, {
      method: "PATCH",
      body: payload,
    });
  },
  replyTicket(ticketId, body) {
    return apiRequest(`/api/v1/crm/tickets/${ticketId}/messages`, {
      method: "POST",
      body: { body },
    });
  },
  listBackInStock({ status = "" } = {}) {
    const qs = new URLSearchParams();
    if (status) qs.set("status", status);
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return apiRequest(`/api/v1/crm/back-in-stock${suffix}`);
  },
  listCommunications() {
    return apiRequest("/api/v1/crm/communications");
  },
};
