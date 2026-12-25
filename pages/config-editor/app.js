const bridge = window.AstrBotPluginPage;
const navEl = document.getElementById("category-nav");
const sectionTitleEl = document.getElementById("section-title");
const sectionCountEl = document.getElementById("section-count");
const fieldsEl = document.getElementById("fields-container");
const dirtyPill = document.getElementById("dirty-pill");
const toastEl = document.getElementById("toast");
const saveBtn = document.getElementById("save-btn");
const modalEl = document.getElementById("preview-modal");
const modalTitleEl = document.getElementById("modal-title");
const modalBodyEl = document.getElementById("modal-body");

const SECTION_SHORT_LABELS = {
  general: "基础与过滤",
  platforms_and_cards: "平台与卡片",
  media: "媒体与清晰度",
  llm: "LLM 摘要",
  network: "网络与浏览器",
};

const DISPLAY_BOOL_META = [
  { key: "show_basic_info", label: "基础信息", tip: "标题 / 作者 / 封面 / 数据" },
  { key: "show_body_preview", label: "正文预览", tip: "正文或简介预览" },
  { key: "show_hot_comments", label: "热评摘要", tip: "热门评论摘要" },
  { key: "show_specs", label: "规格标签", tip: "分区 / 时长 / 标签等附加规格" },
  { key: "include_normalized_url", label: "附带原链接", tip: "合并转发时附带规范化原链接" },
  { key: "prefer_html_render", label: "卡片图渲染", tip: "优先使用 html_render 生成卡片图" },
];

const DISPLAY_INT_META = [
  { key: "max_body_chars", label: "正文字数" },
  { key: "max_comments", label: "热评条数" },
];

const YAMIBO_MODE_OPTIONS = [
  { value: "auto", label: "自动（长文/图文发完整图）" },
  { value: "brief", label: "简略信息" },
  { value: "full_image", label: "完整图文" },
  { value: "forward_brief_and_image", label: "合并转发（简略+完整图）" },
];

const YAMIBO_QUICK_BOARDS = [
  { key: "16", label: "管理版 - 16" },
  { key: "370", label: "使用指南 - 370" },
  { key: "5", label: "動漫區 - 5" },
  { key: "52", label: "百合会最萌世界杯专版！ - 52" },
  { key: "33", label: "海域區 - 33" },
  { key: "13", label: "貼圖區 - 13" },
  { key: "46", label: "原创图作区 - 46" },
  { key: "30", label: "中文百合漫画区 - 30" },
  { key: "37", label: "百合漫画图源区 - 37" },
  { key: "49", label: "文學區 - 49" },
  { key: "55", label: "轻小说/译文区 - 55" },
  { key: "60", label: "TXT小说区 - 60" },
  { key: "44", label: "遊戲區 - 44" },
  { key: "379", label: "影視區 - 379" },
  { key: "19", label: "資源交流區 - 19" },
  { key: "27", label: "非百合資源區 - 27" },
];

// Capture signed asset URLs rewritten by AstrBot from the hidden manifest.
const PREVIEW_URLS = {};
for (const img of document.querySelectorAll("#preview-manifest img[data-platform]")) {
  PREVIEW_URLS[img.dataset.platform] = img.getAttribute("src") || "";
}

let schema = {};
let savedValues = {};
let draftValues = {};
let savedOverrides = {};
let draftOverrides = {};
let savedYamiboModes = { default: "auto", boards: {} };
let draftYamiboModes = { default: "auto", boards: {} };
let platformCardsMeta = [];
let providerIds = [];
let activeSection = "platforms_and_cards";
let toastTimer = null;

function deepClone(obj) {
  return JSON.parse(JSON.stringify(obj || {}));
}

function showToast(message, isError = false) {
  toastEl.textContent = message;
  toastEl.classList.toggle("error", isError);
  toastEl.classList.remove("hidden");
  if (toastTimer) clearTimeout(toastTimer);
  toastTimer = setTimeout(() => toastEl.classList.add("hidden"), isError ? 6000 : 3500);
}

