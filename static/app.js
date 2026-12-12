const state = {
  meta: null,
  items: [],
  manual: [],
  snapshot: null,
  settingsReady: false,
  inspect: null,
  editingId: null,
  confirmDuplicate: false,
  pendingQueue: null,
};

const LABELS = {
  not_started: "Not started",
  started: "Started",
  queued: "Queued",
  downloading: "Downloading",
  paused: "Paused",
  completed: "Completed",
  failed: "Failed",
  cancelled: "Cancelled",
  on_nas: "On NAS",
  manual: "Manual",
};

function el(tag, attrs, children) {
  const node = document.createElement(tag);
  Object.entries(attrs || {}).forEach(([key, value]) => {
    if (value == null) return;
    if (key === "text") node.textContent = String(value);
    else node.setAttribute(key, String(value));
  });
  (children || []).forEach((child) => {
    if (child) node.append(child);
  });
  return node;
}

function formatBytes(n) {
  if (n == null || Number.isNaN(Number(n))) return "n/a";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let value = Number(n);
  let index = 0;
  while (value >= 1000 && index < units.length - 1) {
    value /= 1000;
    index += 1;
  }
  const digits = index === 0 ? 0 : 1;
  return value.toFixed(digits) + " " + units[index];
}

function formatRate(bps) {
  if (!bps) return "0 B/s";
  return formatBytes(bps) + "/s";
}

function formatEta(seconds) {
  if (seconds == null || seconds === "") return "calculating";
  let sec = Math.max(0, Math.round(Number(seconds)));
  const hours = Math.floor(sec / 3600);
  const minutes = Math.floor((sec % 3600) / 60);
  sec = sec % 60;
  if (hours) return hours + "h " + minutes + "m";
  if (minutes) return minutes + "m " + sec + "s";
  return sec + "s";
}

function flash(message) {
  const node = document.getElementById("flash");
  if (!message) {
    node.hidden = true;
    node.textContent = "";
    return;
  }
  node.hidden = false;
  node.textContent = message;
}

async function api(path, options) {
  const response = await fetch(path, options);
  const text = await response.text();
  let body = null;
  if (text) {
    try {
      body = JSON.parse(text);
    } catch (err) {
      body = { detail: text };
    }
  }
  if (!response.ok) {
    const detail = body && body.detail;
    let message = response.statusText;
    if (typeof detail === "string") message = detail;
    else if (detail && detail.message) message = detail.message;
    const error = new Error(message);
    error.status = response.status;
    error.payload = body;
    throw error;
  }
  return body;
}

function jsonOptions(payload) {
  return {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  };
}

function statusOf(item) {
  const live = state.snapshot && state.snapshot.item_status[item.id];
  if (live && live.status) return live.status;
  return item.status || "not_started";
}

function showTab(name) {
  document.querySelectorAll(".tabs button").forEach((button) => {
    button.classList.toggle("on", button.dataset.tab === name);
  });
  document.querySelectorAll("main section").forEach((section) => {
    section.hidden = section.dataset.view !== name;
  });
}

function renderStats() {
  const snap = state.snapshot;
  const node = document.getElementById("stats");
  node.textContent = "";
  if (!snap) return;
  const totals = snap.totals;
  const bits = [
    totals.done + " of " + totals.downloadable + " downloadable done",
    formatBytes(totals.bytes_downloaded) + " transferred",
    formatBytes(totals.bytes_selected) + " selected",
    formatBytes(totals.bytes_catalog) + " catalog",
    formatRate(totals.speed_bps),
    totals.eta_seconds != null ? "ETA " + formatEta(totals.eta_seconds) : "ETA calculating",
  ];
  bits.forEach((text) => node.append(el("span", { class: "chip", text })));
  document.getElementById("base-line").textContent = "Archive folder: " + snap.base_dir;
  const schedule = document.getElementById("schedule-line");
  if (schedule) schedule.textContent = (snap.schedule && snap.schedule.message) || "";
  if (snap.disk && snap.disk.hold) flash(snap.disk.message);
}

