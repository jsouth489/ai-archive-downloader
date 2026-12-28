const state = {
  meta: null,
  items: [],
  lists: [],
  favorites: [],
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
  folderTarget: "",
  updatesBusy: false,
  installTimer: null,
  itemNotes: {},
  dismissedBanners: {},
  storageUsage: null,
  me: { username: "owner", role: "admin", enabled: false },
  view: "home",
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

const REPO_KIND_LABEL = { dataset: "Dataset", space: "Space" };
const SOURCE_LABEL = { modelscope: "ModelScope", ollama: "Ollama", civitai: "Civitai" };

function kindText(info) {
  return SOURCE_LABEL[info.method] || SOURCE_LABEL[info.source] || SOURCE_LABEL[info.kind] || REPO_KIND_LABEL[info.repo_type] || "";
}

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

function formatLocalTime(value) {
  if (!value) return "";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return String(value);
  return date.toLocaleString();
}

function noteItem(id, text, tone) {
  if (!id) return;
  state.itemNotes[id] = { text: text || "", tone: tone || "" };
  const card = document.querySelector('[data-testid="item-' + id + '"]');
  if (!card) {
    flash(text);
    return;
  }
  let box = card.querySelector('[data-testid="item-feedback-' + id + '"]');
  if (!box) {
    box = el("div", { class: "item-feedback", "data-testid": "item-feedback-" + id });
    card.append(box);
  }
  box.className = "item-feedback" + (tone ? " " + tone : "");
  box.setAttribute("role", tone === "bad" ? "alert" : "status");
  box.textContent = text || "";
  box.hidden = !text;
}

function decorateBanner(banner) {
  if (!banner) return;
  if (state.dismissedBanners[banner.id]) {
    banner.hidden = true;
    return;
  }
  if (banner.querySelector("[data-dismiss-banner]")) return;
  banner.append(el("button", {
    type: "button",
    class: "banner-close",
    "data-dismiss-banner": banner.id,
    "data-testid": "dismiss-" + banner.id,
    "aria-label": "Dismiss notice",
    text: "\u00d7",
  }));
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
  opts.headers = Object.assign({}, opts.headers || {});
  // With team mode on, a page opened from another computer gets no launch token and signs in with a cookie instead.
  if (ARCHIVE_TOKEN) opts.headers["X-Archive-Token"] = ARCHIVE_TOKEN;
  opts.credentials = "same-origin";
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
    else if (Array.isArray(detail)) message = validationText(detail);
    else if (detail && detail.message) message = detail.message;
    const error = new Error(message);
    error.status = response.status;
    error.payload = body;
    if (response.status === 401 && state.me && state.me.enabled && typeof showSignin === "function") showSignin();
    throw error;
  }
  return body;
}

// FastAPI sends a list of problems when a form value is the wrong type or size.
function validationText(rows) {
  const parts = rows.slice(0, 5).map((row) => {
    const where = (row.loc || []).filter((part) => part !== "body" && part !== "query").join(" ");
    return (where ? where.replace(/_/g, " ") + ": " : "") + (row.msg || "is not valid");
  });
  return parts.length ? "Please check: " + parts.join("; ") + "." : "Some values are not valid.";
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

const VIEWS = ["home", "plan", "packs", "catalog", "search", "queue", "manual", "integrity", "backup", "run", "settings"];

function showTab(name, keepHash) {
  if (!VIEWS.includes(name)) name = "home";
  state.view = name;
  document.querySelectorAll(".tabs button[data-tab]").forEach((button) => {
    const on = button.dataset.tab === name;
    button.classList.toggle("on", on);
    if (on) button.setAttribute("aria-current", "page");
    else button.removeAttribute("aria-current");
  });
  document.querySelectorAll("main > section[data-view]").forEach((section) => {
    section.hidden = section.dataset.view !== name;
  });
  if (!keepHash && location.hash !== "#" + name) {
    try {
      history.pushState(null, "", "#" + name);
    } catch (err) {
      location.hash = name;
    }
  }
  if (name === "integrity" && typeof loadDriftWatch === "function") loadDriftWatch();
  if (name === "integrity" && typeof loadScrub === "function") loadScrub();
  if (name === "backup" && typeof loadMirrorSchedule === "function") loadMirrorSchedule();
  if (name === "settings" && typeof loadSigning === "function") loadSigning();
  if (typeof onViewShown === "function") onViewShown(name);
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
    state.storageUsage ? ("Archive uses " + formatBytes(state.storageUsage.used_bytes) + ", " + (state.storageUsage.free_bytes == null ? "free space unknown" : formatBytes(state.storageUsage.free_bytes) + " free")) : "",
    formatRate(totals.speed_bps),
    totals.eta_seconds != null ? "ETA " + formatEta(totals.eta_seconds) : "ETA calculating",
  ];
  bits.filter(Boolean).forEach((text) => node.append(el("span", { class: "chip", text })));
  document.getElementById("base-line").textContent = "Archive folder: " + snap.base_dir;
  const chosen = snap.base_dir_chosen !== false;
  if (!chosen) document.getElementById("base-line").textContent = "No archive folder chosen yet.";
  const headerFolder = document.getElementById("header-folder");
  if (headerFolder) headerFolder.textContent = chosen ? snap.base_dir : "No folder chosen";
  const banner = document.getElementById("folder-banner");
  if (banner) {
    banner.hidden = chosen;
    document.getElementById("folder-banner-path").textContent = snap.base_dir;
    if (!chosen) decorateBanner(banner);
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
    ["hf", "Hugging Face"],
    ["git", "git"],
    ["git_lfs", "Git LFS"],
    ["curl", "curl"],
    ["docker", "docker"],
    ["aria2", "aria2c"],
    ["par2", "par2"],
  ];
  tools.forEach(([key, label]) => {
    const row = snap.prereqs[key];
    if (!row) return;
    if (key === "aria2" && !(snap.settings && snap.settings.http_engine === "aria2")) return;
    if (key === "par2" && !(snap.settings && Number(snap.settings.parity_percent) > 0)) return;
    if (key === "git_lfs" && !(snap.prereqs.git && snap.prereqs.git.ok)) return;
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
    const packItems = (pack.item_ids || []).map((id) => state.items.find((row) => row.id === id)).filter(Boolean);
    if (packItems.length && packItems.every((row) => isUncensored(row))) badges.append(el("span", { class: "badge uncensored", "data-testid": "pack-uncensored-" + pack.id, text: "Uncensored" }));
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
  const uncensored = document.getElementById("uncensored-filter") ? document.getElementById("uncensored-filter").value : "all";
  if (!skip.uncensored && uncensored === "only" && !isUncensored(item)) return false;
  if (!skip.uncensored && uncensored === "hide" && isUncensored(item)) return false;
  if (!skip.hardware && !matchesHardware(item)) return false;
  if (!skip.collection && !matchesCollection(item)) return false;
  if (!skip.search && query) {
    const hay = [item.name, item.src, item.note, item.license, item.download_url, item.maker, item.model_family, item.user_note]
      .concat(item.related_makers || [], item.related_models || [], item.tags || [], item.user_tags || [])
      .join(" ")
      .toLowerCase();
    if (!hay.includes(query)) return false;
  }
  return true;
}

function matchesCollection(item) {
  const node = document.getElementById("collection-filter");
  const wanted = node ? node.value : "all";
  if (wanted === "all") return true;
  if (wanted === "favorites") return !!item.favorite;
  if (wanted.startsWith("tag:")) return (item.tags || []).includes(wanted.slice(4));
  return (item.lists || []).includes(wanted);
}

function matchesHardware(item) {
  const quantNode = document.getElementById("quant-filter");
  const vramNode = document.getElementById("vram-filter");
  const quant = quantNode ? quantNode.value : "all";
  const vramText = vramNode ? vramNode.value.trim() : "";
  if (quant === "all" && !vramText) return true;
  const hw = item.hardware || {};
  if (quant !== "all") {
    const have = String(hw.quant || "").toUpperCase();
    if (!have || (have !== quant && hw.quant_family !== quant)) return false;
  }
  if (vramText) {
    const limit = Number(vramText);
    if (Number.isFinite(limit) && (hw.vram_gb == null || hw.vram_gb > limit)) return false;
  }
  return true;
}

function hardwareText(hw) {
  if (!hw) return "";
  const parts = [];
  if (hw.params_b) parts.push(hw.params_b + "B params");
  if (hw.quant) parts.push(hw.quant);
  if (hw.vram_gb) parts.push("about " + hw.vram_gb + " GB to run" + (hw.vram_class ? " (" + hw.vram_class + " GB class)" : ""));
  return parts.join(", ");
}

function isUncensored(item) {
  return (item.tags || []).includes("uncensored");
}

function riskMatches(risk, wanted) {
  if (!risk) return false;
  if (wanted === "safe_formats") return risk.pickle === false && (risk.formats || []).length > 0 && !(risk.formats || []).includes("keras") && !risk.remote_code;
  if (wanted === "open_license") return risk.license_kind === "open";
  if (wanted === "pickle_cleared") return risk.pickle === false || risk.pickle_scan === "clean";
  return (risk.labels || []).includes(wanted);
}

const PICKLE_VERDICTS = {
  clean: { tone: "ok", text: "Pickle scan: clean" },
  suspicious: { tone: "moved", text: "Pickle scan: odd imports" },
  dangerous: { tone: "bad", text: "Pickle scan: risky code" },
  error: { tone: "moved", text: "Pickle scan: unreadable" },
};

function riskBadges(item) {
  const risk = item.risk || {};
  const out = [];
  const where = risk.source === "local" ? "Found in the download" : "From the catalog's file patterns";
  if (risk.pickle === true) {
    out.push(el("span", { class: "badge bad", "data-testid": "risk-pickle-" + item.id, title: where + ". Pickle files can run code when loaded.", text: "Pickle files" }));
  } else if (risk.pickle === false && (risk.formats || []).length) {
    const safe = (risk.formats || []).filter((name) => name !== "keras");
    if (safe.length) out.push(el("span", { class: "badge ok", title: where + ".", text: safe.join(", ") }));
  }
  if ((risk.formats || []).includes("keras")) {
    out.push(el("span", { class: "badge bad", "data-testid": "risk-keras-" + item.id, title: where + ". Keras files can hold Lambda layers that run code when the model loads.", text: "Keras code" }));
  }
  if (risk.remote_code) {
    out.push(el("span", { class: "badge bad", "data-testid": "risk-remote-code-" + item.id, title: "This repo ships its own Python code (auto_map or modeling files). Loading it with trust_remote_code runs that code.", text: "Runs repo code" }));
  }
  const verdict = PICKLE_VERDICTS[risk.pickle_scan || ""];
  if (verdict) {
    out.push(el("span", { class: "badge " + verdict.tone, "data-testid": "pickle-verdict-" + item.id, title: risk.pickle_scan_detail || verdict.text, text: verdict.text }));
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
    decorateBanner(gguf);
  } else gguf.hidden = true;
  if (show7 && state.meta && state.meta.warnings["7"]) {
    companion.hidden = false;
    companion.textContent = "Companion files. " + state.meta.warnings["7"];
    decorateBanner(companion);
  } else companion.hidden = true;
  const uncensoredBanner = document.getElementById("uncensored-banner");
  const showUncensored = suite === "11" || visible.some((item) => isUncensored(item));
  if (uncensoredBanner && showUncensored && state.meta && state.meta.warnings["11"]) {
    uncensoredBanner.hidden = false;
    uncensoredBanner.textContent = "Uncensored models. " + state.meta.warnings["11"];
    decorateBanner(uncensoredBanner);
  } else if (uncensoredBanner) uncensoredBanner.hidden = true;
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
    || (document.getElementById("uncensored-filter") && document.getElementById("uncensored-filter").value !== "all")
    || (document.getElementById("quant-filter") && document.getElementById("quant-filter").value !== "all")
    || (document.getElementById("collection-filter") && document.getElementById("collection-filter").value !== "all")
    || (document.getElementById("vram-filter") && document.getElementById("vram-filter").value.trim() !== "")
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
    title.append(el("button", {
      type: "button",
      class: item.favorite ? "star on" : "star",
      "data-action": "favorite",
      "data-id": item.id,
      "data-testid": "star-" + item.id,
      "data-role-min": "operator",
      "aria-pressed": item.favorite ? "true" : "false",
      "aria-label": item.favorite ? "Remove " + item.name + " from Favorites" : "Add " + item.name + " to Favorites",
      title: item.favorite ? "In Favorites" : "Add to Favorites",
      text: item.favorite ? "\u2605" : "\u2606",
    }));
    title.append(el("strong", { text: item.name }));
    if (item.started) title.append(document.createTextNode(" "));
    if (item.started) title.append(el("span", { class: "badge started", text: "Started" }));
    if (item.gated) title.append(el("span", { class: "badge gated", text: "Gated" }));
    if (item.companion_group) title.append(el("span", { class: "badge", text: "Companion set" }));
    if (item.bundles_companions) title.append(el("span", { class: "badge", text: "Includes encoder and VAE" }));
    if (item.custom) title.append(el("span", { class: "badge", text: "Custom" }));
    if (kindText(item)) title.append(el("span", { class: "badge", "data-testid": "repo-kind-" + item.id, text: kindText(item) }));
    if (isUncensored(item)) title.append(el("span", { class: "badge uncensored", "data-testid": "uncensored-badge-" + item.id, title: "Refusals removed (abliterated or fine-tuned to comply). Third-party build: read the model card first.", text: "Uncensored" }));
    riskBadges(item).forEach((badge) => title.append(badge));
    title.append(el("div", { class: "meta", text: item.src }));
    const hw = hardwareText(item.hardware);
    if (hw) title.append(el("div", { class: "meta", "data-testid": "hardware-" + item.id, title: item.hardware.source === "estimate" ? "Estimated from the name and download size." : "Read from " + item.hardware.source + ".", text: hw }));
    title.append(metaBlock(item));
    const checkedAt = item.last_checked || item.latest_checked_at;
    const updatedAt = item.last_updated || item.latest_updated_at;
    if (checkedAt) title.append(el("div", { class: "meta", "data-testid": "last-checked-" + item.id, text: "Last checked " + formatLocalTime(checkedAt) }));
    if (updatedAt) title.append(el("div", { class: "meta", "data-testid": "last-updated-" + item.id, text: "Last updated " + formatLocalTime(updatedAt) }));
    if (!checkedAt && !updatedAt) title.append(el("div", { class: "meta", "data-testid": "freshness-" + item.id, text: freshnessText(item) }));
    if (item.latest_version) title.append(el("div", { class: "meta", text: "Latest " + item.latest_version + (item.latest_size ? " (" + formatBytes(item.latest_size) + ")" : "") }));
    if (item.disk_bytes) title.append(el("div", { class: "meta", "data-testid": "disk-" + item.id, text: "On disk " + formatBytes(item.disk_bytes) }));
    row.append(title);
    row.append(el("div", { text: "Suite " + item.suite }));
    row.append(el("div", { text: item.tier }));
    row.append(el("div", { text: item.license_group || item.license }));
    row.append(el("div", { text: (item.gb || 0) + " GB" }));
    row.append(el("div", { text: LABELS[status] || status }));
    row.append(revisionBlock(item, ""));
    const actions = el("div", { class: "actions" });
    if (item.method !== "manual") {
      actions.append(el("button", { type: "button", "data-action": "queue-item", "data-id": item.id, "data-testid": "queue-" + item.id, text: "Queue" }));
    } else {
      actions.append(el("button", { type: "button", "data-action": "queue-manual", "data-id": item.id, "data-testid": "queue-" + item.id, text: "Queue" }));
      const onNas = status === "on_nas";
      actions.append(el("button", {
        type: "button",
        "data-action": "on-nas",
        "data-id": item.id,
        "data-enabled": onNas ? "false" : "true",
        text: onNas ? "Clear on NAS" : "On NAS",
      }));
    }
    if (state.lists.length) actions.append(addToListSelect(item));
    actions.append(el("button", { type: "button", "data-action": "command", "data-id": item.id, text: "Command" }));
    actions.append(el("button", { type: "button", "data-action": "folder", "data-id": item.id, text: "Folder" }));
    actions.append(el("button", { type: "button", "data-action": "check-latest", "data-id": item.id, text: "Check Latest Version & Size" }));
    if (item.method === "pip" && (status === "completed" || status === "failed")) {
      actions.append(el("button", { type: "button", "data-action": "relock", "data-id": item.id, "data-testid": "relock-" + item.id, text: "Relock wheels" }));
    }
    if ((item.risk || {}).pickle === true && (status === "completed" || status === "on_nas")) {
      actions.append(el("button", { type: "button", "data-action": "scan-item", "data-id": item.id, "data-testid": "scan-" + item.id, text: "Scan now" }));
    }
    if (item.method !== "manual" && !["not_started", "queued", "downloading", "verifying"].includes(status)) {
      actions.append(el("button", { type: "button", "data-action": "item-space", "data-id": item.id, "data-testid": "space-" + item.id, text: "Space used" }));
      if (roleAtLeast("admin")) {
        actions.append(el("button", { type: "button", class: "danger", "data-action": "delete-files", "data-id": item.id, "data-testid": "delete-files-" + item.id, text: "Delete files" }));
      }
    }
    row.append(actions);
    const note = state.itemNotes[item.id];
    const errorText = item.error || "";
    const feedbackText = (note && note.text) || errorText;
    const feedbackTone = (note && note.tone) || (errorText ? "bad" : "");
    const feedback = el("div", {
      class: "item-feedback" + (feedbackTone ? " " + feedbackTone : ""),
      "data-testid": "item-feedback-" + item.id,
      role: feedbackTone === "bad" ? "alert" : "status",
      text: feedbackText,
    });
    if (!feedbackText) feedback.hidden = true;
    row.append(feedback);
    return row;
}

function metaBlock(item) {
  const block = el("details", { class: "user-meta", "data-testid": "meta-" + item.id });
  const tags = item.user_tags || [];
  const label = item.user_note || tags.length ? "Your note and tags" : "Add a note or tags";
  block.append(el("summary", { text: label }));
  if (tags.length) {
    const chips = el("div", { class: "chips", "data-testid": "meta-tags-" + item.id });
    tags.forEach((tag) => chips.append(el("span", { class: "badge tag", text: tag })));
    block.prepend(chips);
  }
  if (item.user_note) block.append(el("p", { class: "meta", "data-testid": "meta-note-" + item.id, text: item.user_note }));
  const note = el("textarea", { rows: "2", maxlength: "2000", "data-testid": "meta-note-input-" + item.id, placeholder: "Why you keep this row, where it is used" });
  note.value = item.user_note || "";
  const tagInput = el("input", { type: "text", "data-testid": "meta-tags-input-" + item.id, placeholder: "Tags, separated by commas", value: tags.join(", ") });
  block.append(note, tagInput);
  block.append(el("button", { type: "button", "data-action": "save-meta", "data-id": item.id, "data-testid": "meta-save-" + item.id, text: "Save note and tags" }));
  return block;
}

async function saveMeta(id, button) {
  const block = button.closest("details");
  const note = block.querySelector("textarea").value;
  const tags = block.querySelector("input").value.split(",").map((tag) => tag.trim()).filter(Boolean);
  const saved = await api("/api/items/" + encodeURIComponent(id) + "/meta", {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ note, tags }),
  });
  const item = state.items.find((row) => row.id === id);
  if (item) {
    item.user_note = saved.user_note;
    item.user_tags = saved.user_tags;
  }
  flash("Saved your note and tags.");
  renderCatalog();
}

function sectionItems(visible, sectionId) {
  if (sectionId === "custom") return visible.filter((item) => item.custom);
  return visible.filter((item) => item.section === sectionId);
}

function renderOverlapBanner(visible) {
  const banner = document.getElementById("overlap-banner");
  if (!banner) return;
  const shown = new Set(visible.map((item) => item.id));
  const groups = (state.overlap || []).filter((group) => group.items.every((row) => shown.has(row.id)));
  banner.textContent = "";
  if (!groups.length) {
    banner.hidden = true;
    return;
  }
  banner.hidden = false;
  const first = groups[0];
  const names = first.items.map((row) => row.name).join(" and ");
  const lead = first.kind === "duplicate" ? "These rows are the same download: " : "These rows would store the same weights twice: ";
  banner.append(document.createTextNode(lead + names + ". " + first.reason + " About " + first.extra_gb + " GB extra."));
  if (groups.length > 1) banner.append(document.createTextNode(" " + (groups.length - 1) + " more in this view."));
  banner.append(document.createTextNode(" "));
  banner.append(el("button", {
    type: "button",
    "data-action": "dismiss-overlap",
    "data-a": first.items[0].id,
    "data-b": first.items[1].id,
    "data-testid": "dismiss-overlap",
    text: "Keep both",
  }));
  decorateBanner(banner);
}