function isDirty() {
  return (
    JSON.stringify(draftValues) !== JSON.stringify(savedValues) ||
    JSON.stringify(draftOverrides) !== JSON.stringify(savedOverrides) ||
    JSON.stringify(draftYamiboModes) !== JSON.stringify(savedYamiboModes)
  );
}

function updateDirtyIndicator() {
  dirtyPill.classList.toggle("hidden", !isDirty());
}

function getNavKeys() {
  const ordered = ["general", "platforms_and_cards", "media", "llm", "network"];
  return ordered.filter(
    (k) => k === "platforms_and_cards" || (schema[k] && k !== "cookies" && k !== "platform_display"),
  );
}

function countDiffs(sectionKey) {
  if (sectionKey === "platforms_and_cards") {
    let diff = 0;
    for (const sec of ["display", "platforms"]) {
      const s1 = savedValues[sec] || {};
      const s2 = draftValues[sec] || {};
      const keys = new Set([...Object.keys(s1), ...Object.keys(s2)]);
      for (const k of keys) {
        if (JSON.stringify(s1[k]) !== JSON.stringify(s2[k])) diff += 1;
      }
    }
    const allPids = new Set([...Object.keys(savedOverrides), ...Object.keys(draftOverrides)]);
    for (const pid of allPids) {
      if (JSON.stringify(savedOverrides[pid] || {}) !== JSON.stringify(draftOverrides[pid] || {})) {
        diff += 1;
      }
    }
    if (JSON.stringify(savedYamiboModes) !== JSON.stringify(draftYamiboModes)) {
      diff += 1;
    }
    return diff;
  }
  const s1 = savedValues[sectionKey] || {};
  const s2 = draftValues[sectionKey] || {};
  const keys = new Set([...Object.keys(s1), ...Object.keys(s2)]);
  let diff = 0;
  for (const k of keys) {
    if (JSON.stringify(s1[k]) !== JSON.stringify(s2[k])) diff += 1;
  }
  return diff;
}

function getGlobalDisplay() {
  const d = draftValues.display || {};
  return {
    show_basic_info: d.show_basic_info !== false,
    show_body_preview: d.show_body_preview !== false,
    max_body_chars: Number.isFinite(Number(d.max_body_chars)) ? Number(d.max_body_chars) : 280,
    show_hot_comments: d.show_hot_comments !== false,
    max_comments: Number.isFinite(Number(d.max_comments)) ? Number(d.max_comments) : 3,
    show_specs: d.show_specs !== false,
    include_normalized_url: d.include_normalized_url !== false,
    prefer_html_render: d.prefer_html_render !== false,
  };
}

function getEffectiveDisplay(pid) {
  return { ...getGlobalDisplay(), ...(draftOverrides[pid] || {}) };
}

function hasCustomOverride(pid) {
  const ov = draftOverrides[pid];
  return Boolean(ov && Object.keys(ov).length > 0);
}

function setOverrideField(pid, key, value) {
  const base = getGlobalDisplay();
  if (!draftOverrides[pid]) draftOverrides[pid] = {};
  if (JSON.stringify(base[key]) === JSON.stringify(value)) {
    delete draftOverrides[pid][key];
  } else {
    draftOverrides[pid][key] = value;
  }
  if (Object.keys(draftOverrides[pid]).length === 0) {
    delete draftOverrides[pid];
  }
  updateDirtyIndicator();
  renderNav();
}

function renderNav() {
  navEl.innerHTML = "";
  for (const key of getNavKeys()) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = `nav-item ${key === activeSection ? "active" : ""}`;
    const label = document.createElement("span");
    label.textContent = SECTION_SHORT_LABELS[key] || key;
    btn.append(label);
    const diffCount = countDiffs(key);
    if (diffCount > 0) {
      const dot = document.createElement("span");
      dot.className = "nav-badge";
      dot.textContent = String(diffCount);
      btn.append(dot);
    }
    btn.addEventListener("click", () => {
      activeSection = key;
      renderNav();
      renderActiveSection();
    });
    navEl.append(btn);
  }
  const footerHint = document.createElement("div");
  footerHint.className = "nav-tip";
  footerHint.textContent = "Cookie / Token 鉴权已合并至「Cookie 与 Token 鉴权管理」页面。";
  navEl.append(footerHint);
}

