/* Тонкий HTTP-клієнт CORPUS CRM (:8102) */

import { crmState, STORAGE_TOKEN_KEY } from "./state.js?v=20261215b";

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

export const crmApi = {
  health() {
    return apiRequest("/api/v1/health", { auth: false });
  },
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
  listOrders({
    q = "",
    status = "",
    channel = "",
    customerId = null,
    limit = 50,
    offset = 0,
  } = {}) {
    const qs = new URLSearchParams();
    if (q.trim()) qs.set("q", q.trim());
    if (status) qs.set("status", status);
    if (channel) qs.set("channel", channel);
    if (customerId) qs.set("customer_id", String(customerId));
    qs.set("limit", String(limit));
    qs.set("offset", String(offset));
    return apiRequest(`/api/v1/crm/orders?${qs.toString()}`);
  },
  getOrder(storeOrderId) {
    return apiRequest(`/api/v1/crm/orders/${storeOrderId}`);
  },
  listSupplyShipments({
    kind = "",
    status = "",
    q = "",
    limit = 100,
    offset = 0,
  } = {}) {
    const qs = new URLSearchParams();
    if (kind) qs.set("kind", kind);
    if (status) qs.set("status", status);
    if (q.trim()) qs.set("q", q.trim());
    qs.set("limit", String(limit));
    qs.set("offset", String(offset));
    return apiRequest(`/api/v1/crm/supply-shipments?${qs.toString()}`);
  },
  getSupplyShipment(shipmentId) {
    return apiRequest(`/api/v1/crm/supply-shipments/${shipmentId}`);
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
  replyTicket(ticketId, body, { isInternalNote = false } = {}) {
    return apiRequest(`/api/v1/crm/tickets/${ticketId}/messages`, {
      method: "POST",
      body: { body, is_internal_note: Boolean(isInternalNote) },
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
  createCustomer(payload) {
    return apiRequest("/api/v1/crm/customers", {
      method: "POST",
      body: payload,
    });
  },
  addCustomerActivity(customerId, payload) {
    return apiRequest(`/api/v1/crm/customers/${customerId}/activities`, {
      method: "POST",
      body: payload,
    });
  },
  listPipelines() {
    return apiRequest("/api/v1/crm/pipelines");
  },
  createPipeline(payload) {
    return apiRequest("/api/v1/crm/pipelines", {
      method: "POST",
      body: payload,
    });
  },
  listDeals({ pipelineCode = "", status = "" } = {}) {
    const qs = new URLSearchParams();
    if (pipelineCode) qs.set("pipeline_code", pipelineCode);
    if (status) qs.set("status", status);
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return apiRequest(`/api/v1/crm/deals${suffix}`);
  },
  getDeal(dealId) {
    return apiRequest(`/api/v1/crm/deals/${dealId}`);
  },
  createDeal(payload) {
    return apiRequest("/api/v1/crm/deals", {
      method: "POST",
      body: payload,
    });
  },
  updateDeal(dealId, payload) {
    return apiRequest(`/api/v1/crm/deals/${dealId}`, {
      method: "PATCH",
      body: payload,
    });
  },
  moveDealStage(dealId, stageId, note = null) {
    return apiRequest(`/api/v1/crm/deals/${dealId}/stage`, {
      method: "PATCH",
      body: { stage_id: Number(stageId), note },
    });
  },
  addDealItem(dealId, payload) {
    return apiRequest(`/api/v1/crm/deals/${dealId}/items`, {
      method: "POST",
      body: payload,
    });
  },
  deleteDealItem(dealId, itemId) {
    return apiRequest(`/api/v1/crm/deals/${dealId}/items/${itemId}`, {
      method: "DELETE",
    });
  },
  listCompanies({ q = "", companyType = "", status = "" } = {}) {
    const qs = new URLSearchParams();
    if (q.trim()) qs.set("q", q.trim());
    if (companyType) qs.set("company_type", companyType);
    if (status) qs.set("status", status);
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return apiRequest(`/api/v1/crm/companies${suffix}`);
  },
  createCompany(payload) {
    return apiRequest("/api/v1/crm/companies", {
      method: "POST",
      body: payload,
    });
  },
  updateCompany(companyId, payload) {
    return apiRequest(`/api/v1/crm/companies/${companyId}`, {
      method: "PATCH",
      body: payload,
    });
  },
  listTasks({ status = "", onlyOverdue = false } = {}) {
    const qs = new URLSearchParams();
    if (status) qs.set("status", status);
    if (onlyOverdue) qs.set("only_overdue", "true");
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return apiRequest(`/api/v1/crm/tasks${suffix}`);
  },
  createTask(payload) {
    return apiRequest("/api/v1/crm/tasks", {
      method: "POST",
      body: payload,
    });
  },
  updateTask(taskId, payload) {
    return apiRequest(`/api/v1/crm/tasks/${taskId}`, {
      method: "PATCH",
      body: payload,
    });
  },
  escalateOverdueTasks() {
    return apiRequest("/api/v1/crm/tasks/escalate-overdue", {
      method: "POST",
    });
  },
  listCatalog({ q = "", collectionCode = "" } = {}) {
    const qs = new URLSearchParams();
    if (q.trim()) qs.set("q", q.trim());
    if (collectionCode) qs.set("collection_code", collectionCode);
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return apiRequest(`/api/v1/crm/catalog${suffix}`);
  },
  getMeta() {
    return apiRequest("/api/v1/crm/meta");
  },
  createTag(payload) {
    return apiRequest("/api/v1/crm/tags", {
      method: "POST",
      body: payload,
    });
  },
  deleteTag(tagId) {
    return apiRequest(`/api/v1/crm/tags/${tagId}`, {
      method: "DELETE",
    });
  },
};
