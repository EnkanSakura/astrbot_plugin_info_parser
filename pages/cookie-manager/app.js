const bridge = window.AstrBotPluginPage;
const listEl = document.getElementById("platform-list");
const toastEl = document.getElementById("toast");
const qrPanel = document.getElementById("qr-panel");
const qrImage = document.getElementById("qr-image");
const qrStatus = document.getElementById("qr-status");
const autoGuestEl = document.getElementById("opt-auto-guest");

const SOURCE_LABELS = {
  manual: "手动配置",
  qr_login: "扫码登录",
  browser: "浏览器导入",
  guest: "访客自动",
  stored: "已保存",
  none: "未配置",
};

const PLATFORM_GUIDES = {
  bilibili: {
    label: "B站",
    needTag: "推荐扫码",
    loginUrl: "https://www.bilibili.com/",
    tip: "可点「扫码登录」，或复制 api.bilibili.com 请求 Cookie（含 SESSDATA、bili_jct）。",
    placeholder: "SESSDATA=...; bili_jct=...; buvid3=...",
  },
  xiaoheihe: {
    label: "小黑盒",
    needTag: "需完整登录",
    loginUrl: "https://www.xiaoheihe.cn/app/bbs/link/198880446",
    tip: "需开启 enable_playwright_fallback；复制 api.xiaoheihe.cn 请求 Cookie（pkey、user_pkey、heybox_id、x_xhh_tokenid）。",
    placeholder: "pkey=...; user_pkey=...; heybox_id=...; x_xhh_tokenid=...",
  },
  xiaohongshu: {
    label: "小红书",
    needTag: "需登录",
    loginUrl: "https://www.xiaohongshu.com/explore",
    tip: "登录后复制 edith.xiaohongshu.com 或 explore 请求 Cookie（含 a1、web_session、webId）。",
    placeholder: "a1=...; web_session=...; webId=...",
  },
  zhihu: {
    label: "知乎",
    needTag: "回答免登录",
    loginUrl: "https://www.zhihu.com/signin",
    tip: "回答已走免登录接口；专栏文章建议填写 Cookie（含 z_c0、d_c0）。",
    placeholder: "z_c0=...; d_c0=...",
  },
  douyin: {
    label: "抖音",
    needTag: "访客可用",
    loginUrl: "https://www.douyin.com/",
    tip: "默认自动刷新访客 ttwid；风控时可复制登录 Cookie（含 ttwid、sessionid）。",
    placeholder: "ttwid=...; sessionid=...",
  },
  weibo: {
    label: "微博",
    needTag: "访客可用",
    loginUrl: "https://m.weibo.cn/",
    tip: "默认自动刷新访客 SUB/SUBP；受限博文可复制登录 Cookie。",
    placeholder: "SUB=...; SUBP=...",
  },
  tieba: {
    label: "百度贴吧",
    needTag: "免登录可用",
    loginUrl: "https://tieba.baidu.com/",
    tip: "默认走免登录移动端接口；仅受限帖子需要 Cookie（含 BDUSS、STOKEN）。",
    placeholder: "BDUSS=...; STOKEN=...",
  },
  nga: {
    label: "NGA 论坛",
    needTag: "免登录可用",
    loginUrl: "https://bbs.nga.cn/",
    tip: "默认走免登录客户端接口；仅受限版块需要 Cookie（ngaPassportUid、ngaPassportCid）。",
    placeholder: "ngaPassportUid=...; ngaPassportCid=...",
  },
  yamibo: {
    label: "百合会",
    needTag: "免登录可用",
    loginUrl: "https://bbs.yamibo.com/",
    tip: "公开版块无需登录；仅权限版块需要填写 bbs.yamibo.com 的 Cookie。",
    placeholder: "粘贴 bbs.yamibo.com 请求头中的完整 Cookie",
  },
  twitter: {
    label: "Twitter / X",
    needTag: "可选",
    loginUrl: "https://x.com/home",
    tip: "默认通过 FxTwitter/VxTwitter 解析；仅公共接口不可用时填写（auth_token、ct0）。",
    placeholder: "auth_token=...; ct0=...",
  },
  github_token: {
    label: "GitHub Token",
    needTag: "可选",
    loginUrl: "https://github.com/settings/tokens",
    tip: "Personal Access Token，仅用于提高 GitHub API 速率限制。",
    placeholder: "ghp_... 或 github_pat_...",
    isToken: true,
  },
};

