// Admin sessions list: sortable columns, verdict/live and outcome filters, search, live updates.
import { $, $$, h, setText } from "../lib/dom.js";
import {
  endedLabel, formatClock, formatDay, formatDuration, formatMarks, OUTCOME_LABEL, PHASE_LABEL, SEVERITY_LABEL,
  VERDICT_LABEL,
} from "../lib/format.js";
import { createRequestsPanel } from "./emergency.js";
import { resultEmailLine } from "./emails-ui.js";
import { adminFetch } from "./http.js";
import { connectLive } from "./live.js";

const state = {
  sessions: new Map(), filter: "all", outcome: "", track: "", query: "", loaded: false, error: null,
  sort: { key: "started", desc: true },
};
const tbody = $("#rows");
const OUTCOME_RANK = { eligible: 0, needs_review: 1, not_eligible: 2 };

// Each sort: the value to compare (null sorts last either way), the first direction a click
// picks, and how the summary describes each direction.
const SORTS = {
  name: { get: (s) => s.candidate_name.toLocaleLowerCase(), desc: false, words: ["name, Z to A", "name, A to Z"] },
  started: { get: (s) => s.started_at || s.created_at, desc: true, words: ["newest first", "oldest first"] },
  integrity: { get: (s) => s.integrity_score, desc: false, words: ["integrity, highest first", "integrity, lowest first"] },
  marks: { get: (s) => (s.result?.graded ? s.result.percent : null), desc: true, words: ["marks, highest first", "marks, lowest first"] },
  outcome: { get: (s) => OUTCOME_RANK[s.outcome] ?? null, desc: false, words: ["outcome, not eligible first", "outcome, eligible first"] },
};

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
  const extra = s.resume_pending ? "Emergency request waiting"
    : s.resume_count ? `Resumed ${s.resume_count === 1 ? "once" : `${s.resume_count} times`}` : null;
  if (s.status === "live") {
    return h("td", {},
      h("span", { class: "status status--live" }, h("span", { class: "status__pulse", "aria-hidden": "true" }), "Live"),
      h("span", { class: "sub" }, PHASE_LABEL[s.phase] || "In the exam"),
      extra && h("span", { class: "sub" }, extra));
  }
  return h("td", {},
    h("span", { class: "status status--ended" }, endedLabel(s)),
    extra && h("span", { class: "sub" }, extra));
}