function renderPrereqs() {
  const snap = state.snapshot;
  const bar = document.getElementById("prereq-bar");
  bar.textContent = "";
  if (!snap || !snap.prereqs) return;
  const order = [
    ["hf", "hf CLI"],
    ["git", "git"],
    ["curl", "curl"],
    ["docker", "docker"],
    ["hf_login", "HF login"],
  ];
  order.forEach(([key, label]) => {
    const row = snap.prereqs[key];
    if (!row) return;
    const ok = !!row.ok;
    const extra = row.optional ? " (optional)" : "";
    const chip = el("span", { class: ok ? "chip ok" : "chip bad", "data-testid": "prereq-" + key });
    chip.append(el("span", { text: label + (ok ? ": ready" : ": missing") + extra }));
    if (!ok && row.fix) {
      const copy = el("button", { type: "button", "data-action": "copy-fix", "data-fix": row.fix, text: "Copy fix" });
      chip.append(document.createTextNode(" "));
      chip.append(copy);
    }
    bar.append(chip);
  });
  if (snap.prereqs.hf && !snap.prereqs.hf.ok) {
    bar.append(el("button", { type: "button", "data-action": "install-hf", "data-testid": "install-hf", text: "Install hf CLI" }));
  }
  const login = snap.prereqs.hf_login;
  if (login && login.detail) {
    bar.append(el("span", { class: "chip", text: login.detail }));
  }
}

function renderPacks() {
  const snap = state.snapshot;
  const list = document.getElementById("pack-list");
  if (!snap) return;
  list.textContent = "";
  snap.packs.forEach((pack) => {
    const pct = pack.items_total ? Math.round((pack.items_done / pack.items_total) * 100) : 0;
    const title = (pack.number ? String(pack.number).padStart(2, "0") + " " : "Custom ") + pack.title;
    const card = el("article", { class: "card", "data-testid": "pack-" + pack.id });
    card.append(el("h3", { text: title }));
    const badges = el("div", {});
    if (pack.giant) badges.append(el("span", { class: "badge giant", text: "Own pack" }));
    if (pack.custom) badges.append(el("span", { class: "badge", text: "Custom" }));
    card.append(badges);
    card.append(el("p", { class: "meta", text: "Suite " + (pack.suite || "mix") + ", " + pack.items_done + " of " + pack.items_total + ", " + pack.gb + " GB" }));
    const bar = el("div", { class: "bar" });
    const fill = el("span", {});
    fill.style.width = pct + "%";
    bar.append(fill);
    card.append(bar);
    const actions = el("div", { class: "actions" });
    actions.append(el("button", { type: "button", "data-action": "queue-pack", "data-id": pack.id, "data-testid": "queue-pack-" + pack.id, text: "Queue pack" }));
    actions.append(el("button", { type: "button", "data-action": "space-pack", "data-id": pack.id, "data-testid": "space-pack-" + pack.id, text: "Check space" }));
    card.append(actions);
    list.append(card);
  });
}

function passesFilters(item) {
  const suite = document.getElementById("suite-filter").value;
  const tier = document.getElementById("tier-filter").value;
  const status = document.getElementById("status-filter").value;
  const license = document.getElementById("license-filter").value;
  const query = document.getElementById("search").value.trim().toLowerCase();
  if (suite !== "all" && String(item.suite) !== suite) return false;
  if (tier !== "all" && item.tier !== tier) return false;
  if (license !== "all" && item.license_group !== license && item.license !== license) return false;
  if (status !== "all" && statusOf(item) !== status) return false;
  if (query) {
    const hay = [item.name, item.src, item.note, item.license, item.download_url].join(" ").toLowerCase();
    if (!hay.includes(query)) return false;
  }
  return true;
}

function renderBanners(visible) {
  const suite = document.getElementById("suite-filter").value;
  const gguf = document.getElementById("gguf-banner");
  const companion = document.getElementById("companion-banner");
  const show3 = suite === "3" || visible.some((item) => item.suite === 3);
  const show7 = suite === "7" || visible.some((item) => item.suite === 7);
  if (show3 && state.meta && state.meta.warnings["3"]) {
    gguf.hidden = false;
    gguf.textContent = "Suite 3 GGUF trap. " + state.meta.warnings["3"];
  } else gguf.hidden = true;
  if (show7 && state.meta && state.meta.warnings["7"]) {
    companion.hidden = false;
    companion.textContent = "Companion files. " + state.meta.warnings["7"];
  } else companion.hidden = true;
}

