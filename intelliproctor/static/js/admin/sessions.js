// Admin sessions list: sortable columns, the verdict/live pill filters, outcome and track
// filters, an expanding search (Ctrl+K) that highlights what matched, live updates, a ⋯ menu on
// each row, and a shield preview of integrity on hover. Integrity and marks are the big
// numbers; integrity below the drive's eligibility line has a red-pen wavy underline.
import { $, $$, h, setText } from "../lib/dom.js";
import {
  endedLabel, formatClock, formatDay, formatDuration, formatMarks, OUTCOME_LABEL, PHASE_LABEL, SEVERITY_LABEL,
  VERDICT_LABEL,
} from "../lib/format.js";
import { initHold } from "../ui/hold.js";
import { initMenuButton } from "../ui/menu.js";
import { finePointer } from "../ui/motion.js";
import { markMatch, initSearchExpand } from "../ui/search.js";
import { renderShield } from "../ui/shield.js";
import { handoff } from "../ui/skeleton.js";
import { initPill } from "../ui/tabs.js";
import { accessItems, accessNotes, createAccessDialog, createBlockedPanel, doneText, needsReviewer } from "./access.js";
import { createDecisionDialog, createRequestsPanel } from "./emergency.js";
import { resultEmailLine } from "./emails-ui.js";
import { createLocksPanel } from "./locks.js";
import { adminFetch } from "./http.js";
import { adminToast, connectLive } from "./live.js";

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

const mark = (text) => markMatch(text, state.query);

function startedCell(s) {
  const at = s.started_at || s.created_at;
  return h("td", { class: "cell-tight" },
    h("span", { class: "mono" }, formatClock(at)),
    h("span", { class: "sub" }, s.started_at || s.status === "live" ? formatDay(at) : "Never began",
      s.started_at ? h("span", { class: "mono", dataset: { length: s.id } }, `, ${formatDuration(lengthMs(s))}`) : null));
}

function statusCell(s) {
  const times = (n) => (n === 1 ? "once" : `${n} times`);
  const extra = s.resume_pending ? "Emergency request waiting"
    : [s.lock_count ? `Locked ${times(s.lock_count)}` : null,
       s.brief_exits ? `${s.brief_exits} brief ${s.brief_exits === 1 ? "exit" : "exits"}` : null,
       s.flagged_exits ? `${s.flagged_exits} ${s.flagged_exits === 1 ? "exit" : "exits"} recorded` : null,
       s.resume_count ? `Resumed ${times(s.resume_count)}` : null].filter(Boolean).join(", ") || null;
  if (s.status === "live") {
    return h("td", {},
      h("span", { class: "status status--live" }, h("span", { class: "status__pulse", "aria-hidden": "true" }), "Live"),
      h("span", { class: `sub${s.locked ? " sub--attention" : ""}` }, PHASE_LABEL[s.phase] || "In the exam"),
      extra && h("span", { class: `sub${s.resume_pending ? " sub--attention" : ""}` }, extra));
  }
  return h("td", {},
    h("span", { class: "status status--ended" }, endedLabel(s)),
    extra && h("span", { class: "sub" }, extra));
}

// "2 / 2": which attempt of how many, and where the candidate ID stands on its latest one.
function attemptCell(s) {
  const a = s.access;
  return h("td", { class: "cell-attempt" },
    h("span", { class: "mono" }, `${a.attempt} / ${a.attempts}`),
    accessNotes(a).map((text, i) => h("span", { class: `sub${i === 0 && needsReviewer(s) ? " sub--attention" : ""}` }, text)));
}

function eventsCell(s) {
  if (!s.event_count) return h("td", { class: "col-opt col-events" }, h("span", { class: "events__none" }, "None"));
  const counts = s.severity_counts || {};
  const parts = ["high", "medium", "low"]
    .filter((level) => counts[level])
    .map((level) => h("span", { class: `sev sev--${level}`, title: `${counts[level]} ${SEVERITY_LABEL[level].toLowerCase()}` },
      String(counts[level]), h("span", { class: "visually-hidden" }, ` ${SEVERITY_LABEL[level].toLowerCase()}`)));
  return h("td", { class: "col-opt col-events" },
    h("span", { class: "events" },
      h("span", { class: "events__total mono" }, String(s.event_count),
        h("span", { class: "visually-hidden" }, s.event_count === 1 ? " event:" : " events:")),
      parts));
}

