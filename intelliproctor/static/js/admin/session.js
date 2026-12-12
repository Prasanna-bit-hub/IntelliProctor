// Session detail: score and its explanation, timeline, evidence, verdict and deletion.
// Everything shown comes from one endpoint, re-read whenever the live feed says it changed.
import { $, $$, h, setText } from "../lib/dom.js";
import {
  formatClock, formatClockSeconds, formatDay, formatDuration, formatSeconds, SEVERITY_LABEL, VERDICT_LABEL,
} from "../lib/format.js";
import { createBreakdown } from "./breakdown.js";
import { adminFetch } from "./http.js";
import { createLightbox } from "./lightbox.js";
import { connectLive } from "./live.js";
import { createTimeline } from "./timeline.js";

const root = $("#detail");
const id = root.dataset.sessionId;
const api = `/admin/api/sessions/${encodeURIComponent(id)}`;
const REFRESH_MS = 700;

let data = null;
let events = [];
let leaving = false; // true while this reviewer's own delete is going through
const lightbox = createLightbox();
const breakdown = createBreakdown($("#breakdown"), $("#breakdown-box"));
const timeline = createTimeline($("#timeline"), { onSelect: selectEvent });

// ---------------------------------------------------------------- header and score

function lengthMs(s) {
  if (!s.started_at) return 0;
  return Math.max(0, (s.ended_at ? Date.parse(s.ended_at) : Date.now()) - Date.parse(s.started_at));
}

function renderHeader(s) {
  const live = s.status === "live";
  $("#fact-status").replaceChildren(live
    ? h("span", { class: "status status--live" }, h("span", { class: "status__pulse", "aria-hidden": "true" }),
      s.phase === "exam" ? "Live, in the exam" : "Live, checking in")
    : h("span", {}, s.status === "completed" ? "Submitted" : "Ended early"));
  const at = s.started_at || s.created_at;
  setText($("#fact-when"), `${s.started_at ? "Started" : "Checked in"} ${formatDay(at).replace(/^[TY]/, (c) => c.toLowerCase())} at ${formatClock(at)}`);
  setText($("#fact-length"), s.started_at ? formatDuration(lengthMs(s)) : "");
  $("#end-session").hidden = !live;
}

function verdictRule(s) {
  const calculated = VERDICT_LABEL[s.computed_verdict].toLowerCase();
  if (s.verdict_override) return `A reviewer set this verdict. The score alone says ${calculated}.`;
  return { CLEAN: "Scores of 90 and above are clean.",
           REVIEW: "Scores from 70 to 89 need a review.",
           FLAGGED: "Scores below 70 are flagged." }[s.computed_verdict];
}

function renderScore({ session: s, score, override_note: note, overridden_at: at }) {
  setText($("#score"), String(score.score));
  $("#score-fill").style.width = `${score.score}%`;
  const chip = $("#verdict");
  chip.className = `verdict verdict--${s.verdict}`;
  setText(chip, VERDICT_LABEL[s.verdict]);
  setText($("#verdict-rule"), verdictRule(s));
  $("#change-verdict").disabled = false;
  $("#override").hidden = !s.verdict_override;
  setText($("#override-note"), note || "");
  setText($("#override-meta"), at ? `Reviewer’s note, ${formatDay(at).toLowerCase()} at ${formatClock(at)}` : "");
}

function renderWhy(score) {
  const rows = score.breakdown;
  $("#why-body").hidden = rows.length === 0;
  if (!rows.length) {
    setText($("#why-summary"), "Nothing was recorded, so no points were lost.");
    return;
  }
  const lost = score.total_penalty;
  setText($("#why-summary"), lost > 100
    ? `Every session starts at 100. These events add up to ${lost} points, so the score stops at 0.`
    : `Every session starts at 100. This one lost ${lost} ${lost === 1 ? "point" : "points"}.`);
  $("#why-list").replaceChildren(...rows.map((r) => {
    // The server writes the explanation ("−12: No face visible, 8 s total"), so it can't drift.
    const [points, ...rest] = r.explanation.split(": ");
    return h("li", {},
      h("span", { class: "why__points mono" }, points),
      h("span", {}, rest.join(": ")),
      h("span", { class: `sev sev--${r.severity}` }, SEVERITY_LABEL[r.severity]));
  }));
  breakdown.update(rows);
}