function setFieldValue(sectionKey, fieldKey, value) {
  if (!draftValues[sectionKey]) draftValues[sectionKey] = {};
  draftValues[sectionKey][fieldKey] = value;
  updateDirtyIndicator();
  renderNav();
}

function makeSwitch(checked, ariaLabel, onChange) {
  const wrap = document.createElement("label");
  wrap.className = "switch";
  const input = document.createElement("input");
  input.type = "checkbox";
  input.checked = Boolean(checked);
  if (ariaLabel) input.setAttribute("aria-label", ariaLabel);
  input.addEventListener("change", () => onChange(input.checked));
  const slider = document.createElement("span");
  slider.className = "slider";
  wrap.append(input, slider);
  return wrap;
}

function openPreviewModal(title, { imageUrl, html }) {
  modalTitleEl.textContent = `${title} · 卡片预览`;
  modalBodyEl.innerHTML = "";
  if (html) {
    const frame = document.createElement("iframe");
    frame.className = "modal-iframe";
    frame.setAttribute("sandbox", "");
    frame.srcdoc = html;
    modalBodyEl.append(frame);
  } else if (imageUrl) {
    const img = document.createElement("img");
    img.className = "modal-img";
    img.src = imageUrl;
    img.alt = title;
    modalBodyEl.append(img);
  }
  modalEl.classList.remove("hidden");
}

function closePreviewModal() {
  modalEl.classList.add("hidden");
  modalBodyEl.innerHTML = "";
}

async function fetchLivePreviewHtml(pid, eff) {
  const res = await bridge.apiGet("platforms/preview_html", {
    platform: pid,
    show_basic_info: eff.show_basic_info ? "1" : "0",
    show_body_preview: eff.show_body_preview ? "1" : "0",
    show_hot_comments: eff.show_hot_comments ? "1" : "0",
    show_specs: eff.show_specs ? "1" : "0",
    max_body_chars: String(eff.max_body_chars),
    max_comments: String(eff.max_comments),
  });
  return res && res.ok ? res.html : "";
}

function isPreviewUsingDefaults(eff) {
  return (
    eff.show_basic_info === true &&
    eff.show_body_preview === true &&
    eff.show_hot_comments === true &&
    eff.show_specs === true
  );
}

