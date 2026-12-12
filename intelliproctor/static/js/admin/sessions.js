// Admin sessions list: newest first, verdict/live filters, search, and live updates.
import { $, $$, h, setText } from "../lib/dom.js";
import { formatClock, formatDay, formatDuration, SEVERITY_LABEL, VERDICT_LABEL } from "../lib/format.js";
import { adminFetch } from "./http.js";
import { connectLive } from "./live.js";

const state = { sessions: new Map(), filter: "all", query: "", loaded: false, error: null };
const tbody = $("#rows");

// ---------------------------------------------------------------- cells

function lengthMs(s, now = Date.now()) {
  if (!s.started_at) return null;
  const end = s.ended_at ? Date.parse(s.ended_at) : now;
  return Math.max(0, end - Date.parse(s.started_at));
}

function startedCell(s) {
  const at = s.started_at || s.created_at;
  return h("td", {},
    h("span", { class: "mono" }, formatClock(at)),
    h("span", { class: "sub" }, s.started_at ? formatDay(at) : `${formatDay(at)}, not started`));
}

function statusCell(s) {
  if (s.status === "live") {
    return h("td", {},
      h("span", { class: "status status--live" }, h("span", { class: "status__pulse", "aria-hidden": "true" }), "Live"),
      h("span", { class: "sub" }, s.phase === "exam" ? "In the exam" : "Checking in"));
  }
  return h("td", {},
    h("span", { class: "status status--ended" }, s.status === "completed" ? "Submitted" : "Ended early"));
}

function eventsCell(s) {
  if (!s.event_count) return h("td", {}, h("span", { class: "events__none" }, "None"));
  const counts = s.severity_counts || {};
  const parts = ["high", "medium", "low"]
    .filter((level) => counts[level])
    .map((level) => h("span", { class: `sev sev--${level}`, title: `${counts[level]} ${SEVERITY_LABEL[level].toLowerCase()}` },
      String(counts[level]), h("span", { class: "visually-hidden" }, ` ${SEVERITY_LABEL[level].toLowerCase()}`)));
  return h("td", {},
    h("span", { class: "events" },
      h("span", { class: "events__total mono" }, String(s.event_count),
        h("span", { class: "visually-hidden" }, s.event_count === 1 ? " event:" : " events:")),
      parts));
}

function integrityCell(s) {
  const fill = h("span", { class: "integrity__fill" });
  fill.style.width = `${Math.max(0, Math.min(100, s.integrity_score))}%`;
  return h("td", {},
    h("span", { class: "integrity", title: "Ticks mark 70 (review) and 90 (clean)" },
      h("span", { class: "integrity__score mono" }, String(s.integrity_score),
        h("span", { class: "visually-hidden" }, " out of 100")),
      h("span", { class: "integrity__bar", "aria-hidden": "true" }, fill)));
}

function verdictCell(s) {
  return h("td", {},
    h("span", { class: "verdict-cell" },
      h("span", { class: `verdict verdict--${s.verdict}` }, VERDICT_LABEL[s.verdict] || s.verdict),
      s.verdict_override && h("span", { class: "override-mark", title: "Verdict set by a reviewer" },
        "✎", h("span", { class: "visually-hidden" }, "set by a reviewer"))));
}

function row(s) {
  const href = `/admin/sessions/${encodeURIComponent(s.id)}`;
  return h("tr", { dataset: { id: s.id } },
    h("td", { class: "cell-candidate" },
      h("a", { href }, s.candidate_name),
      h("span", { class: "sub mono" }, s.candidate_id)),
    h("td", { class: "col-opt" }, s.exam_name, h("span", { class: "sub mono" }, s.exam_code)),
    startedCell(s),
    h("td", { class: "num mono col-opt", dataset: { length: s.id } }, formatDuration(lengthMs(s))),
    statusCell(s),
    eventsCell(s),
    integrityCell(s),
    verdictCell(s));
}

// ---------------------------------------------------------------- render

function matches(s) {
  if (state.filter === "live" && s.status !== "live") return false;
  if (["CLEAN", "REVIEW", "FLAGGED"].includes(state.filter) && s.verdict !== state.filter) return false;
  if (!state.query) return true;
  const hay = `${s.candidate_name} ${s.candidate_id} ${s.exam_name} ${s.exam_code}`.toLowerCase();
  return hay.includes(state.query);
}