/** Below the drive's eligibility line, integrity gets the red-pen wavy underline, and says so. */
const belowLine = (s) => s.integrity_score < (s.min_integrity ?? 70);

function integrityCell(s) {
  const below = belowLine(s);
  return h("td", { class: "num cell-integrity", dataset: { preview: s.id } },
    h("span", { class: `bignum display${below ? " bignum--alert" : ""}` }, String(s.integrity_score),
      h("span", { class: "visually-hidden" }, ` out of 100${below ? `, below the line of ${s.min_integrity ?? 70}` : ""}`)),
    below ? h("span", { class: "sub sub--alert", "aria-hidden": "true" }, `Below ${s.min_integrity ?? 70}`) : null);
}

function overrideMark(title) {
  return h("span", { class: "override-mark", title }, "✎", h("span", { class: "visually-hidden" }, title.toLowerCase()));
}

function marksCell(s) {
  const r = s.result || {};
  if (!r.graded) {
    const note = s.status === "live" && r.questions ? `${r.answered} of ${r.questions} answered`
      : r.questions ? "Not marked yet" : "No answer key";
    return h("td", { class: "num cell-tight" }, h("span", { class: "bignum bignum--none display", "aria-hidden": "true" }, "–"),
      h("span", { class: "sub" }, note));
  }
  return h("td", { class: "num cell-tight" },
    h("span", { class: "bignum display" }, `${formatMarks(r.percent)}`, h("span", { class: "bignum__unit" }, "%")),
    h("span", { class: "sub" }, h("span", { class: `pass pass--${r.passed ? "yes" : "no"}` }, r.passed ? "Pass" : "Fail"),
      ` ${formatMarks(r.awarded)} of ${formatMarks(r.total)}`));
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
    email ? h("span", { class: `sub${s.email.result_status === "failed" ? " sub--attention" : ""}` }, email) : null);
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
    return h("td", { class: "col-opt col-identity cell-identity" }, h("span", { class: "idmark idmark--ok", title: "Same person throughout" }, "✓",
      h("span", { class: "visually-hidden" }, "Same person throughout")));
  }
  if (id.state !== "warn") {
    return h("td", { class: "col-opt col-identity cell-identity" }, h("span", { class: "idmark idmark--none", title: "Not checked" }, "–",
      h("span", { class: "visually-hidden" }, "Not checked")));
  }
  const issues = id.issues.map((i) => ID_ISSUE[i] ?? ["medium", i]);
  const level = issues.some(([sev]) => sev === "high") ? "high" : "medium";
  const words = issues.map(([, word]) => word);
  return h("td", { class: "col-opt col-identity cell-identity" },
    h("span", { class: `sev sev--${level}`, title: words.join(", ") }, words[0],
      words.length > 1 ? h("span", { class: "muted" }, ` +${words.length - 1}`) : null));
}

function actionsCell(s) {
  const trigger = h("button", { class: "more", type: "button", "aria-label": `Actions for ${s.candidate_name}` },
    h("span", { "aria-hidden": "true" }, "⋯"));
  initMenuButton(trigger, () => rowActions(s), { label: `Actions for ${s.candidate_name}` });
  return h("td", { class: "cell-actions" }, trigger);
}

function rowActions(s) {
  const id = encodeURIComponent(s.id);
  const items = [
    { label: "Open", href: `/admin/sessions/${id}` },
    { label: "Download PDF", hint: "PDF", href: `/admin/sessions/${id}/report.pdf`, download: true },
  ];
  items.push({ separator: true }, ...accessItems(s, access.open, (x) => decision.open("resume", x)));
  if (s.locked) items.push({ separator: true }, { label: "Unlock…", onSelect: () => decision.open("unlock", s) });
  if (s.status === "live") {
    items.push({ separator: true }, {
      label: "End exam now", danger: true, hold: true, hint: "Hold",
      onSelect: () => act(adminFetch(`/admin/api/sessions/${id}/terminate`, { method: "POST" }),
                          `${s.candidate_name}’s exam was ended.`),
    });
  }
  items.push({ separator: true }, {
    label: "Delete session", danger: true, hold: true, hint: "Hold",
    onSelect: () => act(adminFetch(`/admin/api/sessions/${id}`, { method: "DELETE" }).then((r) => {
      state.sessions.delete(s.id);
      render();
      return r;
    }), `${s.candidate_name}’s session was deleted, with its snapshots.`),
  });
  return items;
}

