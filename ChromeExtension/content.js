(() => {
  if (window.__PDM_WEB_CLIPPER_LOADED__) {
    return;
  }
  window.__PDM_WEB_CLIPPER_LOADED__ = true;

  const PAGE_ENTER_TS = Date.now();
  const MAX_CONTENT_CHARS = 60000;
  const NOISE_SELECTOR = [
    "script",
    "style",
    "noscript",
    "iframe",
    "svg",
    "canvas",
    "nav",
    "header",
    "footer",
    "aside",
    "[role='navigation']",
    "[role='banner']",
    "[role='contentinfo']",
    "[aria-hidden='true']"
  ].join(",");

  function cleanText(raw) {
    if (!raw) return "";
    return raw
      .replace(/\r\n?/g, "\n")
      .replace(/[ \t\f\v]+/g, " ")
      .replace(/ *\n */g, "\n")
      .replace(/\n{3,}/g, "\n\n")
      .trim();
  }

  function pickMainContainer() {
    const candidates = [
      document.querySelector("article"),
      document.querySelector("main"),
      document.querySelector("[role='main']"),
      document.querySelector(".article-content, .post-content, .markdown-body, #content, .content")
    ].filter(Boolean);

    for (const el of candidates) {
      const len = (el.innerText || "").trim().length;
      if (len >= 120) {
        return el;
      }
    }
    return document.body || document.documentElement;
  }

  function extractCleanArticleText() {
    const root = pickMainContainer();
    if (!root) return "";
    const clone = root.cloneNode(true);
    try {
      const noisyNodes = clone.querySelectorAll(NOISE_SELECTOR);
      for (const node of noisyNodes) {
        node.remove();
      }
    } catch (_) {
      // 忽略个别自定义 DOM 节点的清理异常
    }
    const text = cleanText(clone.innerText || clone.textContent || "");
    if (text.length > MAX_CONTENT_CHARS) {
      return text.slice(0, MAX_CONTENT_CHARS);
    }
    return text;
  }

  function extractPayload() {
    const selectionObj = window.getSelection ? window.getSelection() : null;
    const selection = cleanText(selectionObj ? selectionObj.toString() : "");
    const content = extractCleanArticleText();
    const dwellSec = Math.max(0, Math.round((Date.now() - PAGE_ENTER_TS) / 1000));

    return {
      url: window.location.href || "",
      title: (document.title || "").trim(),
      selection,
      content,
      dwell_sec: dwellSec,
      source_app: "Google Chrome"
    };
  }

  chrome.runtime.onMessage.addListener((message, _sender, sendResponse) => {
    if (!message || !message.type) {
      return false;
    }
    if (message.type === "PDM_PING") {
      sendResponse({ ok: true });
      return false;
    }
    if (message.type !== "PDM_EXTRACT_PAGE") {
      return false;
    }
    try {
      sendResponse({ ok: true, data: extractPayload() });
    } catch (err) {
      sendResponse({
        ok: false,
        error: err instanceof Error ? err.message : String(err)
      });
    }
    return true;
  });

  // 信息流交互精准感知（每张卡片独立队列防漏 + 同标题 10 分钟防重 + 0% 空闲 CPU）：
  // 连续快速展开 3 个帖子时，每张卡片各自独立 0.8s 延迟捕获，绝不互相覆盖取消！
  const cardTimers = new WeakMap();
  const capturedTitleAt = new Map(); // normalizedTitle -> timestampMs
  const EXPAND_OR_COMMENT_RE = /(阅读全文|展开全文|展开|查看全部|条评论|评论|查看回复|全部回答|Show more|Read more|Comments)/i;
  const CARD_SELECTORS = [
    ".ContentItem",
    ".Card.TopstoryItem",
    "article",
    "[role='article']",
    "[role='dialog']",
    ".Modal-inner",
    ".feed-card",
    ".post-item",
    ".bili-video-card",
    ".reply-list",
    ".comment-list"
  ].join(",");

  function findFocusedCard(targetEl) {
    if (!targetEl || !targetEl.closest) return null;
    const dialogs = Array.from(document.querySelectorAll("[role='dialog'], .Modal-inner, .Comments-container"))
      .filter((el) => el.offsetParent !== null && (el.innerText || "").trim().length >= 60);
    if (dialogs.length > 0) {
      const topDialog = dialogs[dialogs.length - 1];
      if (topDialog.contains(targetEl)) {
        return topDialog;
      }
    }
    return targetEl.closest(CARD_SELECTORS);
  }

  function extractCardTitle(cardEl) {
    if (!cardEl) return "";
    const titleEl = cardEl.querySelector("h1, h2, h3, .ContentItem-title, .QuestionHeader-title, [class*='title' i], a[data-za-detail-view-element_name='Title']");
    const raw = titleEl ? cleanText(titleEl.innerText || titleEl.textContent || "") : "";
    if (raw && raw.length >= 4) {
      return raw.slice(0, 120);
    }
    const firstLine = cleanText(cardEl.innerText || "").split("\n")[0] || "";
    return firstLine.slice(0, 80);
  }

  function extractCardText(cardEl) {
    if (!cardEl) return "";
    const clone = cardEl.cloneNode(true);
    try {
      clone.querySelectorAll(NOISE_SELECTOR).forEach((n) => n.remove());
    } catch (_) {}
    return cleanText(clone.innerText || clone.textContent || "").slice(0, 20000);
  }

  document.addEventListener("click", (ev) => {
    const url = window.location.href || "";
    if (!/^https?:\/\//i.test(url)) return;
    const target = ev.target && ev.target.nodeType === 1 ? ev.target : null;
    if (!target) return;

    const btnText = cleanText(target.innerText || target.getAttribute("aria-label") || "").slice(0, 40);
    const isExpandOrComment = EXPAND_OR_COMMENT_RE.test(btnText);
    const card = findFocusedCard(target);
    if (!card && !isExpandOrComment) return;

    // 按具体卡片元素独立调度计时器，连续展开多条帖子互不干扰、1 条不漏
    const keyEl = card || document.body;
    const prevTimer = cardTimers.get(keyEl);
    if (prevTimer) clearTimeout(prevTimer);

    const tid = setTimeout(async () => {
      cardTimers.delete(keyEl);
      try {
        const stored = await chrome.storage.local.get(["autoRecordEnabled", "lastProject"]);
        if (!stored || !stored.autoRecordEnabled) return;

        let focusEl = card;
        if (isExpandOrComment) {
          const openDialogs = Array.from(document.querySelectorAll("[role='dialog'], .Modal-inner, .Comments-container"))
            .filter((el) => el.offsetParent !== null && (el.innerText || "").trim().length >= 60);
          if (openDialogs.length > 0 && (!card || !card.contains(openDialogs[openDialogs.length - 1]))) {
            focusEl = openDialogs[openDialogs.length - 1];
          }
        }
        if (!focusEl) return;

        const cardText = extractCardText(focusEl);
        if (!cardText || cardText.length < 40) return;

        const cardTitle = extractCardTitle(focusEl) || (document.title || "").trim();
        const dedupKey = `${url}|${cardTitle.slice(0, 60)}`;
        const nowMs = Date.now();
        const lastAt = capturedTitleAt.get(dedupKey) || 0;
        if (nowMs - lastAt < 10 * 60 * 1000 && cardText.length < 300) {
          return;
        }
        capturedTitleAt.set(dedupKey, nowMs);

        const payload = {
          url,
          title: cardTitle.slice(0, 140),
          content: cardText,
          selection: "",
          dwell_sec: Math.max(1, Math.round((nowMs - PAGE_ENTER_TS) / 1000)),
          project: (stored.lastProject || "").trim() || "未分类",
          source_app: "Google Chrome"
        };
        chrome.runtime.sendMessage({ type: "PDM_SEND_CLIP", payload }, () => {
          void chrome.runtime.lastError;
        });
      } catch (_) {
        // 静默无痕忽略
      }
    }, 800);
    cardTimers.set(keyEl, tid);
  }, true);
})();
