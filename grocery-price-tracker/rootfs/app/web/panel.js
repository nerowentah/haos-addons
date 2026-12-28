// Shared app panel: renders the view model from api/state and posts
// toggles/actions back. All URLs are relative so they work behind ingress.
"use strict";

const POLL_MS = 5000;
const THEME_SYNC_MS = 3000;
const MAX_UPLOAD_FILES = 8;
const MAX_UPLOAD_BYTES = 64 * 1024;
const TYPEAHEAD_MS = 250;
// Home Assistant theme variable -> panel variable.
const THEME_VARS = {
  "--primary-color": "--primary",
  "--primary-text-color": "--text",
  "--secondary-text-color": "--text2",
  "--primary-background-color": "--bg",
  "--card-background-color": "--card",
  "--divider-color": "--divider",
  "--success-color": "--success",
  "--warning-color": "--warning",
  "--error-color": "--error",
  "--switch-checked-color": "--switch-on",
  "--switch-unchecked-track-color": "--switch-off-track",
  "--switch-unchecked-button-color": "--switch-off-knob",
  "--ha-card-border-radius": "--radius",
  "--ha-font-family-body": "--font",
};

let lastJson = "";
let stateTag = ""; // names the state on screen: the app then only answers "unchanged" while it stays the same
let pending = 0;
let toastTimer = 0;

function syncTheme() {
  // The ingress page is same-origin with the HA frontend, so the live theme
  // (including dark mode and custom themes) can be read from the parent.
  try {
    if (window.parent === window) return;
    const doc = window.parent.document;
    const host = doc.querySelector("home-assistant") || doc.documentElement;
    const css = window.parent.getComputedStyle(host);
    const root = document.documentElement;
    let applied = false;
    for (const [haVar, ours] of Object.entries(THEME_VARS)) {
      const value = css.getPropertyValue(haVar).trim();
      if (value) {
        root.style.setProperty(ours, value);
        applied = true;
      }
    }
    if (applied) root.dataset.haTheme = "1";
  } catch (_err) {
    // Not embedded or not same-origin: keep the built-in light/dark defaults.
  }
}

function h(tag, attrs, ...children) {
  const el = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs || {})) {
    if (value === undefined || value === null || value === false) continue;
    if (key === "class") el.className = value;
    else if (key.startsWith("on")) el.addEventListener(key.slice(2), value);
    else el.setAttribute(key, value === true ? "" : value);
  }
  for (const child of children.flat()) {
    if (child === null || child === undefined || child === false) continue;
    el.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return el;
}

const SVG_NS = "http://www.w3.org/2000/svg";

function mdi(name, cls) {
  // Inline Material Design Icon from icons.js; unknown names render nothing.
  const key = typeof name === "string" ? name.replace(/^mdi:/, "") : "";
  const path = typeof MDI_PATHS === "object" ? MDI_PATHS[key] : undefined;
  if (!path) return null;
  const svg = document.createElementNS(SVG_NS, "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("class", `icon ${cls || ""}`.trim());
  svg.setAttribute("aria-hidden", "true");
  const shape = document.createElementNS(SVG_NS, "path");
  shape.setAttribute("d", path);
  svg.append(shape);
  return svg;
}

function toast(message, isError) {
  const el = document.getElementById("toast");
  el.textContent = message;
  el.className = isError ? "error" : "";
  el.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => (el.hidden = true), isError ? 6000 : 3000);
}

async function post(path, body) {
  const response = await fetch(path, {
    method: "POST",
    // X-Panel-Request: the server only accepts changes that carry it (see webui.py).
    headers: { "Content-Type": "application/json", "X-Panel-Request": "1" },
    body: JSON.stringify(body),
    credentials: "same-origin",
  });
  let data = {};
  try {
    data = await response.json();
  } catch (_err) {
    // ignore
  }
  if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
  return data;
}

function renderSwitch(item) {
  const button = h("button", {
    class: "switch",
    type: "button",
    role: "switch",
    "aria-checked": String(Boolean(item.value)),
    "aria-label": item.label,
    disabled: item.disabled,
  });
  button.addEventListener("click", async () => {
    const next = button.getAttribute("aria-checked") !== "true";
    button.setAttribute("aria-checked", String(next));
    button.classList.add("pending");
    button.disabled = true;
    pending += 1;
    try {
      await post("api/toggle", { id: item.id, value: next });
      toast(`${item.label}: ${next ? "on" : "off"}`);
    } catch (err) {
      button.setAttribute("aria-checked", String(!next));
      toast(err.message, true);
    } finally {
      pending -= 1;
      button.classList.remove("pending");
      button.disabled = Boolean(item.disabled);
      refresh(true);
    }
  });
  return button;
}

