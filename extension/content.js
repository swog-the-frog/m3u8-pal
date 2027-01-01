(() => {
  const DEFAULT_RULES = [
    { site: "x.com", pattern: "/pl/[^/]+\\.m3u8|/tweet_video/[^/]+\\.mp4" },
  ];

  // Enlarge the resource-timing buffer before anything loads, so early
  // entries are less likely to be evicted before observing starts.
  try {
    performance.setResourceTimingBufferSize(5000);
  } catch {
    // Older engines may not expose this; buffered entries still help.
  }

  const state = {
    regex: null,
    pageUrl: location.href,
    matches: new Map(), // url -> {url, firstSeen}
    removedUrls: new Set(), // downloaded matches to keep hidden this session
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
      // SPA navigations (e.g. opening a post modal) keep the tab session;
      // retain captured matches instead of clearing them.
      state.pageUrl = location.href;
      notify({ type: "pageChanged", pageUrl: location.href });
    }
  }

  function addEntry(entry) {
    if (!state.regex || !entry || !entry.name) return;
    if (state.removedUrls.has(entry.name)) return;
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
    // Retain matches that still satisfy the (possibly new) rule instead
    // of clearing and rescanning only the resource buffer, which may no
    // longer contain older entries.
    const previous = [...state.matches.values()];
    state.matches.clear();
    if (state.regex) {
      for (const match of previous) {
        if (state.regex.test(match.url)) state.matches.set(match.url, match);
      }
    }
    notify({ type: "matchesReset", pageUrl: location.href });
    clearInterval(state.navTimer);
    state.navTimer = null;
    if (!state.regex) return;

    try {
      performance.setResourceTimingBufferSize(5000);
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
      state.removedUrls.add(message.url);
      return false;
    }
    if (message.type !== "listMatches") return false;
    checkNavigation();
    // Recover any buffered entries the observer callback may have missed.
    if (state.regex) {
      for (const entry of performance.getEntriesByType("resource")) {
        addEntry(entry);
      }
    }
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