function renderPlatformsAndCards() {
  sectionTitleEl.textContent = "平台开关与卡片模块";
  sectionCountEl.textContent = `共 ${platformCardsMeta.length} 个平台`;
  fieldsEl.innerHTML = "";
  fieldsEl.classList.remove("grid-compact");

  // Collapsible global defaults bar
  const globalBox = document.createElement("details");
  globalBox.className = "global-defaults";
  const summary = document.createElement("summary");
  summary.textContent = "全局默认卡片模块";
  summary.title = "未单独覆盖的平台继承此处设置";
  globalBox.append(summary);

  const gGrid = document.createElement("div");
  gGrid.className = "global-grid";
  const gDisplay = getGlobalDisplay();
  for (const meta of DISPLAY_BOOL_META) {
    const lbl = document.createElement("label");
    lbl.className = "mini-check";
    if (meta.tip) lbl.title = meta.tip;
    const cb = document.createElement("input");
    cb.type = "checkbox";
    cb.checked = Boolean(gDisplay[meta.key]);
    cb.addEventListener("change", () => {
      setFieldValue("display", meta.key, cb.checked);
      renderPlatformsAndCards();
    });
    const txt = document.createElement("span");
    txt.textContent = meta.label;
    lbl.append(cb, txt);
    gGrid.append(lbl);
  }
  for (const meta of DISPLAY_INT_META) {
    const wrap = document.createElement("label");
    wrap.className = "mini-num";
    const txt = document.createElement("span");
    txt.textContent = meta.label;
    const inp = document.createElement("input");
    inp.type = "number";
    inp.min = "0";
    inp.className = "input num-sm";
    inp.value = String(gDisplay[meta.key]);
    inp.addEventListener("change", () => {
      const n = Number.parseInt(inp.value, 10);
      setFieldValue("display", meta.key, Number.isNaN(n) ? 0 : Math.max(0, n));
      renderPlatformsAndCards();
    });
    wrap.append(txt, inp);
    gGrid.append(wrap);
  }
  globalBox.append(gGrid);

  const applyAllRow = document.createElement("div");
  applyAllRow.className = "global-actions";
  const clearOvBtn = document.createElement("button");
  clearOvBtn.type = "button";
  clearOvBtn.className = "btn secondary small";
  clearOvBtn.textContent = "清空所有覆盖";
  clearOvBtn.title = "所有平台恢复跟随全局默认";
  clearOvBtn.addEventListener("click", () => {
    draftOverrides = {};
    updateDirtyIndicator();
    renderNav();
    renderPlatformsAndCards();
    showToast("已清空各平台覆盖，点击「保存配置」生效");
  });
  applyAllRow.append(clearOvBtn);
  globalBox.append(applyAllRow);
  fieldsEl.append(globalBox);

  // One card per platform row with preview image on the right
  for (const cardMeta of platformCardsMeta) {
    const pid = cardMeta.id;
    const enabled =
      draftValues.platforms && pid in draftValues.platforms
        ? Boolean(draftValues.platforms[pid])
        : Boolean(cardMeta.enabled);
    const eff = getEffectiveDisplay(pid);
    const customized = hasCustomOverride(pid);

    const card = document.createElement("article");
    card.className = `platform-card ${enabled ? "" : "is-disabled"}`;
    card.dataset.platform = pid;

    const mainCol = document.createElement("div");
    mainCol.className = "platform-main";

    const head = document.createElement("div");
    head.className = "platform-head";
    const titleWrap = document.createElement("div");
    titleWrap.className = "platform-title-wrap";
    const dot = document.createElement("span");
    dot.className = "brand-dot";
    dot.style.background = cardMeta.brand_color || "#334155";
    const name = document.createElement("span");
    name.className = "platform-title";
    name.textContent = cardMeta.name;
    titleWrap.append(dot, name);
    if (customized) {
      const cBadge = document.createElement("span");
      cBadge.className = "custom-badge";
      cBadge.textContent = "已自定义";
      titleWrap.append(cBadge);
    }

    const headRight = document.createElement("div");
    headRight.className = "platform-head-right";
    if (customized) {
      const resetBtn = document.createElement("button");
      resetBtn.type = "button";
      resetBtn.className = "btn secondary small";
      resetBtn.textContent = "恢复默认";
      resetBtn.addEventListener("click", () => {
        delete draftOverrides[pid];
        updateDirtyIndicator();
        renderNav();
        renderPlatformsAndCards();
      });
      headRight.append(resetBtn);
    }
    const enableLabel = document.createElement("span");
    enableLabel.className = "muted";
    enableLabel.textContent = enabled ? "已启用" : "已禁用";
    const enableSwitch = makeSwitch(enabled, `启用 ${cardMeta.name}`, (val) => {
      setFieldValue("platforms", pid, val);
      enableLabel.textContent = val ? "已启用" : "已禁用";
      card.classList.toggle("is-disabled", !val);
    });
    headRight.append(enableLabel, enableSwitch);
    head.append(titleWrap, headRight);

    const modGrid = document.createElement("div");
    modGrid.className = "module-grid";

    const previewPane = document.createElement("div");
    previewPane.className = "preview-pane";
    const previewBox = document.createElement("button");
    previewBox.type = "button";
    previewBox.className = "preview-box";
    previewBox.setAttribute("aria-label", `放大预览 ${cardMeta.name} 卡片`);
    const previewTag = document.createElement("span");
    previewTag.className = "preview-caption";

    let currentLiveHtml = "";
    const refreshPreview = async () => {
      const curEff = getEffectiveDisplay(pid);
      previewBox.innerHTML = "";
      if (isPreviewUsingDefaults(curEff) && PREVIEW_URLS[pid]) {
        currentLiveHtml = "";
        const img = document.createElement("img");
        img.className = "preview-img";
        img.src = PREVIEW_URLS[pid];
        img.alt = `${cardMeta.name} 卡片预览`;
        img.loading = "lazy";
        previewBox.append(img);
        previewTag.textContent = "点击放大预览";
      } else {
        try {
          const html = await fetchLivePreviewHtml(pid, curEff);
          if (html) {
            currentLiveHtml = html;
            const frame = document.createElement("iframe");
            frame.className = "preview-iframe";
            frame.setAttribute("sandbox", "");
            frame.srcdoc = html;
            previewBox.append(frame);
            previewTag.textContent = "实时排版 · 点击放大";
            return;
          }
        } catch {
          // Fall back silently to static preview image.
        }
        if (PREVIEW_URLS[pid]) {
          const img = document.createElement("img");
          img.className = "preview-img";
          img.src = PREVIEW_URLS[pid];
          img.alt = `${cardMeta.name} 卡片预览`;
          previewBox.append(img);
          previewTag.textContent = "点击放大预览";
        }
      }
    };

    previewBox.addEventListener("click", () => {
      openPreviewModal(cardMeta.name, {
        imageUrl: PREVIEW_URLS[pid],
        html: currentLiveHtml,
      });
    });

    for (const meta of DISPLAY_BOOL_META) {
      const lbl = document.createElement("label");
      lbl.className = "mod-toggle";
      if (meta.tip) lbl.title = meta.tip;
      const cb = document.createElement("input");
      cb.type = "checkbox";
      cb.checked = Boolean(eff[meta.key]);
      if (meta.key === "show_hot_comments" && !cardMeta.supports_comments) {
        lbl.classList.add("is-muted");
        lbl.title = "该平台当前暂不抓取评论";
      }
      cb.addEventListener("change", () => {
        setOverrideField(pid, meta.key, cb.checked);
        const nowCustom = hasCustomOverride(pid);
        const existingBadge = titleWrap.querySelector(".custom-badge");
        if (nowCustom && !existingBadge) {
          const cBadge = document.createElement("span");
          cBadge.className = "custom-badge";
          cBadge.textContent = "已自定义";
          titleWrap.append(cBadge);
        } else if (!nowCustom && existingBadge) {
          existingBadge.remove();
        }
        void refreshPreview();
      });
      const txt = document.createElement("span");
      txt.textContent =
        meta.key === "show_hot_comments" && !cardMeta.supports_comments
          ? "热评（无）"
          : meta.label;
      lbl.append(cb, txt);
      modGrid.append(lbl);
    }

    const numRow = document.createElement("div");
    numRow.className = "num-row";
    for (const meta of DISPLAY_INT_META) {
      const wrap = document.createElement("label");
      wrap.className = "mini-num";
      const txt = document.createElement("span");
      txt.textContent = meta.label;
      const inp = document.createElement("input");
      inp.type = "number";
      inp.min = "0";
      inp.className = "input num-sm";
      inp.value = String(eff[meta.key]);
      inp.addEventListener("change", () => {
        const n = Number.parseInt(inp.value, 10);
        setOverrideField(pid, meta.key, Number.isNaN(n) ? 0 : Math.max(0, n));
        void refreshPreview();
      });
      wrap.append(txt, inp);
      numRow.append(wrap);
    }

    mainCol.append(head, modGrid, numRow);
    if (pid === "yamibo") {
      mainCol.append(buildYamiboBoardsPanel());
    }
    previewPane.append(previewBox, previewTag);
    card.append(mainCol, previewPane);
    fieldsEl.append(card);
    void refreshPreview();
  }
}