function navigate(path) {
  // Open a Home Assistant page (an automation, a device...) in the main frontend.
  if (typeof path !== "string" || !path.startsWith("/config/")) return;
  openInFrontend(path);
}

function openInFrontend(path) {
  // Same-origin parent: route inside the HA frontend without a reload.
  try {
    const parent = window.parent;
    if (parent !== window) {
      parent.history.pushState(null, "", path);
      parent.dispatchEvent(new CustomEvent("location-changed", { detail: { replace: false } }));
      return;
    }
  } catch (_err) {
    // Not same-origin: fall through to a full navigation.
  }
  window.top.location.href = path;
}

const SLUG_RE = /^[a-z0-9_]+$/;

function appSlug() {
  // The app's full slug, read from the HA frontend URL the panel is embedded in:
  // /hassio/ingress/<slug> ("Open Web UI") or /<repo>_<name> (the sidebar panel).
  try {
    const parts = window.parent.location.pathname.split("/").filter(Boolean);
    let slug = "";
    if (parts[0] === "hassio" && parts[1] === "ingress") slug = parts[2] || "";
    else if (parts.length === 1 && parts[0].includes("_")) slug = parts[0];
    return SLUG_RE.test(slug) ? slug : "";
  } catch (_err) {
    return "";
  }
}

function exitPanel() {
  // Leave the panel for this app's page in Home Assistant; else go back; else HA home.
  const slug = appSlug();
  if (slug) {
    openInFrontend(`/hassio/addon/${slug}/info`);
    return;
  }
  try {
    if (window.parent.history.length > 1) {
      window.parent.history.back();
      return;
    }
  } catch (_err) {
    // Not same-origin: go home instead.
  }
  openInFrontend("/");
}

function setupExit() {
  const button = document.getElementById("exit");
  if (!button || window.parent === window) return; // opened on its own: nothing to exit to
  const icon = mdi("mdi:logout", "btn-icon");
  if (icon) button.prepend(icon);
  button.addEventListener("click", exitPanel);
  button.hidden = false;
}

function renderExternal(item, iconName) {
  // An https:// page (e.g. a sign-in) in a new tab; anything else renders nothing.
  if (typeof item.url !== "string" || !item.url.startsWith("https://")) return null;
  const label = item.button || item.label;
  return h(
    "a",
    { class: "btn", href: item.url, target: "_blank", rel: "noopener noreferrer", title: item.url },
    mdi(iconName || "mdi:open-in-new", "btn-icon"),
    label,
  );
}

function renderLinkButton(item, iconName) {
  if (item.url) return renderExternal(item, iconName || item.icon);
  const label = item.button || item.label;
  const glyph = iconName || (label === "Edit" ? "mdi:pencil" : "mdi:open-in-new");
  const button = h("button", { class: "btn", type: "button", title: item.path }, mdi(glyph, "btn-icon"), label);
  button.addEventListener("click", () => navigate(item.path));
  return button;
}

function pickFiles(accept) {
  // The browser's file picker; resolves to [{name, text}] or null when cancelled or refused.
  return new Promise((resolve) => {
    const input = h("input", { type: "file", accept: accept || null, multiple: true, hidden: true });
    let settled = false;
    const done = (value) => {
      if (settled) return;
      settled = true;
      input.remove();
      resolve(value);
    };
    input.addEventListener("change", async () => {
      const files = Array.from(input.files || []);
      if (files.length === 0) return done(null);
      if (files.length > MAX_UPLOAD_FILES) {
        toast(`Choose at most ${MAX_UPLOAD_FILES} files`, true);
        return done(null);
      }
      const big = files.find((f) => f.size > MAX_UPLOAD_BYTES);
      if (big) {
        toast(`${big.name} is larger than ${MAX_UPLOAD_BYTES / 1024} KB`, true);
        return done(null);
      }
      try {
        done(await Promise.all(files.map(async (f) => ({ name: f.name, text: await f.text() }))));
      } catch (err) {
        toast(err.message, true);
        done(null);
      }
    });
    input.addEventListener("cancel", () => done(null));
    document.body.append(input);
    input.click();
  });
}