function renderCatalog() {
  const list = document.getElementById("item-list");
  syncCatalogFacets();
  const visible = state.items.filter((item) => passesFilters(item));
  const count = document.getElementById("filter-count");
  if (count) count.textContent = "Showing " + visible.length + " of " + state.items.length;
  renderCategoryBar(state.items.filter((item) => passesFilters(item, { category: true })));
  renderBanners(visible);
  renderOverlapBanner(visible);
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
      "aria-expanded": open ? "true" : "false",
      text: (open ? "▾ " : "▸ ") + section.label + " (" + rows.length + " items, " + gb.toFixed(1) + " GB)",
    }));
    if (!open) return;
    const byMaker = new Map();
    rows.forEach((item) => {
      const maker = item.maker || "Other";
      if (!byMaker.has(maker)) byMaker.set(maker, []);
      byMaker.get(maker).push(item);
    });
    const makers = Array.from(byMaker.keys()).sort((a, b) => a.localeCompare(b, undefined, { sensitivity: "base" }));
    makers.forEach((maker) => {
      const makerRows = byMaker.get(maker).slice().sort((a, b) => String(a.name || "").localeCompare(String(b.name || ""), undefined, { sensitivity: "base" }));
      const makerKey = section.id + ":" + maker;
      const makerOpen = forceOpen || !!state.openSections[makerKey];
      const block = el("div", { class: "nested" });
      block.append(el("button", {
        type: "button",
        class: "section-head",
        "data-testid": "maker-" + section.id + "-" + maker.replace(/\s+/g, "-"),
        "data-action": "toggle-section",
        "data-section": makerKey,
        "aria-expanded": makerOpen ? "true" : "false",
        text: (makerOpen ? "▾ " : "▸ ") + maker + " (" + makerRows.length + ")",
      }));
      if (makerOpen) makerRows.forEach((item) => block.append(renderItemRow(item)));
      list.append(block);
    });
  });
}

const CHECK_FAILURES = {
  mismatch: "Checksum mismatch",
  incomplete: "Incomplete",
  disagreement: "Checks disagree",
  error: "Check failed",
  scrub_mismatch: "Changed on disk",
};

function checkFailureLabel(status) {
  return CHECK_FAILURES[status] || "";
}

function secondOpinionBadge(row, testPrefix) {
  const second = row.second_opinion || "";
  const own = row.checksum_status || "";
  if (!second) return null;
  const attrs = { "data-testid": testPrefix + row.id, title: row.second_opinion_detail || "" };
  if (own === "disagreement") return null;
  if ((own === "verified" && second === "mismatch") || (own === "mismatch" && second === "ok")) {
    return el("span", { ...attrs, class: "badge bad", text: "Checks disagree" });
  }
  if (second === "mismatch") return el("span", { ...attrs, class: "badge bad", text: "hf verify failed" });
  if (second === "ok") return el("span", { ...attrs, class: "badge ok", text: "hf verify agrees" });
  return null;
}

