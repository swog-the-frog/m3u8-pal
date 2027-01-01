const DEFAULT_RULES = [
  { site: "x.com", pattern: "/pl/[^/]+\\.m3u8|/tweet_video/[^/]+\\.mp4" },
];
const DEFAULT_COMPANION = "http://127.0.0.1:8765";

const rulesEl = document.getElementById("rules");
const companionEl = document.getElementById("companionUrl");
const statusEl = document.getElementById("status");

function setStatus(text, isError = false) {
  statusEl.textContent = text;
  statusEl.className = isError ? "error" : "";
}

function normalizeSite(raw) {
  const value = String(raw || "").trim().toLowerCase();
  if (!value) return "";
  try {
    if (value.includes("://")) return new URL(value).hostname;
  } catch {
    return "";
  }
  return value.split("/")[0].split(":")[0].replace(/^\*\./, "").replace(/^\./, "");
}

function addRuleRow(rule = { site: "", pattern: "" }) {
  const tr = document.createElement("tr");

  const siteTd = document.createElement("td");
  const siteInput = document.createElement("input");
  siteInput.className = "site";
  siteInput.placeholder = "x.com";
  siteInput.value = rule.site || "";
  siteTd.appendChild(siteInput);

  const patternTd = document.createElement("td");
  const patternInput = document.createElement("input");
  patternInput.className = "pattern";
  patternInput.placeholder = "/pl/[^/]+\\.m3u8|/tweet_video/[^/]+\\.mp4";
  patternInput.value = rule.pattern || "";
  patternTd.appendChild(patternInput);

  const removeTd = document.createElement("td");
  const removeBtn = document.createElement("button");
  removeBtn.type = "button";
  removeBtn.textContent = "Remove";
  removeBtn.addEventListener("click", () => tr.remove());
  removeTd.appendChild(removeBtn);

  tr.append(siteTd, patternTd, removeTd);
  rulesEl.appendChild(tr);
}

document.getElementById("addRule").addEventListener("click", () => addRuleRow());

document.getElementById("save").addEventListener("click", async () => {
  const companionUrl = companionEl.value.trim().replace(/\/+$/, "") || DEFAULT_COMPANION;
  try {
    const parsed = new URL(companionUrl);
    if (!["http:", "https:"].includes(parsed.protocol)) throw new Error("bad protocol");
  } catch {
    setStatus(`Companion URL is not valid: ${companionEl.value}`, true);
    return;
  }

  const validRules = [];
  const ignored = [];
  for (const tr of rulesEl.querySelectorAll("tr")) {
    const site = normalizeSite(tr.querySelector(".site").value);
    const pattern = tr.querySelector(".pattern").value.trim();
    if (!site && !pattern) continue;
    if (!site || !pattern) {
      ignored.push(site || "(no site)");
      continue;
    }
    try {
      new RegExp(pattern);
      validRules.push({ site, pattern });
    } catch {
      ignored.push(site);
    }
  }

  await chrome.storage.local.set({ rules: validRules, companionUrl });
  companionEl.value = companionUrl;
  setStatus(
    ignored.length
      ? `Saved. Ignored invalid/incomplete rule(s) for: ${ignored.join(", ")}`
      : "Saved.",
    ignored.length > 0,
  );
});

(async () => {
  const stored = await chrome.storage.local.get({
    rules: DEFAULT_RULES,
    companionUrl: DEFAULT_COMPANION,
  });
  const initialRules = Array.isArray(stored.rules) ? stored.rules : DEFAULT_RULES;
  if (initialRules.length) {
    for (const rule of initialRules) addRuleRow(rule);
  } else {
    addRuleRow();
  }
  companionEl.value = stored.companionUrl || DEFAULT_COMPANION;
})();