function fieldInput(field, id) {
  // One form input; returns { el, read } where read() gives the value to send (or throws a message).
  const kind = field.kind || "text";
  const attrs = { id, name: field.key, required: field.required, placeholder: field.placeholder || null };
  if (kind === "checkbox") {
    const input = h("input", { ...attrs, type: "checkbox", required: false, checked: Boolean(field.value) });
    return { el: input, read: () => input.checked, inline: true };
  }
  if (kind === "textarea") {
    const input = h("textarea", { ...attrs, rows: "3" });
    input.value = field.value === null || field.value === undefined ? "" : String(field.value);
    return { el: input, read: () => input.value };
  }
  if (kind === "select") {
    const input = h(
      "select",
      attrs,
      !field.required && h("option", { value: "" }, "—"),
      (field.options || []).map((o) => h("option", { value: o.value, selected: String(field.value ?? "") === o.value }, o.label)),
    );
    return { el: input, read: () => input.value };
  }
  if (kind === "search") return searchInput(field, attrs);
  const type = { number: "number", date: "date", url: "url" }[kind] || "text";
  const input = h("input", {
    ...attrs,
    type,
    min: field.min ?? null,
    max: field.max ?? null,
    step: kind === "number" ? (field.step ?? "any") : null,
    inputmode: kind === "number" ? "decimal" : null,
    autocomplete: "off",
  });
  input.value = field.value === null || field.value === undefined ? "" : String(field.value);
  if (kind === "number") return { el: input, read: () => (input.value.trim() === "" ? null : Number(input.value)) };
  return { el: input, read: () => input.value };
}

function searchInput(field, attrs) {
  // A typeahead: typed text queries api/options; picking a suggestion sets the value to send.
  let chosen = field.value === null || field.value === undefined ? "" : String(field.value);
  const input = h("input", { ...attrs, type: "text", autocomplete: "off", role: "combobox", "aria-autocomplete": "list" });
  input.value = field.value_label || chosen;
  const list = h("ul", { class: "suggest", role: "listbox", hidden: true });
  let timer = 0;
  let seq = 0;
  const close = () => (list.hidden = true);
  const show = (options) => {
    list.replaceChildren(
      ...options.map((o) => {
        const li = h("li", { role: "option", tabindex: "-1" }, h("span", {}, o.label), o.description && h("span", { class: "suggest-desc" }, o.description));
        li.addEventListener("mousedown", (event) => {
          event.preventDefault();
          chosen = o.value;
          input.value = o.label;
          close();
        });
        return li;
      }),
    );
    list.hidden = options.length === 0;
  };
  input.addEventListener("input", () => {
    chosen = "";
    clearTimeout(timer);
    const query = input.value.trim();
    timer = setTimeout(async () => {
      const mine = ++seq;
      try {
        const url = `api/options?source=${encodeURIComponent(field.source)}&q=${encodeURIComponent(query)}`;
        const response = await fetch(url, { credentials: "same-origin", cache: "no-store" });
        const data = await response.json();
        if (mine === seq) show(response.ok ? data.options || [] : []);
      } catch (_err) {
        if (mine === seq) close();
      }
    }, TYPEAHEAD_MS);
  });
  input.addEventListener("focus", () => input.value === "" && input.dispatchEvent(new Event("input")));
  input.addEventListener("blur", close);
  input.addEventListener("keydown", (event) => event.key === "Escape" && !list.hidden && (event.stopPropagation(), close()));
  const wrap = h("div", { class: "suggest-wrap" }, input, list);
  return {
    el: wrap,
    read: () => {
      if (chosen) return chosen;
      if (field.free) return input.value;
      if (input.value.trim() !== "") throw new Error(`${field.label}: pick one of the suggestions`);
      return "";
    },
  };
}

function openForm(item) {
  // A modal dialog with the action's fields; resolves to the values, or null when cancelled.
  return new Promise((resolve) => {
    const readers = [];
    const rows = (item.form || []).map((field, index) => {
      const id = `f-${index}-${field.key}`;
      const input = fieldInput(field, id);
      readers.push([field, input.read]);
      return h(
        "div",
        { class: `form-row${input.inline ? " inline" : ""}` },
        h("label", { for: id }, field.label, field.required && h("span", { class: "req", "aria-hidden": "true" }, " *")),
        input.el,
        field.description && h("div", { class: "form-desc" }, field.description),
      );
    });
    const error = h("div", { class: "form-error", role: "alert", hidden: true });
    const cancel = h("button", { class: "btn", type: "button" }, "Cancel");
    const save = h("button", { class: `btn filled${item.danger ? " danger" : ""}`, type: "submit" }, item.submit || "Save");
    const form = h("form", { class: "form", method: "dialog", novalidate: true }, h("h3", { class: "form-title" }, item.form_title || item.label), rows, error, h("div", { class: "form-actions" }, cancel, save));
    const dialog = h("dialog", { class: "form-dialog" }, form);
    let settled = false;
    const done = (value) => {
      if (settled) return;
      settled = true;
      dialog.close();
      dialog.remove();
      pending -= 1;
      resolve(value);
    };
    cancel.addEventListener("click", () => done(null));
    dialog.addEventListener("cancel", (event) => {
      event.preventDefault();
      done(null);
    });
    form.addEventListener("submit", (event) => {
      event.preventDefault();
      if (!form.reportValidity()) return;
      const values = {};
      try {
        for (const [field, read] of readers) values[field.key] = read();
      } catch (err) {
        error.textContent = err.message;
        error.hidden = false;
        return;
      }
      done(values);
    });
    pending += 1; // the 5 s refresh waits while the dialog is open
    document.body.append(dialog);
    dialog.showModal();
    const first = form.querySelector("input:not([type=checkbox]), select, textarea");
    if (first) first.focus();
  });
}