function renderCatalog() {
  const list = document.getElementById("item-list");
  const visible = state.items.filter(passesFilters);
  renderBanners(visible);
  list.textContent = "";
  if (!visible.length) {
    list.append(el("p", { class: "help", text: "No items match these filters." }));
    return;
  }
  visible.forEach((item) => {
    const status = statusOf(item);
    const row = el("article", { class: "item-row", "data-testid": "item-" + item.id });
    const title = el("div", {});
    title.append(el("strong", { text: item.name }));
    if (item.started) title.append(document.createTextNode(" "));
    if (item.started) title.append(el("span", { class: "badge started", text: "Started" }));
    if (item.gated) title.append(el("span", { class: "badge gated", text: "Gated" }));
    if (item.companion_group) title.append(el("span", { class: "badge", text: "Companion set" }));
    if (item.bundles_companions) title.append(el("span", { class: "badge", text: "Includes encoder and VAE" }));
    if (item.custom) title.append(el("span", { class: "badge", text: "Custom" }));
    title.append(el("div", { class: "meta", text: item.src }));
    row.append(title);
    row.append(el("div", { text: "Suite " + item.suite }));
    row.append(el("div", { text: item.tier }));
    row.append(el("div", { text: item.license_group || item.license }));
    row.append(el("div", { text: (item.gb || 0) + " GB" }));
    row.append(el("div", { text: LABELS[status] || status }));
    const actions = el("div", { class: "actions" });
    if (item.method !== "manual") {
      actions.append(el("button", { type: "button", "data-action": "queue-item", "data-id": item.id, text: "Queue" }));
      const onNas = status === "on_nas";
      actions.append(el("button", {
        type: "button",
        "data-action": "on-nas",
        "data-id": item.id,
        "data-enabled": onNas ? "false" : "true",
        text: onNas ? "Clear on NAS" : "On NAS",
      }));
    }
    actions.append(el("button", { type: "button", "data-action": "command", "data-id": item.id, text: "Command" }));
    actions.append(el("button", { type: "button", "data-action": "folder", "data-id": item.id, text: "Folder" }));
    row.append(actions);
    list.append(row);
  });
}

function renderQueue() {
  const snap = state.snapshot;
  const list = document.getElementById("queue-list");
  if (!snap) return;
  list.textContent = "";
  if (!snap.queue.length) {
    list.append(el("p", { class: "help", text: "The queue is empty." }));
    return;
  }
  snap.queue.forEach((row) => {
    const card = el("article", { class: "queue-row", "data-testid": "queue-row-" + row.id });
    card.append(el("div", { text: row.name || row.id }));
    card.append(el("div", { text: LABELS[row.status] || row.status }));
    card.append(el("div", { text: formatBytes(row.bytes_done) + " / " + formatBytes(row.bytes_total) }));
    card.append(el("div", { text: formatRate(row.speed_bps) }));
    card.append(el("div", { text: row.status === "downloading" ? formatEta(row.eta_seconds) : "" }));
    const actions = el("div", { class: "actions" });
    actions.append(el("button", { type: "button", "data-action": "up", "data-id": row.id, text: "Up" }));
    actions.append(el("button", { type: "button", "data-action": "down", "data-id": row.id, text: "Down" }));
    actions.append(el("button", { type: "button", "data-action": "top", "data-id": row.id, text: "Top" }));
    if (row.status === "paused") actions.append(el("button", { type: "button", "data-action": "resume", "data-id": row.id, text: "Resume" }));
    else actions.append(el("button", { type: "button", "data-action": "pause", "data-id": row.id, text: "Pause" }));
    actions.append(el("button", { type: "button", "data-action": "cancel", "data-id": row.id, text: "Cancel" }));
    actions.append(el("button", { type: "button", "data-action": "retry", "data-id": row.id, text: "Retry" }));
    actions.append(el("button", { type: "button", "data-action": "logs", "data-id": row.id, text: "Log" }));
    card.append(actions);
    if (row.error) card.append(el("div", { class: "meta", text: row.error }));
    list.append(card);
  });
}

function renderManual() {
  const list = document.getElementById("manual-list");
  const checks = (state.snapshot && state.snapshot.manual_checks) || {};
  list.textContent = "";
  state.manual.forEach((item) => {
    const row = el("article", { class: "manual-row" });
    const label = el("label", { class: "check" });
    const box = el("input", { type: "checkbox", "data-testid": "manual-" + item.id, "data-action": "manual-check", "data-id": item.id });
    if (checks[item.id]) box.checked = true;
    label.append(box);
    label.append(el("span", { text: item.name }));
    row.append(label);
    row.append(el("div", { class: "meta", text: item.note || "" }));
    if (String(item.src || "").startsWith("http")) {
      row.append(el("a", { href: item.src, target: "_blank", rel: "noreferrer", text: item.src }));
    } else {
      row.append(el("div", { class: "meta", text: item.src }));
    }
    list.append(row);
  });
}

