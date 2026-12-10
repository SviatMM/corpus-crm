/* Безпечний DOM-білдер CORPUS CRM (Zero DOM XSS), форматери і бейджі */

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

export function formatMoney(amount) {
  const num = Number(amount || 0);
  return `${num.toLocaleString("uk-UA", {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  })} ₴`;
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

export function tierPill(tier) {
  return el("span", {
    className: tier === "vip" ? "pill pill--vip" : "pill",
    text: tier === "vip" ? "VIP" : "Standard",
  });
}

export function segmentPill(segment) {
  const map = {
    vip: { cls: "pill pill--vip", label: "vip" },
    active: { cls: "pill pill--ok", label: "active" },
    at_risk: { cls: "pill pill--danger", label: "at risk" },
    new: { cls: "pill pill--info", label: "new" },
  };
  const cfg = map[segment] || { cls: "pill", label: segment || "new" };
  return el("span", { className: cfg.cls, text: cfg.label });
}

export function ticketStatusPill(status) {
  const cls =
    status === "open"
      ? "pill pill--danger"
      : status === "in_progress" || status === "waiting_customer"
        ? "pill pill--warn"
        : "pill pill--ok";
  return el("span", { className: cls, text: status });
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
  return el("span", { className: cls, text: priority || "normal" });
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
    expired: "pill",
  };
  return el("span", {
    className: map[status] || "pill",
    text: status || "pending",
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
    text: paymentStatus || "pending",
  });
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