function counts(all) {
  const c = { all: all.length, live: 0, CLEAN: 0, REVIEW: 0, FLAGGED: 0 };
  for (const s of all) {
    if (s.status === "live") c.live += 1;
    c[s.verdict] = (c[s.verdict] || 0) + 1;
  }
  return c;
}

function render() {
  if (!state.loaded) return;
  const all = [...state.sessions.values()].sort((a, b) => b.created_at.localeCompare(a.created_at));
  const shown = all.filter(matches);
  const c = counts(all);
  for (const el of $$("[data-count]")) setText(el, String(c[el.dataset.count] ?? 0));
  setText($("#summary"), all.length
    ? `${all.length} ${all.length === 1 ? "session" : "sessions"}, ${c.live} live now. Newest first.`
    : "No sessions yet.");

  tbody.replaceChildren(...shown.map(row));
  $("#sessions-table").hidden = shown.length === 0;
  $("#state-empty").hidden = all.length !== 0;
  $("#state-nomatch").hidden = !(all.length && !shown.length);
  $("#state-error").hidden = true;
}

function flash(id) {
  const tr = tbody.querySelector(`tr[data-id="${CSS.escape(id)}"]`);
  if (!tr) return;
  tr.classList.remove("row--updated");
  void tr.offsetWidth; // restart the animation
  tr.classList.add("row--updated");
}

function tickLengths() {
  const now = Date.now();
  for (const cell of tbody.querySelectorAll("[data-length]")) {
    const s = state.sessions.get(cell.dataset.length);
    if (s?.status === "live" && s.started_at) setText(cell, formatDuration(lengthMs(s, now)));
  }
}

// ---------------------------------------------------------------- data

async function load() {
  try {
    const data = await adminFetch("/admin/api/sessions");
    state.sessions = new Map(data.sessions.map((s) => [s.id, s]));
    state.loaded = true;
    render();
  } catch (err) {
    if (err.status === 401) return;
    tbody.replaceChildren();
    $("#sessions-table").hidden = true;
    $("#state-error").hidden = false;
    setText($("#error-detail"), err.status === 0
      ? "The server didn’t respond. Check that it’s running, then try again."
      : err.message);
    setText($("#summary"), "Couldn’t load sessions.");
  }
}

// ---------------------------------------------------------------- controls

for (const button of $$("#filters button")) {
  button.addEventListener("click", () => {
    state.filter = button.dataset.filter;
    for (const b of $$("#filters button")) b.setAttribute("aria-pressed", String(b === button));
    render();
  });
}

$("#search").addEventListener("input", (e) => {
  state.query = e.target.value.trim().toLowerCase();
  render();
});

$("#clear-filters").addEventListener("click", () => {
  state.query = "";
  $("#search").value = "";
  $("#filters button[data-filter='all']").click();
});

$("#retry").addEventListener("click", () => {
  $("#state-error").hidden = true;
  load();
});

for (const button of $$("[data-copy]")) {
  button.addEventListener("click", async () => {
    const text = document.getElementById(button.dataset.copy).textContent.trim();
    try {
      await navigator.clipboard.writeText(text);
      setText(button, "Copied");
    } catch {
      setText(button, "Select and copy it");
    }
    setTimeout(() => setText(button, "Copy link"), 2000);
  });
}

// Only removes snapshots already past the retention period; the server does this on startup too.
$("#retention-run").addEventListener("click", async (event) => {
  const button = event.target;
  button.disabled = true;
  try {
    const { purged } = await adminFetch("/admin/api/retention/cleanup", { method: "POST" });
    setText($("#retention-text"), purged
      ? `Deleted ${purged} expired ${purged === 1 ? "snapshot" : "snapshots"}.`
      : "Nothing to delete: no snapshots are past the retention period.");
  } catch (err) {
    if (err.status !== 401) setText($("#retention-text"), err.message);
  } finally {
    button.disabled = false;
  }
});

connectLive({
  onUpdate: (session) => {
    if (!state.loaded) return;
    state.sessions.set(session.id, session);
    render();
    flash(session.id);
  },
  onDeleted: (id) => {
    state.sessions.delete(id);
    render();
  },
  onReconnect: load,
});

setInterval(tickLengths, 1000);
load();
