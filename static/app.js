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
  category: "all",
  openSections: {},
  folderPath: "",
  installTimer: null,
};

const LABELS = {
  not_started: "Not started",
  started: "Started",
  queued: "Queued",
  downloading: "Downloading",
  verifying: "Verifying",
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

const ARCHIVE_TOKEN = (document.querySelector('meta[name="archive-token"]') || {}).content || "";

async function api(path, options) {
  const opts = Object.assign({}, options || {});
  opts.headers = Object.assign({}, opts.headers || {}, { "X-Archive-Token": ARCHIVE_TOKEN });
  const response = await fetch(path, opts);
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
  if (name === "integrity" && typeof loadDriftWatch === "function") loadDriftWatch();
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
  const chosen = snap.base_dir_chosen !== false;
  if (!chosen) document.getElementById("base-line").textContent = "No archive folder chosen yet.";
  const headerFolder = document.getElementById("header-folder");
  if (headerFolder) headerFolder.textContent = chosen ? snap.base_dir : "No folder chosen";
  const banner = document.getElementById("folder-banner");
  if (banner) {
    banner.hidden = chosen;
    document.getElementById("folder-banner-path").textContent = snap.base_dir;
  }
  const schedule = document.getElementById("schedule-line");
  if (schedule) schedule.textContent = (snap.schedule && snap.schedule.message) || "";
  if (snap.disk && snap.disk.hold) flash(snap.disk.message);
}

function renderPrereqs() {
  const snap = state.snapshot;
  const bar = document.getElementById("prereq-bar");
  bar.textContent = "";
  bar.className = "prereqs prereq-row";
  if (!snap || !snap.prereqs) return;
  const tools = [
    ["hf", "hf CLI"],
    ["git", "git"],
    ["curl", "curl"],
    ["docker", "docker"],
    ["aria2", "aria2c"],
  ];
  tools.forEach(([key, label]) => {
    const row = snap.prereqs[key];
    if (!row) return;
    if (key === "aria2" && !(snap.settings && snap.settings.http_engine === "aria2")) return;
    const ok = !!row.ok;
    const extra = row.optional ? " optional" : "";
    const pill = el("button", {
      type: "button",
      class: ok ? "pill ok" : "pill bad",
      "data-testid": "prereq-" + key,
      "data-action": "prereq-info",
      "data-tool": key,
      "data-path": row.path || "",
      text: ok ? label + ": ready" + extra : label + ": missing" + extra,
    });
    bar.append(pill);
    if (!ok) {
      bar.append(el("button", {
        type: "button",
        class: "pill-action",
        "data-testid": "install-now-" + key,
        "data-action": "install-now",
        "data-tool": key,
        text: "Install Now",
      }));
    }
  });
  const login = snap.prereqs.hf_login || {};
  bar.append(el("button", {
    type: "button",
    class: login.ok ? "pill ok" : "pill bad",
    "data-testid": "prereq-hf_login",
    "data-action": "open-login",
    text: login.ok ? "HF login: ready" : "HF login: missing",
  }));
  if (!login.ok) {
    bar.append(el("button", {
      type: "button",
      class: "pill-action",
      "data-testid": "set-token",
      "data-action": "open-login",
      text: "Set Token / Log In",
    }));
    bar.append(el("a", {
      href: "https://huggingface.co/settings/tokens",
      target: "_blank",
      rel: "noopener",
      "data-testid": "hf-token-top-link",
      text: "Get a token on Hugging Face",
    }));
  }
}

function packMatches(pack) {
  const maker = document.getElementById("pack-maker") ? document.getElementById("pack-maker").value : "all";
  const category = document.getElementById("pack-category").value;
  const suite = document.getElementById("pack-suite").value;
  const tier = document.getElementById("pack-tier").value;
  const members = (pack.item_ids || []).map((id) => state.items.find((item) => item.id === id)).filter(Boolean);
  if (maker && maker !== "all" && !members.some((item) => (item.maker === maker) || (item.related_makers || []).includes(maker))) return false;
  if (category === "custom" && !members.some((item) => item.custom)) return false;
  if (category !== "all" && category !== "custom" && !members.some((item) => item.category === category)) return false;
  if (suite !== "all" && String(pack.suite || "") !== suite) return false;
  if (tier !== "all" && !members.some((item) => item.tier === tier)) return false;
  return true;
}

function syncPackFacets() {
  const maker = document.getElementById("pack-maker");
  if (!maker || !state.snapshot) return;
  const packs = state.snapshot.packs || [];
  const pool = packs.filter((pack) => {
    const saved = maker.value;
    maker.value = "all";
    const ok = packMatches(pack);
    maker.value = saved;
    return ok;
  });
  const names = new Set();
  pool.forEach((pack) => {
    (pack.item_ids || []).forEach((id) => {
      const item = state.items.find((row) => row.id === id);
      if (!item) return;
      if (item.maker) names.add(item.maker);
      (item.related_makers || []).forEach((name) => names.add(name));
    });
  });
  const entries = [{ value: "all", label: "All makers (" + pool.length + ")" }];
  Array.from(names).sort().forEach((name) => {
    const count = pool.filter((pack) => (pack.item_ids || []).some((id) => {
      const item = state.items.find((row) => row.id === id);
      return item && matchesMaker(item, name);
    })).length;
    if (count > 0) entries.push({ value: name, label: name + " (" + count + ")" });
  });
  replaceOptions(maker, entries, maker.value);
}

function renderPacks() {
  const snap = state.snapshot;
  const list = document.getElementById("pack-list");
  if (!snap) return;
  syncPackFacets();
  list.textContent = "";
  const visible = snap.packs.filter(packMatches);
  const count = document.getElementById("pack-count");
  if (count) count.textContent = "Showing " + visible.length + " of " + snap.packs.length + " packs";
  if (!visible.length) {
    list.append(el("p", { class: "help", text: "No packs match these filters." }));
    return;
  }
  visible.forEach((pack) => {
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
    actions.append(el("button", { type: "button", "data-action": "inspect-pack", "data-id": pack.id, "data-testid": "inspect-pack-" + pack.id, text: "Inspect Pack & Checksums" }));
    actions.append(el("button", { type: "button", "data-action": "queue-pack", "data-id": pack.id, "data-testid": "queue-pack-" + pack.id, text: "Queue pack" }));
    actions.append(el("button", { type: "button", "data-action": "space-pack", "data-id": pack.id, "data-testid": "space-pack-" + pack.id, text: "Check space" }));
    card.append(actions);
    list.append(card);
  });
}

function matchesMaker(item, maker) {
  if (!maker || maker === "all") return true;
  return item.maker === maker || (item.related_makers || []).includes(maker);
}

function matchesModel(item, model) {
  if (!model || model === "all") return true;
  return item.model_family === model || (item.related_models || []).includes(model);
}

function matchesSection(item, section) {
  if (!section || section === "all") return true;
  if (section === "custom") return !!item.custom || item.section === "custom";
  return item.section === section;
}

function passesFilters(item, ignore) {
  const skip = ignore || {};
  const suite = document.getElementById("suite-filter").value;
  const tier = document.getElementById("tier-filter").value;
  const status = document.getElementById("status-filter").value;
  const license = document.getElementById("license-filter").value;
  const query = document.getElementById("search").value.trim().toLowerCase();
  const maker = document.getElementById("maker-filter") ? document.getElementById("maker-filter").value : "all";
  const model = document.getElementById("model-filter") ? document.getElementById("model-filter").value : "all";
  const section = document.getElementById("section-filter") ? document.getElementById("section-filter").value : "all";
  if (!skip.maker && !matchesMaker(item, maker)) return false;
  if (!skip.model && !matchesModel(item, model)) return false;
  if (!skip.section && !matchesSection(item, section)) return false;
  if (!skip.category) {
    if (state.category === "custom" && !item.custom) return false;
    if (state.category !== "all" && state.category !== "custom" && item.category !== state.category) return false;
  }
  if (!skip.suite && suite !== "all" && String(item.suite) !== suite) return false;
  if (!skip.tier && tier !== "all" && item.tier !== tier) return false;
  if (!skip.license && license !== "all" && item.license_group !== license && item.license !== license) return false;
  if (!skip.status && status !== "all" && statusOf(item) !== status) return false;
  const risk = document.getElementById("risk-filter") ? document.getElementById("risk-filter").value : "all";
  if (!skip.risk && risk !== "all" && !riskMatches(item.risk, risk)) return false;
  if (!skip.search && query) {
    const hay = [item.name, item.src, item.note, item.license, item.download_url, item.maker, item.model_family]
      .concat(item.related_makers || [], item.related_models || [])
      .join(" ")
      .toLowerCase();
    if (!hay.includes(query)) return false;
  }
  return true;
}

function riskMatches(risk, wanted) {
  if (!risk) return false;
  if (wanted === "safe_formats") return risk.pickle === false && (risk.formats || []).length > 0;
  if (wanted === "open_license") return risk.license_kind === "open";
  return (risk.labels || []).includes(wanted);
}

function riskBadges(item) {
  const risk = item.risk || {};
  const out = [];
  const where = risk.source === "local" ? "Found in the download" : "From the catalog's file patterns";
  if (risk.pickle === true) {
    out.push(el("span", { class: "badge bad", "data-testid": "risk-pickle-" + item.id, title: where + ". Pickle files can run code when loaded.", text: "Pickle files" }));
  } else if (risk.pickle === false && (risk.formats || []).length) {
    out.push(el("span", { class: "badge ok", title: where + ".", text: (risk.formats || []).join(", ") }));
  }
  if (risk.license_kind === "restricted") out.push(el("span", { class: "badge moved", text: "Non-commercial" }));
  else if (risk.license_kind === "custom") out.push(el("span", { class: "badge moved", title: item.license || "", text: "Custom license" }));
  return out;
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

function filtersNarrowed() {
  const search = document.getElementById("search").value.trim();
  const maker = document.getElementById("maker-filter");
  const model = document.getElementById("model-filter");
  const section = document.getElementById("section-filter");
  return state.category !== "all"
    || (maker && maker.value !== "all")
    || (model && model.value !== "all")
    || (section && section.value !== "all")
    || document.getElementById("suite-filter").value !== "all"
    || document.getElementById("tier-filter").value !== "all"
    || document.getElementById("status-filter").value !== "all"
    || document.getElementById("license-filter").value !== "all"
    || (document.getElementById("risk-filter") && document.getElementById("risk-filter").value !== "all")
    || search.length > 0;
}

function groupKey(item) {
  const node = document.getElementById("group-by");
  const mode = node ? node.value : "category";
  if (mode === "suite") return "suite-" + item.suite;
  if (mode === "flat") return "flat";
  return item.category || "open_weight_model";
}

function groupLabel(key, sample) {
  if (key === "flat") return "All matching items";
  if (key.startsWith("suite-")) {
    const suite = (state.meta.suites || []).find((row) => String(row.n) === key.slice(6));
    return suite ? "Suite " + suite.n + ": " + suite.short : key;
  }
  const found = (state.meta.categories || []).find((row) => row.id === key);
  return found ? found.label : key;
}

function categoryMatches(item, category) {
  if (!category || category === "all") return true;
  if (category === "custom") return !!item.custom;
  return item.category === category;
}

function renderCategoryBar(pool) {
  const bar = document.getElementById("category-bar");
  if (!bar || !state.meta) return;
  const rows = pool || state.items;
  bar.textContent = "";
  const pills = [{ id: "all", pill: "All" }].concat(state.meta.categories || []);
  pills.forEach((row) => {
    const count = row.id === "all"
      ? rows.length
      : rows.filter((item) => categoryMatches(item, row.id)).length;
    if (row.id !== "all" && count === 0 && state.category !== row.id) return;
    const button = el("button", {
      type: "button",
      class: state.category === row.id ? "on" : "",
      "data-testid": "category-pill-" + row.id,
      "data-action": "category-pill",
      "data-category": row.id,
      text: row.pill + " (" + count + ")",
    });
    bar.append(button);
  });
}

function renderItemRow(item) {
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
    riskBadges(item).forEach((badge) => title.append(badge));
    title.append(el("div", { class: "meta", text: item.src }));
    row.append(title);
    row.append(el("div", { text: "Suite " + item.suite }));
    row.append(el("div", { text: item.tier }));
    row.append(el("div", { text: item.license_group || item.license }));
    row.append(el("div", { text: (item.gb || 0) + " GB" }));
    row.append(el("div", { text: LABELS[status] || status }));
    row.append(revisionBlock(item, ""));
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
    actions.append(el("button", { type: "button", "data-action": "check-latest", "data-id": item.id, text: "Check Latest Version & Size" }));
    row.append(actions);
    return row;
}

function sectionItems(visible, sectionId) {
  if (sectionId === "custom") return visible.filter((item) => item.custom);
  return visible.filter((item) => item.section === sectionId);
}

function renderCatalog() {
  const list = document.getElementById("item-list");
  syncCatalogFacets();
  const visible = state.items.filter((item) => passesFilters(item));
  const count = document.getElementById("filter-count");
  if (count) count.textContent = "Showing " + visible.length + " of " + state.items.length;
  renderCategoryBar(state.items.filter((item) => passesFilters(item, { category: true })));
  renderBanners(visible);
  list.textContent = "";
  if (!visible.length) {
    list.append(el("p", { class: "help", text: "No items match these filters." }));
    return;
  }
  const forceOpen = filtersNarrowed();
  (state.meta.sections || []).forEach((section) => {
    const rows = sectionItems(visible, section.id);
    if (!rows.length) return;
    const gb = rows.reduce((sum, item) => sum + Number(item.gb || 0), 0);
    const open = forceOpen || !!state.openSections[section.id];
    list.append(el("button", {
      type: "button",
      class: "tree-head",
      "data-testid": "section-" + section.id,
      "data-action": "toggle-section",
      "data-section": section.id,
      text: (open ? "Hide " : "Show ") + section.label + " (" + rows.length + " items, " + gb.toFixed(1) + " GB)",
    }));
    if (!open) return;
    const byMaker = new Map();
    rows.forEach((item) => {
      const maker = item.maker || "Other";
      if (!byMaker.has(maker)) byMaker.set(maker, []);
      byMaker.get(maker).push(item);
    });
    byMaker.forEach((makerRows, maker) => {
      const makerKey = section.id + ":" + maker;
      const makerOpen = forceOpen || !!state.openSections[makerKey];
      const block = el("div", { class: "nested" });
      block.append(el("button", {
        type: "button",
        class: "section-head",
        "data-testid": "maker-" + section.id + "-" + maker.replace(/\s+/g, "-"),
        "data-action": "toggle-section",
        "data-section": makerKey,
        text: (makerOpen ? "Hide " : "Show ") + maker + " (" + makerRows.length + ")",
      }));
      if (makerOpen) makerRows.forEach((item) => block.append(renderItemRow(item)));
      list.append(block);
    });
  });
}

function secondOpinionBadge(row, testPrefix) {
  const second = row.second_opinion || "";
  const own = row.checksum_status || "";
  if (!second) return null;
  const attrs = { "data-testid": testPrefix + row.id, title: row.second_opinion_detail || "" };
  if ((own === "verified" && second === "mismatch") || (own === "mismatch" && second === "ok")) {
    return el("span", { ...attrs, class: "badge bad", text: "Checks disagree" });
  }
  if (second === "mismatch") return el("span", { ...attrs, class: "badge bad", text: "hf verify failed" });
  if (second === "ok") return el("span", { ...attrs, class: "badge ok", text: "hf verify agrees" });
  return null;
}

function revisionLabel(row) {
  if (!row) return "";
  if (row.pinned_revision) return "Pinned " + String(row.pinned_revision).slice(0, 12);
  if (row.resolved_revision) return "Archived " + String(row.resolved_revision).slice(0, 12);
  return "";
}

function revisionBlock(item, prefix) {
  const block = el("div", { class: "meta", "data-testid": (prefix || "") + "revision-" + item.id });
  const label = revisionLabel(item);
  if (label) block.append(el("span", { text: label + " " }));
  if (item.drift) block.append(el("span", { class: "badge moved", "data-testid": (prefix || "") + "drift-badge-" + item.id, text: "Upstream moved" }));
  if (item.checksum_status === "mismatch") block.append(el("span", { class: "badge bad", "data-testid": (prefix || "cat-") + "checksum-badge-" + item.id, text: "Checksum mismatch" }));
  else if (item.checksum_status === "verified") block.append(el("span", { class: "badge ok", text: "Checksum verified" }));
  else if (item.checksum_status === "retrying") block.append(el("span", { class: "badge", text: "Checksum retry" }));
  else if (item.checksum_status === "unverified") block.append(el("span", { class: "badge", text: "No upstream checksum" }));
  const opinion = secondOpinionBadge(item, (prefix || "cat-") + "second-opinion-");
  if (opinion) block.append(opinion);
  const input = el("input", { type: "text", "data-testid": (prefix || "") + "revision-input-" + item.id, placeholder: "Commit SHA or digest", value: item.pinned_revision || item.resolved_revision || "" });
  block.append(input);
  block.append(el("button", { type: "button", "data-action": "pin-revision", "data-id": item.id, "data-prefix": prefix || "", "data-testid": (prefix || "") + "pin-" + item.id, text: "Pin revision" }));
  block.append(el("button", { type: "button", "data-action": "unpin-revision", "data-id": item.id, "data-testid": (prefix || "") + "unpin-" + item.id, text: "Unpin" }));
  block.append(el("button", { type: "button", "data-action": "check-drift", "data-id": item.id, "data-testid": (prefix || "") + "drift-" + item.id, text: "Check upstream drift" }));
  if ((item.method === "hf_snapshot" || item.method === "hf_files") && (item.resolved_revision || item.drift)) {
    block.append(el("button", { type: "button", "data-action": "review-diff", "data-id": item.id, "data-testid": (prefix || "") + "diff-" + item.id, text: "Review upstream changes" }));
  }
  return block;
}

function renderQueue() {
  const snap = state.snapshot;
  const list = document.getElementById("queue-list");
  if (!snap) return;
  const verify = document.getElementById("queue-verify-line");
  const settings = snap.settings || {};
  if (verify) {
    verify.textContent = settings.auto_verify_checksums
      ? "Auto-verify upstream checksums: on. Max checksum mismatch retries: " + (settings.checksum_max_retries ?? 2) + "."
      : "Auto-verify upstream checksums: off.";
  }
  const arm = document.getElementById("shutdown-armed");
  if (arm && document.activeElement !== arm) arm.checked = !!settings.shutdown_armed;
  list.textContent = "";
  if (!snap.queue.length) {
    list.append(el("p", { class: "help", text: "The queue is empty." }));
    return;
  }
  snap.queue.forEach((row) => {
    const card = el("article", { class: "queue-row", "data-testid": "queue-row-" + row.id });
    const title = el("div", {});
    title.append(el("span", { text: row.name || row.id }));
    if (row.checksum_status === "mismatch") title.append(el("span", { class: "badge bad", "data-testid": "checksum-badge-" + row.id, text: "Checksum mismatch" }));
    else if (row.checksum_status === "verified") title.append(el("span", { class: "badge ok", text: "Checksum verified" }));
    else if (row.checksum_status === "retrying") title.append(el("span", { class: "badge", text: "Checksum retry" }));
    else if (row.checksum_status === "unverified") title.append(el("span", { class: "badge", text: "No upstream checksum" }));
    if (row.drift) title.append(el("span", { class: "badge moved", text: "Upstream moved" }));
    const opinion = secondOpinionBadge(row, "second-opinion-");
    if (opinion) title.append(opinion);
    const rev = revisionLabel(row);
    if (rev) title.append(el("div", { class: "meta", text: rev }));
    card.append(title);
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
    row.append(el("button", { type: "button", "data-action": "check-latest", "data-id": item.id, text: "Check Latest Version & Size" }));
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
  document.getElementById("aria2-connections").value = settings.aria2_connections || 4;
  const updates = document.getElementById("updates-enabled");
  if (updates) updates.checked = !!settings.updates_enabled;
  const interval = document.getElementById("updates-interval");
  if (interval && settings.updates_interval_hours) interval.value = settings.updates_interval_hours;
  const driftHours = document.getElementById("drift-check-hours");
  if (driftHours && settings.drift_check_hours != null) driftHours.value = settings.drift_check_hours;
  const agentQueue = document.getElementById("agent-queue-enabled");
  if (agentQueue) agentQueue.checked = !!settings.agent_queue_enabled;
  const autoVerify = document.getElementById("auto-verify-checksums");
  if (autoVerify) autoVerify.checked = settings.auto_verify_checksums !== false;
  const secondOpinion = document.getElementById("second-opinion-verify");
  if (secondOpinion) secondOpinion.checked = settings.second_opinion_verify !== false;
  const checksumRetries = document.getElementById("checksum-max-retries");
  if (checksumRetries && settings.checksum_max_retries != null) checksumRetries.value = settings.checksum_max_retries;
  const desktop = document.getElementById("desktop-notifications");
  if (desktop) desktop.checked = settings.desktop_notifications !== false;
  const webhook = document.getElementById("webhook-url");
  if (webhook) webhook.value = settings.webhook_url || "";
  const hook = document.getElementById("post-queue-hook");
  if (hook) hook.value = settings.post_queue_hook || "none";
  const command = document.getElementById("post-queue-command");
  if (command) command.value = settings.post_queue_command || "";
  const commandOn = document.getElementById("post-queue-command-enabled");
  if (commandOn) commandOn.checked = !!settings.post_queue_command_enabled;
  const commandLocked = !!(state.meta && state.meta.post_queue_command_allowed === false);
  if (command) command.disabled = commandLocked;
  if (commandOn) commandOn.disabled = commandLocked;
  const commandLock = document.getElementById("post-queue-command-lock");
  if (commandLock) commandLock.hidden = !commandLocked;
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
  const batchSuite = document.getElementById("batch-suite");
  state.meta.suites.forEach((row) => {
    const label = "Suite " + row.n + ": " + row.short;
    suite.append(el("option", { value: String(row.n), text: label }));
    addSuite.append(el("option", { value: String(row.n), text: label }));
    if (batchSuite) batchSuite.append(el("option", { value: String(row.n), text: label }));
  });
  license.append(el("option", { value: "all", text: "All licenses" }));
  state.meta.license_groups.forEach((group) => license.append(el("option", { value: group, text: group })));
  document.getElementById("folder-tree").textContent = state.meta.folder_tree || "";
  const category = document.getElementById("add-repo-category");
  const packCategory = document.getElementById("pack-category");
  const packSuite = document.getElementById("pack-suite");
  const batchCategory = document.getElementById("batch-category");
  category.append(el("option", { value: "custom", text: "Custom Repos" }));
  if (batchCategory) batchCategory.append(el("option", { value: "custom", text: "Custom Repos" }));
  (state.meta.categories || []).forEach((row) => {
    if (row.id === "custom") return;
    category.append(el("option", { value: row.id, text: row.label }));
    if (batchCategory) batchCategory.append(el("option", { value: row.id, text: row.label }));
  });
  packCategory.append(el("option", { value: "all", text: "All categories" }));
  (state.meta.categories || []).forEach((row) => packCategory.append(el("option", { value: row.id, text: row.pill })));
  packSuite.append(el("option", { value: "all", text: "All suites" }));
  state.meta.suites.forEach((row) => packSuite.append(el("option", { value: String(row.n), text: "Suite " + row.n + ": " + row.short })));
  fillRelationalFilters();
}

function replaceOptions(select, entries, previous) {
  if (!select) return;
  const signature = entries.map((entry) => entry.value + "=" + entry.label).join("|");
  const keep = entries.some((entry) => entry.value === previous) ? previous : "all";
  if (select.dataset.signature === signature) {
    select.value = keep;
    return;
  }
  select.dataset.signature = signature;
  select.textContent = "";
  entries.forEach((entry) => select.append(el("option", { value: entry.value, text: entry.label })));
  select.value = keep;
}

function namedCounts(pool, names, match) {
  return names.map((name) => ({ value: name, label: name + " (" + pool.filter((item) => match(item, name)).length + ")" }))
    .filter((entry) => !entry.label.endsWith("(0)"));
}

function syncCatalogFacets() {
  const maker = document.getElementById("maker-filter");
  const model = document.getElementById("model-filter");
  const section = document.getElementById("section-filter");
  if (!maker || !model || !section || !state.items.length) return;
  const upstream = state.items.filter((item) => passesFilters(item, { category: true, maker: true, model: true, section: true }));
  if (state.category !== "all" && !upstream.some((item) => categoryMatches(item, state.category))) state.category = "all";
  const afterCategory = state.items.filter((item) => passesFilters(item, { maker: true, model: true, section: true }));
  const makerNames = Array.from(new Set(afterCategory.flatMap((item) => [item.maker].concat(item.related_makers || [])))).filter(Boolean).sort();
  const makerEntries = [{ value: "all", label: "All makers (" + afterCategory.length + ")" }].concat(namedCounts(afterCategory, makerNames, matchesMaker));
  replaceOptions(maker, makerEntries, maker.value);
  const afterMaker = state.items.filter((item) => passesFilters(item, { model: true, section: true }));
  const modelNames = Array.from(new Set(afterMaker.flatMap((item) => [item.model_family].concat(item.related_models || [])))).filter(Boolean).sort();
  const modelEntries = [{ value: "all", label: "All models (" + afterMaker.length + ")" }].concat(namedCounts(afterMaker, modelNames, matchesModel));
  replaceOptions(model, modelEntries, model.value);
  const afterModel = state.items.filter((item) => passesFilters(item, { section: true }));
  const sectionEntries = [{ value: "all", label: "All sections (" + afterModel.length + ")" }];
  (state.meta.sections || []).forEach((row) => {
    const count = afterModel.filter((item) => matchesSection(item, row.id)).length;
    if (count > 0) sectionEntries.push({ value: row.id, label: row.label + " (" + count + ")" });
  });
  replaceOptions(section, sectionEntries, section.value);
}

function fillRelationalFilters() {
  syncCatalogFacets();
  syncPackFacets();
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
    state.confirmPlainHttp = false;
    state.editingId = null;
    state.confirmDuplicate = false;
    document.getElementById("add-repo-title").textContent = "Add Repo / Model";
    document.getElementById("inspect-fields").hidden = false;
    document.getElementById("add-repo-name").value = result.name || "";
    document.getElementById("add-repo-license").value = result.license || "";
    document.getElementById("add-repo-size").value = result.gb || 0;
    document.getElementById("add-repo-gated").checked = !!result.gated;
    document.getElementById("add-repo-warnings").textContent = (result.warnings || []).join(" ");
    if (result.suggested_category) document.getElementById("add-repo-category").value = result.suggested_category;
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
    category: document.getElementById("add-repo-category").value || "custom",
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
    confirm_plain_http: !!state.confirmPlainHttp,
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
    state.confirmPlainHttp = false;
    document.getElementById("add-repo-anyway").hidden = true;
    flash(state.editingId ? "Custom repo updated." : "Custom repo saved.");
    await refreshItems();
    renderCustomList();
  } catch (err) {
    const detail = err.payload && err.payload.detail;
    if (err.status === 409 && detail && detail.plain_http) {
      state.confirmPlainHttp = true;
      flash(detail.message);
      return;
    }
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
  fillRelationalFilters();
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
  document.getElementById("add-repo-category").value = item.category || "custom";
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
["suite-filter", "tier-filter", "status-filter", "license-filter", "risk-filter"].forEach((id) => {
  document.getElementById(id).addEventListener("change", renderCatalog);
});
document.getElementById("search").addEventListener("input", renderCatalog);
document.getElementById("clear-filters").addEventListener("click", () => {
  state.category = "all";
  ["maker-filter", "model-filter", "section-filter", "suite-filter", "tier-filter", "status-filter", "license-filter", "risk-filter"].forEach((id) => {
    const node = document.getElementById(id);
    if (node) node.value = "all";
  });
  document.getElementById("search").value = "";
  renderCatalog();
});
document.getElementById("clear-pack-filters").addEventListener("click", () => {
  ["pack-maker", "pack-category", "pack-suite", "pack-tier"].forEach((id) => {
    const node = document.getElementById(id);
    if (node) node.value = "all";
  });
  renderPacks();
});

document.getElementById("diff-close").addEventListener("click", () => {
  document.getElementById("diff-modal").hidden = true;
  state.pendingDiff = null;
});
document.getElementById("diff-apply").addEventListener("click", async (event) => {
  const confirmSpace = event.currentTarget.dataset.confirm === "1";
  event.currentTarget.dataset.confirm = "";
  await applyDiff(confirmSpace);
});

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
    aria2_connections: Number(document.getElementById("aria2-connections").value || 4),
    updates_enabled: document.getElementById("updates-enabled").checked,
    updates_interval_hours: Number(document.getElementById("updates-interval").value),
    drift_check_hours: Number(document.getElementById("drift-check-hours").value),
    agent_queue_enabled: document.getElementById("agent-queue-enabled").checked,
    auto_verify_checksums: document.getElementById("auto-verify-checksums").checked,
    second_opinion_verify: document.getElementById("second-opinion-verify").checked,
    checksum_max_retries: Number(document.getElementById("checksum-max-retries").value),
    desktop_notifications: document.getElementById("desktop-notifications").checked,
    webhook_url: document.getElementById("webhook-url").value.trim(),
    post_queue_hook: document.getElementById("post-queue-hook").value,
    post_queue_command: document.getElementById("post-queue-command").value.trim(),
    post_queue_command_enabled: document.getElementById("post-queue-command-enabled").checked,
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
document.getElementById("add-mode-single").addEventListener("click", () => {
  document.getElementById("single-add").hidden = false;
  document.getElementById("batch-panel").hidden = true;
  document.getElementById("add-mode-single").classList.add("on");
  document.getElementById("add-mode-batch").classList.remove("on");
});
document.getElementById("add-mode-batch").addEventListener("click", () => {
  document.getElementById("single-add").hidden = true;
  document.getElementById("batch-panel").hidden = false;
  document.getElementById("add-mode-batch").classList.add("on");
  document.getElementById("add-mode-single").classList.remove("on");
});
document.getElementById("batch-inspect").addEventListener("click", async () => {
  const status = document.getElementById("batch-status");
  status.textContent = "Inspecting...";
  try {
    const result = await api("/api/custom/batch-inspect", jsonOptions({ text: document.getElementById("batch-text").value }));
    renderBatchLines(result.lines || []);
    status.textContent = result.valid + " valid, " + result.duplicate + " duplicate, " + result.invalid + " invalid.";
  } catch (err) {
    status.textContent = err.message;
  }
});
document.getElementById("batch-save").addEventListener("click", async () => {
  const status = document.getElementById("batch-status");
  try {
    const result = await api("/api/custom/batch", jsonOptions({
      text: document.getElementById("batch-text").value,
      suite: Number(document.getElementById("batch-suite").value || 1),
      tier: document.getElementById("batch-tier").value,
      category: document.getElementById("batch-category").value || "custom",
      queue: true,
      confirm_space: false,
    }));
    renderBatchLines(result.lines || []);
    status.textContent = "Saved " + (result.saved || []).length + " item(s).";
    await refreshItems();
    await refreshSoon();
  } catch (err) {
    status.textContent = err.message;
  }
});
document.getElementById("shutdown-armed").addEventListener("change", async () => {
  try {
    await api("/api/settings", jsonOptions({ shutdown_armed: document.getElementById("shutdown-armed").checked }));
  } catch (err) {
    flash(err.message);
  }
});
document.getElementById("notify-test").addEventListener("click", async () => {
  try {
    const result = await api("/api/notifications/test", { method: "POST" });
    document.getElementById("notify-status").textContent = result.summary || "Test notification finished.";
  } catch (err) {
    document.getElementById("notify-status").textContent = err.message;
  }
});
function describeDriftWatch(status) {
  if (!status.enabled) return "Scheduled checks are off." + (status.last_run_at ? " Last check " + new Date(status.last_run_at).toLocaleString() + "." : "");
  const parts = [];
  if (status.last_run_at) {
    parts.push("Last check " + new Date(status.last_run_at).toLocaleString() + ": " + status.checked + " items, " + status.changed.length + " changed upstream.");
  } else {
    parts.push("No check has run yet.");
  }
  if (status.error) parts.push("The last check failed: " + status.error);
  if (status.next_run_at) parts.push("Next check " + new Date(status.next_run_at).toLocaleString() + ".");
  return parts.join(" ");
}
async function loadDriftWatch() {
  const line = document.getElementById("drift-watch-status");
  try {
    line.textContent = describeDriftWatch(await api("/api/drift-watch"));
  } catch (err) {
    line.textContent = err.message;
  }
}
document.getElementById("drift-watch-run").addEventListener("click", async () => {
  const line = document.getElementById("drift-watch-status");
  line.textContent = "Checking upstream...";
  try {
    const status = await api("/api/drift-watch/run", { method: "POST" });
    line.textContent = describeDriftWatch(status);
    refreshSoon();
  } catch (err) {
    line.textContent = err.message;
  }
});
document.getElementById("export-manifest").addEventListener("click", () => exportManifest("manifest-result"));
document.getElementById("export-manifest-settings").addEventListener("click", () => exportManifest("notify-status"));
document.getElementById("license-report").addEventListener("click", async () => {
  const status = document.getElementById("license-report-status");
  const scope = document.getElementById("license-report-scope").value;
  try {
    const response = await fetch("/api/reports/licenses.csv?scope=" + encodeURIComponent(scope), { headers: { "X-Archive-Token": ARCHIVE_TOKEN } });
    const text = await response.text();
    if (!response.ok) throw new Error(text || response.statusText);
    const rows = Math.max(0, text.split("\r\n").filter((line) => line).length - 1);
    const link = document.createElement("a");
    link.href = URL.createObjectURL(new Blob([text], { type: "text/csv" }));
    link.download = scope === "all" ? "catalog-licenses.csv" : "archive-licenses.csv";
    link.click();
    status.textContent = "License report ready (" + rows + " items).";
  } catch (err) {
    status.textContent = err.message;
  }
});
document.getElementById("offline-verify").addEventListener("click", async () => {
  const box = document.getElementById("manifest-result");
  try {
    const result = await api("/api/manifest/verify", { method: "POST" });
    const sig = result.signature || {};
    const sigText = { valid: " Signature valid.", valid_untrusted: " Signature valid with the archive's own key " + (sig.key_id || "") + ".", invalid: " Signature INVALID: " + (sig.message || ""), unsigned: " Not signed." }[sig.status] || "";
    box.textContent = (result.ok
      ? "Offline verify passed (" + result.passed + " files)."
      : "Offline verify: passed " + result.passed + ", missing " + result.missing + ", mismatch " + result.mismatch + ".") + sigText;
  } catch (err) {
    box.textContent = err.message;
  }
});

function mirrorText(job) {
  if (!job || job.status === "idle") return "";
  const parts = [
    { running: "Mirroring", done: "Mirror finished", done_with_errors: "Mirror finished with problems", cancelled: "Mirror stopped", failed: "Mirror failed" }[job.status] || job.status,
    (job.files_done || 0) + " of " + (job.files_total || 0) + " files, " + formatBytes(job.bytes_done || 0) + " of " + formatBytes(job.bytes_total || 0) + ".",
    "Copied " + (job.copied || 0) + ", already matching " + (job.skipped || 0) + ", problems " + (job.failed || 0) + ".",
  ];
  if (job.current) parts.push("Now: " + job.current);
  if (job.message) parts.push(job.message);
  (job.errors || []).slice(0, 10).forEach((row) => parts.push(row.path + ": " + row.message));
  return parts.join("\n");
}

async function pollMirror() {
  const box = document.getElementById("mirror-result");
  try {
    const job = await api("/api/mirror");
    box.textContent = mirrorText(job);
    if (job.status === "running") setTimeout(pollMirror, 1000);
  } catch (err) {
    box.textContent = err.message;
  }
}

document.getElementById("mirror-start").addEventListener("click", async () => {
  const box = document.getElementById("mirror-result");
  try {
    const job = await api("/api/mirror", jsonOptions({ target: document.getElementById("mirror-target").value }));
    box.textContent = mirrorText(job);
    setTimeout(pollMirror, 500);
  } catch (err) {
    box.textContent = err.message;
  }
});
document.getElementById("mirror-cancel").addEventListener("click", async () => {
  await api("/api/mirror/cancel", { method: "POST" });
  await pollMirror();
});

function renderBatchLines(lines) {
  const box = document.getElementById("batch-lines");
  box.textContent = "";
  (lines || []).forEach((row) => {
    const card = el("article", { class: "manual-row", "data-testid": "batch-line-" + row.line });
    card.append(el("strong", { text: row.status }));
    card.append(el("div", { text: row.raw || "" }));
    card.append(el("div", { class: "meta", text: row.message || "" }));
    box.append(card);
  });
}

async function exportManifest(statusId) {
  const box = document.getElementById(statusId);
  try {
    const result = await api("/api/manifest/export", { method: "POST" });
    const { signing, ...manifest } = result;
    const blob = new Blob([JSON.stringify(manifest, null, 2)], { type: "application/json" });
    const link = document.createElement("a");
    link.href = URL.createObjectURL(blob);
    link.download = "ARCHIVE-MANIFEST.json";
    link.click();
    const signed = signing && signing.status === "signed"
      ? " Signed with key " + signing.key_id + "."
      : " Not signed: " + ((signing && signing.message) || "signing is unavailable.");
    if (box) box.textContent = "Exported " + (result.item_count || 0) + " items to ARCHIVE-MANIFEST.json." + signed;
  } catch (err) {
    if (box) box.textContent = err.message;
  }
}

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

["maker-filter", "model-filter", "section-filter"].forEach((id) => {
  const node = document.getElementById(id);
  if (node) node.addEventListener("change", renderCatalog);
});
["pack-category", "pack-suite", "pack-tier", "pack-maker"].forEach((id) => {
  const node = document.getElementById(id);
  if (node) node.addEventListener("change", () => {
    if (id === "group-by" || id.startsWith("pack-")) {
      if (id.startsWith("pack-")) renderPacks();
      else renderCatalog();
    }
  });
});

const STATUS_WORD = { match: "Verified Match", mismatch: "Mismatch", source_ready: "Source Checksum Ready (Not Downloaded Yet)", verify_local: "Verify Local File", local_only: "Local file only", unknown: "No checksum yet" };

async function openDiff(itemId) {
  const modal = document.getElementById("diff-modal");
  const list = document.getElementById("diff-list");
  const summary = document.getElementById("diff-summary");
  const apply = document.getElementById("diff-apply");
  list.replaceChildren();
  summary.textContent = "Comparing with Hugging Face.";
  apply.hidden = true;
  modal.hidden = false;
  let diff;
  try {
    diff = await api("/api/items/" + encodeURIComponent(itemId) + "/diff", { method: "POST" });
  } catch (err) {
    summary.textContent = err.message;
    return;
  }
  state.pendingDiff = { id: itemId, revision: diff.latest_revision };
  const groups = [["added", "Added"], ["changed", "Changed"], ["missing", "Missing here"], ["removed", "Removed upstream (kept)"]];
  groups.forEach(([key, label]) => {
    (diff[key] || []).slice(0, 200).forEach((row) => {
      list.append(el("li", { text: label + ": " + row.path + " (" + formatBytes(row.size) + ")" }));
    });
  });
  if (diff.up_to_date) {
    summary.textContent = "Your archive matches the newest commit " + String(diff.latest_revision).slice(0, 12) + ".";
    return;
  }
  summary.textContent = diff.files_to_fetch + " files to download (" + formatBytes(diff.bytes_to_fetch) + ") to reach commit " + String(diff.latest_revision).slice(0, 12) + "."
    + (diff.removed && diff.removed.length ? " " + diff.removed.length + " files were removed upstream and stay in your archive." : "");
  apply.hidden = diff.files_to_fetch === 0 && diff.baseline_revision === diff.latest_revision;
}

async function applyDiff(confirmSpace) {
  const pending = state.pendingDiff;
  if (!pending) return;
  try {
    const result = await api("/api/items/" + encodeURIComponent(pending.id) + "/apply-update", jsonOptions({ revision: pending.revision, confirm_space: Boolean(confirmSpace) }));
    flash(result.message || "Update queued.");
    document.getElementById("diff-modal").hidden = true;
    state.pendingDiff = null;
    await refreshItems();
    await refreshSoon();
  } catch (err) {
    if (err.status === 409 && err.payload && err.payload.detail && err.payload.detail.preflight) {
      document.getElementById("diff-summary").textContent = err.message + " Press the button again to queue it anyway.";
      document.getElementById("diff-apply").dataset.confirm = "1";
      return;
    }
    document.getElementById("diff-summary").textContent = err.message;
  }
}

async function openPack(packId, computeLocal) {
  state.openPackId = packId;
  const pack = (state.snapshot.packs || []).find((row) => row.id === packId);
  document.getElementById("pack-modal").hidden = false;
  document.getElementById("pack-modal-title").textContent = pack ? pack.title : "Pack";
  const body = document.getElementById("pack-modal-body");
  body.textContent = "Loading source checksums...";
  const result = await api("/api/packs/" + packId + "/checksums?compute_local=" + (computeLocal ? "true" : "false"), { method: "POST" });
  body.textContent = "";
  const settings = (state.snapshot && state.snapshot.settings) || {};
  body.append(el("p", {
    "data-testid": "pack-verify-status",
    text: settings.auto_verify_checksums
      ? "Auto-verify upstream checksums: on. Max checksum mismatch retries: " + (settings.checksum_max_retries ?? 2) + "."
      : "Auto-verify upstream checksums: off.",
  }));
  body.append(el("button", { type: "button", "data-action": "check-drift-pack", "data-id": packId, "data-testid": "pack-check-drift", text: "Check upstream drift" }));
  (result.items || []).forEach((item) => {
    const known = state.items.find((row) => row.id === item.id) || {};
    const merged = Object.assign({}, known, item);
    const card = el("article", { class: "manual-row", "data-testid": "pack-item-" + item.id });
    card.append(el("strong", { text: item.name || item.id }));
    card.append(revisionBlock(merged, "pack-"));
    (item.files || []).forEach((file) => {
      const line = el("div", { class: "meta", text: (file.path || "") + " | " + (STATUS_WORD[file.status] || file.status) + (file.sha256 ? " | source " + file.sha256.slice(0, 12) : "") + (file.local_sha256 ? " | local " + file.local_sha256.slice(0, 12) : "") });
      card.append(line);
    });
    if ((item.files || []).some((file) => file.status === "verify_local" || file.present)) {
      card.append(el("button", { type: "button", "data-action": "verify-file", "data-pack": packId, "data-id": item.id, text: "Verify Local File" }));
    }
    body.append(card);
  });
}

async function loadGated() {
  const list = document.getElementById("gated-list");
  if (!list) return;
  const payload = await api("/api/gated");
  list.textContent = "";
  if (!payload.items.length) {
    list.append(el("p", { class: "help", text: "No gated packages in the catalog." }));
    return;
  }
  payload.items.forEach((item) => {
    const row = el("article", { class: "manual-row", "data-testid": "gated-" + item.id });
    row.append(el("strong", { text: item.name }));
    row.append(el("div", { class: "meta", text: (item.src || "") + " | " + (item.maker || "") + " | " + (item.status || "") }));
    if (item.page_url) {
      row.append(el("a", { href: item.page_url, target: "_blank", rel: "noopener", text: "Accept terms on Hugging Face" }));
    }
    list.append(row);
  });
}

async function checkUpdates() {
  const drawer = document.getElementById("updates-drawer");
  drawer.hidden = false;
  document.getElementById("updates-summary").textContent = "Checking...";
  const result = await api("/api/updates/check", { method: "POST" });
  const total = (result.feed_count || 0) + (result.upstream_count || 0);
  document.getElementById("update-badge").textContent = total ? String(total) : "";
  document.getElementById("updates-summary").textContent = total + " new item(s). " + (result.error || "");
  const list = document.getElementById("updates-list");
  list.textContent = "";
  state.pendingUpdates = (result.feed_new || []).concat(result.upstream_new || []);
  state.pendingUpdates.forEach((item) => {
    const row = el("article", { class: "manual-row" });
    row.append(el("strong", { text: item.name || item.src }));
    row.append(el("div", { class: "meta", text: (item.src || "") + " (" + (item.origin || "") + ")" }));
    row.append(el("button", { type: "button", "data-action": "add-update", "data-src": item.src, text: "Add to Catalog" }));
    list.append(row);
  });
}

document.getElementById("check-updates").addEventListener("click", () => checkUpdates().catch((err) => flash(err.message)));
document.getElementById("updates-close").addEventListener("click", () => { document.getElementById("updates-drawer").hidden = true; });
document.getElementById("updates-apply").addEventListener("click", async () => {
  const result = await api("/api/updates/apply", jsonOptions({ items: state.pendingUpdates || [] }));
  flash("Added " + result.added.length + " item(s) to the catalog.");
  await refreshItems();
});
document.getElementById("pack-modal-close").addEventListener("click", () => { document.getElementById("pack-modal").hidden = true; });
document.getElementById("verify-token").addEventListener("click", async () => {
  const result = await api("/api/auth/verify", { method: "POST" });
  document.getElementById("verify-status").textContent = result.message;
});
document.querySelector('[data-tab="settings"]').addEventListener("click", () => loadGated().catch(() => {}));

document.getElementById("header-choose-folder").addEventListener("click", () => openFolderBrowser(""));
document.getElementById("folder-banner-choose").addEventListener("click", () => openFolderBrowser(""));
document.getElementById("folder-banner-default").addEventListener("click", async () => {
  const path = state.snapshot && state.snapshot.base_dir;
  if (!path) return;
  await api("/api/base-dir", jsonOptions({ path }));
  document.getElementById("base-dir").value = path;
  flash("Archive folder saved.");
  await refreshSoon();
});
document.getElementById("browse-folder").addEventListener("click", () => openFolderBrowser(document.getElementById("base-dir").value));
document.getElementById("folder-close").addEventListener("click", () => { document.getElementById("folder-modal").hidden = true; });
document.getElementById("folder-search").addEventListener("input", () => loadFolder(state.folderPath));
document.getElementById("folder-mkdir").addEventListener("click", createFolder);
document.getElementById("folder-select").addEventListener("click", selectFolder);
document.getElementById("folder-native").addEventListener("click", nativePicker);
document.getElementById("settings-native-picker").addEventListener("click", nativePicker);
document.getElementById("login-close").addEventListener("click", () => { document.getElementById("login-popover").hidden = true; });
document.getElementById("login-use").addEventListener("click", async () => {
  const result = await api("/api/auth/token", jsonOptions({ token: document.getElementById("login-token").value }));
  document.getElementById("login-token").value = "";
  document.getElementById("login-status").textContent = result.token_set ? "A token is set in memory." : "No token in memory.";
  await refreshSoon();
});
document.getElementById("login-recheck").addEventListener("click", async () => {
  await api("/api/prereqs");
  await refreshSoon();
  document.getElementById("login-status").textContent = "Login check refreshed.";
});

async function openFolderBrowser(path) {
  document.getElementById("folder-modal").hidden = false;
  document.getElementById("folder-message").textContent = "";
  await loadFolder(path || "");
}

async function loadFolder(path) {
  state.folderPath = path || "";
  const query = document.getElementById("folder-search").value || "";
  const result = await api("/api/fs/browse?path=" + encodeURIComponent(state.folderPath) + "&q=" + encodeURIComponent(query));
  state.folderPath = result.path || "";
  const crumbs = document.getElementById("folder-crumbs");
  crumbs.textContent = "";
  (result.breadcrumbs || []).forEach((crumb) => {
    crumbs.append(el("button", { type: "button", "data-action": "folder-go", "data-path": crumb.path, text: crumb.name }));
  });
  const roots = document.getElementById("folder-roots");
  roots.textContent = "";
  (result.roots || []).forEach((root) => {
    roots.append(el("button", { type: "button", "data-action": "folder-go", "data-path": root.path, text: root.label }));
  });
  const list = document.getElementById("folder-list");
  list.textContent = "";
  if (result.parent) {
    list.append(el("button", { type: "button", "data-action": "folder-go", "data-path": result.parent, text: "Up" }));
  }
  (result.dirs || []).forEach((dir) => {
    list.append(el("button", { type: "button", "data-action": "folder-go", "data-path": dir.path, text: dir.name }));
  });
  document.getElementById("folder-free").textContent = result.free_bytes == null ? "Free space unavailable for this path." : "Free space: " + formatBytes(result.free_bytes);
}

async function createFolder() {
  try {
    const created = await api("/api/fs/mkdir", jsonOptions({ path: state.folderPath, name: document.getElementById("folder-new-name").value }));
    document.getElementById("folder-new-name").value = "";
    await loadFolder(created.path);
  } catch (err) {
    document.getElementById("folder-message").textContent = err.message;
  }
}

async function selectFolder() {
  const path = state.folderPath;
  if (!path) {
    document.getElementById("folder-message").textContent = "Open a folder first.";
    return;
  }
  await api("/api/base-dir", jsonOptions({ path }));
  document.getElementById("base-dir").value = path;
  document.getElementById("folder-modal").hidden = true;
  state.settingsReady = true;
  flash("Archive folder saved.");
  await refreshSoon();
}

async function nativePicker() {
  const result = await api("/api/fs/native-picker", { method: "POST" });
  if (result.ok && result.path) {
    state.folderPath = result.path;
    document.getElementById("base-dir").value = result.path;
    await api("/api/base-dir", jsonOptions({ path: result.path }));
    document.getElementById("folder-modal").hidden = true;
    flash("Archive folder saved.");
    await refreshSoon();
    return;
  }
  await openFolderBrowser(document.getElementById("base-dir").value || "");
  document.getElementById("folder-message").textContent = result.message || "Native picker is unavailable. Use the folder browser.";
}

async function startInstall(tool) {
  const drawer = document.getElementById("installer-drawer");
  drawer.hidden = false;
  document.getElementById("installer-status").textContent = "Starting " + tool + " install...";
  document.getElementById("installer-log").textContent = "";
  const job = await api("/api/prereqs/install", jsonOptions({ tool }));
  showInstallJob(job);
  if (state.installTimer) clearInterval(state.installTimer);
  state.installTimer = setInterval(async () => {
    const current = await api("/api/prereqs/jobs/" + job.id);
    showInstallJob(current);
    if (current.status !== "running") {
      clearInterval(state.installTimer);
      await refreshSoon();
    }
  }, 800);
}

function showInstallJob(job) {
  document.getElementById("installer-status").textContent = job.tool + ": " + job.status + (job.command ? " (" + job.command + ")" : "") + (job.next_action ? " " + job.next_action : "");
  document.getElementById("installer-log").textContent = job.log || "";
}

document.body.addEventListener("click", async (event) => {
  const button = event.target.closest("[data-action]");
  if (!button) return;
  const action = button.dataset.action;
  const id = button.dataset.id;
  try {
    if (action === "add-update") {
      const proposal = (state.pendingUpdates || []).find((item) => item.src === button.dataset.src);
      if (proposal) {
        const result = await api("/api/updates/apply", jsonOptions({ items: [proposal] }));
        flash("Added " + result.added.length + " item(s).");
        await refreshItems();
      }
    } else if (action === "install-now") {
      await startInstall(button.dataset.tool);
    } else if (action === "open-login" || action === "prereq-click") {
      document.getElementById("login-popover").hidden = false;
    } else if (action === "prereq-info") {
      const drawer = document.getElementById("installer-drawer");
      drawer.hidden = false;
      document.getElementById("installer-status").textContent = (button.textContent || "") + (button.dataset.path ? " at " + button.dataset.path : "");
      document.getElementById("installer-log").textContent = "";
    } else if (action === "inspect-pack") {
      await openPack(button.dataset.id);
    } else if (action === "pin-revision") {
      const prefix = button.dataset.prefix || "";
      const input = document.querySelector('[data-testid="' + prefix + 'revision-input-' + id + '"]');
      const revision = input ? input.value.trim() : "";
      await api("/api/items/" + id + "/pin-revision", jsonOptions({ revision, pinned: true }));
      flash("Revision pinned.");
      await refreshItems();
      await refreshSoon();
      if (prefix === "pack-" && state.openPackId) await openPack(state.openPackId);
    } else if (action === "unpin-revision") {
      await api("/api/items/" + id + "/pin-revision", jsonOptions({ pinned: false }));
      flash("Revision unpinned.");
      await refreshItems();
      await refreshSoon();
    } else if (action === "check-drift") {
      const result = await api("/api/revisions/check-drift", jsonOptions({ item_ids: [id] }));
      const row = (result.items || [])[0] || {};
      flash(row.message || "Drift check finished.");
      await refreshItems();
      await refreshSoon();
      const modal = document.getElementById("pack-modal");
      if (state.openPackId && modal && !modal.hidden) await openPack(state.openPackId);
    } else if (action === "review-diff") {
      await openDiff(id);
    } else if (action === "check-drift-pack") {
      const pack = (state.snapshot.packs || []).find((row) => row.id === id);
      const result = await api("/api/revisions/check-drift", jsonOptions({ item_ids: (pack && pack.item_ids) || [] }));
      flash("Drift check finished. Upstream moved: " + (result.drifted || 0) + ".");
      await refreshItems();
      await refreshSoon();
      await openPack(id);
    } else if (action === "verify-file") {
      await openPack(button.dataset.pack, true);
    } else if (action === "category-pill") {
      state.category = button.dataset.category;
      renderCatalog();
    } else if (action === "toggle-section") {
      const key = button.dataset.section;
      state.openSections[key] = !state.openSections[key];
      renderCatalog();
    } else if (action === "folder-go") {
      document.getElementById("folder-search").value = "";
      await loadFolder(button.dataset.path || "");
    } else if (action === "check-latest") {
      const result = await api("/api/items/" + id + "/check-latest", { method: "POST" });
      const box = document.getElementById("command-output");
      box.hidden = false;
      box.textContent = result.message || "";
      flash(result.message || "");
    } else if (action === "queue-pack") await queueBody({ pack_id: id });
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