function eventsCell(s) {
  if (!s.event_count) return h("td", { class: "col-opt" }, h("span", { class: "events__none" }, "None"));
  const counts = s.severity_counts || {};
  const parts = ["high", "medium", "low"]
    .filter((level) => counts[level])
    .map((level) => h("span", { class: `sev sev--${level}`, title: `${counts[level]} ${SEVERITY_LABEL[level].toLowerCase()}` },
      String(counts[level]), h("span", { class: "visually-hidden" }, ` ${SEVERITY_LABEL[level].toLowerCase()}`)));
  return h("td", { class: "col-opt" },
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

function overrideMark(title) {
  return h("span", { class: "override-mark", title }, "✎", h("span", { class: "visually-hidden" }, title.toLowerCase()));
}

function marksCell(s) {
  const r = s.result || {};
  if (!r.graded) {
    const note = s.status === "live" && r.questions ? `${r.answered} of ${r.questions} answered`
      : r.questions ? "Not marked yet" : "No answer key";
    return h("td", {}, h("span", { class: "muted", "aria-hidden": "true" }, "–"), h("span", { class: "sub" }, note));
  }
  return h("td", {},
    h("span", { class: "marks-cell" },
      h("span", { class: "mono" }, `${formatMarks(r.percent)}%`),
      h("span", { class: `pass pass--${r.passed ? "yes" : "no"}` }, r.passed ? "Pass" : "Fail")),
    h("span", { class: "sub" }, `${formatMarks(r.awarded)} of ${formatMarks(r.total)} marks`));
}

function outcomeCell(s) {
  if (!s.outcome) {
    return h("td", {}, h("span", { class: "muted" }, s.status === "live" ? "After the exam" : "Not decided"));
  }
  const email = resultEmailLine(s.email);
  return h("td", {},
    h("span", { class: "verdict-cell" },
      h("span", { class: `outcome outcome--${s.outcome}` }, OUTCOME_LABEL[s.outcome]),
      s.outcome_override && overrideMark("Outcome set by a reviewer")),
    email ? h("span", { class: `sub${s.email.result_status === "failed" ? " sub--alert" : ""}` }, email) : null);
}

function verdictCell(s) {
  return h("td", {},
    h("span", { class: "verdict-cell" },
      h("span", { class: `verdict verdict--${s.verdict}` }, VERDICT_LABEL[s.verdict] || s.verdict),
      s.verdict_override && overrideMark("Verdict set by a reviewer")));
}

// Identity: ✓ same face throughout, ⚠ something for the reviewer, – nothing was checked.
const ID_ISSUE = {
  mismatch: ["high", "Face mismatch"],
  roster: ["high", "Not the roster photo"],
  liveness: ["medium", "Liveness not confirmed"],
  not_checked: ["medium", "No check-in face"],
  id_waiting: ["high", "Waiting for an ID decision"],
  id_review: ["medium", "ID needs review"],
  id_mismatch: ["high", "ID mismatch"],
  id_rejected: ["high", "ID rejected"],
};

function identityCell(s) {
  const id = s.identity || { state: "none", issues: [] };
  if (id.state === "ok") {
    return h("td", {}, h("span", { class: "idmark idmark--ok", title: "Same person throughout" }, "✓",
      h("span", { class: "visually-hidden" }, "Same person throughout")));
  }
  if (id.state !== "warn") {
    return h("td", {}, h("span", { class: "idmark idmark--none", title: "Not checked" }, "–",
      h("span", { class: "visually-hidden" }, "Not checked")));
  }
  const issues = id.issues.map((i) => ID_ISSUE[i] ?? ["medium", i]);
  const level = issues.some(([sev]) => sev === "high") ? "high" : "medium";
  const words = issues.map(([, word]) => word);
  return h("td", {},
    h("span", { class: `idmark idmark--${level}`, title: words.join(", ") }, "⚠",
      h("span", { class: "visually-hidden" }, "Needs a look:")),
    h("span", { class: "sub" }, words.join(", ")));
}

function row(s) {
  const href = `/admin/sessions/${encodeURIComponent(s.id)}`;
  return h("tr", { dataset: { id: s.id } },
    h("td", { class: "cell-candidate" },
      h("a", { href }, s.candidate_name),
      h("span", { class: "sub mono" }, s.candidate_id)),
    h("td", { class: "col-opt" }, s.exam_name, h("span", { class: "sub mono" }, s.exam_code)),
    h("td", { class: "col-opt" }, s.track_name || h("span", { class: "muted" }, "–")),
    startedCell(s),
    h("td", { class: "num mono col-opt", dataset: { length: s.id } }, formatDuration(lengthMs(s))),
    statusCell(s),
    eventsCell(s),
    integrityCell(s),
    verdictCell(s),
    identityCell(s),
    marksCell(s),
    outcomeCell(s));
}

// ---------------------------------------------------------------- render

function matches(s) {
  if (state.filter === "live" && s.status !== "live") return false;
  if (["CLEAN", "REVIEW", "FLAGGED"].includes(state.filter) && s.verdict !== state.filter) return false;
  if (state.outcome && (s.outcome || "none") !== state.outcome) return false;
  if (state.track && s.track_name !== state.track) return false;
  if (!state.query) return true;
  const hay = `${s.candidate_name} ${s.candidate_id} ${s.exam_name} ${s.exam_code} ${s.track_name || ""}`.toLowerCase();
  return hay.includes(state.query);
}

function counts(all) {
  const c = { all: all.length, live: 0, CLEAN: 0, REVIEW: 0, FLAGGED: 0, eligible: 0, needs_review: 0, not_eligible: 0, none: 0 };
  for (const s of all) {
    if (s.status === "live") c.live += 1;
    c[s.verdict] = (c[s.verdict] || 0) + 1;
    c[s.outcome || "none"] += 1;
  }
  return c;
}

function compare(a, b) {
  const { get, desc } = { ...SORTS[state.sort.key], desc: state.sort.desc };
  const x = get(a);
  const y = get(b);
  if (x !== y) {
    if (x === null) return 1;
    if (y === null) return -1;
    return (x < y ? -1 : 1) * (desc ? -1 : 1);
  }
  return b.created_at.localeCompare(a.created_at);
}

function renderSortHeaders() {
  for (const button of $$("[data-sort]")) {
    const active = button.dataset.sort === state.sort.key;
    const th = button.closest("th");
    if (active) th.setAttribute("aria-sort", state.sort.desc ? "descending" : "ascending");
    else th.removeAttribute("aria-sort");
  }
}

// The track filter lists every track name in the loaded sessions, with a count.
function renderTrackFilter(all) {
  const tally = new Map();
  for (const s of all) if (s.track_name) tally.set(s.track_name, (tally.get(s.track_name) || 0) + 1);
  const select = $("#track-filter");
  $("#track-filter-wrap").hidden = tally.size === 0;
  if (state.track && !tally.has(state.track)) tally.set(state.track, 0);
  const names = [...tally.keys()].sort((a, b) => a.localeCompare(b));
  select.replaceChildren(h("option", { value: "" }, "Any track"),
    ...names.map((name) => h("option", { value: name }, `${name} (${tally.get(name)})`)));
  select.value = state.track;
}

function render() {
  if (!state.loaded) return;
  const all = [...state.sessions.values()].sort(compare);
  const shown = all.filter(matches);
  const c = counts(all);
  for (const el of $$("[data-count]")) setText(el, String(c[el.dataset.count] ?? 0));
  for (const option of $("#outcome-filter").options) {
    const label = option.dataset.label;
    if (label) option.textContent = `${label} (${c[option.value] ?? 0})`;
  }
  renderTrackFilter(all);
  const order = SORTS[state.sort.key].words[state.sort.desc ? 0 : 1];
  setText($("#summary"), all.length
    ? `${all.length} ${all.length === 1 ? "session" : "sessions"}, ${c.live} live now. Sorted by ${order}.`
    : "No sessions yet.");
  renderSortHeaders();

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

for (const button of $$("[data-sort]")) {
  button.addEventListener("click", () => {
    const key = button.dataset.sort;
    state.sort = key === state.sort.key ? { key, desc: !state.sort.desc } : { key, desc: SORTS[key].desc };
    render();
  });
}

$("#outcome-filter").addEventListener("change", (e) => {
  state.outcome = e.target.value;
  render();
});

$("#track-filter").addEventListener("change", (e) => {
  state.track = e.target.value;
  render();
});

$("#search").addEventListener("input", (e) => {
  state.query = e.target.value.trim().toLowerCase();
  render();
});

$("#clear-filters").addEventListener("click", () => {
  state.query = "";
  $("#search").value = "";
  state.outcome = "";
  $("#outcome-filter").value = "";
  state.track = "";
  $("#track-filter").value = "";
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

const requests = createRequestsPanel($("#requests"), {
  onDecided: (session) => {
    state.sessions.set(session.id, session);
    render();
  },
});

connectLive({
  onEmergency: () => requests.refresh(),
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
  onReconnect: () => { load(); requests.refresh(); },
});

setInterval(tickLengths, 1000);
load();
requests.refresh();