function freshnessText(item) {
  const checked = item && (item.last_checked || item.latest_checked_at) ? whenText(item.last_checked || item.latest_checked_at) : "never";
  const updated = item && (item.last_updated || item.latest_updated_at) ? whenText(item.last_updated || item.latest_updated_at) : "never";
  return "Last checked " + checked + ". Last updated " + updated + ".";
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
  const checkBad = checkFailureLabel(item.checksum_status);
  if (checkBad) block.append(el("span", { class: "badge bad", "data-testid": (prefix || "cat-") + "checksum-badge-" + item.id, text: checkBad }));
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
  if (diffable(item) && (item.resolved_revision || item.drift || item.status === "completed")) {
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
    const rowBad = checkFailureLabel(row.checksum_status);
    if (rowBad) title.append(el("span", { class: "badge bad", "data-testid": "checksum-badge-" + row.id, text: rowBad }));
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

async function watchInstallerFetch() {
  for (;;) {
    await new Promise((resolve) => setTimeout(resolve, 2000));
    let job;
    try {
      job = await api("/api/installers/fetch/status");
    } catch (err) {
      return;
    }
    if (job.status === "running") {
      if (job.file) flash("Downloading " + job.file + ": " + formatBytes(job.bytes_done || 0) + (job.bytes_total ? " of " + formatBytes(job.bytes_total) : "") + ".");
      continue;
    }
    if (job.status === "done") flash("Installer saved in the archive. sha256 " + ((job.fields || {}).captured_sha256 || ""));
    else if (job.status === "cancelled") flash("Installer download stopped.");
    else flash(job.message || "The installer download did not finish.");
    const manual = await api("/api/manual");
    state.manual = manual.items;
    renderManual();
    return;
  }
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
    row.append(el("div", { class: "meta", "data-testid": "freshness-" + item.id, text: freshnessText(item) }));
    const capture = el("div", { class: "capture" });
    const pathLabel = item.id === "s10-006" ? "Layout folder you made" : "Installer you downloaded";
    const field = el("input", { type: "text", id: "capture-path-" + item.id, "data-testid": "capture-path-" + item.id, placeholder: "Full path", "aria-label": pathLabel });
    capture.append(el("label", { text: pathLabel }));
    capture.append(field);
    capture.append(el("button", { type: "button", "data-action": "capture", "data-id": item.id, "data-testid": "capture-" + item.id, text: "Copy installer into archive" }));
    row.append(capture);
    if (item.guided) {
      const guide = el("div", { class: "capture", "data-testid": "guided-" + item.id });
      guide.append(el("p", { class: "help", text: (item.guided.steps || []).join(" ") }));
      const urlField = el("input", { type: "url", id: "guided-url-" + item.id, "data-testid": "guided-url-" + item.id, placeholder: "https:// NVIDIA download link", "aria-label": "NVIDIA download link" });
      if (item.url_override) urlField.value = item.url_override;
      guide.append(urlField);
      guide.append(el("button", { type: "button", "data-action": "save-guided-url", "data-id": item.id, "data-testid": "save-guided-url-" + item.id, text: "Save link" }));
      guide.append(el("button", { type: "button", "data-action": "fetch-installer", "data-id": item.id, "data-testid": "fetch-installer-" + item.id, text: "Download into archive" }));
      row.append(guide);
    } else if ((item.fetch_links || []).length) {
      const hosts = item.fetch_links.map((url) => { try { return new URL(url).host; } catch (err) { return url; } });
      const fetchRow = el("div", { class: "capture" });
      fetchRow.append(el("span", { class: "meta", text: "Fixed link from " + Array.from(new Set(hosts)).join(", ") + ". The app saves the file and its hash. It never runs it." }));
      fetchRow.append(el("button", { type: "button", "data-action": "fetch-installer", "data-id": item.id, "data-testid": "fetch-installer-" + item.id, text: "Download into archive" }));
      row.append(fetchRow);
    }
    if (item.captured_sha256) {
      const size = formatBytes(item.captured_bytes || 0);
      row.append(el("div", { class: "meta", "data-testid": "captured-" + item.id, text: "Archived at " + item.captured_relpath + " (" + size + "), sha256 " + item.captured_sha256 }));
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

function tokenStatusText(snapshot) {
  if (!snapshot.token_set) return "No token in memory.";
  return snapshot.token_remembered ? "A token is set and saved on this computer." : "A token is set in memory.";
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
  const days = (settings.schedule_days && settings.schedule_days.length) ? settings.schedule_days.map(Number) : [0, 1, 2, 3, 4, 5, 6];
  document.querySelectorAll("input[name=schedule-day]").forEach((box) => { box.checked = days.includes(Number(box.value)); });
  document.getElementById("schedule-override").checked = !!settings.schedule_override;
  document.getElementById("max-retries").value = settings.max_retries;
  document.getElementById("retry-base").value = settings.retry_base_seconds;
  document.getElementById("http-engine").value = settings.http_engine || "auto";
  document.getElementById("aria2-connections").value = settings.aria2_connections || 4;
  const updates = document.getElementById("updates-enabled");
  if (updates) updates.checked = !!settings.updates_enabled;
  const interval = document.getElementById("updates-interval");
  if (interval && settings.updates_interval_hours) interval.value = settings.updates_interval_hours;
  const autoRefresh = document.getElementById("auto-refresh-enabled");
  if (autoRefresh) autoRefresh.checked = !!settings.auto_refresh_enabled;
  const autoRefreshTime = document.getElementById("auto-refresh-time");
  if (autoRefreshTime && settings.auto_refresh_time) autoRefreshTime.value = settings.auto_refresh_time;
  const driftHours = document.getElementById("drift-check-hours");
  if (driftHours && settings.drift_check_hours != null) driftHours.value = settings.drift_check_hours;
  const scrubHours = document.getElementById("scrub-interval-hours");
  if (scrubHours && settings.scrub_interval_hours != null) scrubHours.value = settings.scrub_interval_hours;
  const parityPercent = document.getElementById("parity-percent");
  if (parityPercent && settings.parity_percent != null) parityPercent.value = settings.parity_percent;
  const agentQueue = document.getElementById("agent-queue-enabled");
  if (agentQueue) agentQueue.checked = !!settings.agent_queue_enabled;
  const autoVerify = document.getElementById("auto-verify-checksums");
  if (autoVerify) autoVerify.checked = settings.auto_verify_checksums !== false;
  const secondOpinion = document.getElementById("second-opinion-verify");
  if (secondOpinion) secondOpinion.checked = settings.second_opinion_verify !== false;
  const autoResolve = document.getElementById("auto-resolve-hf");
  if (autoResolve) autoResolve.checked = settings.auto_resolve_hf !== false;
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
  document.getElementById("scan-pickles").checked = settings.scan_pickles !== false;
  document.getElementById("lmstudio-models-dir").value = settings.lmstudio_models_dir || "";
  document.getElementById("catalog-feed-url").value = settings.catalog_feed_url || "";
  const policy = document.getElementById("license-policy-enforced");
  if (policy) policy.checked = !!settings.license_policy_enforced;
  if (settings.team_session_hours) document.getElementById("team-session-hours").value = settings.team_session_hours;
  document.getElementById("wheel-python").value = settings.wheel_python || "3.12";
  document.getElementById("wheel-platform").value = settings.wheel_platform || "win_amd64";
  const token = document.getElementById("token-status");
  token.textContent = tokenStatusText(state.snapshot);
  document.getElementById("civitai-token-status").textContent = civitaiTokenText(state.snapshot.civitai_token_set, state.snapshot.civitai_token_remembered);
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

function civitaiTokenText(set, remembered) {
  if (!set) return "No Civitai token in memory.";
  return remembered ? "A Civitai token is set and saved on this computer." : "A Civitai token is set in memory.";
}

function selectedFile() {
  const picked = document.querySelector("input[name=filepick]:checked");
  if (!picked || !picked.value) return "";
  return picked.value;
}

function renderFiles(files, preferred, kind) {
  const box = document.getElementById("add-repo-files");
  box.textContent = "";
  const full = el("label", { class: "file" });
  const fullInput = el("input", { type: "radio", name: "filepick", value: "", "data-testid": "file-full" });
  full.append(fullInput);
  full.append(el("span", { text: kind === "git" ? "Clone the repository" : (kind === "ollama" ? "The whole model (every blob and manifest.json)" : (kind === "civitai" ? "The primary file" : "Full snapshot")) }));
  box.append(full);
  const sorted = (files || []).slice().sort((a, b) => Number(b.gguf) - Number(a.gguf) || String(a.path).localeCompare(String(b.path)));
  sorted.slice(0, 300).forEach((file) => {
    if (kind === "ollama") {
      // Ollama blobs only work together, so they are listed but not picked one by one.
      box.append(el("div", { class: "file", text: file.path + (file.layer ? " " + file.layer : "") + (file.size ? " (" + formatBytes(file.size) + ")" : "") }));
      return;
    }
    const label = el("label", { class: "file" });
    const input = el("input", { type: "radio", name: "filepick", value: file.path, "data-testid": "file-" + file.path });
    label.append(input);
    const size = file.size ? " (" + formatBytes(file.size) + ")" : "";
    label.append(el("span", { text: file.path + size + (file.gguf ? " GGUF" : "") + (file.asset ? " (release file)" : "") }));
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
    renderFiles(result.files || [], result.preferred_file, result.kind);
    const kindLine = document.getElementById("add-repo-kind");
    kindLine.hidden = !kindText(result);
    kindLine.textContent = kindText(result);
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
  const file = info.kind === "hf" || info.kind === "modelscope" || String(info.method || "").startsWith("hf") || info.method === "modelscope" ? selectedFile() : "";
  let method = info.method || "hf_snapshot";
  if (file && method !== "modelscope") method = "hf_files";
  if (!file && String(method) === "hf_files") method = "hf_snapshot";
  if (info.kind === "civitai") {
    // One Civitai file is a hashed http download from civitai.com.
    const pick = (info.files || []).find((row) => row.path === (selectedFile() || info.preferred_file)) || (info.files || [])[0] || {};
    return Object.assign(customBodyFields(queue, info, pack), {
      method: "http",
      src: pick.url,
      download_url: pick.url,
      include: [],
      files: info.files || [],
      snapshot_bytes: pick.size || 0,
      kind: "civitai",
      repo_type: "model",
      source: "civitai",
      sha256: pick.sha256 || null,
      file_name: pick.path || null,
    });
  }
  const assetName = info.kind === "git" ? selectedFile() : "";
  const asset = assetName ? (info.files || []).find((row) => row.path === assetName && row.asset) : null;
  if (asset) {
    // One release file is saved as a direct download, not a clone.
    return Object.assign(customBodyFields(queue, info, pack), {
      method: "http",
      src: asset.url,
      download_url: asset.url,
      include: [],
      files: [asset],
      snapshot_bytes: asset.size || 0,
      kind: "web",
      repo_type: "model",
      name: assetItemName(document.getElementById("add-repo-name").value, asset.path),
    });
  }
  return Object.assign(customBodyFields(queue, info, pack), {
    method,
    src: info.src || document.getElementById("add-repo-query").value.trim(),
    include: file ? [file] : [],
    download_url: info.download_url || null,
    files: info.files || [],
    snapshot_bytes: info.snapshot_bytes || 0,
    kind: info.kind || null,
    repo_type: REPO_KIND_LABEL[info.repo_type] ? info.repo_type : "model",
    hardware: info.hardware && info.hardware.quant !== undefined ? info.hardware : null,
  });
}

function assetItemName(name, file) {
  const base = String(name || "").trim();
  return base.includes(file) ? base : (base ? base + " " + file : file);
}

function customBodyFields(queue, info, pack) {
  return {
    name: document.getElementById("add-repo-name").value,
    suite: Number(document.getElementById("add-repo-suite").value || 1),
    tier: document.getElementById("add-repo-tier").value,
    category: document.getElementById("add-repo-category").value || "custom",
    license: document.getElementById("add-repo-license").value,
    note: info.note || "",
    gated: document.getElementById("add-repo-gated").checked,
    estimated: !!info.estimated,
    pack_id: pack && pack !== "__new__" ? pack : null,
    new_pack_title: pack === "__new__" ? document.getElementById("add-repo-new-pack").value : null,
    page_url: info.page_url || null,
    gb: Number(document.getElementById("add-repo-size").value || 0),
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
    const saved = await api(path, options);
    notePolicySkips(saved);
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
  let text = (detail.message || preflight.message || "Check space") + " Need " + formatBytes(preflight.need_bytes) + ", free " + formatBytes(preflight.free_bytes);
  if (preflight.reserve_bytes) text += ", reserve kept free " + formatBytes(preflight.reserve_bytes);
  if (preflight.already_bytes) text += ", already on disk " + formatBytes(preflight.already_bytes);
  node.textContent = text + ".";
  document.getElementById("queue-anyway-row").hidden = false;
}

async function queueBody(body) {
  const ids = body.item_ids || [];
  try {
    const result = await api("/api/queue", jsonOptions(body));
    document.getElementById("queue-anyway-row").hidden = true;
    ids.forEach((id) => {
      if ((result.queued || []).includes(id)) noteItem(id, "Queued.", "ok");
      else {
        const skip = (result.skipped || []).find((row) => row.id === id);
        noteItem(id, skip ? ("Not queued: " + (skip.detail || skip.reason || "skipped") + ".") : "Nothing was queued.", "bad");
      }
    });
    if (result.warnings && result.warnings.length) flash(result.warnings.join(" "));
    else if (!ids.length) flash("Queued " + result.queued.length + " item(s).");
    notePolicySkips(result);
    await refreshSoon();
  } catch (err) {
    const detail = err.payload && err.payload.detail;
    if (err.status === 409 && detail && detail.preflight) {
      state.pendingQueue = Object.assign({}, body, { confirm_space: true });
      showSpace(detail);
      ids.forEach((id) => noteItem(id, detail.message || "Not enough free space to queue this item.", "bad"));
      return;
    }
    ids.forEach((id) => noteItem(id, err.message, "bad"));
    if (!ids.length) flash(err.message);
  }
}

async function refreshItems() {
  const payload = await api("/api/items");
  state.items = payload.items;
  await refreshLists(false);
  try {
    state.overlap = (await api("/api/overlap?include_related=false")).groups || [];
  } catch (err) {
    state.overlap = [];
  }
  fillRelationalFilters();
  const manual = await api("/api/manual");
  state.manual = manual.items;
  renderCatalog();
  renderManual();
  renderCustomList();
}

// Polling: only redraw what changed, keep the focused control focused, pause in a hidden
// tab, and say so when the app stops answering.
const poller = { failures: 0, lastSnapshot: "", lastCatalogKey: "", timer: null };

function catalogKey(snap) {
  const rows = (snap && snap.item_status) || {};
  return Object.keys(rows).sort().map((id) => id + ":" + ((rows[id] && rows[id].status) || "")).join("|");
}

function keepFocus(render) {
  const active = document.activeElement;
  const testid = active && active.dataset ? active.dataset.testid : "";
  const scroll = window.scrollY;
  render();
  if (testid && active !== document.body && !document.body.contains(active)) {
    const again = document.querySelector('[data-testid="' + CSS.escape(testid) + '"]');
    if (again && typeof again.focus === "function") again.focus({ preventScroll: true });
    window.scrollTo(0, scroll);
  }
}

function showConnection(message) {
  const banner = document.getElementById("connection-banner");
  if (!banner) return;
  banner.hidden = !message;
  document.getElementById("connection-text").textContent = message || "";
}

async function pollOnce() {
  try {
    await refreshSoon({ poll: true });
    if (poller.failures) showConnection("");
    poller.failures = 0;
  } catch (err) {
    poller.failures += 1;
    if (err.status === 403 && /token/i.test(err.message || "")) {
      showConnection("The archive app restarted, so this page lost its key. Reload the page to reconnect.");
    } else if (poller.failures >= 2) {
      showConnection("The archive app is not answering. It may have stopped or restarted. This page will keep trying.");
    }
  }
}

function schedulePoll() {
  clearTimeout(poller.timer);
  if (document.hidden || state.signedOut) return;
  const rows = (state.snapshot && state.snapshot.queue) || [];
  const busy = rows.some((row) => row.status === "downloading" || row.status === "verifying");
  const wait = poller.failures ? Math.min(15000, 2000 * poller.failures) : busy ? 1000 : 3000;
  poller.timer = setTimeout(async () => {
    await pollOnce();
    schedulePoll();
  }, wait);
}

document.addEventListener("visibilitychange", () => {
  if (document.hidden) {
    clearTimeout(poller.timer);
  } else {
    pollOnce().finally(schedulePoll);
  }
});

async function refreshStorageUsage() {
  try {
    state.storageUsage = await api("/api/storage/usage");
  } catch (err) {
    state.storageUsage = null;
  }
  renderStats();
}

async function queueManual(id) {
  if (!(state.manual || []).some((row) => row.id === id)) {
    try {
      state.manual = (await api("/api/manual")).items || [];
    } catch (err) {
      state.manual = state.manual || [];
    }
  }
  const item = (state.manual || []).find((row) => row.id === id) || state.items.find((row) => row.id === id) || {};
  try {
    if ((item.fetch_links || []).length || item.download_url) {
      await api("/api/items/" + encodeURIComponent(id) + "/fetch-installer", { method: "POST" });
      noteItem(id, "Downloading the installer into the archive.", "ok");
      watchInstallerFetch();
      return;
    }
    if (item.guided) {
      noteItem(id, (item.guided.title || item.name) + " needs a link from the vendor page. Open Manual installs, paste the https download link, then use Download into archive.", "bad");
      return;
    }
    noteItem(id, "Open the vendor page for " + (item.name || "this installer") + ", download the file, then copy it into the archive from Manual installs.", "bad");
  } catch (err) {
    noteItem(id, err.message, "bad");
  }
}

async function refreshSoon(options) {
  const poll = !!(options && options.poll);
  const snap = await api("/api/snapshot");
  const text = JSON.stringify(snap);
  if (poll && text === poller.lastSnapshot) return;
  poller.lastSnapshot = text;
  state.snapshot = snap;
  const key = catalogKey(snap);
  const catalogChanged = !poll || key !== poller.lastCatalogKey;
  poller.lastCatalogKey = key;
  keepFocus(() => {
    renderStats();
    renderPrereqs();
    renderPacks();
    renderQueue();
    if (catalogChanged) renderCatalog();
    renderManual();
  });
  fillSettingsOnce();
  if (!poll) refreshStorageUsage().catch(() => {});
  if (typeof renderHome === "function") renderHome();
  const token = document.getElementById("token-status");
  if (document.activeElement !== document.getElementById("hf-token")) {
    token.textContent = tokenStatusText(state.snapshot);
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
    repo_type: item.repo_type || "model",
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
  renderFiles(item.known_files || [], (item.include || [])[0], item.method === "git" ? "git" : (SOURCE_LABEL[item.method] ? item.method : "hf"));
  const kindLine = document.getElementById("add-repo-kind");
  kindLine.hidden = !kindText(item);
  kindLine.textContent = kindText(item);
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
["suite-filter", "tier-filter", "status-filter", "license-filter", "risk-filter", "uncensored-filter", "quant-filter"].forEach((id) => {
  document.getElementById(id).addEventListener("change", renderCatalog);
});
document.getElementById("vram-filter").addEventListener("input", renderCatalog);
document.getElementById("search").addEventListener("input", renderCatalog);
document.getElementById("clear-filters").addEventListener("click", () => {
  state.category = "all";
  ["maker-filter", "model-filter", "section-filter", "suite-filter", "tier-filter", "status-filter", "license-filter", "risk-filter", "uncensored-filter", "quant-filter", "collection-filter"].forEach((id) => {
    const node = document.getElementById(id);
    if (node) node.value = "all";
  });
  document.getElementById("vram-filter").value = "";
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
document.getElementById("diff-prune").addEventListener("click", pruneDiff);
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
    schedule_days: Array.from(document.querySelectorAll("input[name=schedule-day]:checked")).map((box) => Number(box.value)),
    schedule_override: document.getElementById("schedule-override").checked,
    max_retries: Number(document.getElementById("max-retries").value),
    retry_base_seconds: Number(document.getElementById("retry-base").value),
    http_engine: document.getElementById("http-engine").value,
    aria2_connections: Number(document.getElementById("aria2-connections").value || 4),
    updates_enabled: document.getElementById("updates-enabled").checked,
    updates_interval_hours: Number(document.getElementById("updates-interval").value),
    auto_refresh_enabled: document.getElementById("auto-refresh-enabled").checked,
    auto_refresh_time: document.getElementById("auto-refresh-time").value || "03:00",
    drift_check_hours: Number(document.getElementById("drift-check-hours").value),
    scrub_interval_hours: Number(document.getElementById("scrub-interval-hours").value),
    parity_percent: Number(document.getElementById("parity-percent").value),
    agent_queue_enabled: document.getElementById("agent-queue-enabled").checked,
    auto_verify_checksums: document.getElementById("auto-verify-checksums").checked,
    second_opinion_verify: document.getElementById("second-opinion-verify").checked,
    checksum_max_retries: Number(document.getElementById("checksum-max-retries").value),
    desktop_notifications: document.getElementById("desktop-notifications").checked,
    webhook_url: document.getElementById("webhook-url").value.trim(),
    post_queue_hook: document.getElementById("post-queue-hook").value,
    post_queue_command: document.getElementById("post-queue-command").value.trim(),
    post_queue_command_enabled: document.getElementById("post-queue-command-enabled").checked,
    scan_pickles: document.getElementById("scan-pickles").checked,
    auto_resolve_hf: document.getElementById("auto-resolve-hf").checked,
    lmstudio_models_dir: document.getElementById("lmstudio-models-dir").value.trim(),
    team_session_hours: Number(document.getElementById("team-session-hours").value || 12),
    wheel_python: document.getElementById("wheel-python").value,
    wheel_platform: document.getElementById("wheel-platform").value,
    license_policy_enforced: !!(document.getElementById("license-policy-enforced") && document.getElementById("license-policy-enforced").checked),
  };
  const feedUrl = document.getElementById("catalog-feed-url").value.trim();
  if (!feedUrl.startsWith("(set,")) payload.catalog_feed_url = feedUrl;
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
  const remember = document.getElementById("remember-token").checked;
  const result = await api("/api/auth/token", jsonOptions({ token: document.getElementById("hf-token").value, remember }));
  document.getElementById("hf-token").value = "";
  document.getElementById("token-status").textContent = !result.token_set ? "No token in memory." : (result.remembered ? "A token is set and saved on this computer." : "A token is set in memory.");
  await refreshSoon();
});
document.getElementById("clear-token").addEventListener("click", async () => {
  await api("/api/auth/token", { method: "DELETE" });
  document.getElementById("token-status").textContent = "No token in memory, and none saved on this computer.";
  document.getElementById("remember-token").checked = false;
  await refreshSoon();
});
document.getElementById("save-civitai-token").addEventListener("click", async () => {
  const remember = document.getElementById("remember-civitai-token").checked;
  const result = await api("/api/auth/token", jsonOptions({ token: document.getElementById("civitai-token").value, remember, provider: "civitai" }));
  document.getElementById("civitai-token").value = "";
  document.getElementById("civitai-token-status").textContent = civitaiTokenText(result.token_set, result.remembered);
});
document.getElementById("clear-civitai-token").addEventListener("click", async () => {
  await api("/api/auth/token?provider=civitai", { method: "DELETE" });
  document.getElementById("civitai-token-status").textContent = civitaiTokenText(false, false);
  document.getElementById("remember-civitai-token").checked = false;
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
function describeScrub(status) {
  const parts = [];
  if (!status.enabled) parts.push("Scheduled archive checks are off.");
  if (status.last_run_at) parts.push("Last checked " + new Date(status.last_run_at).toLocaleString() + (status.last_path ? ", up to " + status.last_path : "") + ".");
  else parts.push("No archive check has run yet.");
  parts.push((status.mismatches || []).length + " changed or missing files in this pass.");
  if (status.offline) parts.push("The archive folder could not be reached, so the check will pick up from the same file next time.");
  if (status.next_run_at) parts.push("Next check " + new Date(status.next_run_at).toLocaleString() + ".");
  return parts.join(" ");
}
async function loadScrub() {
  const line = document.getElementById("scrub-status");
  try {
    line.textContent = describeScrub(await api("/api/scrub/status"));
  } catch (err) {
    line.textContent = err.message;
  }
}
async function parityAction(kind) {
  const line = document.getElementById("parity-status");
  const input = document.getElementById(kind === "build" ? "parity-folder" : "parity-file");
  const path = input.value.trim();
  if (kind === "repair" && !path) {
    line.textContent = "Enter the path of the file to repair.";
    return;
  }
  line.textContent = kind === "build" ? "Building repair files. Large folders take a while..." : "Repairing the file...";
  try {
    const result = await api("/api/parity/" + kind, jsonOptions({ path }));
    line.textContent = result.message || "Done.";
  } catch (err) {
    line.textContent = err.message;
  }
}
document.getElementById("parity-build").addEventListener("click", () => parityAction("build"));
document.getElementById("parity-repair").addEventListener("click", () => parityAction("repair"));
document.getElementById("scrub-run").addEventListener("click", async () => {
  const line = document.getElementById("scrub-status");
  line.textContent = "Checking archived files...";
  try {
    line.textContent = describeScrub(await api("/api/scrub/run", { method: "POST" }));
    refreshSoon();
  } catch (err) {
    line.textContent = err.message;
  }
});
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

async function loadSigning() {
  const line = document.getElementById("signing-key-id");
  const list = document.getElementById("signing-trusted");
  try {
    const status = await api("/api/signing");
    line.textContent = status.key_id ? "This computer's key ID: " + status.key_id : "No key yet. One is made the first time you export a manifest or back up the key.";
    list.textContent = "";
    (status.trusted || []).forEach((row) => {
      const item = el("li", { text: row.key_id + (row.label ? " (" + row.label + ")" : "") + " " });
      const remove = el("button", { type: "button", text: "Stop Trusting", "data-testid": "signing-untrust-" + row.key_id });
      remove.addEventListener("click", async () => {
        try {
          await api("/api/signing/trusted/" + encodeURIComponent(row.key_id), { method: "DELETE" });
          await loadSigning();
        } catch (err) {
          document.getElementById("signing-status").textContent = err.message;
        }
      });
      item.append(remove);
      list.append(item);
    });
    if (!list.children.length) list.append(el("li", { text: "None yet." }));
  } catch (err) {
    line.textContent = err.message;
  }
}

document.getElementById("signing-backup").addEventListener("click", async () => {
  const status = document.getElementById("signing-status");
  try {
    const backup = await api("/api/signing/backup", jsonOptions({ passphrase: document.getElementById("signing-passphrase").value }));
    const link = document.createElement("a");
    link.href = URL.createObjectURL(new Blob([JSON.stringify(backup, null, 2)], { type: "application/json" }));
    link.download = "signing-key-" + backup.key_id + ".json";
    link.click();
    status.textContent = "Backup saved for key " + backup.key_id + ". Keep the passphrase somewhere other than the backup file.";
    await loadSigning();
  } catch (err) {
    status.textContent = err.message;
  }
});

document.getElementById("signing-restore-file").addEventListener("change", async (event) => {
  const status = document.getElementById("signing-status");
  const file = event.target.files && event.target.files[0];
  event.target.value = "";
  if (!file) return;
  try {
    const backup = JSON.parse(await file.text());
    const result = await api("/api/signing/restore", jsonOptions({ backup, passphrase: document.getElementById("signing-passphrase").value }));
    status.textContent = "Restored key " + result.key_id + "." + (result.replaced ? " The key it replaced (" + result.replaced + ") stays trusted." : "");
    await loadSigning();
  } catch (err) {
    status.textContent = err instanceof SyntaxError ? "That file is not a key backup." : err.message;
  }
});

document.getElementById("signing-rotate").addEventListener("click", async () => {
  const status = document.getElementById("signing-status");
  if (!confirm("Make a new signing key? The old key stays trusted so older archives still check. Back up the new key afterwards.")) return;
  try {
    const result = await api("/api/signing/rotate", { method: "POST" });
    status.textContent = "New key " + result.key_id + ". The old key " + result.retired + " is kept as trusted. Back up the new key now.";
    await loadSigning();
  } catch (err) {
    status.textContent = err.message;
  }
});

document.getElementById("signing-trust-add").addEventListener("click", async () => {
  const status = document.getElementById("signing-status");
  try {
    const result = await api("/api/signing/trusted", jsonOptions({
      public_key_pem: document.getElementById("signing-trust-pem").value,
      label: document.getElementById("signing-trust-label").value,
    }));
    status.textContent = "Now trusting key " + result.key_id + ".";
    document.getElementById("signing-trust-pem").value = "";
    await loadSigning();
  } catch (err) {
    status.textContent = err.message;
  }
});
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
async function downloadLicenseSummary(kind) {
  const status = document.getElementById("license-report-status");
  const scope = document.getElementById("license-report-scope").value;
  try {
    const response = await fetch("/api/reports/licenses." + kind + "?scope=" + encodeURIComponent(scope), { headers: { "X-Archive-Token": ARCHIVE_TOKEN } });
    const text = await response.text();
    if (!response.ok) throw new Error(text || response.statusText);
    const link = document.createElement("a");
    link.href = URL.createObjectURL(new Blob([text], { type: kind === "json" ? "application/json" : "text/markdown" }));
    link.download = (scope === "all" ? "catalog-license-summary." : "archive-license-summary.") + kind;
    link.click();
    status.textContent = "License summary ready.";
  } catch (err) {
    status.textContent = err.message;
  }
}
document.getElementById("license-summary-md").addEventListener("click", () => downloadLicenseSummary("md"));
document.getElementById("license-summary-json").addEventListener("click", () => downloadLicenseSummary("json"));
document.getElementById("offline-smoke").addEventListener("click", async () => {
  const box = document.getElementById("manifest-result");
  box.textContent = "Running the offline checks...";
  try {
    const result = await api("/api/manifest/smoke", { method: "POST" });
    const lines = result.checks.map((check) => check.state.toUpperCase() + " " + check.name + " (" + check.checked + " checked)" + (check.detail ? " " + check.detail : "") + (check.problems.length ? ": " + check.problems.slice(0, 5).join("; ") : ""));
    lines.push(result.message, "Same check from a terminal: offline-ai-archive smoke --archive <folder> --offline");
    box.textContent = lines.join("\n");
  } catch (err) {
    box.textContent = err.message;
  }
});
document.getElementById("run-drill").addEventListener("click", async () => {
  const box = document.getElementById("manifest-result");
  box.textContent = "Running the air-gap drill...";
  try {
    const result = await api("/api/drill", { method: "POST" });
    const lines = (result.checklist || []).concat([""], result.summary || []);
    if (result.report) lines.push("Saved " + result.report);
    box.textContent = lines.join("\n");
  } catch (err) {
    box.textContent = err.message;
  }
});
document.getElementById("compliance-export").addEventListener("click", async () => {
  const box = document.getElementById("manifest-result");
  box.textContent = "Writing the compliance pack...";
  try {
    const result = await api("/api/compliance/export", { method: "POST" });
    box.textContent = (result.message || "Done.") + (result.folder ? " Folder: " + result.folder : "") + (result.zip ? " Zip: " + result.zip : "");
  } catch (err) {
    box.textContent = err.message;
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
async function loadMirrorSchedule() {
  const line = document.getElementById("mirror-schedule-status");
  try {
    const status = await api("/api/mirror/status");
    const schedule = status.schedule || {};
    document.getElementById("mirror-interval-hours").value = schedule.interval_hours || 0;
    document.getElementById("auto-export-manifest").checked = !!schedule.auto_export_manifest;
    const target = document.getElementById("mirror-target");
    if (schedule.target && !target.value) target.value = schedule.target;
    const parts = [];
    parts.push(schedule.enabled ? "Next scheduled copy: " + (schedule.next_run || "soon") + "." : "The schedule is off.");
    if (schedule.last_run) parts.push("Last run " + schedule.last_run + ": " + (schedule.last_result || "") + (schedule.last_error ? " " + schedule.last_error : ""));
    if (schedule.last_export) parts.push("Manifest last refreshed " + schedule.last_export + ". " + (schedule.last_export_result || ""));
    line.textContent = parts.join(" ");
  } catch (err) {
    line.textContent = err.message;
  }
}

document.getElementById("mirror-schedule-save").addEventListener("click", async () => {
  try {
    await api("/api/settings", jsonOptions({
      mirror_interval_hours: Number(document.getElementById("mirror-interval-hours").value || 0),
      mirror_target: document.getElementById("mirror-target").value.trim(),
      auto_export_manifest: document.getElementById("auto-export-manifest").checked,
    }));
    flash("Mirror schedule saved.");
    await loadMirrorSchedule();
  } catch (err) {
    document.getElementById("mirror-schedule-status").textContent = err.message;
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

function manifestJobText(job) {
  if (!job || job.status === "idle") return "";
  const head = { running: "Exporting the manifest", done: "Wrote ARCHIVE-MANIFEST.json", done_with_errors: "Wrote ARCHIVE-MANIFEST.json with a problem", cancelled: "Export stopped", failed: "Export failed" }[job.status] || job.status;
  const lines = [head + ": " + (job.files_done || 0) + " of " + (job.files_total || 0) + " files, " + formatBytes(job.bytes_done || 0) + " of " + formatBytes(job.bytes_total || 0) + "."];
  if (job.current && job.status === "running") lines.push("Now: " + job.current);
  if (job.hash_cache && job.status !== "running") lines.push("Reused " + (job.hash_cache.reused || 0) + " unchanged digests, read " + (job.hash_cache.read || 0) + " files.");
  if (job.signing) lines.push(job.signing.status === "signed" ? "Signed with key " + job.signing.key_id + "." : "Not signed: " + (job.signing.message || "signing is unavailable."));
  if (job.message) lines.push(job.message);
  return lines.join("\n");
}

async function exportManifest(statusId) {
  const box = document.getElementById(statusId);
  try {
    let job = await api("/api/manifest/export/start", { method: "POST" });
    while (job.status === "running") {
      if (box) box.textContent = manifestJobText(job);
      await new Promise((resolve) => setTimeout(resolve, 1000));
      job = await api("/api/manifest/export/status");
    }
    if (box) box.textContent = manifestJobText(job);
    if (job.status !== "done" && job.status !== "done_with_errors") return;
    const manifest = await api("/api/manifest/file");
    const link = document.createElement("a");
    link.href = URL.createObjectURL(new Blob([JSON.stringify(manifest, null, 2)], { type: "application/json" }));
    link.download = "ARCHIVE-MANIFEST.json";
    link.click();
    const sample = (manifest.items || []).slice(0, 3).map((row) => (row.name || row.id) + ": " + (row.offline_restore || "")).join("\n");
    if (box && sample) box.textContent += "\nOffline restore lines, first few:\n" + sample;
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
    const applied = await api("/api/presets/apply", jsonOptions({ name, confirm_space: false }));
    notePolicySkips(applied);
    document.getElementById("export-status").textContent = "Preset applied.";
    await refreshSoon();
  } catch (err) {
    const detail = err.payload && err.payload.detail;
    if (err.status === 409 && detail && detail.preflight) {
      state.pendingQueue = null;
      showSpace(detail);
      const again = document.getElementById("queue-anyway");
      again.onclick = async () => {
        notePolicySkips(await api("/api/presets/apply", jsonOptions({ name, confirm_space: true })));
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

function diffable(item) {
  if (item.method === "hf_snapshot" || item.method === "hf_files" || item.method === "git" || item.method === "docker") return true;
  return item.method === "http" && /^https:\/\/github\.com\/[^/]+\/[^/]+\/releases\/download\//.test(item.download_url || "");
}

function diffTarget(diff) {
  const short = String(diff.latest_revision || "").slice(0, 12);
  if (diff.method === "git") return "commit " + short;
  if (diff.method === "docker") return "image digest " + String(diff.latest_revision || "").slice(0, 19);
  if (diff.method === "http") return "release " + (diff.release_tag || short);
  return "commit " + short;
}

const STATUS_WORD = { match: "Verified Match", mismatch: "Mismatch", source_ready: "Source Checksum Ready (Not Downloaded Yet)", verify_local: "Verify Local File", local_only: "Local file only", unknown: "No checksum yet" };

async function openDiff(itemId) {
  const modal = document.getElementById("diff-modal");
  const list = document.getElementById("diff-list");
  const summary = document.getElementById("diff-summary");
  const apply = document.getElementById("diff-apply");
  list.replaceChildren();
  summary.textContent = "Comparing with upstream.";
  apply.hidden = true;
  document.getElementById("diff-prune").hidden = true;
  modal.hidden = false;
  let diff;
  try {
    diff = await api("/api/items/" + encodeURIComponent(itemId) + "/diff", { method: "POST" });
  } catch (err) {
    summary.textContent = err.message;
    return;
  }
  state.pendingDiff = { id: itemId, revision: diff.latest_revision };
  (diff.commits || []).forEach((commit) => {
    list.append(el("li", { "data-testid": "diff-commit", text: "Commit " + commit.sha + ": " + commit.subject }));
  });
  const groups = [["added", "Added"], ["changed", "Changed"], ["missing", "Missing here"], ["removed", "Removed upstream (kept)"]];
  groups.forEach(([key, label]) => {
    (diff[key] || []).slice(0, 200).forEach((row) => {
      const size = diff.method === "git" ? "" : " (" + formatBytes(row.size) + ")";
      list.append(el("li", { text: label + ": " + row.path + size }));
    });
  });
  const note = diff.note ? " " + diff.note : "";
  if (diff.up_to_date) {
    summary.textContent = "Your archive matches the newest " + diffTarget(diff) + "." + note;
    return;
  }
  if (diff.method === "git") {
    const count = diff.commits_total || (diff.commits || []).length;
    summary.textContent = count + " new commits and " + ((diff.added || []).length + (diff.changed || []).length) + " changed files up to " + diffTarget(diff) + "." + note;
  } else {
    summary.textContent = diff.files_to_fetch + " files to download (" + formatBytes(diff.bytes_to_fetch) + ") to reach " + diffTarget(diff) + "."
      + (diff.removed && diff.removed.length ? " " + diff.removed.length + " files were removed upstream and stay in your archive." : "") + note;
  }
  apply.hidden = diff.files_to_fetch === 0 && diff.baseline_revision === diff.latest_revision;
  const prune = document.getElementById("diff-prune");
  const removed = (diff.removed || []).map((row) => row.path);
  state.pendingDiff.removed = removed;
  prune.hidden = diff.method === "git" || !removed.length || !roleAtLeast("admin");
}

async function pruneDiff() {
  const pending = state.pendingDiff;
  if (!pending || !(pending.removed || []).length) return;
  if (!confirm("Delete " + pending.removed.length + " files that upstream removed? This cannot be undone.")) return;
  try {
    const result = await api("/api/items/" + encodeURIComponent(pending.id) + "/prune", jsonOptions({ paths: pending.removed }));
    document.getElementById("diff-summary").textContent = "Deleted " + result.removed + " files and freed " + formatBytes(result.freed_bytes) + "."
      + (result.skipped.length ? " " + result.skipped.length + " files were left alone." : "");
    document.getElementById("diff-prune").hidden = true;
  } catch (err) {
    document.getElementById("diff-summary").textContent = err.message;
  }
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

function setUpdatesBusy(busy) {
  state.updatesBusy = !!busy;
  const apply = document.getElementById("updates-apply");
  apply.disabled = !!busy;
  document.querySelectorAll("#updates-list [data-action='add-update']").forEach((button) => {
    button.disabled = !!busy;
  });
}

function showUpdatesProgress(done, total, message) {
  const wrap = document.getElementById("updates-progress-wrap");
  const bar = document.getElementById("updates-progress");
  wrap.hidden = false;
  bar.max = Math.max(total, 1);
  bar.value = Math.min(done, Math.max(total, 1));
  document.getElementById("updates-status").textContent = message;
}

async function checkUpdates() {
  const drawer = document.getElementById("updates-drawer");
  drawer.hidden = false;
  document.getElementById("updates-summary").textContent = "Checking...";
  document.getElementById("updates-progress-wrap").hidden = true;
  try {
    const result = await api("/api/updates/check", { method: "POST" });
    const total = (result.feed_count || 0) + (result.upstream_count || 0);
    document.getElementById("update-badge").textContent = total ? String(total) : "";
    document.getElementById("updates-summary").textContent = total + " new item(s). Last checked " + formatLocalTime(result.checked_at) + ". " + (result.error || "");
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
    drawer.scrollTop = 0;
  } catch (err) {
    document.getElementById("updates-summary").textContent = err.message || "The catalog check failed.";
    throw err;
  }
}

async function applyCatalogUpdates(items) {
  const pending = items || [];
  const drawer = document.getElementById("updates-drawer");
  drawer.hidden = false;
  if (state.updatesBusy) return;
  if (!pending.length) {
    showUpdatesProgress(0, 1, "No new catalog items to add.");
    document.getElementById("updates-summary").textContent = "No new catalog items to add.";
    return;
  }
  setUpdatesBusy(true);
  showUpdatesProgress(0, pending.length, "Applying catalog update...");
  const added = [];
  const skipped = [];
  const errors = [];
  try {
    for (let index = 0; index < pending.length; index += 1) {
      const item = pending[index];
      showUpdatesProgress(index, pending.length, "Adding " + (item.name || item.src) + " (" + (index + 1) + " of " + pending.length + ")...");
      const result = await api("/api/updates/apply", jsonOptions({ items: [item] }));
      added.push.apply(added, result.added || []);
      skipped.push.apply(skipped, result.skipped || []);
      errors.push.apply(errors, result.errors || []);
      showUpdatesProgress(index + 1, pending.length, "Added " + added.length + " of " + pending.length + ".");
    }
    await refreshItems();
    const leftover = pending.filter((item) => errors.some((row) => row.src === item.src));
    state.pendingUpdates = leftover;
    if (errors.length) {
      const detail = errors.map((row) => (row.name || row.src) + ": " + row.reason).join(" ");
      showUpdatesProgress(pending.length, pending.length, "Catalog update finished with problems.");
      document.getElementById("updates-summary").textContent = "Added " + added.length + " item(s). " + detail;
      flash("Catalog update failed for " + errors.length + " item(s).");
      return;
    }
    const skippedNote = skipped.length ? " Skipped " + skipped.length + "." : "";
    const message = "Catalog update finished. Added " + added.length + " item(s)." + skippedNote;
    showUpdatesProgress(pending.length, pending.length, message);
    document.getElementById("updates-summary").textContent = message;
    document.getElementById("update-badge").textContent = "";
    flash(message);
    window.setTimeout(() => {
      if (!state.updatesBusy) drawer.hidden = true;
    }, 1600);
  } catch (err) {
    const message = err.message || "The catalog update failed.";
    showUpdatesProgress(added.length, pending.length, message);
    document.getElementById("updates-summary").textContent = message;
    flash(message);
  } finally {
    setUpdatesBusy(false);
  }
}

document.getElementById("check-updates").addEventListener("click", () => checkUpdates().catch((err) => flash(err.message)));
document.getElementById("quit-app").addEventListener("click", async () => {
  try {
    await api("/api/app/quit", { method: "POST" });
    flash("Stopping Offline AI Archive.");
  } catch (err) {
    flash(err.message);
  }
});
document.body.addEventListener("click", (event) => {
  const close = event.target.closest("[data-dismiss-banner]");
  if (!close) return;
  const banner = document.getElementById(close.dataset.dismissBanner);
  if (!banner) return;
  state.dismissedBanners[banner.id] = true;
  banner.hidden = true;
});
document.getElementById("open-in-browser").addEventListener("click", async () => {
  try {
    const result = await api("/api/app/open-browser", { method: "POST" });
    flash("Opened " + (result.url || "the app") + " in the browser.");
  } catch (err) {
    flash(err.message);
  }
});

async function pollRefresh() {
  const status = await api("/api/refresh");
  const job = status.refresh || {};
  const auto = status.auto || {};
  const line = [];
  if (job.status === "running") line.push("Checking archived repos: " + (job.checked || 0) + " of " + (job.total || 0) + (job.current ? " (" + job.current + ")" : ""));
  else if (job.message) line.push(job.message);
  if (auto.enabled) line.push("Daily refresh at " + auto.time + (auto.last_success_at ? ", last ran " + auto.last_success_at : "") + ".");
  if (auto.catalog_checked_at) line.push("Catalog metadata last checked " + whenText(auto.catalog_checked_at) + ".");
  else line.push("Catalog metadata has not been checked yet.");
  if (auto.enabled && auto.last_error && auto.retry_at) line.push("The last daily refresh failed: " + auto.last_error + " Next try at " + auto.retry_at + ".");
  document.getElementById("refresh-anyway").hidden = job.status === "running" || !(job.held_for_space || []).length;
  setText("refresh-status", line.join(" "));
  if (job.status === "running") setTimeout(() => pollRefresh().catch(() => {}), 1000);
  return job;
}

async function startRefresh(confirmSpace) {
  setText("refresh-status", "Checking every archived repo for newer files...");
  document.getElementById("refresh-anyway").hidden = true;
  try {
    await api("/api/refresh", jsonOptions({ download: true, confirm_space: confirmSpace }));
    await pollRefresh();
    flash("Update started. Newer files download through the queue, with the usual resume and checks.");
  } catch (err) {
    setText("refresh-status", err.message);
    flash(err.message);
  }
}

document.getElementById("refresh-archive").addEventListener("click", () => startRefresh(false));
document.getElementById("refresh-anyway").addEventListener("click", () => startRefresh(true));
document.getElementById("updates-close").addEventListener("click", () => { document.getElementById("updates-drawer").hidden = true; });
document.getElementById("updates-apply").addEventListener("click", () => applyCatalogUpdates(state.pendingUpdates || []));
document.getElementById("pack-modal-close").addEventListener("click", () => { document.getElementById("pack-modal").hidden = true; });
document.getElementById("verify-token").addEventListener("click", async () => {
  const result = await api("/api/auth/verify", { method: "POST" });
  document.getElementById("verify-status").textContent = result.message;
});
document.querySelector('[data-tab="settings"]').addEventListener("click", () => loadGated().catch(() => {}));

document.getElementById("header-choose-folder").addEventListener("click", () => chooseFolder("").catch((err) => flash(err.message)));
document.getElementById("folder-banner-choose").addEventListener("click", () => chooseFolder("").catch((err) => flash(err.message)));
document.getElementById("folder-banner-default").addEventListener("click", async () => {
  const path = state.snapshot && state.snapshot.base_dir;
  if (!path) return;
  await api("/api/base-dir", jsonOptions({ path }));
  document.getElementById("base-dir").value = path;
  flash("Archive folder saved.");
  await refreshSoon();
});
document.getElementById("browse-folder").addEventListener("click", () => chooseFolder(document.getElementById("base-dir").value).catch((err) => flash(err.message)));
document.getElementById("folder-close").addEventListener("click", () => { document.getElementById("folder-modal").hidden = true; });
document.getElementById("folder-search").addEventListener("input", () => loadFolder(state.folderPath));
document.getElementById("folder-go-path").addEventListener("click", () => openTypedFolderPath().catch((err) => { document.getElementById("folder-message").textContent = err.message; }));
document.getElementById("folder-path").addEventListener("keydown", (event) => {
  if (event.key === "Enter") {
    event.preventDefault();
    openTypedFolderPath().catch((err) => { document.getElementById("folder-message").textContent = err.message; });
  }
});
document.getElementById("folder-mkdir").addEventListener("click", createFolder);
document.getElementById("folder-select").addEventListener("click", selectFolder);
document.getElementById("folder-native").addEventListener("click", () => nativePicker().catch((err) => flash(err.message)));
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

async function chooseFolder(path, target) {
  state.folderTarget = target || "";
  const title = state.folderTarget ? "Choose a folder" : "Choose the archive folder";
  const result = await api("/api/fs/native-picker", jsonOptions({ path: path || "", title }));
  if (result.ok && result.path) {
    await applyChosenFolder(result.path);
    return;
  }
  if (result.cancelled) return;
  await openFolderBrowser(path || "", target);
  document.getElementById("folder-message").textContent = result.message || "Type or paste a folder path, or use the folder browser.";
}

async function openFolderBrowser(path, target) {
  state.folderTarget = target || "";
  document.getElementById("folder-title").textContent = state.folderTarget ? "Choose a folder" : "Choose archive folder";
  document.getElementById("folder-modal").hidden = false;
  document.getElementById("folder-message").textContent = "";
  document.getElementById("folder-path").value = path || "";
  await loadFolder(path || "");
}

async function openTypedFolderPath() {
  const typed = document.getElementById("folder-path").value.trim();
  if (!typed) {
    document.getElementById("folder-message").textContent = "Enter a folder path.";
    return;
  }
  await loadFolder(typed);
}

async function loadFolder(path) {
  state.folderPath = path || "";
  const query = document.getElementById("folder-search").value || "";
  const result = await api("/api/fs/browse?path=" + encodeURIComponent(state.folderPath) + "&q=" + encodeURIComponent(query));
  state.folderPath = result.path || "";
  document.getElementById("folder-path").value = state.folderPath;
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
    const parent = (document.getElementById("folder-path").value || state.folderPath || "").trim();
    const created = await api("/api/fs/mkdir", jsonOptions({ path: parent, name: document.getElementById("folder-new-name").value }));
    document.getElementById("folder-new-name").value = "";
    await loadFolder(created.path);
  } catch (err) {
    document.getElementById("folder-message").textContent = err.message;
  }
}

async function applyChosenFolder(path) {
  const ensured = await api("/api/fs/ensure", jsonOptions({ path }));
  path = ensured.path || path;
  if (state.folderTarget) {
    const input = document.getElementById(state.folderTarget);
    if (input) input.value = path;
    state.folderTarget = "";
    document.getElementById("folder-modal").hidden = true;
    return;
  }
  await api("/api/base-dir", jsonOptions({ path }));
  document.getElementById("base-dir").value = path;
  document.getElementById("folder-modal").hidden = true;
  state.settingsReady = true;
  flash("Archive folder saved.");
  await refreshSoon();
  if (typeof onFolderChosen === "function") onFolderChosen();
}

async function selectFolder() {
  const typed = (document.getElementById("folder-path").value || "").trim();
  const path = typed || state.folderPath;
  if (!path) {
    document.getElementById("folder-message").textContent = "Open a folder first, or paste a path.";
    return;
  }
  await applyChosenFolder(path);
}

async function nativePicker() {
  await chooseFolder(document.getElementById("folder-path").value || document.getElementById("base-dir").value || "", state.folderTarget);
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
      if (proposal) await applyCatalogUpdates([proposal]);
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
    } else if (action === "save-meta") {
      await saveMeta(id, button);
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
    } else if (action === "favorite") {
      const item = state.items.find((row) => row.id === id);
      const on = !(item && item.favorite);
      const result = await api("/api/favorites/" + encodeURIComponent(id), { method: on ? "PUT" : "DELETE" });
      applyFavorites(result.items || []);
      flash(on ? "Added to Favorites." : "Removed from Favorites.");
    } else if (action && action.startsWith("list-")) {
      await listAction(action, button);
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
      if (box) {
        box.hidden = false;
        box.textContent = result.message || "";
      }
      flash(result.message || "");
      const bits = [result.message || "Check finished."];
      if (result.last_checked || result.latest_checked_at) bits.push("Last checked " + formatLocalTime(result.last_checked || result.latest_checked_at) + ".");
      if (result.last_updated || result.latest_updated_at || result.updated_at) bits.push("Last updated " + formatLocalTime(result.last_updated || result.latest_updated_at || result.updated_at) + ".");
      noteItem(id, bits.join(" "), result.ok === false || result.needs_token ? "bad" : "ok");
      await refreshItems();
    } else if (action === "queue-pack") await queueBody({ pack_id: id });
    else if (action === "queue-item") await queueBody({ item_ids: [id] });
    else if (action === "queue-manual") await queueManual(id);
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
    } else if (action === "capture") {
      const field = document.getElementById("capture-path-" + id);
      const path = (field && field.value || "").trim();
      if (!path) {
        flash("Give the full path of the file first.");
        return;
      }
      const result = await api("/api/items/" + id + "/capture", jsonOptions({ path }));
      flash("Copied. sha256 " + result.captured_sha256);
      const manual = await api("/api/manual");
      state.manual = manual.items;
      renderManual();
    } else if (action === "save-guided-url") {
      const field = document.getElementById("guided-url-" + id);
      const url = field ? field.value.trim() : "";
      await api("/api/items/" + encodeURIComponent(id) + "/url-override", jsonOptions({ url }));
      flash("NVIDIA link saved. Use Download into archive to fetch it.");
      const manual = await api("/api/manual");
      state.manual = manual.items;
      renderManual();
    } else if (action === "fetch-installer") {
      await api("/api/items/" + encodeURIComponent(id) + "/fetch-installer", { method: "POST" });
      flash("Downloading the installer into the archive.");
      watchInstallerFetch();
    } else if (action === "relock") {
      await api("/api/items/" + id + "/relock", { method: "POST" });
      flash("Wheels queued again for the target in Settings.");
      await refreshSoon();
    } else if (action === "retry") {
      await api("/api/items/" + id + "/retry", { method: "POST" });
      await refreshSoon();
    } else if (action === "up" || action === "down" || action === "top") {
      await api("/api/queue/reorder", jsonOptions({ id, direction: action }));
      await refreshSoon();
    } else if (action === "dismiss-overlap") {
      await api("/api/overlap/dismiss", jsonOptions({ a: button.dataset.a, b: button.dataset.b }));
      state.overlap = (state.overlap || []).filter((group) => !(group.items[0].id === button.dataset.a && group.items[1].id === button.dataset.b));
      renderCatalog();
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
      flash(result.ok ? "Hugging Face downloader install finished." : "Install did not succeed. Copy the fix command and run it in a terminal (PowerShell on Windows).");
      await refreshSoon();
    } else if (action === "scan-item") {
      const result = await api("/api/items/" + encodeURIComponent(id) + "/scan", { method: "POST" });
      flash(result.summary || ("Scan finished: " + (result.verdict || "done") + "."));
      await refreshItems();
    } else if (action === "item-space") {
      const space = await api("/api/items/" + encodeURIComponent(id) + "/space");
      if (!space.exists) noteItem(id, "No files for this item are in the archive.", "bad");
      else noteItem(id, "This item uses " + formatBytes(space.bytes) + " in " + space.files + " files at " + (space.path || "the archive folder") + (space.measured ? "." : " so far. The count stopped before the end."), "ok");
      await refreshStorageUsage();
    } else if (action === "delete-files") {
      const preview = await api("/api/items/" + encodeURIComponent(id) + "/delete-preview");
      const ok = window.confirm("Delete files for " + (preview.name || "this item") + "?\n" + (preview.path || "") + "\nThis frees " + formatBytes(preview.bytes) + " from " + (preview.files || 0) + " file(s). This cannot be undone.");
      if (!ok) return;
      const result = await api("/api/items/" + encodeURIComponent(id) + "/delete-files", jsonOptions({ confirm: true }));
      noteItem(id, "Deleted " + result.files + " files and freed " + formatBytes(result.freed_bytes) + ".", "ok");
      await refreshItems();
      await refreshStorageUsage();
    } else if (action === "edit-custom") editCustom(id);
    else if (action === "delete-custom") {
      const slot = document.querySelector('[data-confirm-for="' + id + '"]');
      if (slot) slot.hidden = false;
    } else if (action === "delete-custom-confirm") await deleteCustom(id);
  } catch (err) {
    if (id) noteItem(id, err.message, "bad");
    else flash(err.message);
  }
});

async function boot() {
  try {
    if (!(await checkSession())) return;
    state.meta = await api("/api/meta");
    fillSuiteSelects();
    await refreshItems();
    await refreshSoon();
    startShell();
    schedulePoll();
    pollRefresh().catch(() => {});
  } catch (err) {
    flash(err.message);
  }
}

// ---------------------------------------------------------------------------
// Version 9 shell: navigation, sign-in, roles, Home, setup guide, and the new
// views. Every piece of text that comes from the server goes through el() or
// textContent, never innerHTML.
// ---------------------------------------------------------------------------

const ROLE_RANK = { viewer: 0, operator: 1, admin: 2 };
const ROLE_WORD = { viewer: "Viewer", operator: "Operator", admin: "Admin" };
const WIZARD_SKIP_KEY = "archive.wizardSkipped";
const MANIFEST_VERIFIED_KEY = "archive.manifestVerifiedAt";
const ACTIVE_STATUSES = ["queued", "downloading", "verifying", "paused"];
const VIEWER_SAFE_ACTIONS = new Set([
  "prereq-info", "open-login", "prereq-click", "category-pill", "toggle-section", "folder-go",
  "command", "folder", "logs", "copy-fix", "inspect-pack", "review-diff",
  "list-show", "list-export",
]);

state.home = { updateWatch: null, driftWatch: null, pickle: null, bom: null, fromManifest: false, key: "" };
state.wizard = { step: 1, pack: "", packs: [], open: false };
state.plan = { loaded: false, body: null, result: null };
state.jobTimers = {};
state.auditOffset = 0;
state.policy = null;

function byId(id) {
  return document.getElementById(id);
}

function setText(id, text) {
  const node = byId(id);
  if (node) node.textContent = text == null ? "" : String(text);
}

function roleAtLeast(role) {
  const mine = ROLE_RANK[state.me.role] ?? 0;
  const needed = ROLE_RANK[role] ?? 2;
  return mine >= needed;
}

function storageGet(key) {
  try {
    return localStorage.getItem(key);
  } catch (err) {
    return null;
  }
}

function storageSet(key, value) {
  try {
    localStorage.setItem(key, value);
  } catch (err) {
    // Private windows can refuse storage. The app still works without it.
  }
}

function itemName(id) {
  const item = (state.items || []).find((row) => row.id === id);
  return (item && item.name) || id;
}

function whenText(value) {
  if (!value) return "never";
  const date = new Date(typeof value === "number" ? value * 1000 : value);
  if (Number.isNaN(date.getTime())) return String(value);
  return date.toLocaleString();
}

function gbText(gb) {
  const value = Number(gb || 0);
  return (value >= 10 ? value.toFixed(0) : value.toFixed(1)) + " GB";
}

function pill(text, tone) {
  return el("span", { class: "pill " + (tone || ""), text });
}

function notePolicySkips(result) {
  const node = byId("policy-note");
  if (!node) return;
  let skipped = [];
  [result, result && result.result, result && result.queue].forEach((holder) => {
    if (holder && Array.isArray(holder.skipped)) skipped = skipped.concat(holder.skipped);
  });
  const blocked = skipped.filter((row) => row && row.reason === "policy");
  if (!blocked.length) {
    node.hidden = true;
    node.textContent = "";
    return;
  }
  const names = blocked.slice(0, 5).map((row) => {
    const why = [].concat(row.detail || []).filter(Boolean).join("; ");
    return itemName(row.id) + (why ? " (" + why + ")" : "");
  });
  const more = blocked.length > 5 ? ", and " + (blocked.length - 5) + " more" : "";
  node.textContent = blocked.length + " item(s) were not queued because of your download rules: " + names.join(", ") + more + ". You can change the rules under Verify and prove.";
  node.hidden = false;
}

async function queueWithConfirm(path, body, statusId, anywayId, onDone) {
  const status = byId(statusId);
  const anyway = byId(anywayId);
  try {
    const response = await api(path, jsonOptions(body));
    if (anyway) anyway.hidden = true;
    const result = (response && response.result) || response || {};
    notePolicySkips(result);
    const count = (result.queued || []).length;
    const parts = [count ? "Queued " + count + " item(s). Downloads start on their own." : "Nothing new was queued."];
    if (result.warnings && result.warnings.length) parts.push(result.warnings.join(" "));
    if (status) status.textContent = parts.join(" ");
    await refreshSoon();
    if (onDone) onDone(response);
    return response;
  } catch (err) {
    const detail = err.payload && err.payload.detail;
    if (err.status === 409 && detail && detail.preflight) {
      if (status) status.textContent = (detail.message || "There may not be enough free space for this.") + " Use Queue anyway if you are sure.";
      if (anyway) {
        anyway.hidden = false;
        anyway.onclick = () => queueWithConfirm(path, Object.assign({}, body, { confirm_space: true }), statusId, anywayId, onDone);
      }
      return null;
    }
    if (status) status.textContent = err.message;
    return null;
  }
}

// ----- Sign-in and roles ----------------------------------------------------

async function checkSession() {
  let status = { enabled: false };
  try {
    status = await api("/api/team/status");
  } catch (err) {
    status = { enabled: false };
  }
  if (!status.enabled) {
    state.me = { username: "owner", role: "admin", enabled: false };
    return true;
  }
  state.me = { username: "", role: "viewer", enabled: true };
  try {
    const me = await api("/api/team/me");
    state.me = { username: me.username || "", role: me.role || "viewer", enabled: true };
    return true;
  } catch (err) {
    if (err.status === 401) {
      showSignin();
      return false;
    }
    throw err;
  }
}

function showSignin(message) {
  state.signedOut = true;
  byId("app-shell").hidden = true;
  ["wizard", "folder-modal", "pack-modal", "diff-modal", "updates-drawer"].forEach((id) => {
    const node = byId(id);
    if (node) node.hidden = true;
  });
  byId("signin").hidden = false;
  if (message) {
    const error = byId("signin-error");
    error.textContent = message;
    error.hidden = false;
  }
  const user = byId("signin-username");
  if (user && document.activeElement !== byId("signin-password")) user.focus();
}

byId("signin-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const error = byId("signin-error");
  const submit = byId("signin-submit");
  const username = byId("signin-username").value.trim().toLowerCase();
  const password = byId("signin-password").value;
  error.hidden = true;
  if (!username || !password) {
    error.textContent = "Enter your user name and password.";
    error.hidden = false;
    return;
  }
  submit.disabled = true;
  try {
    await api("/api/team/login", jsonOptions({ username, password }));
    location.reload();
  } catch (err) {
    error.textContent = err.status === 401 || err.status === 403 ? "That user name and password did not match." : err.message;
    error.hidden = false;
    byId("signin-password").value = "";
    byId("signin-password").focus();
  } finally {
    submit.disabled = false;
  }
});

function renderUserBadge() {
  const badge = byId("user-badge");
  const out = byId("sign-out");
  const on = !!state.me.enabled;
  badge.hidden = !on;
  out.hidden = !on || !state.me.username || state.me.username === "owner";
  if (on) badge.textContent = (state.me.username || "owner") + " (" + (ROLE_WORD[state.me.role] || state.me.role) + ")";
}

byId("sign-out").addEventListener("click", async () => {
  try {
    await api("/api/team/logout", { method: "POST" });
  } catch (err) {
    // Signing out locally is enough to show the sign-in form again.
  }
  location.reload();
});

function applyRoles() {
  document.querySelectorAll("[data-role-min]").forEach((node) => {
    const allowed = roleAtLeast(node.dataset.roleMin);
    node.disabled = !allowed;
    if (!allowed) node.title = "Your role cannot do this. Ask an admin.";
  });
  const admin = roleAtLeast("admin");
  if (!admin) {
    document.querySelectorAll('section[data-view="settings"] input, section[data-view="settings"] select, section[data-view="settings"] textarea, section[data-view="settings"] button').forEach((node) => {
      node.disabled = true;
    });
  }
  byId("settings-locked").hidden = admin;
  if (!admin) decorateBanner(byId("settings-locked"));
}

// Viewers can look around but every change goes through an operator or admin.
document.body.addEventListener("click", (event) => {
  if (roleAtLeast("operator")) return;
  const button = event.target.closest("[data-action]");
  if (!button || VIEWER_SAFE_ACTIONS.has(button.dataset.action)) return;
  event.preventDefault();
  event.stopImmediatePropagation();
  flash("Your role can look but not change anything. Ask an admin for operator access.");
}, true);

// ----- Navigation -----------------------------------------------------------

function hashView() {
  return (location.hash || "").replace(/^#/, "");
}

function onHashMove() {
  const name = hashView() || "home";
  if (name !== state.view) showTab(name, true);
}
window.addEventListener("popstate", onHashMove);
window.addEventListener("hashchange", onHashMove);

document.querySelectorAll("[data-goto]").forEach((button) => {
  button.addEventListener("click", () => showTab(button.dataset.goto));
});

function onViewShown(name) {
  if (!state.meta) return;
  const loaders = {
    home: loadHomeAlerts,
    plan: loadPlanView,
    search: loadSearchStatus,
    integrity: loadProofView,
    backup: loadBackupView,
    run: loadRuntimes,
    settings: loadSettingsExtras,
  };
  const loader = loaders[name];
  if (loader) loader().catch((err) => flash(err.message));
}

function startShell() {
  applyRoles();
  renderUserBadge();
  const initial = hashView();
  showTab(VIEWS.includes(initial) ? initial : "home", true);
  maybeShowWizard();
  setInterval(() => {
    if (state.view === "home" && !state.signedOut) loadHomeAlerts().catch(() => {});
  }, 60000);
}

document.getElementById("connection-reload").addEventListener("click", () => location.reload());

document.addEventListener("keydown", (event) => {
  if (event.key !== "Escape") return;
  const folder = byId("folder-modal");
  if (!folder.hidden) {
    folder.hidden = true;
    state.folderTarget = "";
    return;
  }
  if (!byId("wizard").hidden) {
    closeWizard(true);
    return;
  }
  ["pack-modal", "diff-modal", "updates-drawer", "login-popover"].forEach((id) => {
    const node = byId(id);
    if (node && !node.hidden) node.hidden = true;
  });
});

function trapFocus(container, event) {
  if (event.key !== "Tab") return;
  const nodes = [...container.querySelectorAll("button, input, select, textarea, a[href]")].filter((node) => !node.disabled && node.offsetParent !== null);
  if (!nodes.length) return;
  const first = nodes[0];
  const last = nodes[nodes.length - 1];
  if (event.shiftKey && document.activeElement === first) {
    event.preventDefault();
    last.focus();
  } else if (!event.shiftKey && document.activeElement === last) {
    event.preventDefault();
    first.focus();
  }
}

// ----- Home -----------------------------------------------------------------

function homeChecklist() {
  const snap = state.snapshot;
  const totals = snap.totals || {};
  const queue = snap.queue || [];
  const chosen = snap.base_dir_chosen !== false;
  const active = queue.some((row) => ACTIVE_STATUSES.includes(row.status));
  const verifiedAt = storageGet(MANIFEST_VERIFIED_KEY);
  const bom = state.home.bom || {};
  return [
    { id: "check-folder", done: chosen, text: chosen ? "Archive folder chosen" : "Choose where the archive lives", action: chosen ? null : "folder", label: "Choose folder" },
    { id: "check-queued", done: queue.length > 0 || (totals.done || 0) > 0, text: "Plan a drive or queue a pack", action: "plan", label: "Plan a drive" },
    { id: "check-done", done: (totals.done || 0) > 0 && !active, text: active ? "Downloads are running" : "Let the downloads finish", action: "queue", label: "Open the queue" },
    {
      id: "check-manifest",
      done: !!state.home.fromManifest && !!verifiedAt,
      text: state.home.fromManifest ? (verifiedAt ? "Manifest exported and verified" : "Manifest exported. Verify it offline next") : "Export and verify the archive manifest",
      action: "integrity",
      label: "Verify and prove",
    },
    { id: "check-bom", done: !!bom.exists, text: "Export the AI bill of materials", action: "integrity", label: "Export AI-BOM" },
  ];
}

function homeAlerts() {
  const snap = state.snapshot || {};
  const out = [];
  const failed = (snap.queue || []).filter((row) => row.status === "failed").length;
  if (failed) out.push({ tone: "bad", text: failed + " download(s) failed. Retry them from the queue.", goto: "queue", label: "Open the queue" });
  if (snap.disk && snap.disk.hold) out.push({ tone: "bad", text: snap.disk.message || "Downloads are paused because the drive is nearly full.", goto: "settings", label: "Settings" });
  const locked = snap.archive_lock && snap.archive_lock.held_by_other;
  if (locked) out.push({ tone: "bad", text: snap.archive_lock.message, goto: "queue", label: "Open the queue" });
  else if (snap.state_warning) out.push({ tone: "bad", text: snap.state_warning, goto: "queue", label: "Open the queue" });
  const updates = state.home.updateWatch;
  if (updates && (updates.found || (updates.last_alert || []).length)) {
    const count = updates.found || (updates.last_alert || []).length;
    out.push({ tone: "warn", text: count + " new model(s) or update(s) were found.", action: "updates", label: "Review updates" });
  }
  if (updates && updates.error) out.push({ tone: "warn", text: "The last new model check did not finish: " + updates.error, goto: "integrity", label: "Verify and prove" });
  const drift = state.home.driftWatch;
  if (drift && (drift.changed || []).length) out.push({ tone: "warn", text: drift.changed.length + " archived item(s) changed upstream.", goto: "integrity", label: "See changes" });
  const pickle = state.home.pickle;
  const counts = (pickle && pickle.counts) || {};
  if (counts.dangerous) out.push({ tone: "bad", text: counts.dangerous + " item(s) have pickle files with risky code.", goto: "integrity", label: "See scan" });
  if (counts.suspicious) out.push({ tone: "warn", text: counts.suspicious + " item(s) have pickle files with odd imports.", goto: "integrity", label: "See scan" });
  return out;
}

function renderHome() {
  const snap = state.snapshot;
  if (!snap || !byId("home-checklist")) return;
  const totals = snap.totals || {};
  const queue = snap.queue || [];
  const statuses = {};
  Object.values(snap.item_status || {}).forEach((row) => {
    const status = (row && row.status) || "not_started";
    statuses[status] = (statuses[status] || 0) + 1;
  });
  const downloading = queue.filter((row) => row.status === "downloading");
  const checklist = homeChecklist();
  const alerts = homeAlerts();
  const key = JSON.stringify([checklist, alerts, totals, statuses, downloading.map((row) => [row.id, row.bytes_done, row.speed_bps]), snap.disk && snap.disk.free_bytes, snap.disk && snap.disk.archive_space, state.me.role]);
  if (key === state.home.key) return;
  state.home.key = key;

  const list = byId("home-checklist");
  list.textContent = "";
  checklist.forEach((step) => {
    const row = el("li", { class: step.done ? "done" : "todo", "data-testid": step.id, "data-done": step.done ? "true" : "false" });
    row.append(pill(step.done ? "Done" : "To do", step.done ? "ok" : ""));
    row.append(el("span", { class: "grow", text: step.text }));
    if (!step.done && step.action) {
      const button = el("button", { type: "button", "data-home-step": step.action, text: step.label });
      if (step.action === "folder" && !roleAtLeast("admin")) button.disabled = true;
      row.append(button);
    }
    list.append(row);
  });

  const storage = byId("home-storage");
  storage.textContent = "";
  const selected = Number(totals.bytes_selected || 0);
  const done = Number(totals.bytes_downloaded || 0);
  const meter = el("progress", { max: String(Math.max(selected, 1)), value: String(Math.min(done, Math.max(selected, 1))), "aria-label": "Downloaded so far" });
  storage.append(meter);
  const free = snap.disk && snap.disk.free_bytes;
  storage.append(el("p", { class: "meta", text: formatBytes(done) + " downloaded of " + formatBytes(selected) + " picked." }));
  const space = snap.disk && snap.disk.archive_space;
  let used = "Archive space used is not measured yet.";
  if (space && (space.measured || space.scanning || space.partial || space.bytes)) {
    used = "Archive space used: " + formatBytes(space.bytes || 0);
    if (space.scanning) used += " (still scanning)";
    else if (space.partial || space.measured === false) used += " (partial)";
    used += ".";
  }
  const freeText = free == null ? "Free on drive is not known yet." : "Free on drive: " + formatBytes(free) + ".";
  storage.append(el("p", { class: "meta", "data-testid": "home-archive-space", text: used + " " + freeText }));

  const counts = byId("home-counts");
  counts.textContent = "";
  [["completed", "ok"], ["downloading", ""], ["queued", ""], ["paused", "warn"], ["failed", "bad"]].forEach(([status, tone]) => {
    counts.append(pill((LABELS[status] || status) + ": " + (statuses[status] || 0), tone));
  });

  const active = byId("home-active");
  active.textContent = "";
  if (!downloading.length) {
    active.append(el("p", { class: "help", text: queue.length ? "Nothing is downloading this second. " + queue.length + " item(s) are in the queue." : "Nothing is downloading right now." }));
  }
  downloading.slice(0, 5).forEach((row) => {
    const box = el("div", { class: "active-row", "data-testid": "home-active-" + row.id });
    box.append(el("strong", { text: row.name || row.id }));
    box.append(el("progress", { max: String(Math.max(row.bytes_total || 0, 1)), value: String(row.bytes_done || 0), "aria-label": "Progress for " + (row.name || row.id) }));
    box.append(el("span", { class: "meta", text: formatBytes(row.bytes_done) + " of " + formatBytes(row.bytes_total) + ", " + formatRate(row.speed_bps) + ", " + formatEta(row.eta_seconds) + " left" }));
    active.append(box);
  });

  const alertList = byId("home-alerts");
  alertList.textContent = "";
  if (!alerts.length) alertList.append(el("li", { class: "quiet", text: "Nothing needs you right now." }));
  alerts.forEach((alert) => {
    const row = el("li", { class: "alert " + alert.tone });
    row.append(el("span", { class: "grow", text: alert.text }));
    row.append(el("button", { type: "button", "data-home-goto": alert.goto || "", "data-home-alert": alert.action || "", text: alert.label }));
    alertList.append(row);
  });
}

async function loadHomeAlerts() {
  const calls = [
    api("/api/update-watch"),
    api("/api/drift-watch"),
    api("/api/pickle-scan"),
    api("/api/bom"),
    api("/api/drives/redistribution"),
  ];
  const [updates, drift, pickle, bom, redistribution] = await Promise.allSettled(calls);
  state.home.updateWatch = updates.status === "fulfilled" ? updates.value : null;
  state.home.driftWatch = drift.status === "fulfilled" ? drift.value : null;
  state.home.pickle = pickle.status === "fulfilled" ? pickle.value : null;
  state.home.bom = bom.status === "fulfilled" ? bom.value : null;
  state.home.fromManifest = redistribution.status === "fulfilled" && !!redistribution.value.from_manifest;
  state.home.key = "";
  renderHome();
}

byId("home-checklist").addEventListener("click", (event) => {
  const button = event.target.closest("[data-home-step]");
  if (!button) return;
  const step = button.dataset.homeStep;
  if (step === "folder") chooseFolder("").catch((err) => flash(err.message));
  else showTab(step);
});

byId("home-alerts").addEventListener("click", (event) => {
  const button = event.target.closest("button");
  if (!button) return;
  if (button.dataset.homeAlert === "updates") checkUpdates().catch((err) => flash(err.message));
  else if (button.dataset.homeGoto) showTab(button.dataset.homeGoto);
});

byId("home-alerts-refresh").addEventListener("click", () => loadHomeAlerts().catch((err) => flash(err.message)));

// ----- Setup guide ----------------------------------------------------------

function wizardWanted() {
  const snap = state.snapshot;
  if (!snap || !roleAtLeast("admin")) return false;
  if (storageGet(WIZARD_SKIP_KEY) === "1") return false;
  return snap.base_dir_chosen === false && !(snap.queue || []).length;
}

function maybeShowWizard() {
  if (wizardWanted()) openWizard(1).catch((err) => flash(err.message));
}

async function openWizard(step) {
  const modal = byId("wizard");
  state.wizard.open = true;
  state.wizard.returnFocus = document.activeElement;
  modal.hidden = false;
  showWizardStep(step || 1);
  byId("wizard-skip").focus();
  if (!state.wizard.packs.length) {
    try {
      const result = await api("/api/starter-packs");
      state.wizard.packs = result.packs || [];
    } catch (err) {
      setText("wizard-status", err.message);
    }
  }
  renderWizardPacks();
}

function closeWizard(skip) {
  const modal = byId("wizard");
  if (modal.hidden) return;
  modal.hidden = true;
  state.wizard.open = false;
  if (skip) storageSet(WIZARD_SKIP_KEY, "1");
  const back = state.wizard.returnFocus;
  if (back && typeof back.focus === "function" && document.body.contains(back)) back.focus();
}

function renderWizardPacks() {
  const box = byId("wizard-packs");
  box.textContent = "";
  if (!state.wizard.packs.length) {
    box.append(el("p", { class: "help", text: "No starter sets are available. Plan a drive instead." }));
    return;
  }
  state.wizard.packs.forEach((pack) => {
    const label = el("label", { class: "choice" + (state.wizard.pack === pack.id ? " on" : "") });
    const input = el("input", { type: "radio", name: "wizard-pack", value: pack.id, "data-testid": "wizard-pack-" + pack.id });
    if (state.wizard.pack === pack.id) input.checked = true;
    label.append(input);
    const text = el("span", { class: "choice-text" });
    text.append(el("strong", { text: pack.title }));
    text.append(el("span", { class: "meta", text: (pack.blurb || "") + " About " + gbText(pack.download_gb ?? pack.total_gb) + " to download, " + (pack.item_count || 0) + " item(s)." }));
    label.append(text);
    box.append(label);
  });
}

function showWizardStep(step) {
  state.wizard.step = step;
  const snap = state.snapshot || {};
  const chosen = snap.base_dir_chosen !== false;
  [1, 2, 3].forEach((n) => {
    document.querySelector('#wizard [data-step="' + n + '"]').hidden = n !== step;
    const dot = document.querySelector('#wizard [data-step-dot="' + n + '"]');
    dot.classList.toggle("on", n === step);
    dot.classList.toggle("done", n < step);
    if (n === step) dot.setAttribute("aria-current", "step");
    else dot.removeAttribute("aria-current");
  });
  byId("wizard-back").hidden = step === 1;
  byId("wizard-next").hidden = step === 3;
  byId("wizard-next").disabled = (step === 1 && !chosen) || (step === 2 && !state.wizard.pack);
  setText("wizard-folder", chosen ? "Archive folder: " + snap.base_dir : "Suggested folder: " + (snap.base_dir || "none yet"));
  byId("wizard-use-default").hidden = chosen;
  if (step === 3) {
    const pack = state.wizard.packs.find((row) => row.id === state.wizard.pack);
    setText("wizard-summary", pack
      ? "Ready to download " + pack.title + ": " + (pack.item_count || 0) + " item(s), about " + gbText(pack.download_gb ?? pack.total_gb) + ", into " + snap.base_dir + ". You can pause or cancel any item from the queue."
      : "Pick a starter set first.");
    byId("wizard-queue").disabled = !pack;
    if (pack) loadSetupCheck("starter_id=" + encodeURIComponent(pack.id), "wizard-check").catch(() => {});
  }
}

// What would stop these items before they start: missing tools, gated terms, a FAT32 drive.
async function loadSetupCheck(query, boxId) {
  const box = byId(boxId);
  box.hidden = true;
  box.textContent = "";
  const result = await api("/api/setup/check?" + query);
  const lines = (result.problems || []).map((text) => ({ text, bad: true })).concat((result.notes || []).map((text) => ({ text, bad: false })));
  if (!lines.length) return result;
  box.append(el("p", { class: "setup-check-title", text: result.ok ? "Before you start" : "Fix these first, or some items will fail" }));
  const list = el("ul", { class: "setup-check-list" });
  lines.forEach((line) => list.append(el("li", { class: line.bad ? "bad" : "", text: line.text })));
  (result.missing_tools || []).forEach((row) => {
    if (row.fix) list.append(el("li", { class: "meta", text: row.label + ": " + row.fix }));
  });
  box.append(list);
  if ((result.gated || []).length) {
    const terms = el("details", { class: "setup-check-gated" });
    terms.append(el("summary", { text: "Gated items to accept on Hugging Face (" + result.gated.length + ")" }));
    const links = el("ul");
    result.gated.forEach((row) => {
      const li = el("li");
      if (row.page_url) li.append(el("a", { href: row.page_url, target: "_blank", rel: "noopener noreferrer", text: row.name || row.id }));
      else li.append(document.createTextNode(row.name || row.id));
      links.append(li);
    });
    terms.append(links);
    box.append(terms);
  }
  box.hidden = false;
  return result;
}

function onFolderChosen() {
  if (!state.wizard.open) return;
  showWizardStep(state.wizard.step === 1 ? 2 : state.wizard.step);
}

byId("wizard").addEventListener("keydown", (event) => trapFocus(byId("wizard"), event));
byId("wizard-skip").addEventListener("click", () => closeWizard(true));
byId("wizard-back").addEventListener("click", () => showWizardStep(Math.max(1, state.wizard.step - 1)));
byId("wizard-next").addEventListener("click", () => showWizardStep(Math.min(3, state.wizard.step + 1)));
byId("wizard-choose-folder").addEventListener("click", () => chooseFolder("").catch((err) => setText("wizard-status", err.message)));
byId("wizard-use-default").addEventListener("click", async () => {
  const path = state.snapshot && state.snapshot.base_dir;
  if (!path) return;
  try {
    await api("/api/base-dir", jsonOptions({ path }));
    byId("base-dir").value = path;
    await refreshSoon();
    onFolderChosen();
  } catch (err) {
    setText("wizard-folder", err.message);
  }
});
byId("wizard-packs").addEventListener("change", (event) => {
  if (event.target.name !== "wizard-pack") return;
  state.wizard.pack = event.target.value;
  document.querySelectorAll("#wizard-packs .choice").forEach((node) => node.classList.toggle("on", node.contains(event.target)));
  byId("wizard-next").disabled = false;
});
byId("wizard-plan-link").addEventListener("click", () => {
  closeWizard(false);
  showTab("plan");
});
async function wizardQueue(confirmSpace) {
  const id = state.wizard.pack;
  if (!id) return;
  byId("wizard-queue").disabled = true;
  setText("wizard-status", "Queueing...");
  await queueWithConfirm("/api/starter-packs/" + encodeURIComponent(id) + "/queue", { confirm_space: !!confirmSpace }, "wizard-status", "wizard-queue-anyway", () => {
    flash(byId("wizard-status").textContent);
    closeWizard(false);
    showTab("home");
  });
  byId("wizard-queue").disabled = false;
}
byId("wizard-queue").addEventListener("click", () => wizardQueue(false));
byId("open-wizard").addEventListener("click", () => openWizard(1).catch((err) => flash(err.message)));


// ----- Find a file by SHA256 --------------------------------------------------

async function lookupSha() {
  const box = byId("sha-lookup-result");
  box.textContent = "";
  const digest = byId("sha-lookup").value.trim();
  if (!digest) {
    box.append(el("p", { class: "meta", text: "Paste a SHA256 first." }));
    return;
  }
  try {
    const result = await api("/api/lookup/sha256/" + encodeURIComponent(digest));
    box.append(el("p", { class: "meta", text: result.message }));
    const list = el("ul", { class: "setup-check-list" });
    (result.matches || []).forEach((row) => {
      list.append(el("li", { text: (row.name || row.item_id || "Not in the catalog") + ": " + (row.path || "") + " (" + row.source + ")" }));
    });
    if ((result.matches || []).length) box.append(list);
  } catch (err) {
    box.append(el("p", { class: "meta", text: err.message }));
  }
}
byId("sha-lookup-run").addEventListener("click", () => lookupSha());
byId("sha-lookup").addEventListener("keydown", (event) => {
  if (event.key === "Enter") lookupSha();
});

// ----- Plan a drive ---------------------------------------------------------

async function loadPlanView() {
  if (state.plan.loaded) return;
  state.plan.loaded = true;
  renderGoalChips();
  const recipes = await api("/api/drive-recipes");
  state.plan.recipes = recipes.recipes || [];
  renderRecipes();
  const result = await api("/api/starter-packs");
  state.wizard.packs = result.packs || [];
  renderStarters();
}

function renderRecipes() {
  const box = byId("recipe-list");
  if (!box) return;
  box.textContent = "";
  (state.plan.recipes || []).forEach((recipe) => {
    const card = el("article", { class: "pack-card", "data-testid": "recipe-" + recipe.id });
    card.append(el("h4", { text: recipe.title }));
    card.append(el("p", { class: "help", text: recipe.blurb || "" }));
    card.append(el("p", { class: "meta", text: recipe.summary || ("About " + gbText(recipe.total_gb) + ", " + (recipe.model_count || 0) + " models.") }));
    card.append(el("p", { class: "meta", text: "Hardware fit: " + (recipe.hardware_fit || "unknown") + ". Drive size " + gbText(recipe.drive_gb) + "." }));
    const actions = el("div", { class: "actions" });
    actions.append(el("button", { type: "button", class: "primary", "data-recipe-plan": recipe.id, "data-testid": "recipe-plan-" + recipe.id, text: "Use this recipe" }));
    card.append(actions);
    box.append(card);
  });
}

function renderGoalChips() {
  const box = byId("plan-goals");
  box.textContent = "";
  const seen = new Set();
  const goals = [];
  ((state.meta && state.meta.categories) || []).forEach((row) => goals.push({ id: row.id, label: row.pill || row.label }));
  ((state.meta && state.meta.sections) || []).forEach((row) => goals.push({ id: row.id, label: row.label }));
  ((state.meta && state.meta.suites) || []).forEach((row) => goals.push({ id: "suite:" + row.n, label: "Suite " + row.n + ": " + (row.short || row.title) }));
  goals.forEach((goal) => {
    if (seen.has(goal.id)) return;
    seen.add(goal.id);
    const label = el("label", { class: "chip-toggle" });
    label.append(el("input", { type: "checkbox", value: goal.id, "data-testid": "plan-goal-" + goal.id.replace(":", "-") }));
    label.append(document.createTextNode(" " + goal.label));
    box.append(label);
  });
}

function renderStarters() {
  const box = byId("starter-list");
  box.textContent = "";
  state.wizard.packs.forEach((pack) => {
    const card = el("article", { class: "pack-card", "data-testid": "starter-" + pack.id });
    card.append(el("h4", { text: pack.title }));
    card.append(el("p", { class: "help", text: pack.blurb || "" }));
    card.append(el("p", { class: "meta", text: "About " + gbText(pack.download_gb ?? pack.total_gb) + " to download, " + (pack.item_count || 0) + " item(s). Made for a " + gbText(pack.drive_gb) + " drive." }));
    if (pack.summary) card.append(el("p", { class: "meta", text: pack.summary }));
    const actions = el("div", { class: "actions" });
    const queue = el("button", { type: "button", class: "primary", "data-starter-queue": pack.id, "data-testid": "starter-queue-" + pack.id, text: "Queue this set" });
    if (!roleAtLeast("operator")) queue.disabled = true;
    actions.append(queue);
    actions.append(el("button", { type: "button", "data-starter-use": pack.id, "data-testid": "starter-use-" + pack.id, text: "Adjust it first" }));
    card.append(actions);
    box.append(card);
  });
}

byId("recipe-list").addEventListener("click", async (event) => {
  const button = event.target.closest("[data-recipe-plan]");
  if (!button) return;
  const recipe = (state.plan.recipes || []).find((row) => row.id === button.dataset.recipePlan);
  if (!recipe) return;
  byId("plan-drive-gb").value = recipe.drive_gb || 500;
  byId("plan-vram").value = recipe.vram_gb ?? "";
  byId("plan-ram").value = recipe.ram_gb ?? "";
  byId("plan-one-variant").checked = recipe.one_variant !== false;
  byId("plan-uncensored").checked = !(recipe.exclude_tags || []).includes("uncensored");
  ["core", "crown", "opt"].forEach((tier) => {
    byId("plan-tier-" + tier).checked = (recipe.tiers || ["core"]).includes(tier);
  });
  const goals = new Set(recipe.goals || []);
  byId("plan-goals").querySelectorAll("input").forEach((input) => {
    input.checked = goals.has(input.value);
  });
  setText("recipe-status", "Planning this recipe...");
  try {
    await runPlan();
    const result = state.plan.result || {};
    setText("recipe-status", (recipe.title || "Recipe") + ": " + (result.item_count || (result.items || []).length) + " items, " + (recipe.model_count || 0) + " models, " + gbText(result.total_gb) + ", hardware fit " + (recipe.hardware_fit || "unknown") + ".");
  } catch (err) {
    setText("recipe-status", err.message);
  }
});

byId("starter-list").addEventListener("click", (event) => {
  const queue = event.target.closest("[data-starter-queue]");
  if (queue) {
    const id = queue.dataset.starterQueue;
    setText("starter-status", "Queueing...");
    queueWithConfirm("/api/starter-packs/" + encodeURIComponent(id) + "/queue", { confirm_space: false }, "starter-status", "starter-queue-anyway");
    return;
  }
  const use = event.target.closest("[data-starter-use]");
  if (!use) return;
  const pack = state.wizard.packs.find((row) => row.id === use.dataset.starterUse);
  if (!pack) return;
  byId("plan-drive-gb").value = pack.drive_gb || 500;
  byId("plan-vram").value = pack.vram_gb ?? "";
  byId("plan-ram").value = pack.ram_gb ?? "";
  byId("plan-one-variant").checked = pack.one_variant !== false;
  byId("plan-uncensored").checked = !(pack.exclude_tags || []).includes("uncensored");
  ["core", "crown", "opt"].forEach((tier) => {
    byId("plan-tier-" + tier).checked = (pack.tiers || ["core"]).includes(tier);
  });
  const goals = new Set(pack.goals || []);
  byId("plan-goals").querySelectorAll("input").forEach((input) => {
    input.checked = goals.has(input.value);
  });
  runPlan();
});

function planBody() {
  const number = (id) => {
    const raw = byId(id).value.trim();
    return raw === "" ? null : Number(raw);
  };
  const goals = [...byId("plan-goals").querySelectorAll("input:checked")].map((input) => input.value);
  const wantsUncensored = byId("plan-uncensored").checked || goals.includes("suite:11");
  return {
    drive_gb: number("plan-drive-gb"),
    vram_gb: number("plan-vram"),
    ram_gb: number("plan-ram"),
    reserve_pct: number("plan-reserve") ?? 5,
    goals,
    exclude_tags: wantsUncensored ? [] : ["uncensored"],
    tiers: ["core", "crown", "opt"].filter((tier) => byId("plan-tier-" + tier).checked),
    one_variant: byId("plan-one-variant").checked,
    use_free_space: byId("plan-use-free").checked,
  };
}

async function runPlan() {
  const body = planBody();
  const box = byId("plan-result");
  if (!body.drive_gb || body.drive_gb <= 0) {
    box.hidden = false;
    setText("plan-summary", "Enter the drive size in GB.");
    byId("plan-rows").textContent = "";
    return;
  }
  setText("plan-summary", "Planning...");
  box.hidden = false;
  const result = await api("/api/planner", jsonOptions(body));
  state.plan.body = body;
  state.plan.result = result;
  setText("plan-summary", result.summary || ("The plan uses " + gbText(result.total_gb) + "."));
  setText("plan-queue-status", "");
  byId("plan-queue-anyway").hidden = true;
  const rows = byId("plan-rows");
  rows.textContent = "";
  (result.items || []).forEach((item) => {
    const tr = el("tr", { "data-testid": "plan-row-" + item.id });
    const name = el("td", {});
    name.append(el("span", { text: item.name || item.id }));
    if (item.archived) name.append(pill("Already in your archive", "ok"));
    if (item.forced) name.append(pill("You asked for this", ""));
    tr.append(name);
    tr.append(el("td", { text: gbText(item.archived ? item.gb : (item.download_gb ?? item.gb)) }));
    tr.append(el("td", { text: item.fit || "unknown", "data-testid": "plan-fit-" + item.id, title: item.fit_reason || "" }));
    tr.append(el("td", { text: item.reason || "" }));
    rows.append(tr);
  });
  if (!(result.items || []).length) {
    rows.append(el("tr", {}, [el("td", { colspan: "4", text: "Nothing fits these choices. Try a bigger drive or more tiers." })]));
  }
  const skipped = byId("plan-skipped");
  skipped.textContent = "";
  (result.skipped || []).slice(0, 200).forEach((item) => {
    skipped.append(el("li", { text: (item.name || item.id) + " (" + gbText(item.gb) + "): " + (item.reason || "left out") }));
  });
  setText("plan-skipped-title", "Left out (" + (result.skipped || []).length + ")");
  const toDownload = (result.items || []).filter((item) => !item.archived).length;
  byId("plan-queue").disabled = !toDownload || !roleAtLeast("operator");
}

byId("plan-detect-hardware").addEventListener("click", async () => {
  try {
    const info = await api("/api/hardware");
    if (info.ram_gb) byId("plan-ram").value = info.ram_gb;
    if (info.vram_gb) byId("plan-vram").value = info.vram_gb;
    if (info.disk_gb) byId("plan-drive-gb").value = Math.round(info.disk_gb);
    const bits = [];
    if (info.ram_gb) bits.push(info.ram_gb + " GB RAM");
    if (info.vram_gb) bits.push(info.vram_gb + " GB GPU memory");
    else bits.push("GPU memory was not detected. Enter it if you know it.");
    if (info.free_gb) bits.push(info.free_gb + " GB free on the archive drive");
    setText("plan-hardware-status", bits.join(". ") + ".");
  } catch (err) {
    setText("plan-hardware-status", err.message);
  }
});
byId("plan-run").addEventListener("click", () => runPlan().catch((err) => setText("plan-summary", err.message)));
byId("plan-queue").addEventListener("click", () => {
  if (!state.plan.body) return;
  setText("plan-queue-status", "Queueing...");
  queueWithConfirm("/api/planner/queue", Object.assign({}, state.plan.body, { confirm_space: false }), "plan-queue-status", "plan-queue-anyway");
});

// ----- Search model cards ---------------------------------------------------

function describeSearchStatus(status) {
  if (!status || !status.built) return "The index is not built yet. Use Rebuild index to read the model cards in your archive.";
  return "Index built " + whenText(status.built_at) + " from " + (status.card_files || 0) + " model card file(s) and " + (status.catalog_rows || 0) + " catalog entries.";
}

async function loadSearchStatus() {
  setText("search-status", describeSearchStatus(await api("/api/search/status")));
}

function snippetNode(text) {
  const node = el("p", { class: "snippet" });
  String(text || "").split(/\[([^\]]+)\]/).forEach((part, index) => {
    if (!part) return;
    node.append(index % 2 ? el("mark", { text: part }) : document.createTextNode(part));
  });
  return node;
}

byId("search-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const query = byId("search-query").value.trim();
  const box = byId("search-results");
  box.textContent = "";
  if (!query) {
    box.append(el("p", { class: "help", text: "Type what you are looking for first." }));
    return;
  }
  try {
    const result = await api("/api/search?limit=20&q=" + encodeURIComponent(query));
    const seen = {};
    (result.results || []).forEach((row) => {
      seen[row.item_id] = (seen[row.item_id] || 0) + 1;
      const suffix = seen[row.item_id] > 1 ? "-" + seen[row.item_id] : "";
      const card = el("article", { class: "result", "data-testid": "search-result-" + row.item_id + suffix });
      const head = el("div", { class: "row" });
      head.append(el("strong", { text: row.name || row.item_id }));
      if (row.source) head.append(pill(row.source === "card" ? "Model card" : row.source, ""));
      card.append(head);
      if (row.path) card.append(el("p", { class: "meta", text: row.path }));
      card.append(snippetNode(row.snippet));
      box.append(card);
    });
    if (!(result.results || []).length) box.append(el("p", { class: "help", text: result.message || "No matches. Try other words, or rebuild the index after new downloads." }));
  } catch (err) {
    box.append(el("p", { class: "warn", text: err.message }));
  }
});

byId("search-rebuild").addEventListener("click", async () => {
  setText("search-status", "Rebuilding the index...");
  try {
    await api("/api/search/rebuild", { method: "POST" });
    await loadSearchStatus();
  } catch (err) {
    setText("search-status", err.message);
  }
});

// ----- Verify and prove -----------------------------------------------------

function describeBom(bom) {
  if (!bom || !bom.exists) return "Not exported yet.";
  return "Last export " + whenText(bom.created_at) + " with " + (bom.component_count || 0) + " component(s)." + (bom.signed ? " Signed." : " Not signed.");
}

function describeAttest(info) {
  if (!info || !info.exists) return "No attestations written yet.";
  return info.count + " statement(s) written " + whenText(info.created_at) + (info.key_id ? ", key " + info.key_id : "") + ".";
}

function describeUpdateWatch(status) {
  if (!status) return "";
  const parts = [status.enabled ? "On, every " + (status.interval_hours || 24) + " hour(s)." : "Off. Turn it on in Settings, under Checks."];
  parts.push("Last check: " + whenText(status.last_run_at) + ".");
  if (status.catalog_checked_at) parts.push("Catalog metadata last checked: " + whenText(status.catalog_checked_at) + ".");
  if (status.enabled && status.next_run_at) parts.push("Next check: " + whenText(status.next_run_at) + ".");
  if (status.found) parts.push("Found " + status.found + " new model(s) or update(s).");
  if (status.error) parts.push("Problem: " + status.error);
  return parts.join(" ");
}

function renderPickleSummary(result) {
  const box = byId("pickle-summary");
  box.textContent = "";
  const counts = result.counts || {};
  const total = Object.values(counts).reduce((sum, n) => sum + n, 0);
  if (!total) {
    box.append(el("p", { class: "meta", text: "No items with pickle files are in the catalog or your archive." }));
    return;
  }
  const line = el("div", { class: "status-counts" });
  [["clean", "Clean", "ok"], ["suspicious", "Odd imports", "warn"], ["dangerous", "Risky code", "bad"], ["error", "Unreadable", "warn"], ["not_scanned", "Not scanned", ""]].forEach(([key, word, tone]) => {
    if (counts[key]) line.append(pill(word + ": " + counts[key], tone));
  });
  box.append(line);
  const worrying = (result.items || []).filter((row) => row.verdict === "dangerous" || row.verdict === "suspicious");
  if (worrying.length) {
    const list = el("ul", { class: "plain-list" });
    worrying.slice(0, 20).forEach((row) => list.append(el("li", { text: row.name + ": " + (row.detail || row.verdict) })));
    box.append(list);
  }
}

function fillPolicy(payload) {
  state.policy = payload.policy || {};
  const kinds = state.policy.block_license_kinds || [];
  byId("policy-block-pickle").checked = !!state.policy.block_pickle;
  byId("policy-block-unsafe-pickle").checked = !!state.policy.block_unsafe_pickle;
  byId("policy-block-gated").checked = !!state.policy.block_gated;
  byId("policy-block-restricted").checked = kinds.includes("restricted");
  byId("policy-block-custom").checked = kinds.includes("custom");
  byId("policy-max-gb").value = state.policy.max_item_gb == null ? "" : state.policy.max_item_gb;
  byId("policy-allow-ids").value = (state.policy.allow_ids || []).join(", ");
  byId("policy-note-text").value = state.policy.note || "";
  setText("policy-summary", payload.active ? payload.summary : "No rules are on. Anything can be queued.");
}

async function loadProofView() {
  const [bom, attest, pickle, updates, policy] = await Promise.allSettled([
    api("/api/bom"),
    api("/api/attestations"),
    api("/api/pickle-scan"),
    api("/api/update-watch"),
    api("/api/policy"),
  ]);
  if (bom.status === "fulfilled") setText("bom-status", describeBom(bom.value));
  if (attest.status === "fulfilled") setText("attest-status", describeAttest(attest.value));
  if (pickle.status === "fulfilled") renderPickleSummary(pickle.value);
  if (updates.status === "fulfilled") setText("update-watch-status", describeUpdateWatch(updates.value));
  if (policy.status === "fulfilled") fillPolicy(policy.value);
}

byId("bom-export").addEventListener("click", async () => {
  setText("bom-status", "Writing the bill of materials...");
  try {
    const result = await api("/api/bom/export", jsonOptions({ compute_missing: true }));
    const signature = result.signature || {};
    setText("bom-status", "Wrote " + result.path + " with " + (result.component_count || 0) + " component(s) and " + (result.file_count || 0) + " file(s)." + (signature.status === "signed" ? " Signed with key " + signature.key_id + "." : ""));
    state.home.bom = { exists: true };
  } catch (err) {
    setText("bom-status", err.message);
  }
});
byId("bom-verify").addEventListener("click", async () => {
  try {
    const result = await api("/api/bom/verify", { method: "POST" });
    const word = result.status === "valid" ? "Valid. " : result.status === "valid_untrusted" ? "Valid, with the key stored in the archive. " : "Not valid. ";
    setText("bom-status", word + (result.message || "") + (result.key_id ? " Key " + result.key_id + "." : ""));
  } catch (err) {
    setText("bom-status", err.message);
  }
});
byId("attest-export").addEventListener("click", async () => {
  setText("attest-status", "Writing attestations...");
  try {
    const result = await api("/api/attestations/export", { method: "POST" });
    setText("attest-status", "Wrote " + (result.written || 0) + " statement(s) to " + result.folder + ". Skipped " + (result.skipped || 0) + " item(s) with no files yet." + (result.key_id ? " Key " + result.key_id + "." : ""));
  } catch (err) {
    setText("attest-status", err.message);
  }
});
byId("attest-verify").addEventListener("click", async () => {
  setText("attest-status", "Checking attestations...");
  try {
    const result = await api("/api/attestations/verify", jsonOptions({ check_files: byId("attest-check-files").checked }));
    setText("attest-status", (result.ok ? "All good. " : "Problem found. ") + (result.message || ""));
  } catch (err) {
    setText("attest-status", err.message);
  }
});
byId("pickle-refresh").addEventListener("click", async () => {
  try {
    renderPickleSummary(await api("/api/pickle-scan"));
  } catch (err) {
    setText("pickle-summary", err.message);
  }
});
byId("update-watch-run").addEventListener("click", async () => {
  setText("update-watch-status", "Checking for new models...");
  try {
    setText("update-watch-status", describeUpdateWatch(await api("/api/update-watch/run", { method: "POST" })));
  } catch (err) {
    setText("update-watch-status", err.message);
  }
});
byId("policy-save").addEventListener("click", async () => {
  const keep = ((state.policy && state.policy.block_license_kinds) || []).filter((kind) => kind !== "restricted" && kind !== "custom");
  if (byId("policy-block-restricted").checked) keep.push("restricted");
  if (byId("policy-block-custom").checked) keep.push("custom");
  const maxRaw = byId("policy-max-gb").value.trim();
  if (maxRaw !== "" && !(Number(maxRaw) > 0)) {
    setText("policy-status", "The size limit must be a number above 0, or blank for no limit.");
    return;
  }
  const policy = {
    block_license_kinds: keep,
    block_pickle: byId("policy-block-pickle").checked,
    block_unsafe_pickle: byId("policy-block-unsafe-pickle").checked,
    block_gated: byId("policy-block-gated").checked,
    max_item_gb: maxRaw === "" ? null : Number(maxRaw),
    allow_ids: byId("policy-allow-ids").value.split(",").map((part) => part.trim()).filter(Boolean),
    note: byId("policy-note-text").value.trim(),
  };
  try {
    fillPolicy(await api("/api/policy", { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ policy }) }));
    setText("policy-status", "Rules saved.");
  } catch (err) {
    setText("policy-status", err.message);
  }
});

// Offline verify does not leave a record on the server yet, so the browser remembers the last pass.
byId("offline-verify").addEventListener("click", () => {
  setTimeout(() => {
    const text = byId("manifest-result").textContent || "";
    if (/passed/i.test(text)) storageSet(MANIFEST_VERIFIED_KEY, new Date().toISOString());
  }, 3000);
});

// ----- Backup and move ------------------------------------------------------

const JOB_WORDS = {
  idle: "Nothing is running.",
  running: "Working.",
  done: "Finished.",
  done_with_errors: "Finished with problems.",
  cancelled: "Stopped.",
  failed: "Failed.",
  drill_failed: "The drill found problems. The mirror could not rebuild everything.",
  verify_failed: "The check found problems.",
};

function jobLines(job) {
  if (!job) return [];
  const lines = [JOB_WORDS[job.status] || job.status];
  if (job.message) lines.push(job.message);
  if (job.files_total) lines.push((job.files_done || 0) + " of " + job.files_total + " file(s), " + formatBytes(job.bytes_done || 0) + " of " + formatBytes(job.bytes_total || 0) + ".");
  if (job.current && job.status === "running") lines.push("Now: " + job.current);
  (job.errors || []).slice(0, 8).forEach((row) => lines.push((row.path || "") + ": " + (row.message || "")));
  return lines;
}

function pollJob(name, path, render) {
  clearTimeout(state.jobTimers[name]);
  api(path).then((job) => {
    render(job);
    if (job && job.status === "running" && state.view === "backup") {
      state.jobTimers[name] = setTimeout(() => pollJob(name, path, render), 1500);
    }
  }).catch((err) => flash(err.message));
}

function renderRestore(job) {
  const lines = jobLines(job);
  const report = job && job.report;
  if (report && typeof report === "object") {
    if (report.message) lines.push(report.message);
    ["missing", "damaged", "restored", "ok"].forEach((key) => {
      if (Array.isArray(report[key])) lines.push(key + ": " + report[key].length);
      else if (typeof report[key] === "number") lines.push(key + ": " + report[key]);
    });
  }
  setText("restore-status", lines.join("\n"));
}

function renderTransfer(job) {
  const lines = jobLines(job);
  const result = (job && (job.result || job.report)) || null;
  if (result && typeof result === "object") {
    if (result.message) lines.push(result.message);
    if (result.chunks != null) lines.push("Chunks: " + (Array.isArray(result.chunks) ? result.chunks.length : result.chunks));
    if (result.key_id) lines.push("Signed with key " + result.key_id + ".");
  }
  setText("transfer-status", lines.join("\n"));
}

function renderDedupe(job) {
  const lines = jobLines(job);
  const box = byId("dedupe-groups");
  const result = job && job.result;
  box.textContent = "";
  const groups = (result && result.groups) || [];
  const scanned = job && job.mode === "scan" && (job.status === "done" || job.status === "done_with_errors");
  if (result && result.files_scanned != null) {
    lines.push("Looked at " + result.files_scanned + " file(s) and found " + (result.group_count || groups.length) + " group(s) of copies. Linking them would save " + formatBytes(result.bytes_saved_possible || 0) + ".");
  }
  if (job && job.mode === "apply" && result) lines.push(result.message || "Linked the chosen copies.");
  setText("dedupe-status", lines.join(" "));
  byId("dedupe-apply-selected").hidden = !(scanned && groups.length);
  byId("dedupe-apply-all").hidden = !(scanned && groups.length);
  if (!scanned) return;
  groups.slice(0, 100).forEach((group) => {
    const short = String(group.sha256 || "").slice(0, 8);
    const label = el("label", { class: "check group", "data-testid": "dedupe-group-" + short });
    label.append(el("input", { type: "checkbox", value: group.sha256 }));
    label.append(document.createTextNode(" " + group.copies + " copies of " + formatBytes(group.size) + ", saves " + formatBytes(group.bytes_saved) + ": " + (group.paths || []).slice(0, 3).join(", ")));
    box.append(label);
  });
}

function renderDrive(job) {
  const lines = jobLines(job);
  if (job && job.status !== "idle") {
    if (job.target) lines.push("Target: " + job.target);
    lines.push("Copied " + (job.copied || 0) + ", already there " + (job.skipped || 0) + ", problems " + (job.failed || 0) + ".");
    if ((job.excluded || []).length) lines.push("Left out " + job.excluded.length + " item(s) whose licenses do not allow sharing.");
  }
  setText("drive-status", lines.join("\n"));
}

async function loadDriveReport() {
  const result = await api("/api/drives/redistribution");
  const rows = byId("drive-rows");
  rows.textContent = "";
  (result.items || []).slice(0, 300).forEach((row) => {
    const tr = el("tr", { "data-testid": "drive-row-" + row.id });
    tr.append(el("td", { text: row.name }));
    tr.append(el("td", { text: row.license || "Unknown" }));
    const cell = el("td", {});
    cell.append(pill(row.allowed ? "Yes" : "No", row.allowed ? "ok" : "warn"));
    if (row.reason) cell.append(el("span", { class: "meta", text: " " + row.reason }));
    tr.append(cell);
    rows.append(tr);
  });
  if (!(result.items || []).length) rows.append(el("tr", {}, [el("td", { colspan: "3", text: "Nothing in the archive yet." })]));
  setText("drive-report-summary", result.allowed + " item(s) can be shared and " + result.blocked + " cannot. " + (result.from_manifest ? "Read from the exported manifest." : "Export the manifest first for exact file lists."));
  setText("drive-note", result.note || "");
}

async function loadBackupView() {
  pollMirror();
  pollJob("restore", "/api/restore", renderRestore);
  pollJob("dedupe", "/api/dedupe", renderDedupe);
  pollJob("transfer", "/api/transfer", renderTransfer);
  pollJob("drive", "/api/drives/build", renderDrive);
}

async function startJob(name, path, body, statusPath, render, statusId) {
  try {
    const job = await api(path, body === undefined ? { method: "POST" } : jsonOptions(body));
    render(job);
    setTimeout(() => pollJob(name, statusPath, render), 600);
  } catch (err) {
    setText(statusId, err.message);
  }
}

function needValue(id, statusId, message) {
  const value = byId(id).value.trim();
  if (!value) setText(statusId, message);
  return value;
}

byId("mirror-browse").addEventListener("click", () => chooseFolder(byId("mirror-target").value, "mirror-target").catch((err) => flash(err.message)));
byId("restore-drill").addEventListener("click", () => {
  const dir = needValue("restore-mirror", "restore-status", "Enter the mirror folder first.");
  if (dir) startJob("restore", "/api/restore/drill", { mirror_dir: dir }, "/api/restore", renderRestore, "restore-status");
});
byId("restore-run").addEventListener("click", () => {
  const dir = needValue("restore-mirror", "restore-status", "Enter the mirror folder first.");
  if (dir) startJob("restore", "/api/restore/run", { mirror_dir: dir }, "/api/restore", renderRestore, "restore-status");
});
byId("restore-cancel").addEventListener("click", () => startJob("restore", "/api/restore/cancel", undefined, "/api/restore", renderRestore, "restore-status"));
byId("dedupe-scan").addEventListener("click", () => {
  const minMb = Number(byId("dedupe-min-mb").value || 0);
  setText("dedupe-status", "Looking for identical files...");
  startJob("dedupe", "/api/dedupe/scan", { min_mb: Math.max(0, minMb) }, "/api/dedupe", renderDedupe, "dedupe-status");
});
byId("dedupe-apply-selected").addEventListener("click", () => {
  const chosen = [...byId("dedupe-groups").querySelectorAll("input:checked")].map((input) => input.value);
  if (!chosen.length) {
    setText("dedupe-status", "Tick the groups to link first.");
    return;
  }
  startJob("dedupe", "/api/dedupe/apply", { sha256: chosen }, "/api/dedupe", renderDedupe, "dedupe-status");
});
byId("dedupe-apply-all").addEventListener("click", () => startJob("dedupe", "/api/dedupe/apply", {}, "/api/dedupe", renderDedupe, "dedupe-status"));
byId("dedupe-cancel").addEventListener("click", () => startJob("dedupe", "/api/dedupe/cancel", undefined, "/api/dedupe", renderDedupe, "dedupe-status"));
byId("transfer-pack").addEventListener("click", () => {
  const out = needValue("transfer-out", "transfer-status", "Enter the folder to write chunks to first.");
  const chunk = Number(byId("transfer-chunk-gb").value || 4);
  if (out) startJob("transfer", "/api/transfer/pack", { out_dir: out, chunk_gb: chunk > 0 ? chunk : 4 }, "/api/transfer", renderTransfer, "transfer-status");
});
byId("transfer-verify").addEventListener("click", () => {
  const dir = needValue("transfer-in", "transfer-status", "Enter the pack folder to check first.");
  if (dir) startJob("transfer", "/api/transfer/verify", { in_dir: dir }, "/api/transfer", renderTransfer, "transfer-status");
});
byId("transfer-cancel").addEventListener("click", () => startJob("transfer", "/api/transfer/cancel", undefined, "/api/transfer", renderTransfer, "transfer-status"));
byId("drive-report-load").addEventListener("click", () => loadDriveReport().catch((err) => setText("drive-report-summary", err.message)));
byId("drive-browse").addEventListener("click", () => chooseFolder(byId("drive-target").value, "drive-target").catch((err) => flash(err.message)));
byId("drive-allow-restricted").addEventListener("change", (event) => {
  byId("drive-restricted-warning").hidden = !event.target.checked;
  if (event.target.checked) decorateBanner(byId("drive-restricted-warning"));
});
byId("drive-build").addEventListener("click", () => {
  const target = needValue("drive-target", "drive-status", "Choose the target folder first.");
  if (target) startJob("drive", "/api/drives/build", { target, allow_restricted: byId("drive-allow-restricted").checked }, "/api/drives/build", renderDrive, "drive-status");
});
byId("drive-cancel").addEventListener("click", () => startJob("drive", "/api/drives/build/cancel", undefined, "/api/drives/build", renderDrive, "drive-status"));

// ----- Run models -----------------------------------------------------------

const RUN_TARGETS = [
  ["ollama", "Ollama"],
  ["lmstudio", "LM Studio"],
  ["llamacpp", "llama.cpp"],
];

function codeBlock(text, testid) {
  const wrap = el("div", { class: "code-wrap" });
  wrap.append(el("pre", { class: "code", "data-testid": testid, text }));
  const copy = el("button", { type: "button", class: "copy", text: "Copy" });
  copy.addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(text);
      copy.textContent = "Copied";
    } catch (err) {
      copy.textContent = "Select and copy";
    }
  });
  wrap.append(copy);
  return wrap;
}

async function loadServerStatus() {
  const info = await api("/api/runtimes/server");
  const text = info.status === "running"
    ? ("Running " + (info.file || "model") + " at " + (info.url || "") + ".")
    : (info.message || "No model is running.");
  setText("run-server-status", text);
}

async function loadRuntimes() {
  await loadServerStatus().catch(() => {});
  const result = await api("/api/runtimes");
  const found = result.runtimes || {};
  const bar = byId("run-runtimes");
  bar.textContent = "";
  [["ollama", "Ollama"], ["lms", "LM Studio"], ["llama_server", "llama.cpp server"]].forEach(([key, word]) => {
    bar.append(pill(word + (found[key] ? ": found" : ": not found"), found[key] ? "ok" : ""));
  });
  if (found.lmstudio_dir) bar.append(pill("LM Studio folder " + (found.lmstudio_dir_exists ? "found" : "missing"), found.lmstudio_dir_exists ? "ok" : "warn"));
  const list = byId("run-list");
  list.textContent = "";
  const items = result.items || [];
  if (!items.length) {
    list.append(el("p", { class: "help", "data-testid": "run-empty", text: "No downloaded GGUF or safetensors models yet. Finished downloads show up here." }));
    return;
  }
  const canRun = roleAtLeast("admin");
  items.forEach((item) => {
    const card = el("article", { class: "card run-item", "data-testid": "run-item-" + item.id });
    card.append(el("h3", { text: item.name || item.id }));
    (item.gguf || []).forEach((file, index) => {
      const row = el("div", { class: "run-file" });
      row.append(el("p", { class: "meta", text: file.file + " (" + formatBytes(file.bytes) + (file.shards > 1 ? ", " + file.shards + " parts" : "") + ")" }));
      const actions = el("div", { class: "actions" });
      RUN_TARGETS.forEach(([target, word]) => {
        const button = el("button", { type: "button", "data-run-target": target, "data-run-item": item.id, "data-run-file": file.file, "data-testid": "run-" + target + "-" + item.id + "-" + index, text: "Send to " + word });
        if (!canRun) button.disabled = true;
        actions.append(button);
      });
      const runNow = el("button", { type: "button", "data-run-server": "1", "data-run-item": item.id, "data-run-file": file.file, "data-testid": "run-server-" + item.id + "-" + index, text: "Run archived model" });
      if (!roleAtLeast("operator")) runNow.disabled = true;
      actions.append(runNow);
      row.append(actions);
      card.append(row);
    });
    (item.commands || []).forEach((command) => {
      card.append(el("p", { class: "meta", text: "Folder " + command.dir + " can be served with " + command.runtime + ":" }));
      card.append(codeBlock(command.command, "run-vllm-" + item.id));
    });
    card.append(el("div", { class: "run-output", "data-testid": "run-output-" + item.id }));
    list.append(card);
  });
}

byId("run-server-stop").addEventListener("click", async () => {
  try {
    const result = await api("/api/runtimes/server/stop", { method: "POST" });
    setText("run-server-status", result.message || "Stopped.");
  } catch (err) {
    setText("run-server-status", err.message);
  }
});
byId("run-list").addEventListener("click", async (event) => {
  const runButton = event.target.closest("[data-run-server]");
  if (runButton) {
    runButton.disabled = true;
    setText("run-server-status", "Starting llama-server...");
    try {
      const result = await api("/api/runtimes/server/start", jsonOptions({ item_id: runButton.dataset.runItem, file: runButton.dataset.runFile, target: "llamacpp" }));
      setText("run-server-status", result.message || "Running.");
    } catch (err) {
      setText("run-server-status", err.message);
    } finally {
      runButton.disabled = false;
    }
    return;
  }
  const button = event.target.closest("[data-run-target]");
  if (!button) return;
  const itemId = button.dataset.runItem;
  const out = document.querySelector('[data-testid="run-output-' + CSS.escape(itemId) + '"]');
  out.textContent = "";
  button.disabled = true;
  try {
    const result = await api("/api/runtimes/handoff", jsonOptions({ item_id: itemId, file: button.dataset.runFile, target: button.dataset.runTarget }));
    out.append(el("p", { "data-testid": "run-result-" + itemId, text: result.message || "Done." }));
    if (result.command) out.append(codeBlock(result.command, "run-command-" + itemId));
  } catch (err) {
    out.append(el("p", { class: "warn", "data-testid": "run-result-" + itemId, text: err.message }));
  } finally {
    button.disabled = false;
  }
});
byId("run-refresh").addEventListener("click", () => loadRuntimes().catch((err) => flash(err.message)));

// ----- Settings: feed, edition, team, audit ---------------------------------

function describeFeed(feed) {
  if (!feed.configured) return "No feed is set. The app uses the catalog that shipped with it" + (feed.current_version ? " (version " + feed.current_version + ")." : ".");
  const parts = ["Feed set." + (feed.token_set ? " An access token is saved." : "")];
  if (feed.current_version) parts.push("Catalog in use: version " + feed.current_version + ".");
  if (feed.pending_version) parts.push("Version " + feed.pending_version + " is ready to use.");
  if (feed.checked_at) parts.push("Last check " + whenText(feed.checked_at) + ".");
  if (feed.message) parts.push(feed.message);
  return parts.join(" ");
}

async function loadFeed() {
  const feed = await api("/api/catalog-feed");
  setText("feed-status", describeFeed(feed));
  byId("catalog-feed-token").placeholder = feed.token_set ? "A token is saved. Type a new one to replace it." : "Access token, if the feed needs one";
}

function describeEdition(info) {
  const label = info.edition_label || "Free";
  const parts = [label + " edition."];
  if (!info.policy_enforced) parts.push("License policy is off, so every feature stays available.");
  else parts.push("License policy is on.");
  if (info.installed && info.valid) parts.push("Licensed to " + (info.licensee || "your organization") + (info.seats ? " for " + info.seats + " seat(s)" : "") + (info.expires ? ", until " + whenText(info.expires) : "") + ".");
  if (info.problem) parts.push(info.problem);
  return parts.join(" ");
}

function showAppUpdate(info) {
  const parts = ["Running version " + info.current + "."];
  if (info.message) parts.push(info.message);
  if (info.checked_at) parts.push("Last checked " + new Date(info.checked_at * 1000).toLocaleString() + ".");
  setText("app-update-status", parts.join(" "));
  const repo = byId("app-update-repo");
  if (repo && document.activeElement !== repo) repo.value = info.repo || "";
  const link = byId("app-update-link");
  const url = String(info.page_url || "");
  link.hidden = !(info.newer && url.startsWith("https://github.com/"));
  link.href = link.hidden ? "#" : url;
  const download = byId("app-update-download");
  if (download) download.hidden = !info.newer;
}

async function loadAppUpdate() {
  showAppUpdate(await api("/api/app/update"));
}

byId("app-update-check").addEventListener("click", async () => {
  setText("app-update-status", "Checking GitHub for a newer version...");
  try {
    if (roleAtLeast("admin")) await api("/api/settings", jsonOptions({ app_update_repo: byId("app-update-repo").value.trim() }));
    showAppUpdate(await api("/api/app/update/check", { method: "POST" }));
  } catch (err) {
    setText("app-update-status", err.message);
  }
});
byId("app-update-download").addEventListener("click", async () => {
  setText("app-update-status", "Downloading the release and checking SHA-256...");
  try {
    showAppUpdate(await api("/api/app/update/download", { method: "POST" }));
  } catch (err) {
    setText("app-update-status", err.message);
  }
});

async function loadEdition() {
  const info = await api("/api/edition");
  setText("edition-status", describeEdition(info));
  const policy = document.getElementById("license-policy-enforced");
  if (policy && document.activeElement !== policy) policy.checked = !!info.policy_enforced;
}

async function loadTeam() {
  const info = await api("/api/team");
  const admin = roleAtLeast("admin");
  byId("team-enable-box").hidden = info.enabled;
  byId("team-admin-box").hidden = !info.enabled || !admin;
  setText("team-status", info.enabled
    ? "Team mode is on. You are " + (info.me.username || "signed in") + " (" + (ROLE_WORD[info.me.role] || info.me.role) + ")."
    : "Team mode is off. Anyone who can open this page on this computer has full access.");
  if (info.session_hours) byId("team-session-hours").value = info.session_hours;
  const rows = byId("team-user-rows");
  rows.textContent = "";
  (info.users || []).forEach((user) => {
    const tr = el("tr", { "data-testid": "team-user-" + user.username });
    tr.append(el("td", { text: user.username }));
    const roleCell = el("td", {});
    const select = el("select", { "data-team-role": user.username, "aria-label": "Role for " + user.username });
    ["viewer", "operator", "admin"].forEach((role) => {
      const option = el("option", { value: role, text: ROLE_WORD[role] });
      if (role === user.role) option.selected = true;
      select.append(option);
    });
    roleCell.append(select);
    tr.append(roleCell);
    tr.append(el("td", {}, [pill(user.disabled ? "Turned off" : "Active", user.disabled ? "warn" : "ok")]));
    const actions = el("td", { class: "actions" });
    actions.append(el("button", { type: "button", "data-team-toggle": user.username, "data-disabled": user.disabled ? "false" : "true", text: user.disabled ? "Turn on" : "Turn off" }));
    actions.append(el("button", { type: "button", "data-team-remove": user.username, text: "Remove" }));
    tr.append(actions);
    rows.append(tr);
  });
  if (!admin) applyRoles();
}

const AUDIT_PAGE = 20;

async function loadAudit(offset) {
  state.auditOffset = Math.max(0, offset || 0);
  const query = "?limit=" + AUDIT_PAGE + "&offset=" + state.auditOffset
    + "&actor=" + encodeURIComponent(byId("audit-actor").value.trim())
    + "&action=" + encodeURIComponent(byId("audit-action").value.trim());
  const result = await api("/api/audit" + query);
  const rows = byId("audit-rows");
  rows.textContent = "";
  (result.entries || []).forEach((row) => {
    const tr = el("tr", {});
    tr.append(el("td", { text: whenText(row.time) }));
    tr.append(el("td", { text: (row.actor || "unknown") + (row.role ? " (" + row.role + ")" : "") }));
    tr.append(el("td", { text: (row.action || "") + (row.target ? ": " + row.target : "") }));
    tr.append(el("td", { text: String(row.status || "") }));
    rows.append(tr);
  });
  if (!(result.entries || []).length) rows.append(el("tr", {}, [el("td", { colspan: "4", text: "No entries match." })]));
  const total = result.total || 0;
  const first = total ? state.auditOffset + 1 : 0;
  const last = Math.min(total, state.auditOffset + AUDIT_PAGE);
  setText("audit-status", "Showing " + first + " to " + last + " of " + total + ".");
  byId("audit-prev").disabled = state.auditOffset === 0;
  byId("audit-next").disabled = last >= total;
}

async function loadSettingsExtras() {
  const tasks = [loadFeed(), loadEdition(), loadTeam(), loadAppUpdate()];
  if (roleAtLeast("admin")) tasks.push(loadAudit(state.auditOffset));
  const results = await Promise.allSettled(tasks);
  const failed = results.find((row) => row.status === "rejected");
  if (failed) throw failed.reason;
}

function feedAction(path, restartNote) {
  return async () => {
    setText("feed-status", "Working...");
    try {
      const result = await api(path, { method: "POST" });
      await loadFeed();
      const extra = [result && result.message, restartNote].filter(Boolean).join(" ");
      if (extra) byId("feed-status").textContent += " " + extra;
      if (restartNote) await refreshItems();
    } catch (err) {
      setText("feed-status", err.message);
    }
  };
}

byId("feed-check").addEventListener("click", feedAction("/api/catalog-feed/check", ""));
byId("feed-apply").addEventListener("click", feedAction("/api/catalog-feed/apply", "Restart the app if a page still shows the old catalog."));
byId("feed-revert").addEventListener("click", feedAction("/api/catalog-feed/revert", "Restart the app if a page still shows the old catalog."));
byId("feed-token-save").addEventListener("click", async () => {
  const input = byId("catalog-feed-token");
  try {
    await api("/api/catalog-feed/token", jsonOptions({ token: input.value }));
    input.value = "";
    await loadFeed();
  } catch (err) {
    setText("feed-status", err.message);
  }
});
byId("license-install").addEventListener("click", async () => {
  const text = byId("license-text").value.trim();
  if (!text) {
    setText("edition-status", "Paste the license file text first.");
    return;
  }
  try {
    setText("edition-status", describeEdition(await api("/api/edition/license", jsonOptions({ text }))));
    byId("license-text").value = "";
  } catch (err) {
    setText("edition-status", err.message);
  }
});
byId("license-policy-enforced").addEventListener("change", async () => {
  try {
    await api("/api/settings", jsonOptions({ license_policy_enforced: byId("license-policy-enforced").checked }));
    await loadEdition();
  } catch (err) {
    setText("edition-status", err.message);
  }
});
byId("license-remove").addEventListener("click", async () => {
  try {
    setText("edition-status", describeEdition(await api("/api/edition/license", { method: "DELETE" })));
  } catch (err) {
    setText("edition-status", err.message);
  }
});

const USERNAME_RE = /^[a-z0-9][a-z0-9._-]{1,31}$/;

function checkCredentials(username, password, statusId) {
  if (!USERNAME_RE.test(username)) {
    setText(statusId, "User names use 2 to 32 lower-case letters, digits, dots, dashes or underscores, and start with a letter or digit.");
    return false;
  }
  if ((password || "").length < 10) {
    setText(statusId, "Passwords need 10 or more characters.");
    return false;
  }
  return true;
}

byId("team-enable").addEventListener("click", async () => {
  const username = byId("team-enable-user").value.trim().toLowerCase();
  const password = byId("team-enable-password").value;
  if (!checkCredentials(username, password, "team-status")) return;
  try {
    await api("/api/team/enable", jsonOptions({ username, password }));
    byId("team-enable-password").value = "";
    await checkSession();
    renderUserBadge();
    await loadTeam();
    flash("Team mode is on. People on other computers now need to sign in.");
  } catch (err) {
    setText("team-status", err.message);
  }
});
byId("team-disable").addEventListener("click", async () => {
  try {
    await api("/api/team/disable", { method: "POST" });
    await checkSession();
    renderUserBadge();
    await loadTeam();
    flash("Team mode is off.");
  } catch (err) {
    setText("team-status", err.message);
  }
});
byId("team-add").addEventListener("click", async () => {
  const username = byId("team-add-user").value.trim().toLowerCase();
  const password = byId("team-add-password").value;
  if (!checkCredentials(username, password, "team-status")) return;
  try {
    await api("/api/team/users", jsonOptions({ username, password, role: byId("team-add-role").value }));
    byId("team-add-user").value = "";
    byId("team-add-password").value = "";
    await loadTeam();
  } catch (err) {
    setText("team-status", err.message);
  }
});
byId("team-user-rows").addEventListener("change", async (event) => {
  const name = event.target.dataset.teamRole;
  if (!name) return;
  try {
    await api("/api/team/users/" + encodeURIComponent(name), { method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ role: event.target.value }) });
    await loadTeam();
  } catch (err) {
    setText("team-status", err.message);
    await loadTeam();
  }
});
byId("team-user-rows").addEventListener("click", async (event) => {
  const toggle = event.target.closest("[data-team-toggle]");
  const remove = event.target.closest("[data-team-remove]");
  try {
    if (toggle) {
      await api("/api/team/users/" + encodeURIComponent(toggle.dataset.teamToggle), { method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ disabled: toggle.dataset.disabled === "true" }) });
    } else if (remove) {
      if (remove.dataset.confirm !== "yes") {
        remove.dataset.confirm = "yes";
        remove.textContent = "Confirm remove";
        return;
      }
      await api("/api/team/users/" + encodeURIComponent(remove.dataset.teamRemove), { method: "DELETE" });
    } else {
      return;
    }
    await loadTeam();
  } catch (err) {
    setText("team-status", err.message);
  }
});
byId("audit-load").addEventListener("click", () => loadAudit(0).catch((err) => setText("audit-status", err.message)));
byId("audit-prev").addEventListener("click", () => loadAudit(state.auditOffset - AUDIT_PAGE).catch((err) => setText("audit-status", err.message)));
byId("audit-next").addEventListener("click", () => loadAudit(state.auditOffset + AUDIT_PAGE).catch((err) => setText("audit-status", err.message)));
byId("audit-verify").addEventListener("click", async () => {
  try {
    const result = await api("/api/audit/verify");
    setText("audit-status", (result.ok ? "The audit chain is intact. " : "The audit chain is broken. ") + (result.message || "") + " " + (result.lines || 0) + " line(s) checked.");
  } catch (err) {
    setText("audit-status", err.message);
  }
});

// Start last, so every handler above is in place before the first request returns.
boot();


// Favorites and named lists.

function applyFavorites(ids) {
  const set = new Set(ids);
  state.favorites = ids.slice();
  state.items.forEach((item) => { item.favorite = set.has(item.id); });
  renderLists();
  renderCatalog();
}

function applyMembership() {
  const byItem = new Map();
  state.lists.forEach((entry) => (entry.items || []).forEach((itemId) => {
    if (!byItem.has(itemId)) byItem.set(itemId, []);
    byItem.get(itemId).push(entry.id);
  }));
  state.items.forEach((item) => { item.lists = byItem.get(item.id) || []; });
}

async function refreshLists(render) {
  try {
    const listed = await api("/api/lists");
    state.lists = listed.lists || [];
    if (listed.warning && listed.warning !== state.listsWarning) flash(listed.warning);
    state.listsWarning = listed.warning || "";
    state.favorites = (await api("/api/favorites")).items || [];
  } catch (err) {
    state.lists = [];
    state.favorites = [];
  }
  applyMembership();
  const set = new Set(state.favorites);
  state.items.forEach((item) => { item.favorite = set.has(item.id); });
  renderLists();
  if (render !== false) renderCatalog();
}

function fillCollectionFilter() {
  const select = document.getElementById("collection-filter");
  if (!select) return;
  const current = select.value || "all";
  select.textContent = "";
  select.append(el("option", { value: "all", text: "All models" }));
  select.append(el("option", { value: "favorites", text: "Favorites (" + state.favorites.length + ")" }));
  const cyber = state.items.filter((item) => (item.tags || []).includes("cyber-security")).length;
  select.append(el("option", { value: "tag:cyber-security", text: "Cyber security models (" + cyber + ")" }));
  state.lists.forEach((entry) => select.append(el("option", { value: entry.id, text: entry.name + " (" + entry.count + ")" })));
  select.value = Array.from(select.options).some((option) => option.value === current) ? current : "all";
}

function addToListSelect(item) {
  const select = el("select", { "data-change": "add-to-list", "data-id": item.id, "data-testid": "add-to-list-" + item.id, "aria-label": "Add " + item.name + " to a list", "data-role-min": "operator" });
  select.append(el("option", { value: "", text: "Add to list" }));
  state.lists.forEach((entry) => {
    const inList = (item.lists || []).includes(entry.id);
    select.append(el("option", { value: entry.id, text: (inList ? "Remove from " : "Add to ") + entry.name }));
  });
  return select;
}

function renderLists() {
  fillCollectionFilter();
  const box = document.getElementById("list-rows");
  const summary = document.getElementById("lists-summary");
  if (summary) summary.textContent = state.favorites.length + " favorites, " + state.lists.length + " lists";
  if (!box) return;
  box.textContent = "";
  if (!state.lists.length) {
    box.append(el("p", { class: "help", text: "No lists yet. Name one above, or import a list file." }));
    return;
  }
  state.lists.forEach((entry) => {
    const row = el("div", { class: "list-row", "data-testid": "list-" + entry.id });
    const name = el("input", { type: "text", maxlength: "80", value: entry.name, id: "list-name-" + entry.id, "data-testid": "list-name-" + entry.id, "aria-label": "Name of the list " + entry.name });
    row.append(name);
    let detail = rowsText(entry.count) + ", " + entry.gb + " GB, " + entry.done + " downloaded";
    if (entry.missing) detail += ", " + entry.missing + " no longer in the catalog";
    row.append(el("span", { class: "meta", text: detail }));
    const actions = el("div", { class: "actions" });
    const button = (action, text, role) => el("button", { type: "button", "data-action": action, "data-id": entry.id, "data-testid": action + "-" + entry.id, "data-role-min": role || "operator", text });
    actions.append(button("list-show", "Show", "viewer"));
    actions.append(button("list-rename", "Save name"));
    actions.append(button("list-queue", "Queue"));
    actions.append(button("list-plan", "Plan"));
    actions.append(button("list-export", "Export", "viewer"));
    actions.append(button("list-delete", "Delete"));
    row.append(actions);
    box.append(row);
  });
}

function rowsText(count) {
  return count + (count === 1 ? " row" : " rows");
}

function listStatus(text) {
  const node = document.getElementById("list-status");
  if (node) node.textContent = text;
}

async function listAction(action, button) {
  const id = button.dataset.id;
  const entry = state.lists.find((row) => row.id === id);
  if (!entry) return;
  const path = "/api/lists/" + encodeURIComponent(id);
  if (action === "list-show") {
    document.getElementById("collection-filter").value = id;
    renderCatalog();
    listStatus("Showing the rows in " + entry.name + ".");
  } else if (action === "list-rename") {
    const name = document.getElementById("list-name-" + id).value;
    await api(path, { method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ name }) });
    await refreshLists();
    listStatus("Renamed to " + name.trim() + ".");
  } else if (action === "list-queue") {
    const known = new Set(state.items.map((item) => item.id));
    const ids = (entry.items || []).filter((itemId) => known.has(itemId));
    if (!ids.length) {
      listStatus("That list has no catalog rows to queue.");
      return;
    }
    await queueBody({ item_ids: ids });
  } else if (action === "list-plan") {
    const gb = Number(document.getElementById("list-plan-gb").value);
    if (!Number.isFinite(gb) || gb <= 0) {
      listStatus("Give a drive size in GB first.");
      return;
    }
    const result = await api(path + "/plan", jsonOptions({ drive_gb: gb }));
    const picked = (result.item_ids || []).length;
    const size = result.total_gb != null ? result.total_gb : result.used_gb;
    listStatus(entry.name + " on a " + gb + " GB drive: " + picked + " of " + entry.count + " rows fit" + (size != null ? ", about " + size + " GB" : "") + ".");
  } else if (action === "list-export") {
    const payload = await api(path + "/export");
    const blob = new Blob([JSON.stringify(payload, null, 2)], { type: "application/json" });
    const link = document.createElement("a");
    link.href = URL.createObjectURL(blob);
    link.download = (entry.id || "list") + ".list.json";
    link.click();
    listStatus("Exported " + entry.name + ".");
  } else if (action === "list-delete") {
    if (button.dataset.confirm !== "yes") {
      button.dataset.confirm = "yes";
      button.textContent = "Delete for good";
      listStatus("Press Delete for good to remove " + entry.name + ". The models stay in the catalog and on disk.");
      return;
    }
    await api(path, { method: "DELETE" });
    const filter = document.getElementById("collection-filter");
    if (filter && filter.value === id) filter.value = "all";
    await refreshLists();
    listStatus("Deleted " + entry.name + ".");
  }
}

document.getElementById("collection-filter").addEventListener("change", renderCatalog);

document.getElementById("list-new").addEventListener("submit", async (event) => {
  event.preventDefault();
  const name = document.getElementById("list-new-name").value;
  const ids = document.getElementById("list-new-shown").checked ? state.items.filter((item) => passesFilters(item)).map((item) => item.id).slice(0, 2000) : [];
  try {
    const made = await api("/api/lists", jsonOptions({ name, item_ids: ids }));
    document.getElementById("list-new-name").value = "";
    await refreshLists();
    listStatus("Made " + made.name + " with " + rowsText(made.count) + ".");
  } catch (err) {
    listStatus(err.message);
  }
});

document.getElementById("list-import").addEventListener("change", async (event) => {
  const file = event.target.files && event.target.files[0];
  if (!file) return;
  try {
    const payload = JSON.parse(await file.text());
    const made = await api("/api/lists/import", jsonOptions({ payload }));
    await refreshLists();
    const missing = (made.not_found || []).length;
    listStatus("Imported " + made.name + " with " + rowsText(made.count) + "." + (missing ? " " + rowsText(missing) + " from the file are not in this catalog." : ""));
  } catch (err) {
    listStatus(err instanceof SyntaxError ? "That file is not a list file." : err.message);
  }
  event.target.value = "";
});

document.body.addEventListener("change", async (event) => {
  const select = event.target.closest("[data-change='add-to-list']");
  if (!select || !select.value) return;
  const listId = select.value;
  const itemId = select.dataset.id;
  const entry = state.lists.find((row) => row.id === listId);
  const inList = entry && (entry.items || []).includes(itemId);
  try {
    await api("/api/lists/" + encodeURIComponent(listId) + "/items", jsonOptions(inList ? { remove: [itemId] } : { add: [itemId] }));
    await refreshLists();
    flash((inList ? "Removed from " : "Added to ") + (entry ? entry.name : "the list") + ".");
  } catch (err) {
    flash(err.message);
  }
});