// ---------------------------------------------------------------- timeline, log, gallery

function renderTimeline(s) {
  $("#timeline-help").hidden = events.length === 0;
  if (!events.length) {
    timeline.clear(s.status !== "live" ? "No events were recorded during this exam."
      : s.started_at ? "No events so far. They appear here as they happen."
        : "The exam hasn’t started yet.");
    return;
  }
  const last = Math.max(...events.map((e) => e.at + e.duration_ms));
  timeline.render(events, Math.max(lengthMs(s), last, 30000));
}

function selectEvent(e) {
  if (e.snapshot_url) {
    lightbox.open(e, events);
    return;
  }
  const row = $(`#log tr[data-id="${CSS.escape(e.id)}"]`);
  row?.scrollIntoView({ block: "center" });
  flash(row);
}

function flash(row) {
  if (!row) return;
  row.classList.remove("row--updated");
  void row.offsetWidth; // restart the animation
  row.classList.add("row--updated");
}

function snapshotCell(e) {
  if (e.snapshot_url) {
    return h("button", { class: "link", type: "button", onclick: () => lightbox.open(e, events) },
      "View", h("span", { class: "visually-hidden" }, ` snapshot for ${e.label} at ${formatDuration(e.at)}`));
  }
  return h("span", { class: "muted" }, e.meta.snapshot_purged ? "Expired" : "None");
}

function renderLog(s, fresh) {
  $("#log-shell").hidden = events.length === 0;
  $("#log-empty").hidden = events.length !== 0;
  setText($("#log-empty"), s.status === "live" ? "Nothing yet." : "Nothing was recorded.");
  const active = document.activeElement?.closest?.("#log tr")?.dataset.id;
  $("#log").replaceChildren(...events.map((e) => h("tr", { dataset: { id: e.id } },
    h("td", { class: "mono", title: formatClockSeconds(e.started_at) }, formatDuration(e.at)),
    h("td", { class: "log__event" }, e.label),
    h("td", {}, h("span", { class: `sev sev--${e.severity}` }, SEVERITY_LABEL[e.severity])),
    h("td", { class: "num mono" }, e.ongoing ? `${formatSeconds(e.duration_ms)}…` : e.duration_ms ? formatSeconds(e.duration_ms) : "–"),
    h("td", {}, snapshotCell(e)))));
  if (active) $(`#log tr[data-id="${CSS.escape(active)}"] .link`)?.focus();
  for (const eventId of fresh) flash($(`#log tr[data-id="${CSS.escape(eventId)}"]`));
}

const thumbs = new Map(); // keep thumbnails between refreshes so images don't reload

function renderGallery() {
  const shown = events.filter((e) => e.snapshot_url);
  const purged = events.filter((e) => e.meta.snapshot_purged).length;
  $("#gallery-empty").hidden = shown.length !== 0;
  setText($("#gallery-empty"), purged
    ? "The snapshots for this session have passed their retention period and were deleted."
    : "No snapshots. They’re taken when an event needs visual evidence.");
  $("#gallery").replaceChildren(...shown.map((e) => {
    if (!thumbs.has(e.id)) {
      const img = h("img", { src: e.snapshot_url, alt: "", loading: "lazy", width: "320", height: "240" });
      img.addEventListener("error", () => { img.closest("button").dataset.broken = ""; });
      thumbs.set(e.id, h("li", {}, h("button", { type: "button", class: "thumb", "aria-label":
        `Open snapshot: ${e.label}, at ${formatDuration(e.at)}`,
        onclick: () => lightbox.open(events.find((x) => x.id === e.id), events) },
        h("span", { class: "thumb__frame" }, img),
        h("span", { class: "thumb__cap" },
          h("span", { class: `sev sev--${e.severity}`, title: `${SEVERITY_LABEL[e.severity]} severity` }),
          h("span", { class: "thumb__name" }, e.label),
          h("span", { class: "mono muted" }, formatDuration(e.at))))));
    }
    return thumbs.get(e.id);
  }));
}