function renderAction(item) {
  if (item.path || item.url) return renderLinkButton({ ...item, button: item.label }, item.icon);
  const button = h(
    "button",
    {
      class: `btn${item.danger ? " danger" : ""}${item.compact ? " compact" : ""}`,
      type: "button",
      disabled: item.disabled,
      title: item.disabled ? item.reason : item.compact && item.icon ? item.label : null,
      "aria-label": item.compact && item.icon ? item.label : null,
    },
    mdi(item.icon, "btn-icon"),
    item.compact && item.icon ? null : item.label,
  );
  button.addEventListener("click", async () => {
    if (item.confirm && !window.confirm(item.confirm)) return;
    const args = { ...(item.args || {}) };
    if (item.form && item.form.length > 0) {
      const values = await openForm(item);
      if (values === null) return;
      Object.assign(args, values, item.args || {});
    }
    if (item.upload) {
      const files = await pickFiles(item.upload);
      if (files === null) return;
      args.files = files;
    }
    if (item.prompt) {
      const text = window.prompt(item.prompt, item.prompt_value || "");
      if (text === null) return;
      args.text = text;
    }
    button.disabled = true;
    try {
      await runAction(item.id, args, item.label);
    } finally {
      button.disabled = Boolean(item.disabled);
    }
  });
  return button;
}

async function runAction(id, args, label) {
  pending += 1;
  try {
    const data = await post("api/action", { id, args });
    toast(data.message || `${label}: started`);
  } catch (err) {
    toast(err.message, true);
  } finally {
    pending -= 1;
    refresh(true);
  }
}

function cellClass(column, c) {
  const parts = [`align-${column.align || "left"}`];
  if (c.tone) parts.push(`tone-${c.tone}`);
  if (c.strong) parts.push("strong");
  if (column.sticky) parts.push("sticky");
  if (column.fill) parts.push(`col-${column.fill}`);
  if (c.fill) parts.push(`fill-${c.fill}`);
  if (c.flag) parts.push("flagged");
  return parts.join(" ");
}

function renderCell(value, column) {
  const c = value && typeof value === "object" ? value : { text: value === undefined || value === null || value === "" ? "-" : String(value) };
  const text =
    typeof c.url === "string" && c.url.startsWith("https://")
      ? h("a", { href: c.url, target: "_blank", rel: "noopener noreferrer", title: c.url }, c.text)
      : h("span", {}, c.text);
  return h(
    "td",
    { class: cellClass(column, c), "data-label": column.label, "data-group": column.group || null },
    c.flag && h("span", { class: "cell-flag" }, c.flag),
    text,
    c.chip && h("div", { class: "cell-chip" }, c.chip),
    c.sub && h("div", { class: "cell-sub" }, c.sub),
  );
}

function layoutSticky(tableEl) {
  // Sticky columns stay put while the rest scrolls sideways: each one starts where the previous ends.
  const head = tableEl.tHead && tableEl.tHead.rows[0];
  if (!head) return;
  let left = 0;
  const offsets = [];
  for (const th of head.cells) {
    if (!th.classList.contains("sticky")) break;
    offsets.push(left);
    left += th.getBoundingClientRect().width;
  }
  for (const row of tableEl.rows) {
    offsets.forEach((offset, index) => {
      if (row.cells[index]) row.cells[index].style.left = `${offset}px`;
    });
  }
}

const tableQueries = {}; // table key -> what was typed in its search box (kept across refreshes, not page loads)
const tableFilters = {}; // table key -> { rows: chosen row group, columns: chosen column group }
const tableSorts = {}; // table key -> { index: column index, dir: 1 | -1 }

function rowMatches(row, words) {
  const text = (row.dataset.search || row.textContent || "").toLowerCase();
  return words.every((word) => text.includes(word));
}