function renderCustomList() {
  const list = document.getElementById("custom-item-list");
  list.textContent = "";
  const custom = state.items.filter((item) => item.custom);
  if (!custom.length) {
    list.append(el("p", { class: "help", text: "No custom repos yet." }));
    return;
  }
  custom.forEach((item) => {
    const row = el("article", { class: "manual-row", "data-testid": "custom-" + item.id });
    row.append(el("strong", { text: item.name }));
    row.append(el("div", { class: "meta", text: item.src + ", " + (LABELS[statusOf(item)] || "") }));
    const actions = el("div", { class: "actions" });
    actions.append(el("button", { type: "button", "data-action": "edit-custom", "data-id": item.id, "data-testid": "custom-edit-" + item.id, text: "Edit" }));
    actions.append(el("button", { type: "button", "data-action": "delete-custom", "data-id": item.id, "data-testid": "custom-delete-" + item.id, text: "Delete" }));
    row.append(actions);
    const confirm = el("div", { hidden: "hidden", "data-confirm-for": item.id });
    confirm.append(el("button", { type: "button", "data-action": "delete-custom-confirm", "data-id": item.id, "data-testid": "custom-delete-confirm-" + item.id, text: "Confirm delete" }));
    row.append(confirm);
    list.append(row);
  });
}

function fillSettingsOnce() {
  if (state.settingsReady || !state.snapshot) return;
  const settings = state.snapshot.settings;
  document.getElementById("base-dir").value = state.snapshot.base_dir || "";
  document.getElementById("concurrency").value = settings.max_concurrent;
  document.getElementById("throttle-enabled").checked = !!settings.throttle_enabled;
  document.getElementById("throttle-mbps").value = settings.throttle_mbps;
  document.getElementById("min-free").value = settings.min_free_gb;
  document.getElementById("schedule-enabled").checked = !!settings.schedule_enabled;
  document.getElementById("schedule-start").value = settings.schedule_start_hour;
  document.getElementById("schedule-end").value = settings.schedule_end_hour;
  document.getElementById("schedule-override").checked = !!settings.schedule_override;
  document.getElementById("max-retries").value = settings.max_retries;
  document.getElementById("retry-base").value = settings.retry_base_seconds;
  document.getElementById("http-engine").value = settings.http_engine || "auto";
  const token = document.getElementById("token-status");
  token.textContent = state.snapshot.token_set ? "A token is set in memory." : "No token in memory.";
  state.settingsReady = true;
}

function fillSuiteSelects() {
  const suite = document.getElementById("suite-filter");
  const addSuite = document.getElementById("add-repo-suite");
  const license = document.getElementById("license-filter");
  if (suite.options.length) return;
  suite.append(el("option", { value: "all", text: "All suites" }));
  state.meta.suites.forEach((row) => {
    const label = "Suite " + row.n + ": " + row.short;
    suite.append(el("option", { value: String(row.n), text: label }));
    addSuite.append(el("option", { value: String(row.n), text: label }));
  });
  license.append(el("option", { value: "all", text: "All licenses" }));
  state.meta.license_groups.forEach((group) => license.append(el("option", { value: group, text: group })));
  document.getElementById("folder-tree").textContent = state.meta.folder_tree || "";
  const notes = document.getElementById("unverified");
  notes.textContent = "";
  (state.meta.unverified || []).forEach((row) => {
    notes.append(el("p", { text: row.item + ": " + row.finding }));
  });
}

function fillPackSelect() {
  const select = document.getElementById("add-repo-pack");
  const current = select.value;
  select.textContent = "";
  select.append(el("option", { value: "", text: "No pack yet" }));
  select.append(el("option", { value: "__new__", text: "Create a custom pack" }));
  (state.snapshot ? state.snapshot.packs : []).forEach((pack) => {
    if (pack.id === "unpacked") return;
    const label = (pack.number ? String(pack.number).padStart(2, "0") + " " : "") + pack.title;
    select.append(el("option", { value: pack.id, text: label }));
  });
  if (current) select.value = current;
}

function selectedFile() {
  const picked = document.querySelector("input[name=filepick]:checked");
  if (!picked || !picked.value) return "";
  return picked.value;
}

