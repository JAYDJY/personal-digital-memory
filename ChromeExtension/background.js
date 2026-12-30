const DEFAULT_ENDPOINT = "http://127.0.0.1:18766";
const REQUEST_TIMEOUT_MS = 4000;

async function fetchWithTimeout(url, options = {}, timeoutMs = REQUEST_TIMEOUT_MS) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    return await fetch(url, { ...options, signal: controller.signal });
  } finally {
    clearTimeout(timer);
  }
}

async function checkLocalHealth() {
  try {
    const resp = await fetchWithTimeout(`${DEFAULT_ENDPOINT}/health`, {
      method: "GET",
      cache: "no-store"
    });
    if (!resp.ok) {
      return { ok: false, error: `HTTP ${resp.status}` };
    }
    const data = await resp.json();
    return {
      ok: Boolean(data && data.ok),
      service: data.service || "pdm-web-clipper",
      port: data.port || 18766
    };
  } catch (err) {
    return {
      ok: false,
      error: err && err.name === "AbortError" ? "连接超时" : "无法连接本机服务"
    };
  }
}

async function sendClipToLocal(payload) {
  try {
    const resp = await fetchWithTimeout(`${DEFAULT_ENDPOINT}/clip`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json"
      },
      body: JSON.stringify(payload)
    });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) {
      return {
        ok: false,
        status: resp.status,
        error: data.error || `HTTP ${resp.status}`
      };
    }
    return data;
  } catch (err) {
    return {
      ok: false,
      error: err && err.name === "AbortError" ? "保存超时，请确认本机应用正在运行" : "本机服务未启动（127.0.0.1:18766）"
    };
  }
}

function setTabBadge(tabId, text, color) {
  if (!tabId) return;
  try {
    chrome.action.setBadgeText({ text: String(text || ""), tabId });
    if (color) {
      chrome.action.setBadgeBackgroundColor({ color, tabId });
    }
    if (chrome.action.setBadgeTextColor) {
      chrome.action.setBadgeTextColor({ color: "#ffffff", tabId });
    }
  } catch (_) {
    // 忽略徽章设置异常
  }
}

chrome.runtime.onMessage.addListener((message, sender, sendResponse) => {
  if (!message || !message.type) {
    return false;
  }

  const tabId = sender && sender.tab ? sender.tab.id : undefined;

  if (message.type === "PDM_CHECK_HEALTH") {
    checkLocalHealth().then(sendResponse);
    return true;
  }

  if (message.type === "PDM_SET_BADGE") {
    setTabBadge(tabId, message.text || "", message.color || "#d97706");
    sendResponse({ ok: true });
    return false;
  }

  if (message.type === "PDM_SEND_CLIP") {
    sendClipToLocal(message.payload || {}).then((res) => {
      if (tabId) {
        if (res && res.ok && (res.recorded || res.deduplicated)) {
          setTabBadge(tabId, "✓", "#16a34a");
        } else {
          setTabBadge(tabId, "✕", "#dc2626");
        }
      }
      sendResponse(res);
    });
    return true;
  }

  return false;
});

const tabTimers = new Map(); // tabId -> { timerId, remaining, url }
const savedUrlsByTab = new Map(); // tabId -> lastSavedUrl

function clearTabTimer(tabId) {
  const entry = tabTimers.get(tabId);
  if (entry && entry.timerId) {
    clearInterval(entry.timerId);
  }
  tabTimers.delete(tabId);
}

// 独立无状态页面正文提取函数（直接注入任意新/旧标签页运行，绝不受旧脚本残留影响）
function inlineExtractPageData() {
  const cleanText = (raw) => {
    if (!raw) return "";
    return String(raw)
      .replace(/\r\n?/g, "\n")
      .replace(/[ \t\f\v]+/g, " ")
      .replace(/ *\n */g, "\n")
      .replace(/\n{3,}/g, "\n\n")
      .trim();
  };
  const noiseSel = "script,style,noscript,iframe,svg,canvas,nav,header,footer,aside,[role='navigation'],[role='banner'],[role='contentinfo'],[aria-hidden='true']";
  const candidates = [
    document.querySelector("article"),
    document.querySelector("main"),
    document.querySelector("[role='main']"),
    document.querySelector(".article-content,.post-content,.markdown-body,#content,.content")
  ].filter(Boolean);
  let root = document.body || document.documentElement;
  for (const el of candidates) {
    if (((el.innerText || "").trim()).length >= 120) {
      root = el;
      break;
    }
  }
  let text = "";
  if (root) {
    const clone = root.cloneNode(true);
    try {
      clone.querySelectorAll(noiseSel).forEach((n) => n.remove());
    } catch (_) {}
    text = cleanText(clone.innerText || clone.textContent || "");
    if (text.length > 60000) text = text.slice(0, 60000);
  }
  const selObj = window.getSelection ? window.getSelection() : null;
  const selection = cleanText(selObj ? selObj.toString() : "");
  return {
    url: window.location.href || "",
    title: (document.title || "").trim(),
    content: text,
    selection,
    dwell_sec: 5,
    source_app: "Google Chrome"
  };
}

