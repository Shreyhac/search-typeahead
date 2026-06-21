// Search Typeahead frontend.
// - debounced /suggest calls (avoids a request per keystroke)
// - keyboard navigation (Up/Down/Enter/Escape)
// - submit via Enter or the Search button -> POST /search -> show dummy response
// - trending list + live metrics polled periodically
// - loading (spinner) + error states, stale-response guarding via AbortController

const $ = (id) => document.getElementById(id);
const input = $("searchInput");
const searchBtn = $("searchBtn");
const clearBtn = $("clearBtn");
const spinner = $("spinner");
const list = $("suggestions");
const resultBox = $("resultBox");
const resultMsg = $("resultMsg");
const resultSub = $("resultSub");
const trendingList = $("trendingList");
const modeBasic = $("modeBasic");
const modeTrending = $("modeTrending");

const DEBOUNCE_MS = 140;
let debounceTimer = null;
let activeIndex = -1;
let currentSuggestions = [];
let inFlight = null; // AbortController for the latest /suggest
let currentMode = "basic";

function setMode(mode) {
  currentMode = mode;
  const trending = mode === "trending";
  modeTrending.classList.toggle("active", trending);
  modeBasic.classList.toggle("active", !trending);
  modeTrending.setAttribute("aria-selected", String(trending));
  modeBasic.setAttribute("aria-selected", String(!trending));
  if (input.value.trim()) fetchSuggestions();
}

function escapeHtml(s) {
  return s.replace(/[&<>"']/g, (c) => (
    { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]
  ));
}

function fmt(n) {
  return Number(n).toLocaleString();
}

const SEARCH_SVG =
  '<svg class="s-icon" viewBox="0 0 24 24" width="15" height="15"><circle cx="11" cy="11" r="7" fill="none" stroke="currentColor" stroke-width="2"/><line x1="16.5" y1="16.5" x2="21" y2="21" stroke="currentColor" stroke-width="2" stroke-linecap="round"/></svg>';

function renderSuggestions(prefix, suggestions) {
  currentSuggestions = suggestions;
  activeIndex = -1;
  if (!prefix) {
    list.hidden = true;
    list.innerHTML = "";
    return;
  }
  if (!suggestions.length) {
    list.innerHTML = `<li class="no-match">No matches for “${escapeHtml(prefix)}”</li>`;
    list.hidden = false;
    return;
  }
  list.innerHTML = suggestions.map((s, i) => {
    const q = s.query;
    const matched = q.toLowerCase().startsWith(prefix.toLowerCase());
    const qHtml = matched
      ? `<mark>${escapeHtml(q.slice(0, prefix.length))}</mark>${escapeHtml(q.slice(prefix.length))}`
      : escapeHtml(q);
    const badge = s.score !== undefined
      ? `<span class="badge score">★ ${s.score}</span>`
      : `<span class="badge">${fmt(s.count)}</span>`;
    return `<li role="option" data-index="${i}">
              ${SEARCH_SVG}
              <span class="q">${qHtml}</span>
              ${badge}
            </li>`;
  }).join("");
  list.hidden = false;

  list.querySelectorAll("li[data-index]").forEach((li) => {
    li.addEventListener("mousedown", (e) => {
      e.preventDefault();
      chooseSuggestion(Number(li.dataset.index));
    });
  });
}

function chooseSuggestion(idx) {
  if (idx < 0 || idx >= currentSuggestions.length) return;
  input.value = currentSuggestions[idx].query;
  list.hidden = true;
  submitSearch();
}

async function fetchSuggestions() {
  const q = input.value.trim();
  clearBtn.hidden = !q;
  if (!q) {
    renderSuggestions("", []);
    spinner.hidden = true;
    return;
  }
  if (inFlight) inFlight.abort();
  inFlight = new AbortController();
  spinner.hidden = false;
  try {
    const res = await fetch(`/suggest?q=${encodeURIComponent(q)}&mode=${currentMode}`, { signal: inFlight.signal });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    spinner.hidden = true;
    renderSuggestions(q, data.suggestions);
  } catch (err) {
    if (err.name === "AbortError") return; // superseded by a newer keystroke
    spinner.hidden = true;
    list.innerHTML = `<li class="no-match">⚠ Couldn’t load suggestions</li>`;
    list.hidden = false;
  }
}