function renderFiles(files, preferred) {
  const box = document.getElementById("add-repo-files");
  box.textContent = "";
  const full = el("label", { class: "file" });
  const fullInput = el("input", { type: "radio", name: "filepick", value: "", "data-testid": "file-full" });
  full.append(fullInput);
  full.append(el("span", { text: "Full snapshot" }));
  box.append(full);
  const sorted = (files || []).slice().sort((a, b) => Number(b.gguf) - Number(a.gguf) || String(a.path).localeCompare(String(b.path)));
  sorted.slice(0, 300).forEach((file) => {
    const label = el("label", { class: "file" });
    const input = el("input", { type: "radio", name: "filepick", value: file.path, "data-testid": "file-" + file.path });
    label.append(input);
    const size = file.size ? " (" + formatBytes(file.size) + ")" : "";
    label.append(el("span", { text: file.path + size + (file.gguf ? " GGUF" : "") }));
    box.append(label);
  });
  const match = preferred && box.querySelector('input[value="' + CSS.escape(preferred) + '"]');
  if (match) match.checked = true;
  else fullInput.checked = true;
  box.onchange = () => {
    const chosen = selectedFile();
    const found = (files || []).find((row) => row.path === chosen);
    if (found && found.size) document.getElementById("add-repo-size").value = (found.size / 1000000000).toFixed(4);
    else if (state.inspect) document.getElementById("add-repo-size").value = state.inspect.gb || 0;
  };
}

function openAddPanel() {
  document.getElementById("add-repo-panel").hidden = false;
  fillPackSelect();
}

function closeAddPanel() {
  document.getElementById("add-repo-panel").hidden = true;
}

async function inspectQuery() {
  const error = document.getElementById("add-repo-error");
  error.hidden = true;
  const button = document.getElementById("add-repo-inspect");
  button.disabled = true;
  button.textContent = "Fetching metadata...";
  try {
    const result = await api("/api/custom/inspect", jsonOptions({ query: document.getElementById("add-repo-query").value }));
    state.inspect = result;
    state.editingId = null;
    state.confirmDuplicate = false;
    document.getElementById("add-repo-title").textContent = "Add Repo / Model";
    document.getElementById("inspect-fields").hidden = false;
    document.getElementById("add-repo-name").value = result.name || "";
    document.getElementById("add-repo-license").value = result.license || "";
    document.getElementById("add-repo-size").value = result.gb || 0;
    document.getElementById("add-repo-gated").checked = !!result.gated;
    document.getElementById("add-repo-warnings").textContent = (result.warnings || []).join(" ");
    renderFiles(result.files || [], result.preferred_file);
    document.getElementById("add-repo-anyway").hidden = true;
  } catch (err) {
    error.hidden = false;
    error.textContent = err.message;
  } finally {
    button.disabled = false;
    button.textContent = "Inspect / Fetch Metadata";
  }
}

function customBody(queue) {
  const info = state.inspect || {};
  const pack = document.getElementById("add-repo-pack").value;
  const file = info.kind === "hf" || String(info.method || "").startsWith("hf") ? selectedFile() : "";
  let method = info.method || "hf_snapshot";
  if (file) method = "hf_files";
  if (!file && String(method) === "hf_files") method = "hf_snapshot";
  return {
    name: document.getElementById("add-repo-name").value,
    suite: Number(document.getElementById("add-repo-suite").value || 1),
    tier: document.getElementById("add-repo-tier").value,
    method,
    src: info.src || document.getElementById("add-repo-query").value.trim(),
    license: document.getElementById("add-repo-license").value,
    note: info.note || "",
    include: file ? [file] : [],
    download_url: info.download_url || null,
    gated: document.getElementById("add-repo-gated").checked,
    estimated: !!info.estimated,
    pack_id: pack && pack !== "__new__" ? pack : null,
    new_pack_title: pack === "__new__" ? document.getElementById("add-repo-new-pack").value : null,
    files: info.files || [],
    snapshot_bytes: info.snapshot_bytes || 0,
    page_url: info.page_url || null,
    gb: Number(document.getElementById("add-repo-size").value || 0),
    kind: info.kind || null,
    confirm_duplicate: state.confirmDuplicate,
    queue,
    confirm_space: false,
  };
}

