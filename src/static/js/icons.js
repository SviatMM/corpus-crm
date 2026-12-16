/* Zero-XSS Monoline SVG іконки CORPUS CRM (1.5px stroke, 0px architectural geometry) */

const SVG_NS = "http://www.w3.org/2000/svg";

const ICON_PATHS = {
  dashboard: [
    ["rect", { x: "3", y: "3", width: "6", height: "6" }],
    ["rect", { x: "11", y: "3", width: "6", height: "6" }],
    ["rect", { x: "3", y: "11", width: "6", height: "6" }],
    ["rect", { x: "11", y: "11", width: "6", height: "6" }],
  ],
  orders: [
    ["path", { d: "M4 5h12v12H4z" }],
    ["path", { d: "M7 5V3h6v2" }],
    ["path", { d: "M7 10h6" }],
    ["path", { d: "M7 13h4" }],
  ],
  customers: [
    ["circle", { cx: "10", cy: "7", r: "3.2" }],
    ["path", { d: "M4 17c0-3 2.7-5 6-5s6 2 6 5" }],
  ],
  tickets: [
    ["path", { d: "M3 5h14v10H3z" }],
    ["path", { d: "M3 6l7 5 7-5" }],
  ],
  mail: [
    ["rect", { x: "3", y: "5", width: "14", height: "10" }],
    ["path", { d: "M3 6l7 5 7-5" }],
  ],
  refresh: [
    ["path", { d: "M16 10a6 6 0 1 1-1.7-4.2" }],
    ["path", { d: "M16 4v4h-4" }],
  ],
  deals: [
    ["rect", { x: "3", y: "4", width: "4", height: "12" }],
    ["rect", { x: "8.5", y: "4", width: "4", height: "9" }],
    ["rect", { x: "14", y: "4", width: "3", height: "6" }],
  ],
  companies: [
    ["path", { d: "M4 17V4h8v13" }],
    ["path", { d: "M12 9h4v8" }],
    ["path", { d: "M2.5 17h15" }],
    ["path", { d: "M7 7h2M7 10h2M7 13h2" }],
  ],
  tasks: [
    ["rect", { x: "3.5", y: "3.5", width: "13", height: "13" }],
    ["path", { d: "M6.5 10.2l2.4 2.3 4.6-5" }],
  ],
  catalog: [
    ["path", { d: "M10 2.8L16.5 6.5v7L10 17.2 3.5 13.5v-7z" }],
    ["path", { d: "M3.5 6.5L10 10.2l6.5-3.7" }],
    ["path", { d: "M10 10.2v7" }],
  ],
  settings: [
    ["circle", { cx: "10", cy: "10", r: "2.8" }],
    ["path", { d: "M10 3v2M10 15v2M3 10h2M15 10h2M5 5l1.5 1.5M13.5 13.5L15 15M15 5l-1.5 1.5M6.5 13.5L5 15" }],
  ],
  close: [
    ["path", { d: "M5 5l10 10" }],
    ["path", { d: "M15 5L5 15" }],
  ],
  menu: [
    ["path", { d: "M3 5.5h14" }],
    ["path", { d: "M3 10h14" }],
    ["path", { d: "M3 14.5h14" }],
  ],
  bolt: [
    ["path", { d: "M11.2 2.5L4.8 11h4.7l-.7 6.5 6.4-8.5h-4.7z" }],
  ],
  check: [
    ["path", { d: "M4.5 10.5l3.6 3.5 7.4-8" }],
  ],
  star: [
    ["path", { d: "M10 3l2.1 4.4 4.9.7-3.5 3.4.8 4.8-4.3-2.3-4.3 2.3.8-4.8L3 8.1l4.9-.7z" }],
  ],
  sun: [
    ["circle", { cx: "10", cy: "10", r: "3.4" }],
    ["path", { d: "M10 2.5v2M10 15.5v2M2.5 10h2M15.5 10h2M4.7 4.7l1.4 1.4M13.9 13.9l1.4 1.4M15.3 4.7l-1.4 1.4M6.1 13.9l-1.4 1.4" }],
  ],
  moon: [
    ["path", { d: "M15.4 12.2A6.2 6.2 0 0 1 7.8 4.6a6.4 6.4 0 1 0 7.6 7.6z" }],
  ],
  "arrow-up-right": [
    ["path", { d: "M6 14L14 6" }],
    ["path", { d: "M7.5 6H14v6.5" }],
  ],
  "arrow-right": [
    ["path", { d: "M4 10h12" }],
    ["path", { d: "M11 5.5L16 10l-5 4.5" }],
  ],
  "chevron-down": [
    ["path", { d: "M5 7.5l5 5 5-5" }],
  ],
  search: [
    ["circle", { cx: "9", cy: "9", r: "5" }],
    ["path", { d: "M13 13l4 4" }],
  ],
  logout: [
    ["path", { d: "M8 4H4v12h4" }],
    ["path", { d: "M9 10h7" }],
    ["path", { d: "M13 7l3 3-3 3" }],
  ],
  lock: [
    ["rect", { x: "4.5", y: "9", width: "11", height: "8" }],
    ["path", { d: "M7 9V6.5a3 3 0 0 1 6 0V9" }],
  ],
  edit: [
    ["path", { d: "M13.5 3.5l3 3-9.5 9.5H4v-3z" }],
    ["path", { d: "M11.5 5.5l3 3" }],
  ],
  trash: [
    ["path", { d: "M4 6h12" }],
    ["path", { d: "M7.5 6V4h5v2" }],
    ["path", { d: "M5.5 6l.8 10.5h7.4L14.5 6" }],
    ["path", { d: "M8.5 9.2v4.6M11.5 9.2v4.6" }],
  ],
  plus: [
    ["path", { d: "M10 4.5v11" }],
    ["path", { d: "M4.5 10h11" }],
  ],
};

export function createIcon(name, { size = 15, className = "svg-icon" } = {}) {
  const svg = document.createElementNS(SVG_NS, "svg");
  svg.setAttribute("viewBox", "0 0 20 20");
  svg.setAttribute("width", String(size));
  svg.setAttribute("height", String(size));
  svg.setAttribute("fill", "none");
  svg.setAttribute("stroke", "currentColor");
  svg.setAttribute("stroke-width", "1.5");
  svg.setAttribute("stroke-linecap", "square");
  svg.setAttribute("stroke-linejoin", "miter");
  svg.setAttribute("aria-hidden", "true");
  if (className) svg.setAttribute("class", className);

  const primitives = ICON_PATHS[name] || ICON_PATHS.dashboard;
  for (const [tag, attrs] of primitives) {
    const node = document.createElementNS(SVG_NS, tag);
    for (const [k, v] of Object.entries(attrs)) {
      node.setAttribute(k, v);
    }
    svg.appendChild(node);
  }
  return svg;
}

export function hydrateStaticIcons(root = document) {
  for (const slot of root.querySelectorAll("[data-icon]")) {
    const name = slot.getAttribute("data-icon");
    const size = Number(slot.getAttribute("data-size") || 15);
    if (!name) continue;
    slot.replaceChildren(createIcon(name, { size }));
  }
}