function applyTableSearch(block) {
  // Search words, the row dropdown and the column dropdown together decide what is visible.
  const input = block.querySelector(".table-search input");
  const tableEl = block.querySelector("table");
  if (!tableEl) return;
  const filters = tableFilters[block.dataset.key] || {};
  const query = input ? input.value.trim() : "";
  const words = query.toLowerCase().split(/\s+/).filter(Boolean);
  const rows = [...tableEl.tBodies[0].rows];
  let shown = 0;
  for (const row of rows) {
    const match = (words.length === 0 || rowMatches(row, words)) && (!filters.rows || row.dataset.group === filters.rows);
    row.hidden = !match;
    if (match) shown += 1;
  }
  if (filters.columns !== undefined) {
    for (const row of tableEl.rows) {
      for (const cellEl of row.cells) {
        const group = cellEl.dataset.group;
        cellEl.hidden = Boolean(filters.columns && group && group !== filters.columns);
      }
    }
  }
  const narrowed = words.length > 0 || Boolean(filters.rows);
  const count = block.querySelector(".table-search-count");
  if (count) count.textContent = narrowed ? `${shown} of ${rows.length}` : `${rows.length}`;
  const clear = block.querySelector(".table-search-clear");
  if (clear) clear.hidden = !query;
  const none = block.querySelector(".table-search-none");
  if (none) {
    none.hidden = !(narrowed && shown === 0);
    const label = none.querySelector(".table-search-none-text");
    if (label) label.textContent = query ? `Nothing here matches "${query}".` : "Nothing here for this selection.";
    const shops = none.querySelector("button");
    if (shops) shops.hidden = !query;
    if (shops && query) shops.lastChild.textContent = `Search for "${query}"`;
  }
  if (tableEl.classList.contains("has-sticky")) layoutSticky(tableEl);
}

function sortValue(td) {
  // A cell's main text (not its second line): a number when it holds one, else lower-case text; empty cells sort last.
  const text = ((td.querySelector("span:not(.cell-flag)") || td).textContent || "").trim();
  if (!text || text === "-" || /^(n\/a|no price)/i.test(text)) return null;
  const money = text.replace(/,/g, "").match(/^[≈~\s]*(?:RM|S\$|\$)?\s*(-?\d+(?:\.\d+)?)$/i);
  return money ? parseFloat(money[1]) : text.toLowerCase();
}

function applyTableSort(block, key) {
  const tableEl = block.querySelector("table");
  const sort = tableSorts[key];
  if (!tableEl) return;
  [...tableEl.tHead.rows[0].cells].forEach((th, index) => {
    th.classList.toggle("sorted", Boolean(sort) && sort.index === index);
    if (th.classList.contains("sortable")) th.setAttribute("aria-sort", sort && sort.index === index ? (sort.dir > 0 ? "ascending" : "descending") : "none");
    const arrow = th.querySelector(".sort-arrow");
    if (arrow) arrow.textContent = sort && sort.index === index ? (sort.dir > 0 ? "▲" : "▼") : "";
  });
  if (!sort) return;
  const body = tableEl.tBodies[0];
  const keyed = [...body.rows].map((row, order) => ({ row, order, value: row.cells[sort.index] ? sortValue(row.cells[sort.index]) : null }));
  keyed.sort((a, b) => {
    if (a.value === null || b.value === null) return a.value === b.value ? a.order - b.order : a.value === null ? 1 : -1;
    const cmp = typeof a.value === "number" && typeof b.value === "number" ? a.value - b.value : String(a.value).localeCompare(String(b.value), undefined, { numeric: true });
    return cmp ? cmp * sort.dir : a.order - b.order;
  });
  body.append(...keyed.map((entry) => entry.row));
}

function renderTableFilters(table, key) {
  // The dropdowns of a spreadsheet-like table: a store picker for the columns and/or one for the rows.
  const picker = (label, values, kind) => {
    const select = h("select", { class: "input table-filter-select", "aria-label": label }, h("option", { value: "" }, `All ${label.toLowerCase()}s`), values.map((v) => h("option", { value: v }, v)));
    select.value = (tableFilters[key] || {})[kind] || "";
    if (select.value !== ((tableFilters[key] || {})[kind] || "")) select.value = "";
    select.addEventListener("change", () => {
      tableFilters[key] = { ...(tableFilters[key] || {}), [kind]: select.value };
      applyTableSearch(select.closest(".table-block"));
    });
    return h("label", { class: "table-filter" }, h("span", {}, label), select);
  };
  const unique = (items) => [...new Set(items.filter(Boolean))];
  const bars = [];
  if (table.column_filter) bars.push(picker(table.column_filter, unique((table.columns || []).map((c) => c.group)), "columns"));
  if (table.row_filter) bars.push(picker(table.row_filter, unique((table.rows || []).map((r) => r.group)), "rows"));
  return bars.length ? h("div", { class: "table-filters" }, bars) : null;
}