function onInput() {
  clearTimeout(debounceTimer);
  debounceTimer = setTimeout(fetchSuggestions, DEBOUNCE_MS);
}

function moveActive(delta) {
  if (list.hidden || !currentSuggestions.length) return;
  activeIndex = (activeIndex + delta + currentSuggestions.length) % currentSuggestions.length;
  const items = list.querySelectorAll("li[data-index]");
  items.forEach((li, i) => li.classList.toggle("active", i === activeIndex));
  if (items[activeIndex]) items[activeIndex].scrollIntoView({ block: "nearest" });
}

function onKeyDown(e) {
  switch (e.key) {
    case "ArrowDown": e.preventDefault(); moveActive(1); break;
    case "ArrowUp": e.preventDefault(); moveActive(-1); break;
    case "Enter":
      if (activeIndex >= 0) { e.preventDefault(); chooseSuggestion(activeIndex); }
      else submitSearch();
      break;
    case "Escape": list.hidden = true; activeIndex = -1; break;
  }
}

async function submitSearch() {
  const q = input.value.trim();
  if (!q) return;
  list.hidden = true;
  try {
    const res = await fetch("/search", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ query: q }),
    });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    resultMsg.textContent = data.message;
    resultSub.textContent = `recorded “${q}” · count updated in the data store`;
    resultBox.hidden = false;
    setTimeout(() => { refreshTrending(); refreshMetrics(); }, 400);
  } catch (err) {
    resultMsg.textContent = "Search failed";
    resultSub.textContent = "could not reach the backend";
    resultBox.hidden = false;
  }
}

async function refreshTrending() {
  try {
    const res = await fetch("/trending?k=10");
    const data = await res.json();
    if (!data.trending.length) {
      trendingList.innerHTML = `<li class="empty">No trending data yet — search a few things to see this fill up.</li>`;
      return;
    }
    trendingList.innerHTML = data.trending.map((t, i) => `
      <li data-q="${escapeHtml(t.query)}">
        <span class="rank">${i + 1}</span>
        <span class="t-query">${escapeHtml(t.query)}</span>
        <span class="t-meta">
          <span class="t-chip">${fmt(t.count)} all-time</span>
          <span class="t-chip hot">↑ ${t.recent_score}</span>
        </span>
      </li>`).join("");
    trendingList.querySelectorAll("li[data-q]").forEach((li) => {
      li.addEventListener("click", () => {
        input.value = li.dataset.q;
        input.focus();
        fetchSuggestions();
      });
    });
  } catch (err) { /* keep existing list */ }
}

async function refreshMetrics() {
  try {
    const s = await (await fetch("/stats")).json();
    $("mHit").textContent = (s.cache.overall_hit_rate * 100).toFixed(0) + "%";
    $("mLat").textContent = (s.suggest_latency.p95_ms ?? 0).toFixed(3) + " ms";
    const r = s.batch.write_reduction_ratio || 0;
    $("mReduction").textContent = r ? r.toFixed(0) + "×" : "—";
    $("mQueries").textContent = fmt(s.index.trie_queries);
  } catch (err) { /* leave as-is */ }
}

// wiring
input.addEventListener("input", onInput);
input.addEventListener("keydown", onKeyDown);
input.addEventListener("focus", () => { if (input.value.trim()) fetchSuggestions(); });
input.addEventListener("blur", () => setTimeout(() => (list.hidden = true), 120));
searchBtn.addEventListener("click", submitSearch);
clearBtn.addEventListener("click", () => { input.value = ""; input.focus(); fetchSuggestions(); });
modeBasic.addEventListener("click", () => setMode("basic"));
modeTrending.addEventListener("click", () => setMode("trending"));

refreshTrending();
refreshMetrics();
setInterval(refreshTrending, 5000);
setInterval(refreshMetrics, 5000);