async function act(promise, done) {
  try {
    const body = await promise;
    if (body?.session) {
      state.sessions.set(body.session.id, body.session);
      render();
    }
    adminToast(done);
  } catch (err) {
    if (err.status !== 401) adminToast(err.message);
  }
}

function row(s) {
  const href = `/admin/sessions/${encodeURIComponent(s.id)}`;
  return h("tr", { dataset: { id: s.id }, "data-verdict": s.verdict },
    h("td", { class: "cell-candidate" },
      h("a", { href }, mark(s.candidate_name)),
      h("span", { class: "sub mono" }, mark(s.candidate_id))),
    h("td", { class: "col-opt cell-exam", title: [s.exam_name, s.track_name, s.exam_code].filter(Boolean).join(", ") },
      h("span", {}, mark(s.exam_name)),
      h("span", { class: "sub" }, s.track_name ? mark(s.track_name) : h("span", { class: "mono" }, mark(s.exam_code)))),
    startedCell(s),
    statusCell(s),
    attemptCell(s),
    eventsCell(s),
    integrityCell(s),
    verdictCell(s),
    identityCell(s),
    marksCell(s),
    outcomeCell(s),
    actionsCell(s));
}

// ---------------------------------------------------------------- render

function matches(s) {
  if (state.filter === "live" && s.status !== "live") return false;
  if (state.filter === "blocked" && !needsReviewer(s)) return false;
  if (["CLEAN", "REVIEW", "FLAGGED"].includes(state.filter) && s.verdict !== state.filter) return false;
  if (state.outcome && (s.outcome || "none") !== state.outcome) return false;
  if (state.track && s.track_name !== state.track) return false;
  if (!state.query) return true;
  const hay = `${s.candidate_name} ${s.candidate_id} ${s.exam_name} ${s.exam_code} ${s.track_name || ""} ${s.access.reference}`.toLowerCase();
  return hay.includes(state.query.toLowerCase());
}

function counts(all) {
  const c = { all: all.length, live: 0, CLEAN: 0, REVIEW: 0, FLAGGED: 0, eligible: 0, needs_review: 0, not_eligible: 0, none: 0, blocked: 0 };
  for (const s of all) {
    if (s.status === "live") c.live += 1;
    if (needsReviewer(s)) c.blocked += 1;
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
  pill.update();
  for (const option of $("#outcome-filter").options) {
    const label = option.dataset.label;
    if (label) option.textContent = `${label} (${c[option.value] ?? 0})`;
  }
  renderTrackFilter(all);
  const order = SORTS[state.sort.key].words[state.sort.desc ? 0 : 1];
  setText($("#summary"), all.length
    ? `${all.length} ${all.length === 1 ? "session" : "sessions"}, ${c.live} live now. Sorted by ${order}.`
    : "No sessions yet.");
  setText($("#ghost-live"), String(c.live));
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
    if (s?.status === "live" && s.started_at) setText(cell, `, ${formatDuration(lengthMs(s, now))}`);
  }
}

// ---------------------------------------------------------------- the row preview
// On a mouse, resting on a row shows its integrity as a shield, above the number. (The row's
// link covers the whole row, so the row is what the pointer is over.)

const preview = $("#row-preview");
let previewFor = null;
let previewTimer = 0;

function showPreview(cell) {
  const s = state.sessions.get(cell.dataset.preview);
  if (!s) return;
  previewFor = s.id;
  const line = s.min_integrity ?? 70;
  renderShield($("#row-preview-shield"), { score: s.integrity_score, threshold: line, label: "" });
  setText($("#row-preview-score"), String(s.integrity_score));
  $("#row-preview-score").classList.toggle("bignum--alert", belowLine(s));
  setText($("#row-preview-line"), belowLine(s) ? `Below the line of ${line}` : `Line at ${line}`);
  const r = cell.getBoundingClientRect();
  preview.hidden = false;
  const box = preview.getBoundingClientRect();
  const left = Math.min(innerWidth - box.width - 12, r.left + r.width / 2 - box.width / 2);
  const top = r.top - box.height - 10 < 64 ? r.bottom + 10 : r.top - box.height - 10;
  preview.style.left = `${Math.max(12, left)}px`;
  preview.style.top = `${top}px`;
}