function renderTableSearch(table, key) {
  const input = h("input", {
    type: "search",
    class: "input",
    placeholder: table.search,
    "aria-label": table.search,
    "data-key": key,
    maxlength: "80",
    autocomplete: "off",
  });
  input.value = tableQueries[key] || "";
  const run = () => {
    const query = input.value.trim();
    if (table.search_action && query) runAction(table.search_action, { q: query }, "Search");
  };
  input.addEventListener("input", () => {
    tableQueries[key] = input.value;
    applyTableSearch(input.closest(".table-block"));
  });
  input.addEventListener("keydown", (event) => {
    if (event.key === "Enter") {
      event.preventDefault();
      run();
    } else if (event.key === "Escape" && input.value) {
      input.value = "";
      tableQueries[key] = "";
      applyTableSearch(input.closest(".table-block"));
    }
  });
  const clear = h("button", { class: "btn compact table-search-clear", type: "button", title: "Clear", "aria-label": "Clear the search" }, mdi("mdi:close", "btn-icon"));
  clear.addEventListener("click", () => {
    input.value = "";
    tableQueries[key] = "";
    applyTableSearch(input.closest(".table-block"));
    input.focus();
  });
  const shops = table.search_action && h("button", { class: "btn", type: "button" }, mdi("mdi:magnify", "btn-icon"), "Search");
  if (shops) shops.addEventListener("click", run);
  return [
    h("div", { class: "table-search" }, mdi("mdi:magnify", "table-search-icon"), input, h("span", { class: "table-search-count" }), clear),
    h("div", { class: "table-search-none empty", hidden: true }, h("span", { class: "table-search-none-text" }), shops),
  ];
}

function renderTable(table, key) {
  const columns = table.columns || [];
  const rows = table.rows || [];
  const hasActions = rows.some((r) => (r.actions || []).length > 0);
  if (rows.length === 0) {
    return h("div", { class: "table-block" }, table.title && h("div", { class: "table-title" }, table.title), h("div", { class: "empty" }, table.empty || "Nothing here yet"));
  }
  const searchKey = key || table.title || "table";
  const headClass = (c) => [`align-${c.align || "left"}`, c.sticky && "sticky", c.fill && `col-${c.fill}`, table.sortable && "sortable"].filter(Boolean).join(" ");
  const heading = (c, index) => {
    const th = h("th", { class: headClass(c), scope: "col", "data-group": c.group || null }, c.label, table.sortable && h("span", { class: "sort-arrow", "aria-hidden": "true" }));
    if (table.sortable) {
      th.tabIndex = 0;
      th.title = "Click to sort";
      const sortBy = () => {
        const current = tableSorts[searchKey];
        tableSorts[searchKey] = current && current.index === index ? (current.dir > 0 ? { index, dir: -1 } : undefined) : { index, dir: 1 };
        applyTableSort(th.closest(".table-block"), searchKey);
        applyTableSearch(th.closest(".table-block"));
      };
      th.addEventListener("click", sortBy);
      th.addEventListener("keydown", (event) => {
        if (event.key === "Enter" || event.key === " ") {
          event.preventDefault();
          sortBy();
        }
      });
    }
    return th;
  };
  const tableEl = h(
    "table",
    { class: `table${columns.some((c) => c.sticky) ? " has-sticky" : ""}` },
    h("thead", {}, h("tr", {}, columns.map(heading), hasActions && h("th", { class: "align-right" }, h("span", { class: "sr-only" }, "Actions")))),
    h(
      "tbody",
      {},
      rows.map((r) =>
        h(
          "tr",
          { class: r.tone ? `tone-${r.tone}` : null, "data-search": r.search || null, "data-group": r.group || null },
          columns.map((c) => renderCell((r.cells || {})[c.key], c)),
          hasActions && h("td", { class: "row-actions align-right" }, (r.actions || []).map((a) => renderAction({ ...a, compact: true }))),
        ),
      ),
    ),
  );
  const block = h(
    "div",
    { class: "table-block", "data-key": searchKey },
    table.title && h("div", { class: "table-title" }, table.title),
    renderTableFilters(table, searchKey),
    table.search && renderTableSearch(table, searchKey),
    h("div", { class: "table-wrap" }, tableEl),
    table.note && h("div", { class: "table-note" }, table.note),
  );
  requestAnimationFrame(() => {
    if (table.sortable) applyTableSort(block, searchKey);
    if (table.search || table.column_filter || table.row_filter) applyTableSearch(block);
    else if (columns.some((c) => c.sticky)) layoutSticky(tableEl);
  });
  return block;
}

function renderHero(items) {
  return h(
    "div",
    { class: "hero" },
    items.map((item) =>
      h(
        "div",
        { class: "hero-item" },
        h("div", { class: "hero-value" }, item.value, item.unit && item.value !== "-" && h("span", { class: "hero-unit" }, item.unit)),
        h("div", { class: "hero-label" }, item.label),
      ),
    ),
  );
}

function progressFill(pct) {
  // Set through the style object: the panel's Content-Security-Policy blocks style attributes.
  const fill = h("div", { class: "progress-fill" });
  fill.style.width = `${pct}%`;
  return fill;
}

function renderProgress(bar) {
  const pct = Math.round(Math.min(Math.max(Number(bar.value) || 0, 0), 1) * 100);
  return h(
    "div",
    { class: "progress" },
    h(
      "div",
      { class: "progress-track", role: "progressbar", "aria-valuemin": "0", "aria-valuemax": "100", "aria-valuenow": String(pct), "aria-label": bar.label },
      progressFill(pct),
    ),
    h("div", { class: "progress-text" }, h("span", {}, bar.label), bar.caption && h("span", { class: "muted" }, bar.caption)),
  );
}