async function saveCustom(queue) {
  if (!state.inspect && !state.editingId) {
    flash("Inspect the repo before saving it.");
    return;
  }
  const path = state.editingId ? "/api/custom/" + state.editingId : "/api/custom";
  const options = jsonOptions(customBody(queue && !state.editingId));
  if (state.editingId) options.method = "PUT";
  try {
    await api(path, options);
    state.confirmDuplicate = false;
    document.getElementById("add-repo-anyway").hidden = true;
    flash(state.editingId ? "Custom repo updated." : "Custom repo saved.");
    await refreshItems();
    renderCustomList();
  } catch (err) {
    const detail = err.payload && err.payload.detail;
    if (err.status === 409 && detail && detail.duplicate_of) {
      document.getElementById("add-repo-anyway").hidden = false;
      flash(detail.message + " Use Save anyway to keep a second copy.");
      return;
    }
    if (err.status === 409 && detail && detail.preflight) {
      state.pendingQueue = { item_ids: detail.saved_id ? [detail.saved_id] : [], confirm_space: true };
      showSpace(detail);
      await refreshItems();
      return;
    }
    flash(err.message);
  }
}

function showSpace(detail) {
  const node = document.getElementById("space-result");
  const preflight = detail.preflight || detail;
  node.hidden = false;
  node.textContent = (detail.message || preflight.message || "Check space") + " Need " + formatBytes(preflight.need_bytes) + ", free " + formatBytes(preflight.free_bytes) + ".";
  document.getElementById("queue-anyway-row").hidden = false;
}

async function queueBody(body) {
  try {
    const result = await api("/api/queue", jsonOptions(body));
    document.getElementById("queue-anyway-row").hidden = true;
    if (result.warnings && result.warnings.length) flash(result.warnings.join(" "));
    else flash("Queued " + result.queued.length + " item(s).");
    await refreshSoon();
  } catch (err) {
    const detail = err.payload && err.payload.detail;
    if (err.status === 409 && detail && detail.preflight) {
      state.pendingQueue = Object.assign({}, body, { confirm_space: true });
      showSpace(detail);
      return;
    }
    flash(err.message);
  }
}

async function refreshItems() {
  const payload = await api("/api/items");
  state.items = payload.items;
  const manual = await api("/api/manual");
  state.manual = manual.items;
  renderCatalog();
  renderManual();
  renderCustomList();
}

async function refreshSoon() {
  state.snapshot = await api("/api/snapshot");
  renderStats();
  renderPrereqs();
  renderPacks();
  renderQueue();
  renderCatalog();
  renderManual();
  fillSettingsOnce();
  const token = document.getElementById("token-status");
  if (document.activeElement !== document.getElementById("hf-token")) {
    token.textContent = state.snapshot.token_set ? "A token is set in memory." : "No token in memory.";
  }
}

function editCustom(id) {
  const item = state.items.find((row) => row.id === id);
  if (!item) return;
  state.editingId = id;
  state.inspect = {
    method: item.method,
    kind: item.kind,
    src: item.src,
    files: item.known_files || [],
    snapshot_bytes: item.size_bytes_est,
    download_url: item.download_url,
    page_url: item.page_url,
    note: item.note,
    estimated: item.estimated,
    gb: item.gb,
    preferred_file: (item.include || [])[0] || null,
  };
  openAddPanel();
  document.getElementById("add-repo-title").textContent = "Edit repo";
  document.getElementById("inspect-fields").hidden = false;
  document.getElementById("add-repo-query").value = item.src;
  document.getElementById("add-repo-name").value = item.name;
  document.getElementById("add-repo-license").value = item.license;
  document.getElementById("add-repo-size").value = item.gb;
  document.getElementById("add-repo-gated").checked = !!item.gated;
  document.getElementById("add-repo-suite").value = String(item.suite);
  document.getElementById("add-repo-tier").value = item.tier || "opt";
  fillPackSelect();
  if (item.pack_id) document.getElementById("add-repo-pack").value = item.pack_id;
  renderFiles(item.known_files || [], (item.include || [])[0]);
}

async function deleteCustom(id) {
  await api("/api/custom/" + id, { method: "DELETE" });
  flash("Custom repo deleted.");
  if (state.editingId === id) state.editingId = null;
  await refreshItems();
  await refreshSoon();
}

document.querySelectorAll(".tabs button").forEach((button) => {
  button.addEventListener("click", () => showTab(button.dataset.tab));
});