let pollTimer = null;
let currentQrKey = "";
let toastTimer = null;

function showToast(message, isError = false) {
  toastEl.textContent = message;
  toastEl.classList.toggle("error", isError);
  toastEl.classList.remove("hidden");
  if (toastTimer) clearTimeout(toastTimer);
  toastTimer = setTimeout(() => toastEl.classList.add("hidden"), isError ? 6000 : 3500);
}

function stopPolling() {
  if (pollTimer) {
    clearInterval(pollTimer);
    pollTimer = null;
  }
}

function applySettings(settings) {
  if (!settings) return;
  autoGuestEl.checked = Boolean(settings.auto_guest_cookie);
}

function createActionButton(text, className, onClick) {
  const btn = document.createElement("button");
  btn.type = "button";
  btn.className = `btn ${className}`;
  btn.textContent = text;
  btn.addEventListener("click", onClick);
  return btn;
}

function renderPlatforms(rows) {
  listEl.innerHTML = "";
  for (const row of rows) {
    const guide = PLATFORM_GUIDES[row.platform] || {
      label: row.platform,
      needTag: "可选",
      loginUrl: "",
      tip: "",
      placeholder: "粘贴完整 Cookie",
    };

    const card = document.createElement("article");
    card.className = "card";
    card.dataset.platform = row.platform;

    // Header row: name + needTag + status badge + masked summary
    const head = document.createElement("div");
    head.className = "card-head";

    const identity = document.createElement("div");
    identity.className = "identity";
    const name = document.createElement("span");
    name.className = "platform-name";
    name.textContent = guide.label;
    const tag = document.createElement("span");
    tag.className = "need-tag";
    tag.textContent = guide.needTag;
    const badge = document.createElement("span");
    badge.className = `badge ${row.configured ? "ok" : ""}`;
    badge.textContent = SOURCE_LABELS[row.source] || row.source;
    identity.append(name, tag, badge);

    const masked = document.createElement("span");
    masked.className = "masked";
    masked.textContent = row.masked || (guide.isToken ? "未填写 Token" : "未配置 Cookie");

    head.append(identity, masked);

    // Control row: password input + show/hide + save + optional clear + login link + qr/guest
    const controls = document.createElement("div");
    controls.className = "card-controls";

    const inputWrap = document.createElement("div");
    inputWrap.className = "input-wrap";
    const input = document.createElement("input");
    input.type = "password";
    input.autocomplete = "off";
    input.className = "input";
    input.placeholder = row.manual_configured
      ? "已保存（留空不修改，粘贴新值可覆盖）"
      : guide.placeholder;
    input.value = "";
    input.setAttribute("aria-label", `${guide.label} ${guide.isToken ? "Token" : "Cookie"}`);

    const eyeBtn = createActionButton("显示", "ghost small", () => {
      const hidden = input.type === "password";
      input.type = hidden ? "text" : "password";
      eyeBtn.textContent = hidden ? "隐藏" : "显示";
    });
    inputWrap.append(input, eyeBtn);

    const btnGroup = document.createElement("div");
    btnGroup.className = "btn-group";

    const saveBtn = createActionButton("保存", "primary", async () => {
      const nextVal = input.value.trim();
      if (!nextVal) {
        showToast(
          row.manual_configured
            ? "未输入新内容；如需清除请点击「清除」按钮"
            : `请先粘贴 ${guide.isToken ? "Token" : "Cookie"} 内容`,
          true,
        );
        return;
      }
      saveBtn.disabled = true;
      try {
        const res = await bridge.apiPost("cookies/save_manual", {
          platform: row.platform,
          value: nextVal,
        });
        showToast(res.message || "已保存", !res.ok);
        if (res.platforms) renderPlatforms(res.platforms);
        if (res.settings) applySettings(res.settings);
      } catch (err) {
        showToast(`保存失败：${err}`, true);
      } finally {
        saveBtn.disabled = false;
      }
    });
    btnGroup.append(saveBtn);

    if (row.supports_qr) {
      btnGroup.append(createActionButton("扫码", "secondary", () => startBilibiliQr()));
    }
    if (row.supports_guest) {
      btnGroup.append(
        createActionButton("刷新访客", "secondary", async () => {
          try {
            const res = await bridge.apiPost("cookies/refresh_guest", {
              platform: row.platform,
            });
            showToast(res.message || "访客凭证已刷新", !res.ok);
            await loadStatus();
          } catch (err) {
            showToast(`刷新失败：${err}`, true);
          }
        }),
      );
    }
    if (guide.loginUrl) {
      const link = document.createElement("a");
      link.className = "btn link";
      link.href = guide.loginUrl;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      link.textContent = guide.isToken ? "Token ↗" : "登录页 ↗";
      btnGroup.append(link);
    }
    if (row.manual_configured || row.configured) {
      btnGroup.append(
        createActionButton("清除", "danger", async () => {
          try {
            const res = row.manual_configured
              ? await bridge.apiPost("cookies/save_manual", {
                  platform: row.platform,
                  value: "",
                })
              : await bridge.apiPost("cookies/clear", { platform: row.platform });
            showToast(res.message || "已清除", !res.ok);
            if (res.platforms) {
              renderPlatforms(res.platforms);
            } else {
              await loadStatus();
            }
          } catch (err) {
            showToast(`清除失败：${err}`, true);
          }
        }),
      );
    }

    controls.append(inputWrap, btnGroup);

    const tip = document.createElement("p");
    tip.className = "tip";
    tip.textContent = guide.tip;

    card.append(head, controls, tip);
    listEl.append(card);
  }
}