function renderChart(chart) {
  // Inline SVG bars, scaled to the largest value; the last bar is highlighted.
  const bars = chart.bars || [];
  const width = 100;
  const height = 40;
  const gap = 1.5;
  const max = Math.max(...bars.map((b) => Number(b.value) || 0), 0);
  const step = bars.length ? width / bars.length : width;
  const svg = document.createElementNS(SVG_NS, "svg");
  svg.setAttribute("viewBox", `0 0 ${width} ${height}`);
  svg.setAttribute("preserveAspectRatio", "none");
  svg.setAttribute("class", "chart-svg");
  svg.setAttribute("role", "img");
  svg.setAttribute("aria-label", chart.title || "chart");
  bars.forEach((bar, index) => {
    const value = Number(bar.value) || 0;
    const barHeight = max > 0 ? Math.max((value / max) * (height - 2), value > 0 ? 1 : 0.5) : 0.5;
    const rect = document.createElementNS(SVG_NS, "rect");
    rect.setAttribute("x", String(index * step + gap / 2));
    rect.setAttribute("y", String(height - barHeight));
    rect.setAttribute("width", String(Math.max(step - gap, 0.5)));
    rect.setAttribute("height", String(barHeight));
    rect.setAttribute("rx", "0.8");
    rect.setAttribute("class", index === bars.length - 1 ? "bar last" : "bar");
    const title = document.createElementNS(SVG_NS, "title");
    title.textContent = `${bar.label}: ${value.toLocaleString(undefined, { maximumFractionDigits: 2 })}${chart.unit ? ` ${chart.unit}` : ""}`;
    rect.append(title);
    svg.append(rect);
  });
  const first = bars[0];
  const last = bars[bars.length - 1];
  return h(
    "div",
    { class: "chart" },
    chart.title && h("div", { class: "chart-title" }, chart.title),
    svg,
    first && last && h("div", { class: "chart-axis" }, h("span", {}, first.label), h("span", {}, last.label)),
    chart.caption && h("div", { class: "chart-caption" }, chart.caption),
  );
}

function storageGet(key) {
  try {
    return window.sessionStorage.getItem(key);
  } catch (_err) {
    return null;
  }
}

function storageSet(key, value) {
  try {
    window.sessionStorage.setItem(key, value);
  } catch (_err) {
    // Storage blocked: the section just starts closed again after a reload.
  }
}

function renderToggleRows(toggles) {
  return toggles.map((t) =>
    h(
      "div",
      { class: "row" },
      mdi(t.icon, "row-icon"),
      h("div", { class: "row-text" }, h("div", { class: "row-label" }, t.label), t.description && h("div", { class: "row-desc" }, t.description)),
      renderSwitch(t),
    ),
  );
}

function renderToggles(card, toggles) {
  if (!card.toggles_label) return h("div", { class: "rows" }, renderToggleRows(toggles));
  // Collapsible: remember open/closed per card so the 5 s refresh keeps it.
  const key = `panel-open:${card.id || card.title}`;
  const details = h(
    "details",
    { class: "rows toggles", open: storageGet(key) === "1" },
    h("summary", {}, mdi("mdi:cog", "row-icon"), h("span", {}, `${card.toggles_label} (${toggles.length} switch${toggles.length === 1 ? "" : "es"})`)),
    renderToggleRows(toggles),
  );
  details.addEventListener("toggle", () => storageSet(key, details.open ? "1" : "0"));
  return details;
}