// ---------------------------------------------------------------- answers and device

function renderContext({ session: s, answers, client_info: info, calibration }) {
  const entries = Object.entries(answers || {});
  setText($("#answers-note"), entries.length
    ? "As submitted. IntelliProctor doesn’t mark answers."
    : s.status === "live" ? "They arrive when the candidate submits." : "No answers were submitted.");
  $("#answers").replaceChildren(...entries.map(([question, answer]) => h("li", {},
    h("span", { class: "muted mono" }, question.replace(/^q/, "")),
    h("span", { class: "answers__bubble" }, String(answer)))));

  const checks = info?.checks || {};
  const engine = checks.engine?.objects;
  const facts = [
    ["Browser", checks.browser],
    ["Camera", checks.camera?.replace("x", " × ")],
    ["Screen", info?.screen?.replace("x", " × ")],
    ["Time zone", info?.timezone],
    ["Detection ran on", engine && (engine === "webgpu" ? "Graphics card" : "Processor")],
    ["Calibration", calibration?.samples && `${calibration.samples} samples`],
  ].filter(([, value]) => value);
  $("#device").replaceChildren(...(facts.length
    ? facts.flatMap(([name, value]) => [h("dt", {}, name), h("dd", {}, String(value))])
    : [h("dt", {}, "Nothing reported"), h("dd", {}, "Details arrive when the exam starts.")]));
}

// ---------------------------------------------------------------- data

function render() {
  const s = data.session;
  const start = Date.parse(s.started_at || s.created_at);
  const known = new Set(events.map((e) => e.id));
  const firstRender = root.hasAttribute("aria-busy");
  events = data.events.map((e) => ({ ...e, at: Math.max(0, Date.parse(e.started_at) - start) }))
    .sort((a, b) => a.at - b.at);
  const fresh = firstRender ? [] : events.filter((e) => !known.has(e.id));
  renderHeader(s);
  renderScore(data);
  renderWhy(data.score);
  renderTimeline(s);
  renderLog(s, fresh.map((e) => e.id));
  renderGallery();
  renderContext(data);
  if (fresh.length) setText($("#announce"), `New event: ${fresh.at(-1).label}. Score now ${data.score.score}.`);
  root.removeAttribute("aria-busy");
}

function showProblem(title, detail, retry = true) {
  $("#content").hidden = true;
  $("#state-error").hidden = false;
  setText($("#error-title"), title);
  setText($("#error-detail"), detail);
  $("#retry").hidden = !retry;
}

async function load() {
  try {
    data = await adminFetch(api);
    $("#state-error").hidden = true;
    $("#content").hidden = false;
    render();
  } catch (err) {
    if (err.status === 401) return;
    if (err.status === 404) gone();
    else if (!data) {
      showProblem("This session didn’t load", err.status === 0
        ? "The server didn’t respond. Check that it’s running, then try again." : err.message);
    }
  }
}

function gone() {
  for (const el of $$(".page-head .toolbar > *")) el.hidden = true;
  showProblem("This session was deleted", "Another reviewer deleted it, along with its events and snapshots.", false);
}

let pending = 0;
function refreshSoon() {
  pending ||= setTimeout(() => { pending = 0; load(); }, REFRESH_MS);
}

// ---------------------------------------------------------------- dialogs

const confirmDialog = $("#confirm");
let onConfirm = null;