function makeYamiboModeSelect(currentValue, onChange) {
  const sel = document.createElement("select");
  sel.className = "input select-inline";
  for (const opt of YAMIBO_MODE_OPTIONS) {
    const o = document.createElement("option");
    o.value = opt.value;
    o.textContent = opt.label;
    if (opt.value === currentValue) o.selected = true;
    sel.append(o);
  }
  sel.addEventListener("change", () => onChange(sel.value));
  return sel;
}

function buildYamiboBoardsPanel() {
  const panel = document.createElement("div");
  panel.className = "yamibo-panel";

  const titleRow = document.createElement("div");
  titleRow.className = "yamibo-head";
  const title = document.createElement("span");
  title.className = "yamibo-title";
  title.textContent = "版块渲染方案";
  const defaultWrap = document.createElement("label");
  defaultWrap.className = "yamibo-default";
  const dLabel = document.createElement("span");
  dLabel.textContent = "默认方案";
  const dSelect = makeYamiboModeSelect(draftYamiboModes.default || "auto", (val) => {
    draftYamiboModes.default = val;
    updateDirtyIndicator();
    renderNav();
  });
  defaultWrap.append(dLabel, dSelect);
  titleRow.append(title, defaultWrap);
  panel.append(titleRow);

  const rulesList = document.createElement("div");
  rulesList.className = "yamibo-rules";

  const renderRules = () => {
    rulesList.innerHTML = "";
    const entries = Object.entries(draftYamiboModes.boards || {});
    for (const [boardKey, modeVal] of entries) {
      const row = document.createElement("div");
      row.className = "yamibo-rule-row";
      const label = document.createElement("span");
      label.className = "yamibo-key";
      const preset = YAMIBO_QUICK_BOARDS.find((b) => b.key === boardKey);
      label.textContent = preset ? preset.label : boardKey;
      const sel = makeYamiboModeSelect(modeVal, (val) => {
        draftYamiboModes.boards[boardKey] = val;
        updateDirtyIndicator();
        renderNav();
      });
      const delBtn = document.createElement("button");
      delBtn.type = "button";
      delBtn.className = "btn secondary small";
      delBtn.textContent = "删除";
      delBtn.addEventListener("click", () => {
        delete draftYamiboModes.boards[boardKey];
        updateDirtyIndicator();
        renderNav();
        renderRules();
      });
      row.append(label, sel, delBtn);
      rulesList.append(row);
    }
  };
  renderRules();
  panel.append(rulesList);

  const addRow = document.createElement("div");
  addRow.className = "yamibo-add-row";
  const boardSel = document.createElement("select");
  boardSel.className = "input yamibo-board-select";
  for (const preset of YAMIBO_QUICK_BOARDS) {
    const opt = document.createElement("option");
    opt.value = preset.key;
    opt.textContent = preset.label;
    boardSel.append(opt);
  }
  const customOpt = document.createElement("option");
  customOpt.value = "__custom__";
  customOpt.textContent = "自定义 fid...";
  boardSel.append(customOpt);

  const customFidInput = document.createElement("input");
  customFidInput.type = "text";
  customFidInput.inputMode = "numeric";
  customFidInput.className = "input yamibo-fid-input hidden";
  customFidInput.placeholder = "输入数字 fid";
  boardSel.addEventListener("change", () => {
    customFidInput.classList.toggle("hidden", boardSel.value !== "__custom__");
  });

  const modeSel = makeYamiboModeSelect("full_image", () => {});
  const addBtn = document.createElement("button");
  addBtn.type = "button";
  addBtn.className = "btn secondary small";
  addBtn.textContent = "添加规则";
  addBtn.addEventListener("click", () => {
    const k =
      boardSel.value === "__custom__" ? customFidInput.value.trim() : boardSel.value;
    if (!/^\d+$/.test(k)) {
      showToast("请选择预设版块或输入纯数字 fid", true);
      return;
    }
    if (!draftYamiboModes.boards) draftYamiboModes.boards = {};
    draftYamiboModes.boards[k] = modeSel.value;
    if (boardSel.value === "__custom__") customFidInput.value = "";
    updateDirtyIndicator();
    renderNav();
    renderRules();
  });
  addRow.append(boardSel, customFidInput, modeSel, addBtn);
  panel.append(addRow);
  return panel;
}