function renderCard(card) {
  const stats = card.stats || [];
  const toggles = card.toggles || [];
  const actions = card.actions || [];
  const links = card.links || [];
  const hero = card.hero || [];
  return h(
    "section",
    { class: `card${card.off ? " is-off" : ""}${card.wide ? " wide" : ""}` },
    h(
      "div",
      { class: "card-head" },
      h(
        "div",
        { class: "card-head-main" },
        mdi(card.icon, "card-icon"),
        h("div", {}, h("h3", { class: "card-title" }, card.title), card.subtitle && h("p", { class: "card-sub" }, card.subtitle)),
      ),
      card.badge && h("span", { class: `badge ${card.badge.tone || ""}` }, card.badge.text),
    ),
    h(
      "div",
      { class: "card-body" },
      hero.length > 0 && renderHero(hero),
      card.progress && renderProgress(card.progress),
      card.chart && (card.chart.bars || []).length > 0 && renderChart(card.chart),
      stats.length > 0 &&
        h(
          "div",
          { class: "stats" },
          stats.map((s) =>
            h("div", {}, h("div", { class: "stat-label" }, s.label), h("div", { class: "stat-value" }, s.value, s.unit && s.value !== "-" && h("span", { class: "stat-unit" }, s.unit))),
          ),
        ),
      card.table && renderTable(card.table, card.id),
    ),
    toggles.length > 0 && renderToggles(card, toggles),
    links.length > 0 &&
      h(
        "div",
        { class: "rows links" },
        links.map((l) =>
          h(
            "div",
            { class: "row" },
            mdi(l.icon, "row-icon"),
            h("div", { class: "row-text" }, h("div", { class: "row-label" }, l.label), l.description && h("div", { class: "row-desc" }, l.description)),
            (l.path || l.url) && renderLinkButton(l),
          ),
        ),
      ),
    card.notice &&
      h(
        "div",
        { class: `notice ${card.notice.tone || ""}` },
        mdi(card.notice.tone === "ok" || card.notice.tone === "neutral" ? "mdi:information" : "mdi:alert", "notice-icon"),
        h("span", {}, card.notice.text),
      ),
    card.empty && stats.length === 0 && toggles.length === 0 && links.length === 0 && !card.table && h("div", { class: `empty${card.mono ? " mono" : ""}` }, card.empty),
    actions.length > 0 && h("div", { class: "actions" }, actions.map(renderAction)),
  );
}

let lastState = null;
let activePage = "";
try {
  activePage = sessionStorage.getItem("panel-page") || "";
} catch (_err) {
  // Storage blocked: the first page opens on every load.
}

function renderTabs(pages) {
  const tabs = h("nav", { class: "tabs", role: "tablist" });
  for (const page of pages) {
    const selected = page.id === activePage;
    const tab = h("button", { class: `tab${selected ? " active" : ""}`, type: "button", role: "tab", "aria-selected": selected ? "true" : "false" }, mdi(page.icon, "btn-icon"), page.title);
    tab.addEventListener("click", () => {
      activePage = page.id;
      try {
        sessionStorage.setItem("panel-page", activePage);
      } catch (_err) {
        // not persisted
      }
      if (lastState) render(lastState);
      window.scrollTo(0, 0);
    });
    tabs.append(tab);
  }
  return tabs;
}

function render(state) {
  lastState = state;
  // Optional pages: state.pages = [{id, title, icon}], each section names its page (default: the first one).
  const pages = Array.isArray(state.pages) ? state.pages : [];
  if (pages.length && !pages.some((p) => p.id === activePage)) activePage = pages[0].id;
  const visible = (state.sections || []).filter((section) => pages.length === 0 || (section.page || pages[0].id) === activePage);
  document.title = state.title || "Panel";
  document.getElementById("title").textContent = state.title || "";
  document.getElementById("subtitle").textContent = state.subtitle || "";
  const container = document.getElementById("sections");
  // A table search box being typed in keeps its focus and caret through a re-render.
  const active = document.activeElement;
  const typing =
    active && active.matches && active.matches(".table-search input") ? { key: active.dataset.key, start: active.selectionStart, end: active.selectionEnd } : null;
  container.replaceChildren(
    ...(pages.length > 1 ? [renderTabs(pages)] : []),
    ...visible.map((section) =>
      h("div", {}, section.title && h("h2", { class: "section-title" }, mdi(section.icon, "section-icon"), section.title), h("div", { class: "grid" }, (section.cards || []).map(renderCard))),
    ),
  );
  if (typing) {
    const again = [...container.querySelectorAll(".table-search input")].find((el) => el.dataset.key === typing.key);
    if (again) {
      again.focus();
      try {
        again.setSelectionRange(typing.start, typing.end);
      } catch (_err) {
        // not every input type has a caret
      }
    }
  }
}

async function refresh(force) {
  if (pending > 0 && !force) return;
  try {
    const query = stateTag ? `?known=${encodeURIComponent(stateTag)}` : "";
    const response = await fetch(`api/state${query}`, { credentials: "same-origin", cache: "no-store" });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const text = await response.text();
    if (text === lastJson || pending > 0) return;
    const state = JSON.parse(text);
    if (state.unchanged === true) return;
    render(state);
    lastJson = text;
    stateTag = response.headers.get("X-Panel-State") || "";
  } catch (err) {
    lastJson = stateTag = ""; // draw the page again after the message below
    document.getElementById("subtitle").textContent = `Cannot reach the app (${err.message}); retrying…`;
  }
}

// Poll only while the panel is visible: a hidden tab or a closed sidebar panel
// costs neither the browser nor the app anything.
setupExit();
syncTheme();
setInterval(() => document.hidden || syncTheme(), THEME_SYNC_MS);
refresh(true);
setInterval(() => document.hidden || refresh(false), POLL_MS);
document.addEventListener("visibilitychange", () => {
  if (!document.hidden) {
    syncTheme();
    refresh(true);
  }
});