document.getElementById("add-repo-open").addEventListener("click", openAddPanel);
document.getElementById("add-repo-close").addEventListener("click", closeAddPanel);
document.getElementById("add-repo-inspect").addEventListener("click", inspectQuery);
document.getElementById("add-repo-query").addEventListener("keydown", (event) => {
  if (event.key === "Enter") inspectQuery();
});
document.getElementById("add-repo-save").addEventListener("click", () => saveCustom(false));
document.getElementById("add-repo-save-queue").addEventListener("click", () => saveCustom(true));
document.getElementById("add-repo-anyway").addEventListener("click", () => {
  state.confirmDuplicate = true;
  saveCustom(false);
});
document.getElementById("add-repo-pack").addEventListener("change", () => {
  const field = document.getElementById("add-repo-new-pack");
  field.hidden = document.getElementById("add-repo-pack").value !== "__new__";
});
["suite-filter", "tier-filter", "status-filter", "license-filter"].forEach((id) => {
  document.getElementById(id).addEventListener("change", renderCatalog);
});
document.getElementById("search").addEventListener("input", renderCatalog);

document.getElementById("pause-all").addEventListener("click", async () => {
  await api("/api/queue/pause-all", { method: "POST" });
  await refreshSoon();
});
document.getElementById("resume-all").addEventListener("click", async () => {
  await api("/api/queue/resume-all", { method: "POST" });
  await refreshSoon();
});
document.getElementById("queue-anyway").addEventListener("click", async () => {
  if (state.pendingQueue) await queueBody(state.pendingQueue);
});

document.getElementById("save-settings").addEventListener("click", async () => {
  const payload = {
    max_concurrent: Number(document.getElementById("concurrency").value),
    throttle_enabled: document.getElementById("throttle-enabled").checked,
    throttle_mbps: Number(document.getElementById("throttle-mbps").value),
    min_free_gb: Number(document.getElementById("min-free").value),
    schedule_enabled: document.getElementById("schedule-enabled").checked,
    schedule_start_hour: Number(document.getElementById("schedule-start").value),
    schedule_end_hour: Number(document.getElementById("schedule-end").value),
    schedule_override: document.getElementById("schedule-override").checked,
    max_retries: Number(document.getElementById("max-retries").value),
    retry_base_seconds: Number(document.getElementById("retry-base").value),
    http_engine: document.getElementById("http-engine").value,
  };
  try {
    await api("/api/settings", jsonOptions(payload));
    document.getElementById("settings-status").textContent = "Saved.";
  } catch (err) {
    document.getElementById("settings-status").textContent = err.message;
  }
});
document.getElementById("save-base").addEventListener("click", async () => {
  try {
    await api("/api/base-dir", jsonOptions({ path: document.getElementById("base-dir").value }));
    flash("Archive folder saved.");
    await refreshSoon();
  } catch (err) {
    flash(err.message);
  }
});
document.getElementById("save-token").addEventListener("click", async () => {
  const result = await api("/api/auth/token", jsonOptions({ token: document.getElementById("hf-token").value }));
  document.getElementById("hf-token").value = "";
  document.getElementById("token-status").textContent = result.token_set ? "A token is set in memory." : "No token in memory.";
  await refreshSoon();
});
document.getElementById("clear-token").addEventListener("click", async () => {
  await api("/api/auth/token", { method: "DELETE" });
  document.getElementById("token-status").textContent = "No token in memory.";
  await refreshSoon();
});
document.getElementById("preset-save").addEventListener("click", async () => {
  const ids = (state.snapshot && state.snapshot.queue || []).map((row) => row.id);
  await api("/api/presets", jsonOptions({ name: document.getElementById("preset-name").value, item_ids: ids }));
  document.getElementById("export-status").textContent = "Preset saved.";
});
document.getElementById("preset-apply").addEventListener("click", async () => {
  await queueBodyFromPreset();
});
document.getElementById("export-state").addEventListener("click", async () => {
  const payload = await api("/api/export");
  const blob = new Blob([JSON.stringify(payload, null, 2)], { type: "application/json" });
  const link = document.createElement("a");
  link.href = URL.createObjectURL(blob);
  link.download = "archive-state.json";
  link.click();
  document.getElementById("export-status").textContent = "Export ready (" + (payload.items ? Object.keys(payload.items).length : 0) + " item records).";
});
document.getElementById("import-state").addEventListener("change", async (event) => {
  const file = event.target.files && event.target.files[0];
  if (!file) return;
  const text = await file.text();
  await api("/api/import", jsonOptions(JSON.parse(text)));
  document.getElementById("export-status").textContent = "Import applied.";
  state.settingsReady = false;
  await refreshItems();
  await refreshSoon();
});
document.getElementById("hash-generate").addEventListener("click", async () => {
  try {
    const result = await api("/api/hash/generate", jsonOptions({ path: document.getElementById("hash-path").value }));
    document.getElementById("hash-result").textContent = "Generated " + result.count + " hashes.";
  } catch (err) {
    document.getElementById("hash-result").textContent = err.message;
  }
});
document.getElementById("hash-verify").addEventListener("click", async () => {
  try {
    const result = await api("/api/hash/verify", jsonOptions({ path: document.getElementById("hash-path").value }));
    document.getElementById("hash-result").textContent = result.ok
      ? "Verified " + result.checked + " files."
      : "Changed " + result.changed.length + ", missing " + result.missing.length + ".";
  } catch (err) {
    document.getElementById("hash-result").textContent = err.message;
  }
});

