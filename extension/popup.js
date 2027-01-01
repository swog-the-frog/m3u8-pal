const DEFAULT_COMPANION = "http://127.0.0.1:8765";

const healthEl = document.getElementById("health");
const listEl = document.getElementById("list");
const emptyEl = document.getElementById("empty");
const jobsEl = document.getElementById("jobs");
const sendBtn = document.getElementById("send");
const selectedCountEl = document.getElementById("selectedCount");

let companionBase = DEFAULT_COMPANION;
const jobs = new Map(); // id -> job UI state
let activeTabId = null;
let knownPageUrl = null;
const seenUrls = new Set();
const downloadedUrls = new Set();
let previewObserver = null;
let popupStateReady = false;
let popupStateSaveTimer = null;

function truncateMiddle(text, max = 76) {
  if (text.length <= max) return text;
  const half = Math.floor((max - 3) / 2);
  return text.slice(0, half) + "…" + text.slice(-half);
}

function updateSendState() {
  const count = listEl.querySelectorAll(".pick:checked").length;
  selectedCountEl.textContent = `${count} selected`;
  sendBtn.disabled = count === 0;
  schedulePopupStateSave();
}

function popupStateKey() {
  return activeTabId == null ? null : `popupState:${activeTabId}`;
}

function hostnameOf(url) {
  try {
    return new URL(url).hostname;
  } catch {
    return null;
  }
}

function schedulePopupStateSave() {
  if (!popupStateReady) return;
  clearTimeout(popupStateSaveTimer);
  popupStateSaveTimer = setTimeout(() => {
    void savePopupState();
  }, 150);
}

async function savePopupState() {
  const key = popupStateKey();
  if (!key || !popupStateReady) return;

  const checkedUrls = [...listEl.querySelectorAll(".pick:checked")]
    .map((input) => input.closest(".row")?.dataset.url)
    .filter(Boolean);

  let anchorUrl = null;
  let anchorOffset = 0;
  for (const row of listEl.querySelectorAll(".row")) {
    if (row.offsetTop + row.offsetHeight > listEl.scrollTop) {
      anchorUrl = row.dataset.url;
      anchorOffset = row.offsetTop - listEl.scrollTop;
      break;
    }
  }

  try {
    await chrome.storage.session.set({
      [key]: {
        pageUrl: knownPageUrl,
        checkedUrls,
        anchorUrl,
        anchorOffset,
        scrollTop: listEl.scrollTop,
      },
    });
  } catch {
    // Session storage unavailable; state just won't persist.
  }
}

async function restorePopupState() {
  const key = popupStateKey();
  if (!key) return;

  let stored;
  try {
    stored = (await chrome.storage.session.get(key))[key];
  } catch {
    stored = null;
  }

  const storedHost = hostnameOf(stored?.pageUrl);
  const currentHost = hostnameOf(knownPageUrl);
  if (!stored || (storedHost && currentHost && storedHost !== currentHost)) {
    popupStateReady = true;
    return;
  }

  const checked = new Set(stored.checkedUrls || []);
  for (const row of listEl.querySelectorAll(".row")) {
    const checkbox = row.querySelector(".pick");
    if (checkbox) checkbox.checked = checked.has(row.dataset.url);
  }
  updateSendState();
  popupStateReady = true;

  requestAnimationFrame(() => {
    let restored = false;
    if (stored.anchorUrl) {
      const anchorRow = [...listEl.querySelectorAll(".row")].find(
        (row) => row.dataset.url === stored.anchorUrl,
      );
      if (anchorRow) {
        listEl.scrollTop = anchorRow.offsetTop - (stored.anchorOffset || 0);
        restored = true;
      }
    }
    if (!restored && typeof stored.scrollTop === "number") {
      listEl.scrollTop = stored.scrollTop;
    }
  });
}

async function checkHealth() {
  try {
    const res = await fetch(`${companionBase}/health`);
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    healthEl.textContent = "companion: connected";
    healthEl.className = "ok";
  } catch {
    healthEl.textContent = "companion: unreachable";
    healthEl.className = "bad";
  }
}

/**
 * Lazily play a native looping preview for a row.
 *
 * The playlist URL is assigned only once the row becomes visible after
 * the popup opens (never during capture on the page), and playback
 * pauses when the row scrolls out of view. Browsers without native
 * HLS playback simply leave the placeholder; the row stays selectable.
 */
function togglePreview(row, isVisible) {
  const video = row.querySelector("video.thumb");
  if (!video) return;
  if (isVisible) {
    if (!video.dataset.srcSet) {
      video.src = row.dataset.url;
      video.dataset.srcSet = "1";
    }
    video.play().catch(() => {
      video.setAttribute("aria-label", "no preview");
    });
  } else {
    video.pause();
  }
}

function ensurePreviewObserver() {
  if (!previewObserver) {
    previewObserver = new IntersectionObserver((entries) => {
      for (const entry of entries) {
        togglePreview(entry.target, entry.isIntersecting);
      }
    });
  }
  return previewObserver;
}

/**
 * Hide a match row after its download completed. The URL stays in
 * downloadedUrls for this popup session (until the page changes), is
 * removed from the content script's capture map, and so does not
 * reappear on reconcile or popup reopen for the same page.
 */