async function loadStatus() {
  try {
    const data = await bridge.apiGet("cookies/status");
    if (data.settings) applySettings(data.settings);
    renderPlatforms(Array.isArray(data.platforms) ? data.platforms : []);
  } catch (err) {
    showToast(`加载状态失败：${err}`, true);
  }
}

async function startBilibiliQr() {
  stopPolling();
  qrPanel.classList.remove("hidden");
  qrStatus.textContent = "正在生成二维码...";
  qrImage.removeAttribute("src");
  try {
    const res = await bridge.apiPost("cookies/bilibili/qr/start", {});
    if (!res.ok) {
      qrStatus.textContent = res.message || "二维码生成失败";
      return;
    }
    currentQrKey = res.qrcode_key;
    qrImage.src = res.qr_data_uri;
    qrStatus.textContent = "请使用 B站 App 扫码登录";

    pollTimer = setInterval(async () => {
      try {
        const poll = await bridge.apiGet("cookies/bilibili/qr/poll", {
          qrcode_key: currentQrKey,
        });
        qrStatus.textContent = poll.message || poll.status;
        if (poll.status === "success") {
          stopPolling();
          showToast("B站扫码登录成功");
          await loadStatus();
          setTimeout(() => qrPanel.classList.add("hidden"), 700);
        } else if (poll.status === "expired" || poll.status === "error") {
          stopPolling();
        }
      } catch (err) {
        qrStatus.textContent = String(err);
        stopPolling();
      }
    }, 2500);
  } catch (err) {
    qrStatus.textContent = `生成失败：${err}`;
  }
}

autoGuestEl.addEventListener("change", async () => {
  const prev = !autoGuestEl.checked;
  autoGuestEl.disabled = true;
  try {
    const res = await bridge.apiPost("cookies/save_manual", {
      settings: { auto_guest_cookie: autoGuestEl.checked },
    });
    showToast(res.message || "已保存", !res.ok);
    if (!res.ok) autoGuestEl.checked = prev;
  } catch (err) {
    autoGuestEl.checked = prev;
    showToast(`保存失败：${err}`, true);
  } finally {
    autoGuestEl.disabled = false;
  }
});

document.getElementById("refresh-btn").addEventListener("click", () => loadStatus());
document.getElementById("qr-refresh-btn").addEventListener("click", () => startBilibiliQr());
document.getElementById("qr-close-btn").addEventListener("click", () => {
  stopPolling();
  qrPanel.classList.add("hidden");
});

await bridge.ready();
await loadStatus();