function hidePreview() {
  clearTimeout(previewTimer);
  previewFor = null;
  preview.hidden = true;
}

if (finePointer()) {
  tbody.addEventListener("pointerover", (event) => {
    const tr = event.target.closest?.("tr[data-id]");
    if (!tr || tr.dataset.id === previewFor || event.target.closest(".cell-actions")) return;
    clearTimeout(previewTimer);
    const cell = tr.querySelector("[data-preview]");
    previewTimer = setTimeout(() => showPreview(cell), 450);
  });
  tbody.addEventListener("pointerout", (event) => {
    const tr = event.target.closest?.("tr[data-id]");
    if (tr && !tr.contains(event.relatedTarget)) hidePreview();
  });
  tbody.addEventListener("pointerover", (event) => {
    if (event.target.closest?.(".cell-actions")) hidePreview();
  });
  window.addEventListener("scroll", hidePreview, { passive: true });
}

// ---------------------------------------------------------------- access decisions

const access = createAccessDialog({
  onDone: (reply, kind) => {
    adminToast(doneText(reply, kind));
    if (reply.blocked) blocked.render(reply.blocked);
    else if (state.filter === "blocked") blocked.show(true);
    load(); // the candidate's other attempts change with this one
  },
});
const blocked = createBlockedPanel($("#blocked-panel"), { open: access.open });
const decision = createDecisionDialog({ onDone: () => load() });

// ---------------------------------------------------------------- data

let firstLoad = true;

async function load() {
  try {
    const data = await adminFetch("/admin/api/sessions");
    state.sessions = new Map(data.sessions.map((s) => [s.id, s]));
    state.loaded = true;
    render();
    if (firstLoad) {
      firstLoad = false;
      $("#table-shell").classList.remove("is-loading");
      await handoff($("#skeleton"));
    }
  } catch (err) {
    if (err.status === 401) return;
    $("#skeleton").hidden = true;
    $("#table-shell").classList.remove("is-loading");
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

const pill = initPill($("#filters"));
for (const button of $$("#filters button")) {
  button.addEventListener("click", () => {
    state.filter = button.dataset.filter;
    blocked.show(state.filter === "blocked");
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

const search = initSearchExpand($("#search-wrap"), {
  onInput: (query) => {
    state.query = query;
    render();
  },
  siblings: () => $$("#toolbar [data-slide]:not([hidden])"),
});

$("#clear-filters").addEventListener("click", () => {
  state.query = "";
  search.field.value = "";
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
const retention = initHold($("#retention-run"), {
  onConfirm: async () => {
    try {
      const { purged } = await adminFetch("/admin/api/retention/cleanup", { method: "POST" });
      setText($("#retention-text"), purged
        ? `Deleted ${purged} expired ${purged === 1 ? "snapshot" : "snapshots"}.`
        : "Nothing to delete: no snapshots are past the retention period.");
    } catch (err) {
      if (err.status !== 401) setText($("#retention-text"), err.message);
    } finally {
      setTimeout(() => retention.reset(), 900);
    }
  },
});

const decided = (session) => {
  state.sessions.set(session.id, session);
  render();
};
const requests = createRequestsPanel($("#requests"), { onDecided: decided });
const locks = createLocksPanel($("#locks-panel"), { onDecided: decided });

connectLive({
  onEmergency: () => requests.refresh(),
  onLock: () => locks.refresh(),
  onUpdate: (session, event) => {
    if (session.locked && event) locks.refresh(); // its photo has arrived
    if (!state.loaded) return;
    state.sessions.set(session.id, session);
    render();
    flash(session.id);
  },
  onDeleted: (id) => {
    state.sessions.delete(id);
    render();
  },
  onReconnect: () => { load(); requests.refresh(); locks.refresh(); },
});

$("#table-shell").classList.add("is-loading");
setInterval(tickLengths, 1000);
load();
requests.refresh();
locks.refresh();