function removeMatchRow(url) {
  if (!url) return;
  downloadedUrls.add(url);
  seenUrls.delete(url);
  for (const row of [...listEl.querySelectorAll(".row")]) {
    if (row.dataset.url === url) {
      previewObserver?.unobserve(row);
      row.remove();
    }
  }
  if (!seenUrls.size) emptyEl.style.display = "";
  updateSendState();
  if (activeTabId != null) {
    try {
      Promise.resolve(
        chrome.tabs.sendMessage(activeTabId, { type: "removeMatch", url }),
      ).catch(() => {});
    } catch {
      // Content script may be gone; local suppression still applies.
    }
  }
}

/** Append one match row (deduped by URL). Returns true if appended. */
function appendMatch(match) {
  if (!match?.url || seenUrls.has(match.url) || downloadedUrls.has(match.url)) return false;
  seenUrls.add(match.url);

  const row = document.createElement("div");
  row.className = "row";
  row.dataset.url = match.url;

  const checkbox = document.createElement("input");
  checkbox.type = "checkbox";
  checkbox.className = "pick";
  checkbox.addEventListener("change", updateSendState);
  // Clicking anywhere else on the row toggles the checkbox too.
  // (Clicks on the checkbox itself are handled natively above.)
  row.addEventListener("click", (event) => {
    if (event.target !== checkbox) {
      event.preventDefault();
      checkbox.click();
    }
  });

  const video = document.createElement("video");
  video.className = "thumb";
  video.muted = true;
  video.loop = true;
  video.playsInline = true;
  video.preload = "none";
  video.setAttribute("aria-label", "loading preview…");
  video.addEventListener(
    "error",
    () => video.setAttribute("aria-label", "no preview"),
    { once: true },
  );

  const meta = document.createElement("div");
  meta.className = "meta";
  const urlEl = document.createElement("div");
  urlEl.className = "url";
  urlEl.textContent = truncateMiddle(match.url);
  urlEl.title = match.url;
  const timeEl = document.createElement("div");
  timeEl.className = "time";
  timeEl.textContent = new Date(match.firstSeen).toLocaleTimeString();
  meta.append(urlEl, timeEl);

  const openBtn = document.createElement("button");
  openBtn.type = "button";
  openBtn.className = "openBtn";
  openBtn.textContent = "Open ↗";
  openBtn.title = "Open playlist in a new tab";
  openBtn.setAttribute("aria-label", "Open playlist in a new tab");
  openBtn.addEventListener("click", (event) => {
    // Don't let the row-click handler toggle the checkbox too.
    event.stopPropagation();
    event.preventDefault();
    window.open(match.url, "_blank", "noopener");
  });

  row.append(checkbox, video, meta, openBtn);
  listEl.appendChild(row);
  ensurePreviewObserver().observe(row);
  emptyEl.style.display = "none";
  updateSendState();
  return true;
}

/**
 * Reconcile the list with a content-script snapshot: drop rows no
 * longer present, append anything new.
 */
function syncMatches(matches, pageUrl) {
  // Matches are retained across SPA navigations, so a page change just
  // updates the known URL; the diff below adds/removes rows as needed.
  if (pageUrl) knownPageUrl = pageUrl;

  const incoming = new Set((matches || []).map((match) => match.url));
  for (const row of [...listEl.querySelectorAll(".row")]) {
    if (!incoming.has(row.dataset.url)) {
      previewObserver?.unobserve(row);
      row.remove();
      seenUrls.delete(row.dataset.url);
    }
  }
  for (const match of matches || []) {
    appendMatch(match);
  }
  emptyEl.style.display = seenUrls.size ? "none" : "";
  updateSendState();
}

async function syncFromContent() {
  if (activeTabId == null) return;
  let response;
  try {
    response = await chrome.tabs.sendMessage(activeTabId, { type: "listMatches" });
  } catch {
    return; // No content script on this tab (yet); keep showing what we have.
  }
  if (!response) return;
  syncMatches(response.matches || [], response.pageUrl);
}

// Live updates pushed by the content script as new matches arrive while
// scrolling. Filtered to the tab this popup is showing.
chrome.runtime.onMessage.addListener((message, sender) => {
  if (activeTabId == null || sender.tab?.id !== activeTabId) return false;
  if (message?.type === "matchAdded" && message.match) {
    appendMatch(message.match);
  } else if (message?.type === "matchesReset" || message?.type === "pageChanged") {
    // Content retains matches across navigations/rule changes; reconcile
    // from its snapshot instead of clearing the list.
    void syncFromContent();
  }
  return false;
});