function renderActiveSection() {
  if (activeSection === "platforms_and_cards") {
    renderPlatformsAndCards();
    return;
  }
  const sectionMeta = schema[activeSection];
  if (!sectionMeta) {
    sectionTitleEl.textContent = "暂无配置项";
    sectionCountEl.textContent = "";
    fieldsEl.innerHTML = "";
    return;
  }
  const items = sectionMeta.items || {};
  const entries = Object.entries(items);
  sectionTitleEl.textContent = sectionMeta.description || SECTION_SHORT_LABELS[activeSection] || activeSection;
  sectionCountEl.textContent = `共 ${entries.length} 项`;
  fieldsEl.innerHTML = "";

  for (const [fieldKey, fieldMeta] of entries) {
    const curVal =
      draftValues[activeSection] && fieldKey in draftValues[activeSection]
        ? draftValues[activeSection][fieldKey]
        : fieldMeta.default;

    const row = document.createElement("div");
    row.className = `field-card ${fieldMeta.type === "bool" ? "field-bool" : ""}`;

    const info = document.createElement("div");
    info.className = "field-info";
    const label = document.createElement("label");
    label.className = "field-label";
    label.textContent = fieldMeta.description || fieldKey;
    const keyTag = document.createElement("code");
    keyTag.className = "field-key";
    keyTag.textContent = `${activeSection}.${fieldKey}`;
    info.append(label, keyTag);
    if (fieldMeta.hint) {
      const hint = document.createElement("p");
      hint.className = "field-hint";
      hint.textContent = fieldMeta.hint;
      info.append(hint);
    }

    const control = document.createElement("div");
    control.className = "field-control";
    if (fieldMeta.type === "bool") {
      control.append(
        makeSwitch(Boolean(curVal), fieldMeta.description || fieldKey, (val) =>
          setFieldValue(activeSection, fieldKey, val),
        ),
      );
    } else if (fieldMeta.type === "int") {
      const input = document.createElement("input");
      input.type = "number";
      input.className = "input";
      input.min = "0";
      input.value = curVal ?? 0;
      input.addEventListener("input", () => {
        const num = Number.parseInt(input.value, 10);
        setFieldValue(activeSection, fieldKey, Number.isNaN(num) ? 0 : Math.max(0, num));
      });
      control.append(input);
    } else if (Array.isArray(fieldMeta.options) && fieldMeta.options.length > 0) {
      const select = document.createElement("select");
      select.className = "input";
      for (const opt of fieldMeta.options) {
        const o = document.createElement("option");
        o.value = opt;
        o.textContent = opt;
        if (String(curVal) === String(opt)) o.selected = true;
        select.append(o);
      }
      select.addEventListener("change", () => setFieldValue(activeSection, fieldKey, select.value));
      control.append(select);
    } else if (fieldMeta._special === "select_provider" && providerIds.length > 0) {
      const select = document.createElement("select");
      select.className = "input";
      const blank = document.createElement("option");
      blank.value = "";
      blank.textContent = "（未选择）";
      select.append(blank);
      for (const pid of providerIds) {
        const o = document.createElement("option");
        o.value = pid;
        o.textContent = pid;
        if (String(curVal) === pid) o.selected = true;
        select.append(o);
      }
      select.addEventListener("change", () => setFieldValue(activeSection, fieldKey, select.value));
      control.append(select);
    } else if (fieldMeta.type === "list") {
      const ta = document.createElement("textarea");
      ta.className = "input textarea";
      ta.rows = 3;
      ta.placeholder = "每行填写一项，或使用英文逗号分隔";
      ta.value = Array.isArray(curVal) ? curVal.join("\n") : String(curVal || "");
      ta.addEventListener("input", () => {
        const list = ta.value
          .split(/[\n,]/)
          .map((s) => s.trim())
          .filter(Boolean);
        setFieldValue(activeSection, fieldKey, list);
      });
      control.append(ta);
    } else {
      const input = document.createElement("input");
      input.type = "text";
      input.className = "input";
      input.value = String(curVal || "");
      input.addEventListener("input", () => setFieldValue(activeSection, fieldKey, input.value));
      control.append(input);
    }
    row.append(info, control);
    fieldsEl.append(row);
  }
}