async function handleTabBadgeImmediately(tabId, url) {
  if (!tabId) return;
  let stored = null;
  try {
    stored = await chrome.storage.local.get(["autoRecordEnabled", "lastProject"]);
  } catch (_) {
    return;
  }
  if (!stored || !stored.autoRecordEnabled) {
    clearTabTimer(tabId);
    setTabBadge(tabId, "", "#d97706");
    return;
  }

  // 非 http/https（如 chrome://、edge://、新标签页、Chrome 应用店）0 延迟立刻亮红 ✕
  if (!url || !/^https?:\/\//i.test(url) || url.startsWith("https://chrome.google.com/webstore") || url.startsWith("https://chromewebstore.google.com")) {
    clearTabTimer(tabId);
    setTabBadge(tabId, "✕", "#dc2626");
    return;
  }

  // 若当前标签页该 URL 已经保存成功，保持绿 ✓
  if (savedUrlsByTab.get(tabId) === url) {
    setTabBadge(tabId, "✓", "#16a34a");
    return;
  }

  // 若已在对该 URL 倒计时，不重复重启
  const existing = tabTimers.get(tabId);
  if (existing && existing.url === url) {
    return;
  }

  clearTabTimer(tabId);
  let remaining = 5;
  setTabBadge(tabId, String(remaining), "#d97706");

  const project = (stored.lastProject || "").trim() || "未分类";
  const timerId = setInterval(async () => {
    try {
      const tab = await chrome.tabs.get(tabId);
      if (!tab || !tab.active) {
        return; // 切到后台时暂停倒数，切回前台自动继续
      }
      if (tab.url && tab.url !== url) {
        clearTabTimer(tabId);
        void handleTabBadgeImmediately(tabId, tab.url);
        return;
      }
    } catch (_) {
      clearTabTimer(tabId);
      return;
    }

    remaining -= 1;
    if (remaining > 0) {
      setTabBadge(tabId, String(remaining), "#d97706");
      return;
    }

    clearTabTimer(tabId);
    try {
      const results = await chrome.scripting.executeScript({
        target: { tabId },
        func: inlineExtractPageData
      });
      const data = results && results[0] ? results[0].result : null;
      if (!data || !data.url) {
        setTabBadge(tabId, "✕", "#dc2626");
        return;
      }
      data.project = project;
      const res = await sendClipToLocal(data);
      if (res && res.ok && (res.recorded || res.deduplicated)) {
        savedUrlsByTab.set(tabId, url);
        setTabBadge(tabId, "✓", "#16a34a");
      } else {
        setTabBadge(tabId, "✕", "#dc2626");
      }
    } catch (_) {
      setTabBadge(tabId, "✕", "#dc2626");
    }
  }, 1000);

  tabTimers.set(tabId, { timerId, remaining, url });
}

chrome.tabs.onRemoved.addListener((tabId) => {
  clearTabTimer(tabId);
  savedUrlsByTab.delete(tabId);
});

// 网页刚启动加载（loading）或加载完成（complete）或 SPA URL 变化立刻响应
chrome.tabs.onUpdated.addListener((tabId, changeInfo, tab) => {
  if (changeInfo.status === "loading" || changeInfo.status === "complete" || changeInfo.url) {
    if (tab && tab.active) {
      void handleTabBadgeImmediately(tabId, changeInfo.url || tab.url || "");
    }
  }
});

// 切换任意已打开的标签页时立刻开始倒计时（或亮红 ✕ / 绿 ✓）
chrome.tabs.onActivated.addListener(async ({ tabId }) => {
  try {
    const tab = await chrome.tabs.get(tabId);
    void handleTabBadgeImmediately(tabId, (tab && tab.url) || "");
  } catch (_) {
    // 忽略
  }
});

// 监听开关变更，立即对当前活动标签页生效
chrome.storage.onChanged.addListener(async (changes, area) => {
  if (area !== "local" || !changes.autoRecordEnabled) return;
  try {
    const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
    if (tab && tab.id) {
      if (changes.autoRecordEnabled.newValue) {
        savedUrlsByTab.delete(tab.id);
        void handleTabBadgeImmediately(tab.id, tab.url || "");
      } else {
        clearTabTimer(tab.id);
        setTabBadge(tab.id, "", "#d97706");
      }
    }
  } catch (_) {
    // 忽略
  }
});