function createJobRow(url) {
  const el = document.createElement("div");
  el.className = "job";

  const statusEl = document.createElement("div");
  statusEl.className = "status";
  statusEl.textContent = "queued…";

  const urlEl = document.createElement("div");
  urlEl.className = "file";
  urlEl.textContent = truncateMiddle(url);
  urlEl.title = url;

  const errorEl = document.createElement("div");
  errorEl.className = "error";

  const downloadBtn = document.createElement("button");
  downloadBtn.textContent = "Save file…";
  downloadBtn.style.display = "none";

  const cancelBtn = document.createElement("button");
  cancelBtn.type = "button";
  cancelBtn.className = "cancelBtn";
  cancelBtn.textContent = "×";
  cancelBtn.title = "Cancel this job and delete any file on the companion";
  cancelBtn.setAttribute("aria-label", "Cancel job");

  el.append(statusEl, urlEl, errorEl, downloadBtn, cancelBtn);
  jobsEl.prepend(el);
  return { el, statusEl, errorEl, downloadBtn, cancelBtn, timer: null, file: null, url };
}

function watchDownload(job, downloadId) {
  const listener = (delta) => {
    if (delta.id !== downloadId || !delta.state) return;
    if (delta.state.current === "complete") {
      chrome.downloads.onChanged.removeListener(listener);
      job.el.remove();
      removeMatchRow(job.url);
    } else if (delta.state.current === "interrupted") {
      chrome.downloads.onChanged.removeListener(listener);
      job.statusEl.textContent = "download interrupted — you can try again";
      job.downloadBtn.disabled = false;
    }
  };
  chrome.downloads.onChanged.addListener(listener);
}

function startBrowserDownload(job) {
  job.downloadBtn.disabled = true;
  job.statusEl.textContent = "downloading…";
  // No filename: specifying one anchors the save dialog to the default
  // Downloads folder. Omitting it lets Edge remember the last folder;
  // the companion's Content-Disposition still prefills the filename.
  chrome.downloads.download(
    {
      url: `${companionBase}/jobs/${job.id}/file`,
      saveAs: true,
    },
    (downloadId) => {
      if (chrome.runtime.lastError || downloadId == null) {
        job.statusEl.textContent = "download could not start";
        job.errorEl.textContent = chrome.runtime.lastError?.message || "";
        job.downloadBtn.disabled = false;
        return;
      }
      watchDownload(job, downloadId);
    },
  );
}

async function cancelJob(job) {
  job.cancelBtn.disabled = true;
  job.statusEl.textContent = "cancelling…";
  job.errorEl.textContent = "";
  try {
    const res = await fetch(`${companionBase}/jobs/${job.id}/cancel`, {
      method: "POST",
    });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    // The companion has stopped the job and deleted any staged file.
    job.el.remove();
  } catch (err) {
    job.statusEl.textContent = "cancel failed";
    job.errorEl.textContent = err.message || String(err);
    job.cancelBtn.disabled = false;
  }
}

function pollJob(job) {
  const tick = async () => {
    try {
      const res = await fetch(`${companionBase}/jobs/${job.id}`);
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const data = await res.json();
      job.file = data.file;

      if (data.downloaded) {
        clearInterval(job.timer);
        job.el.remove();
        removeMatchRow(job.url);
      } else if (data.status === "done") {
        job.statusEl.textContent = "done";
        job.downloadBtn.disabled = false;
        job.downloadBtn.style.display = "";
        clearInterval(job.timer);
      } else if (data.status === "failed") {
        job.statusEl.textContent = "failed";
        job.errorEl.textContent = data.error || "";
        job.cancelBtn.title = "Remove this job row";
        job.cancelBtn.setAttribute("aria-label", "Remove job row");
        clearInterval(job.timer);
      } else {
        job.statusEl.textContent = "running…";
      }
    } catch (err) {
      job.statusEl.textContent = "companion unreachable while polling";
      job.errorEl.textContent = err.message || String(err);
      clearInterval(job.timer);
    }
  };

  tick();
  job.timer = setInterval(tick, 2000);
}

async function sendSelected() {
  const urls = [...listEl.querySelectorAll(".pick:checked")].map(
    (input) => input.closest(".row").dataset.url,
  );
  sendBtn.disabled = true;

  for (const url of urls) {
    const job = createJobRow(url);
    try {
      const res = await fetch(`${companionBase}/download`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ url }),
      });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const data = await res.json();
      job.id = data.id;
      jobs.set(data.id, job);
      job.downloadBtn.addEventListener("click", () => startBrowserDownload(job));
      job.cancelBtn.addEventListener("click", () => cancelJob(job));
      pollJob(job);
    } catch (err) {
      job.statusEl.textContent = "could not send to companion";
      job.errorEl.textContent = err.message || String(err);
    }
  }
  updateSendState();
}

sendBtn.addEventListener("click", sendSelected);

(async () => {
  const stored = await chrome.storage.local.get({ companionUrl: DEFAULT_COMPANION });
  companionBase = String(stored.companionUrl || DEFAULT_COMPANION).replace(/\/+$/, "");
  await checkHealth();
  const [tab] = await chrome.tabs.query({ active: true, lastFocusedWindow: true });
  activeTabId = tab?.id ?? null;
  await syncFromContent();
  await restorePopupState();
  listEl.addEventListener("scroll", schedulePopupStateSave, { passive: true });
  window.addEventListener("pagehide", () => {
    clearTimeout(popupStateSaveTimer);
    void savePopupState();
  });
  // Reconcile periodically in case a pushed update was missed.
  setInterval(syncFromContent, 3000);
})();