async function queueBodyFromPreset() {
  const name = document.getElementById("preset-name").value;
  try {
    await api("/api/presets/apply", jsonOptions({ name, confirm_space: false }));
    document.getElementById("export-status").textContent = "Preset applied.";
    await refreshSoon();
  } catch (err) {
    const detail = err.payload && err.payload.detail;
    if (err.status === 409 && detail && detail.preflight) {
      state.pendingQueue = null;
      showSpace(detail);
      const again = document.getElementById("queue-anyway");
      again.onclick = async () => {
        await api("/api/presets/apply", jsonOptions({ name, confirm_space: true }));
        await refreshSoon();
      };
      return;
    }
    flash(err.message);
  }
}

document.body.addEventListener("click", async (event) => {
  const button = event.target.closest("[data-action]");
  if (!button) return;
  const action = button.dataset.action;
  const id = button.dataset.id;
  try {
    if (action === "queue-pack") await queueBody({ pack_id: id });
    else if (action === "queue-item") await queueBody({ item_ids: [id] });
    else if (action === "space-pack") {
      const result = await api("/api/preflight?pack_id=" + encodeURIComponent(id));
      showSpace({ message: result.message, preflight: result });
      document.getElementById("queue-anyway-row").hidden = !!result.ok;
      if (!result.ok) state.pendingQueue = { pack_id: id, confirm_space: true };
    } else if (action === "pause") {
      await api("/api/items/" + id + "/pause", { method: "POST" });
      await refreshSoon();
    } else if (action === "resume") {
      await api("/api/items/" + id + "/resume", { method: "POST" });
      await refreshSoon();
    } else if (action === "cancel") {
      await api("/api/items/" + id + "/cancel", { method: "POST" });
      await refreshSoon();
    } else if (action === "retry") {
      await api("/api/items/" + id + "/retry", { method: "POST" });
      await refreshSoon();
    } else if (action === "up" || action === "down" || action === "top") {
      await api("/api/queue/reorder", jsonOptions({ id, direction: action }));
      await refreshSoon();
    } else if (action === "on-nas") {
      await api("/api/items/" + id + "/on-nas", jsonOptions({ enabled: button.dataset.enabled === "true" }));
      await refreshSoon();
    } else if (action === "command") {
      const result = await api("/api/items/" + id + "/command");
      const box = document.getElementById("command-output");
      box.hidden = false;
      box.textContent = result.command;
    } else if (action === "folder") {
      const result = await api("/api/items/" + id + "/folder");
      const box = document.getElementById("command-output");
      box.hidden = false;
      box.textContent = result.path;
    } else if (action === "logs") {
      const result = await api("/api/items/" + id + "/logs");
      const box = document.getElementById("log-view");
      box.hidden = false;
      box.textContent = (result.lines || []).join("\n");
    } else if (action === "manual-check") {
      await api("/api/manual/" + id, jsonOptions({ checked: button.checked }));
    } else if (action === "copy-fix") {
      const box = document.getElementById("command-output");
      box.hidden = false;
      box.textContent = button.dataset.fix;
      showTab("catalog");
    } else if (action === "install-hf") {
      const result = await api("/api/prereqs/install-hf", { method: "POST" });
      flash(result.ok ? "Hugging Face CLI install finished." : "Install did not succeed. Copy the fix command and run it in PowerShell.");
      await refreshSoon();
    } else if (action === "edit-custom") editCustom(id);
    else if (action === "delete-custom") {
      const slot = document.querySelector('[data-confirm-for="' + id + '"]');
      if (slot) slot.hidden = false;
    } else if (action === "delete-custom-confirm") await deleteCustom(id);
  } catch (err) {
    flash(err.message);
  }
});

async function boot() {
  try {
    state.meta = await api("/api/meta");
    fillSuiteSelects();
    await refreshItems();
    await refreshSoon();
    setInterval(() => {
      refreshSoon().catch(() => {});
    }, 1000);
  } catch (err) {
    flash(err.message);
  }
}

boot();
