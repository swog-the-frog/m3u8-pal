(() => {
  const DEFAULT_RULES = [{ site: "x.com", pattern: "/pl/[^/]+\\.m3u8" }];

  // Enlarge the resource-timing buffer before anything loads, so early
  // entries are less likely to be evicted before observing starts.
  try {
    performance.setResourceTimingBufferSize(1000);
  } catch {
    // Older engines may not expose this; buffered entries still help.
  }

  const state = {
    regex: null,
    pageUrl: location.href,
    matches: new Map(), // url -> {url, firstSeen}
    observer: null,
    navTimer: null,
  };

  function ruleForHost(hostname, rules) {
    const host = hostname.toLowerCase();
    return rules.find((rule) => {
      const site = String(rule.site || "").trim().toLowerCase();
      return site && (host === site || host.endsWith("." + site));
    });
  }

  function compileRule(rules) {
    const rule = ruleForHost(location.hostname, rules || DEFAULT_RULES);
    if (!rule) return null;
    try {
      return new RegExp(rule.pattern);
    } catch {
      return null;
    }
  }

  function notify(message) {
    // Broadcast to extension pages (e.g. an open popup). Rejections just
    // mean nobody is listening right now, which is fine.
    try {
      Promise.resolve(chrome.runtime.sendMessage(message)).catch(() => {});
    } catch {
      // No receiver / messaging unavailable.
    }
  }

  function checkNavigation() {
    if (location.href !== state.pageUrl) {
      state.pageUrl = location.href;
      state.matches.clear();
      notify({ type: "matchesReset", pageUrl: location.href });
    }
  }

  function addEntry(entry) {
    if (!state.regex || !entry || !entry.name) return;
    if (!state.regex.test(entry.name)) return;
    if (!state.matches.has(entry.name)) {
      const match = { url: entry.name, firstSeen: Date.now() };
      state.matches.set(entry.name, match);
      notify({ type: "matchAdded", match });
    }
  }

  function startObserving(rules) {
    state.regex = compileRule(rules);
    if (state.observer) {
      state.observer.disconnect();
      state.observer = null;
    }
    state.matches.clear();
    notify({ type: "matchesReset", pageUrl: location.href });
    clearInterval(state.navTimer);
    state.navTimer = null;
    if (!state.regex) return;

    try {
      performance.setResourceTimingBufferSize(1000);
    } catch {
      // Older engines may not expose this; buffered entries still help.
    }

    // Entries already loaded before this script ran.
    for (const entry of performance.getEntriesByType("resource")) {
      addEntry(entry);
    }

    state.observer = new PerformanceObserver((list) => {
      checkNavigation();
      for (const entry of list.getEntries()) addEntry(entry);
    });
    state.observer.observe({ type: "resource", buffered: true });

    // SPA navigations produce no resource entries of their own.
    clearInterval(state.navTimer);
    state.navTimer = setInterval(checkNavigation, 1000);
  }

  chrome.runtime.onMessage.addListener((message, _sender, sendResponse) => {
    if (!message) return false;
    if (message.type === "removeMatch" && message.url) {
      state.matches.delete(message.url);
      return false;
    }
    if (message.type !== "listMatches") return false;
    checkNavigation();
    sendResponse({
      pageUrl: location.href,
      matches: [...state.matches.values()],
    });
    return false;
  });

  (async () => {
    const stored = await chrome.storage.local.get({ rules: DEFAULT_RULES });
    startObserving(stored.rules);
  })();

  chrome.storage.onChanged.addListener((changes, area) => {
    if (area === "local" && changes.rules) {
      startObserving(changes.rules.newValue || DEFAULT_RULES);
    }
  });
})();