async function loadConfig() {
  try {
    const res = await bridge.apiGet("config/schema_and_values");
    if (!res.ok) {
      showToast(res.message || "加载配置失败", true);
      return;
    }
    schema = res.schema || {};
    savedValues = deepClone(res.values || {});
    draftValues = deepClone(res.values || {});
    savedOverrides = deepClone(res.platform_overrides || {});
    draftOverrides = deepClone(res.platform_overrides || {});
    savedYamiboModes = deepClone(res.yamibo_board_modes || { default: "auto", boards: {} });
    draftYamiboModes = deepClone(res.yamibo_board_modes || { default: "auto", boards: {} });
    platformCardsMeta = Array.isArray(res.platform_cards) ? res.platform_cards : [];
    providerIds = Array.isArray(res.providers) ? res.providers : [];
    const keys = getNavKeys();
    if (!keys.includes(activeSection)) activeSection = keys[0] || "platforms_and_cards";
    updateDirtyIndicator();
    renderNav();
    renderActiveSection();
  } catch (err) {
    showToast(`加载配置失败：${err}`, true);
  }
}

async function saveConfig() {
  saveBtn.disabled = true;
  saveBtn.textContent = "保存中...";
  try {
    const res = await bridge.apiPost("config/save", {
      values: draftValues,
      platform_overrides: draftOverrides,
      yamibo_board_modes: draftYamiboModes,
    });
    if (!res.ok) {
      showToast(res.message || "保存失败", true);
      return;
    }
    savedValues = deepClone(res.values || draftValues);
    draftValues = deepClone(savedValues);
    savedOverrides = deepClone(res.platform_overrides || draftOverrides);
    draftOverrides = deepClone(savedOverrides);
    savedYamiboModes = deepClone(res.yamibo_board_modes || draftYamiboModes);
    draftYamiboModes = deepClone(savedYamiboModes);
    if (Array.isArray(res.platform_cards)) platformCardsMeta = res.platform_cards;
    updateDirtyIndicator();
    renderNav();
    renderActiveSection();
    showToast(res.message || "配置已保存");
  } catch (err) {
    showToast(`保存失败：${err}`, true);
  } finally {
    saveBtn.disabled = false;
    saveBtn.textContent = "保存配置";
  }
}

document.getElementById("save-btn").addEventListener("click", saveConfig);
document.getElementById("reload-btn").addEventListener("click", async () => {
  await loadConfig();
  showToast("已重新加载最新配置");
});
document.getElementById("reset-section-btn").addEventListener("click", () => {
  if (activeSection === "platforms_and_cards") {
    draftValues.display = deepClone(savedValues.display || {});
    draftValues.platforms = deepClone(savedValues.platforms || {});
    draftOverrides = deepClone(savedOverrides);
    draftYamiboModes = deepClone(savedYamiboModes);
  } else if (activeSection) {
    draftValues[activeSection] = deepClone(savedValues[activeSection] || {});
  }
  updateDirtyIndicator();
  renderNav();
  renderActiveSection();
  showToast("已还原当前栏目未保存更改");
});
document.getElementById("modal-close-btn").addEventListener("click", closePreviewModal);
modalEl.addEventListener("click", (ev) => {
  if (ev.target === modalEl) closePreviewModal();
});

await bridge.ready();
await loadConfig();