function ask({ title, text, yes, no, run }) {
  setText($("#confirm-title"), title);
  setText($("#confirm-text"), text);
  setText($("#confirm-yes"), yes);
  setText($("#confirm-no"), no);
  setText($("#confirm-error"), "");
  onConfirm = run;
  confirmDialog.showModal();
}

$("#confirm-no").addEventListener("click", () => confirmDialog.close());
$("#confirm-yes").addEventListener("click", async (event) => {
  event.target.disabled = true;
  try {
    await onConfirm();
    confirmDialog.close();
  } catch (err) {
    if (err.status !== 401) setText($("#confirm-error"), `${err.message} Try again.`);
  } finally {
    event.target.disabled = false;
  }
});

$("#delete-session").addEventListener("click", () => {
  const shots = events.filter((e) => e.snapshot_url).length;
  const count = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;
  ask({
    title: "Delete this session?",
    text: `This permanently deletes the session, its ${count(events.length, "event")} and ${count(shots, "snapshot")}.${
      data?.session.status === "live" ? " The candidate’s exam ends immediately." : ""} You can’t undo this.`,
    yes: "Delete session",
    no: "Keep session",
    run: async () => {
      leaving = true;
      try {
        await adminFetch(api, { method: "DELETE" });
      } catch (err) {
        leaving = false;
        throw err;
      }
      window.location.assign("/admin/sessions");
    },
  });
});

$("#end-session").addEventListener("click", () => ask({
  title: "End this session now?",
  text: "The candidate’s exam stops straight away, and answers they haven’t submitted are lost.",
  yes: "End session",
  no: "Let it continue",
  run: async () => { await adminFetch(`${api}/terminate`, { method: "POST" }); await load(); },
}));

const verdictDialog = $("#verdict-dialog");

$("#change-verdict").addEventListener("click", () => {
  const s = data.session;
  setText($("#verdict-calculated"), `The score of ${data.score.score} works out as ${VERDICT_LABEL[s.computed_verdict].toLowerCase()}.`);
  for (const radio of $$("input[name=verdict]")) radio.checked = radio.value === s.verdict;
  $("#verdict-note").value = data.override_note || "";
  setText($("#verdict-error"), "");
  $("#verdict-note").removeAttribute("aria-invalid");
  $("#verdict-reset").hidden = !s.verdict_override;
  verdictDialog.showModal();
});
$("#verdict-cancel").addEventListener("click", () => verdictDialog.close());

async function saveVerdict(verdict, note) {
  const buttons = $$("#verdict-form .dialog__actions button");
  for (const b of buttons) b.disabled = true;
  try {
    await adminFetch(`${api}/verdict`, { method: "POST", json: { verdict, note } });
    await load();
    verdictDialog.close();
  } catch (err) {
    if (err.status !== 401) setText($("#verdict-error"), err.message);
  } finally {
    for (const b of buttons) b.disabled = false;
  }
}

$("#verdict-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const note = $("#verdict-note");
  if (!note.value.trim()) {
    note.setAttribute("aria-invalid", "true");
    setText($("#verdict-error"), "Add a short note explaining the change.");
    note.focus();
    return;
  }
  saveVerdict($("input[name=verdict]:checked").value, note.value.trim());
});
$("#verdict-reset").addEventListener("click", () => saveVerdict(null, null));

// ---------------------------------------------------------------- start

$("#retry").addEventListener("click", load);
// The report prints times in the reviewer's time zone, like this page.
const pdf = $("#download-pdf");
pdf.href += `?tz=${encodeURIComponent(Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC")}`;

connectLive({
  onUpdate: (session) => { if (session.id === id) refreshSoon(); },
  onDeleted: (deleted) => { if (deleted === id && !leaving) gone(); },
  onReconnect: load,
});

setInterval(() => {
  if (data?.session.status !== "live" || !data.session.started_at) return;
  setText($("#fact-length"), formatDuration(lengthMs(data.session)));
}, 1000);
setInterval(() => {
  if (data?.session.status === "live" && events.length) renderTimeline(data.session);
}, 10000);

load();
