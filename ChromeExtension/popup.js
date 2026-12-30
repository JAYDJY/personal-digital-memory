const statusDot = document.getElementById("statusDot");
const statusText = document.getElementById("statusText");
const pageTitleEl = document.getElementById("pageTitle");
const pageUrlEl = document.getElementById("pageUrl");
const pagePreviewEl = document.getElementById("pagePreview");
const projectInput = document.getElementById("projectInput");
const selectionRow = document.getElementById("selectionRow");
const selectionOnlyCb = document.getElementById("selectionOnly");
const selectionLabel = document.getElementById("selectionLabel");
const autoRecordCb = document.getElementById("autoRecordCb");
const clipBtn = document.getElementById("clipBtn");
const feedbackEl = document.getElementById("feedback");

let currentPageData = null;
let localServiceHealthy = false;

function setFeedback(text, level = "") {
  feedbackEl.textContent = text;
  feedbackEl.className = level ? `message ${level}` : "message";
}

function updateButtonState() {
  clipBtn.disabled = !(localServiceHealthy && currentPageData);
}

async function checkHealth() {
  const res = await chrome.runtime.sendMessage({ type: "PDM_CHECK_HEALTH" });
  if (res && res.ok) {
    localServiceHealthy = true;
    statusDot.className = "dot ok";
    statusText.textContent = `已连接 (${res.port || 18766})`;
  } else {
    localServiceHealthy = false;
    statusDot.className = "dot err";
    statusText.textContent = "本机服务未启动";
    setFeedback("请先打开「个人数字记忆.app」以启动本机 18766 接收服务。", "err");
  }
  updateButtonState();
}

async function loadSavedProject() {
  try {
    const stored = await chrome.storage.local.get(["lastProject", "autoRecordEnabled"]);
    if (stored && stored.lastProject) {
      projectInput.value = stored.lastProject;
    }
    if (autoRecordCb) {
      autoRecordCb.checked = Boolean(stored && stored.autoRecordEnabled);
    }
  } catch (_) {
    // 忽略存储读取异常
  }
}

if (autoRecordCb) {
  autoRecordCb.addEventListener("change", async () => {
    const enabled = Boolean(autoRecordCb.checked);
    try {
      await chrome.storage.local.set({ autoRecordEnabled: enabled });
      setFeedback(
        enabled
          ? "已开启自动记录：打开网页停留 5 秒将自动存入本机（自动跳过银行/登录页）。"
          : "已切换为手动剪藏模式（注重隐私，仅点击按钮时保存）。",
        enabled ? "ok" : "warn"
      );
    } catch (_) {
      // 忽略存储异常
    }
  });
}

async function extractFromActiveTab() {
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  if (!tab || !tab.id) {
    pageTitleEl.textContent = "未找到活动标签页";
    return;
  }

  const url = tab.url || "";
  if (!/^https?:\/\//i.test(url)) {
    pageTitleEl.textContent = tab.title || "内部页面不支持剪藏";
    pageUrlEl.textContent = url;
    pagePreviewEl.textContent = "仅支持 http / https 网页正文剪藏。";
    setFeedback("浏览器内部页面不会采集。", "warn");
    return;
  }

  let response = null;
  try {
    response = await chrome.tabs.sendMessage(tab.id, { type: "PDM_EXTRACT_PAGE" });
  } catch (_) {
    // 若页面在插件加载前打开，按需注入 content.js 再提取
    try {
      await chrome.scripting.executeScript({
        target: { tabId: tab.id },
        files: ["content.js"]
      });
      response = await chrome.tabs.sendMessage(tab.id, { type: "PDM_EXTRACT_PAGE" });
    } catch (injectErr) {
      pageTitleEl.textContent = tab.title || "无法读取该页面";
      pageUrlEl.textContent = url;
      setFeedback(`无法读取正文：${injectErr instanceof Error ? injectErr.message : String(injectErr)}`, "err");
      return;
    }
  }

  if (!response || !response.ok || !response.data) {
    pageTitleEl.textContent = tab.title || "正文提取失败";
    pageUrlEl.textContent = url;
    setFeedback("未能提取网页正文，请刷新页面后重试。", "err");
    return;
  }

  currentPageData = response.data;
  pageTitleEl.textContent = currentPageData.title || "(无标题网页)";
  pageUrlEl.textContent = currentPageData.url || url;

  const hasSelection = Boolean(currentPageData.selection && currentPageData.selection.length > 0);
  if (hasSelection) {
    selectionRow.style.display = "flex";
    selectionOnlyCb.checked = true;
    selectionLabel.textContent = `仅保存当前选中的文本（${currentPageData.selection.length} 字）`;
  }

  const previewSource = hasSelection
    ? currentPageData.selection
    : (currentPageData.content || "");
  pagePreviewEl.textContent = previewSource
    ? `${previewSource.slice(0, 140)}${previewSource.length > 140 ? "…" : ""}`
    : "（当前页面未检测到可读正文，将保存标题与链接）";

  updateButtonState();
}

clipBtn.addEventListener("click", async () => {
  if (!currentPageData || !localServiceHealthy) return;

  clipBtn.disabled = true;
  setFeedback("正在保存到本机知识库…", "");

  const project = (projectInput.value || "").trim() || "未分类";
  try {
    await chrome.storage.local.set({ lastProject: project === "未分类" ? "" : project });
  } catch (_) {
    // 忽略存储异常
  }

  const useSelectionOnly = Boolean(selectionOnlyCb.checked && currentPageData.selection);
  const payload = {
    url: currentPageData.url,
    title: currentPageData.title,
    content: useSelectionOnly ? currentPageData.selection : currentPageData.content,
    selection: currentPageData.selection || "",
    dwell_sec: currentPageData.dwell_sec || 0,
    project,
    source_app: "Google Chrome"
  };

  const res = await chrome.runtime.sendMessage({
    type: "PDM_SEND_CLIP",
    payload
  });

  if (!res || !res.ok) {
    setFeedback(`保存失败：${(res && res.error) || "未知错误"}`, "err");
    updateButtonState();
    return;
  }

  if (res.recorded) {
    setFeedback(`已保存到本地知识库（项目：${project}）`, "ok");
  } else if (res.deduplicated) {
    setFeedback("短期内已保存过相同正文，已自动去重。", "warn");
  } else if (res.skipped && res.privacy_reason) {
    setFeedback(`触发隐私保护规则，未入库（${res.privacy_reason}）。`, "warn");
  } else {
    setFeedback("未写入新记录。", "warn");
  }
  updateButtonState();
});

document.addEventListener("DOMContentLoaded", async () => {
  await Promise.all([loadSavedProject(), checkHealth(), extractFromActiveTab()]);
});
