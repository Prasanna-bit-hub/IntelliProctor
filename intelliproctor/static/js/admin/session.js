// Session detail: the three numbers a reviewer decides on (integrity as a shield, marks,
// outcome), then tabs for the score's explanation and timeline, the evidence, identity,
// answers and emails. Everything shown comes from one endpoint, re-read whenever the live
// feed says it changed. Ending and deleting are held to confirm, from the ⋯ menu.
import { $, $$, h, setText } from "../lib/dom.js";
import {
  endedLabel, formatClock, formatClockSeconds, formatDay, formatDuration, formatMarks, formatSeconds,
  OUTCOME_LABEL, PHASE_LABEL, SEVERITY_LABEL, VERDICT_LABEL,
} from "../lib/format.js";
import { accessItems, atTime, createAccessDialog, doneText, isAccessEntry } from "./access.js";
import { createBreakdown } from "./breakdown.js";
import { initDownload } from "./download.js";
import { createDecisionDialog } from "./emergency.js";
import { createEmails } from "./session-emails.js";
import { renderIdentity } from "./identity.js";
import { adminFetch } from "./http.js";
import { createLightbox } from "./lightbox.js";
import { connectLive } from "./live.js";
import { renderLocks } from "./locks.js";
import { createTimeline } from "./timeline.js";
import { initMagnetic } from "../ui/magnetic.js";
import { initMenuButton } from "../ui/menu.js";
import { renderShield } from "../ui/shield.js";
import { handoff } from "../ui/skeleton.js";
import { initPill } from "../ui/tabs.js";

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
const decision = createDecisionDialog({ onDone: () => load() });
const access = createAccessDialog({
  onDone: (reply, kind) => { setText($("#announce"), doneText(reply, kind)); load(); },
});
const emails = createEmails(id, { announce: (text) => setText($("#announce"), text), onChange: () => load() });

// ---------------------------------------------------------------- header and score

function lengthMs(s) {
  if (!s.started_at) return 0;
  return Math.max(0, (s.ended_at ? Date.parse(s.ended_at) : Date.now()) - Date.parse(s.started_at));
}

function renderHeader(s) {
  const live = s.status === "live";
  $("#fact-status").replaceChildren(live
    ? h("span", { class: "status status--live" }, h("span", { class: "status__pulse", "aria-hidden": "true" }),
      `Live, ${(PHASE_LABEL[s.phase] || "in the exam").toLowerCase()}`)
    : h("span", {}, endedLabel(s)));
  const at = s.started_at || s.created_at;
  setText($("#fact-when"), `${s.started_at ? "Started" : "Checked in"} ${formatDay(at).replace(/^[TY]/, (c) => c.toLowerCase())} at ${formatClock(at)}`);
  setText($("#fact-length"), s.started_at ? formatDuration(lengthMs(s)) : "");
  setText($("#fact-attempt"), s.access.attempts > 1 ? `Attempt ${s.access.attempt} of ${s.access.attempts}` : "");
  setText($("#fact-text"), data.text_version ? "Questions as text" : "");
  // A reviewer can resume any session ended early; a waiting request, and the check-in access
  // panel when it offers the choice, have their own buttons.
  $("#resume-session").hidden = !data.can_resume || s.resume_pending || data.access.state === "review";
}

// ---------------------------------------------------------------- emergency and the log

function who(d) {
  return { id: d.session.id, candidate_name: d.session.candidate_name, auto_end_below: d.auto_end_below };
}

function renderPending(d) {
  const pending = d.resume_requests.find((r) => r.status === "pending");
  $("#pending-request").hidden = !pending;
  if (!pending) return;
  setText($("#pending-when"), `Sent ${formatDay(pending.requested_at).toLowerCase()} at ${formatClock(pending.requested_at)}`);
  setText($("#pending-reason"), pending.reason);
  setText($("#pending-facts"), `Integrity ${pending.score} when sent. ${d.resumes_left} ${
    d.resumes_left === 1 ? "resume" : "resumes"} left for this candidate. The exam ends below ${d.auto_end_below} now.`);
}

// ---------------------------------------------------------------- check-in access

/** Whether the candidate can check in again, in a sentence. */
function accessState(s, a) {
  const name = s.candidate_name;
  if (a.block) {
    const where = a.block.all_exams ? "all exams" : "this exam";
    const by = a.block.by ? ` by ${a.block.by}` : "";
    return `${s.candidate_id} is blocked for ${where}${by}, ${atTime(a.block.at)}.${
      s.status === "live" ? " Their exam keeps running until it ends or you end it." : ""}`;
  }
  switch (a.state) {
    case "live": return `${name} is in this attempt now. Nobody else can check in with their ID.`;
    case "past": return "There’s a newer attempt, and that one decides whether they can check in again.";
    case "open": return `${name} can check in again${a.counts ? `, for attempt ${a.attempt + 1}` : ""}.`;
    case "used": return a.attempts === 1 ? `${name} has used their one attempt.` : `${name} has used all ${a.attempts} attempts.`;
    default: return s.verdict === "FLAGGED" && s.status === "completed"
      ? `${name} can’t check in again: this attempt is Flagged and waiting for your review.`
      : `This attempt ended early, so ${name} can’t check in again until you decide.`;
  }
}

function attemptItem(c) {
  const status = [c.status_label, c.counts ? `integrity ${c.score}` : null, c.counts ? VERDICT_LABEL[c.verdict] : null,
                  c.outcome ? c.outcome_label : null].filter(Boolean).join(", ");
  const title = c.counts ? `Attempt ${c.attempt}` : "Never began";
  return h("li", { class: "attempts__item", "aria-current": c.current ? "true" : null },
    h("span", { class: "attempts__n display", "aria-hidden": "true" }, c.counts ? String(c.attempt) : "–"),
    h("div", {},
      c.current ? h("span", { class: "attempts__title" }, `${title}, this page`)
        : h("a", { class: "attempts__title", href: `/admin/sessions/${encodeURIComponent(c.id)}` }, title),
      h("span", { class: "sub" }, `${atTime(c.started_at || c.created_at)}. ${status}`),
      c.candidate_name !== data.session.candidate_name
        ? h("span", { class: "sub sub--attention" }, `As ${c.candidate_name}`) : null));
}

function auditItem(e, attempt = null) {
  return h("li", {},
    h("span", { class: "mono muted" }, attempt === null ? formatClockSeconds(e.at) : formatClock(e.at)),
    h("div", {},
      h("span", { class: "audit__title" }, e.title),
      h("span", { class: "audit__who" }, attempt === null ? ` ${ACTOR[e.actor] || `by ${e.actor}`}`
        : ` ${[e.actor === "system" ? null : `by ${e.actor}`, formatDay(e.at).toLowerCase(), `attempt ${attempt}`].filter(Boolean).join(", ")}`),
      e.text && h("p", { class: "audit__text" }, e.text),
      e.note && h("blockquote", { class: "audit__note" }, e.note)));
}

function renderAccess(d) {
  const s = d.session;
  const a = d.access;
  // A first attempt that's going well, or done with nothing decided, needs no panel.
  $("#access").hidden = !(a.block || a.history.length || a.chain.length > 1 || a.state === "review" || a.state === "used");
  $("#access").dataset.state = a.block ? "blocked" : a.state;
  setText($("#access-ref"), a.reference);
  setText($("#access-state"), accessState(s, a));
  $("#access-refused").hidden = !(a.latest && a.refused_at);
  setText($("#access-refused"), a.refused_at
    ? `Tried to check in again ${atTime(a.refused_at)}. They were given the reference above.` : "");
  $("#access-reason").hidden = !a.block?.reason;
  setText($("#access-reason"), a.block?.reason || "");

  // An attempt that was cut short: carry on with it, or start over.
  const choose = a.state === "review" && d.can_resume;
  $("#access-choice").hidden = !choose;
  const act = (label, kind) => h("button", { class: "button button--quiet button--small", type: "button",
                                             onclick: () => access.open(kind, s) }, label);
  $("#access-actions").replaceChildren(...[
    a.actions.unflag ? act("Unflag…", "unflag") : null,
    a.actions.retake && !choose ? act("Allow retake…", "retake") : null,
    a.actions.unblock ? act("Unblock…", "unblock") : null,
  ].filter(Boolean));

  $("#access-chain").hidden = a.chain.length < 2;
  $("#access-chain").replaceChildren(...a.chain.map(attemptItem));
  $("#access-history").hidden = a.history.length === 0;
  setText($("#access-history-count"), String(a.history.length));
  $("#access-history-list").replaceChildren(...a.history.map((e) => auditItem(e, e.attempt)));
}

$("#access-resume").addEventListener("click", () => decision.open("resume", who(data)));
$("#access-fresh").addEventListener("click", () => access.open("retake", data.session));

const ACTOR = { system: "by the proctoring system", candidate: "by the candidate" };

function renderAudit(d) {
  const entries = d.log.filter((e) => !isAccessEntry(e));
  $("#audit").hidden = entries.length === 0;
  if (!entries.length) return;
  const warnings = entries.filter((e) => e.kind === "warning" || e.kind === "final_warning").length;
  const resumes = entries.filter((e) => e.kind === "resume_approved").length;
  setText($("#audit-summary"), [
    warnings ? `${warnings} ${warnings === 1 ? "warning" : "warnings"} shown to the candidate.` : "No warnings shown to the candidate.",
    resumes ? `Resumed ${resumes === 1 ? "once" : `${resumes} times`}; the exam now ends below ${d.auto_end_below}.`
      : `The exam ends below ${d.auto_end_below} integrity.`,
  ].join(" "));
  $("#audit-list").replaceChildren(...entries.map((e) => auditItem(e)));
}

function verdictRule(s) {
  const calculated = VERDICT_LABEL[s.computed_verdict].toLowerCase();
  if (s.verdict_override) return `A reviewer set this verdict. The calculation says ${calculated}.`;
  // A confirmed identity problem flags the session whatever the score (see Identity below).
  const identity = (s.identity?.issues || []).some((i) => i === "mismatch" || i === "roster");
  if (s.computed_verdict === "FLAGGED" && identity && s.integrity_score >= 70) {
    return "Flagged because of an identity problem, whatever the score. See Identity below.";
  }
  return { CLEAN: "Scores of 90 and above are clean.",
           REVIEW: "Scores from 70 to 89 need a review.",
           FLAGGED: "Scores below 70 are flagged." }[s.computed_verdict];
}

function whoWhen(by, at) {
  if (!at) return "";
  return `Reviewer’s note${by ? `, ${by}` : ""}, ${formatDay(at).toLowerCase()} at ${formatClock(at)}`;
}

function renderDecision(d) {
  const s = d.session;
  const el = $("#outcome");
  el.className = s.outcome ? `outcome outcome--${s.outcome}` : "outcome muted";
  setText(el, s.outcome ? OUTCOME_LABEL[s.outcome] : "Not decided yet");
  setText($("#outcome-reason"), s.outcome_override
    ? `A reviewer set this outcome. Calculated: ${OUTCOME_LABEL[s.computed_outcome] || "not decided"}. ${s.outcome_reason}`
    : s.outcome_reason);
  $("#change-outcome").disabled = s.status === "live";
  $("#change-outcome").title = s.status === "live" ? "You can change it once the exam has ended." : "";
  $("#outcome-override").hidden = !s.outcome_override;
  setText($("#outcome-note"), d.outcome_note || "");
  setText($("#outcome-meta"), whoWhen(d.outcome_overridden_by, d.outcome_overridden_at));
}

function renderMarks({ session: s, breakdown: b }) {
  const r = s.result || {};
  $("#marks-gauge").hidden = !b;
  if (!b) {
    setText($("#marks-percent"), "––");
    setText($("#marks-of"), "");
    $("#pass-result").className = "pass"; // a resumed session was marked once; it isn't now
    setText($("#pass-result"), "");
    setText($("#marks-counts"), "");
    setText($("#marks-rule"), s.status === "live" && r.questions
      ? `Marked when the exam ends. ${r.answered} of ${r.questions} answered so far.`
      : r.questions ? "Not marked yet." : "This session has no answer key, so it wasn’t marked.");
    return;
  }
  setText($("#marks-percent"), `${formatMarks(b.percent)}%`);
  setText($("#marks-of"), `${formatMarks(b.awarded)} of ${formatMarks(b.total)} marks`);
  $("#marks-fill").style.width = `${Math.min(100, b.percent)}%`;
  const tick = $("#pass-tick");
  tick.style.left = `${b.pass_percent}%`;
  $("#marks-bar").style.setProperty("--pass", `${b.pass_percent}%`);
  setText(tick, `${b.pass_percent}%`);
  const pass = $("#pass-result");
  pass.className = `pass pass--${b.passed ? "yes" : "no"}`;
  setText(pass, b.passed ? "Passed" : "Failed");
  setText($("#marks-counts"), `${b.correct} right, ${b.wrong} wrong, ${b.blank} blank`);
  setText($("#marks-rule"), `The pass mark is ${b.pass_percent}%.`);
}

let shown = null; // the shield on screen, as "score/line": redrawn (and poured) only when it changes

function renderScore({ session: s, score, override_note: note, overridden_at: at, overridden_by: by }) {
  const line = s.min_integrity ?? 70;
  const below = score.score < line;
  setText($("#score"), String(score.score));
  $("#score").classList.toggle("hero__num--below", below);
  $("#score-remark").hidden = !below;
  if (shown !== `${score.score}/${line}`) {
    shown = `${score.score}/${line}`;
    renderShield($("#hero-shield"), { score: score.score, threshold: line,
                                       label: `Integrity ${score.score} out of 100. This exam needs ${line}.` });
  }
  const chip = $("#verdict");
  chip.className = `verdict verdict--${s.verdict}`;
  setText(chip, VERDICT_LABEL[s.verdict]);
  setText($("#verdict-rule"), verdictRule(s));
  $("#change-verdict").disabled = false;
  $("#override").hidden = !s.verdict_override;
  setText($("#override-note"), note || "");
  setText($("#override-meta"), whoWhen(by, at));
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
  // The chart is of points lost, so events that cost none are only in the list.
  const costly = rows.filter((r) => r.penalty > 0);
  $("#why-chart").hidden = costly.length === 0;
  if (costly.length) breakdown.update(costly);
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
  const start = Date.parse(s.started_at || s.created_at);
  // Reviewers' later changes (verdict, outcome) aren't part of the exam's time line.
  const notes = data.log.filter((e) => !e.kind.endsWith("_changed") && !isAccessEntry(e))
    .map((e) => ({ ...e, at: Math.max(0, Date.parse(e.at) - start) }));
  const last = Math.max(...events.map((e) => e.at + e.duration_ms));
  timeline.render(events, Math.max(lengthMs(s), last, 30000), notes, data.questions.path);
}

function selectEvent(e) {
  if (e.snapshot_url) {
    lightbox.open(e, events);
    return;
  }
  showTab("evidence");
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
    h("td", { class: "log__event" }, e.label,
      e.detail || e.question ? h("span", { class: "sub" },
        [e.detail, e.question && `On question ${e.question}.`].filter(Boolean).join(" ")) : null),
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
      const skeleton = h("span", { class: "handoff__skeleton sk", "aria-hidden": "true" });
      img.addEventListener("load", () => handoff(skeleton), { once: true });
      img.addEventListener("error", () => {
        skeleton.hidden = true;
        img.closest("button").dataset.broken = "";
      });
      thumbs.set(e.id, h("li", {}, h("button", { type: "button", class: "thumb", onclick: () => lightbox.open(events.find((x) => x.id === e.id), events) },
        h("span", { class: "thumb__frame handoff" }, img, skeleton),
        h("span", { class: "visually-hidden" }, "Open snapshot: "),
        h("span", { class: "thumb__cap" },
          h("span", { class: `sev sev--${e.severity}`, title: `${SEVERITY_LABEL[e.severity]} severity` }),
          h("span", { class: "thumb__name" }, e.label),
          h("span", { class: "mono muted" }, formatDuration(e.at))))));
    }
    return thumbs.get(e.id);
  }));
}

// ---------------------------------------------------------------- answers and device

const LETTERS = "ABCDEF";
const STATUS_WORD = { correct: "Correct", partial: "Partly right", wrong: "Wrong", blank: "Blank" };

/** `chosen`: one option's index, or a list of them for a question with several right answers. */
function answerLine(q, chosen) {
  const picked = [chosen ?? []].flat();
  if (!picked.length) return h("dd", { class: "muted" }, "Not answered");
  return h("dd", {}, picked.map((index) => [index, q.order.indexOf(index)]).sort((a, b) => a[1] - b[1])
    .map(([index, place]) => h("div", {},
      h("span", { class: "qa__letter mono" }, LETTERS[place] ?? "?"), q.options[index])));
}

/** "42 s on screen, opened twice, answer changed 3 times", or "" when it was never opened. */
function timeLine(t) {
  if (!t) return "";
  const times = (n) => (n === 2 ? "twice" : `${n} times`);
  return [`${formatSeconds(t.seconds * 1000)} on screen`, t.visits > 1 && `opened ${times(t.visits)}`,
          t.changes > 1 && `answer changed ${t.changes === 2 ? "once" : times(t.changes - 1)}`].filter(Boolean).join(", ");
}

function renderContext({ session: s, breakdown: b, answers, questions, client_info: info, calibration }) {
  const r = s.result || {};
  if (!b) {
    setText($("#answers-note"), s.status === "live"
      ? `Saved as the candidate chooses them: ${r.answered || 0} of ${r.questions || 0} so far. The breakdown appears when the exam ends.`
      : Object.keys(answers || {}).length ? "Answered without an answer key, so they weren’t marked." : "No answers were saved.");
    $("#answers").replaceChildren();
  } else {
    setText($("#answers-note"), `In the order this candidate saw them; letters are theirs too${
      b.shuffled_options || b.shuffled_questions ? " (their paper was shuffled)" : ""}.`);
    $("#answers").replaceChildren(...b.questions.map((q) => {
      const sign = q.awarded > 0 ? "+" : q.awarded < 0 ? "−" : "";
      return h("li", {},
        h("div", { class: "qa__head" },
          h("span", { class: "mono muted" }, String(q.number)),
          h("span", {}, q.text),
          h("span", { class: "mono" }, `${sign}${formatMarks(Math.abs(q.awarded))}`)),
        h("dl", { class: "qa__lines" },
          h("dt", {}, STATUS_WORD[q.status]), answerLine(q, q.chosen),
          q.status !== "correct" && h("dt", {}, "Right answer"),
          q.status !== "correct" && answerLine(q, q.correct),
          questions.times[q.id] && h("dt", {}, "Time"),
          questions.times[q.id] && h("dd", {}, timeLine(questions.times[q.id]))));
    }));
  }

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
  renderDecision(data);
  renderMarks(data);
  renderScore(data);
  renderIdentity(data.identity, { startMs: start, totalMs: lengthMs(s), events, live: s.status === "live" });
  renderWhy(data.score);
  renderTimeline(s);
  renderPending(data);
  renderLocks(data, { openPhoto: (eventId) => selectEvent(events.find((e) => e.id === eventId)) });
  renderAccess(data);
  renderAudit(data);
  renderLog(s, fresh.map((e) => e.id));
  renderGallery();
  renderContext(data);
  setText($("#count-evidence"), events.length ? String(events.length) : "");
  syncTabs();
  if (fresh.length) setText($("#announce"), `New event: ${fresh.at(-1).label}. Score now ${data.score.score}.`);
  root.removeAttribute("aria-busy");
  if (firstRender) handoff($("#hero-skeleton"));
}

function showProblem(title, detail, retry = true) {
  $("#content").hidden = true;
  $("#session-menu").hidden = true;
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
    emails.refresh();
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

const count = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;

function menuItems() {
  if (!data) return [];
  const s = data.session;
  const items = [...accessItems(s, access.open, () => decision.open("resume", who(data))), { separator: true }];
  if (s.locked) items.push({ label: "Unlock…", onSelect: () => decision.open("unlock", who(data)) });
  if (s.status === "live") {
    const on = !data.text_version;
    items.push({
      label: on ? "Show questions as text" : "Show questions as pictures",
      onSelect: () => act(async () => {
        await adminFetch(`${api}/text-version`, { method: "POST", json: { on } });
        await load();
      }, on ? `${s.candidate_name} gets normal text, for a screen reader, from the next question they open.`
        : `${s.candidate_name} sees pictures again from the next question they open.`),
    });
    items.push({
      label: "End exam now", danger: true, hold: true, hint: "Hold",
      onSelect: () => act(async () => {
        await adminFetch(`${api}/terminate`, { method: "POST" });
        await load();
      }, `${s.candidate_name}’s exam was ended. The answers they saved are marked.`),
    }, { separator: true });
  }
  items.push({
    label: "Delete session", danger: true, hold: true, hint: "Hold",
    onSelect: () => act(async () => {
      leaving = true;
      try {
        await adminFetch(api, { method: "DELETE" });
      } catch (err) {
        leaving = false;
        throw err;
      }
      window.location.assign("/admin/sessions");
    }),
  });
  return items;
}

async function act(run, done = "") {
  try {
    await run();
    if (done) setText($("#announce"), done);
  } catch (err) {
    if (err.status !== 401) setText($("#announce"), `${err.message} Try again.`);
  }
}

initMenuButton($("#session-menu"), menuItems, { label: "Session actions" });

const verdictDialog = $("#verdict-dialog");

$("#change-verdict").addEventListener("click", () => {
  const s = data.session;
  setText($("#verdict-calculated"), `The score of ${data.score.score} works out as ${VERDICT_LABEL[s.computed_verdict].toLowerCase()}.`);
  for (const radio of $$("input[name=verdict]")) radio.checked = radio.value === s.verdict;
  $("#verdict-note").value = data.override_note || "";
  setText($("#verdict-error"), "");
  $("#verdict-note").removeAttribute("aria-invalid");
  $("#verdict-reset").hidden = !s.verdict_override;
  showVerdictEffect();
  verdictDialog.showModal();
});
// Changing Flagged on an attempt that ended early is the same decision as Unflag.
function showVerdictEffect() {
  const picked = $("input[name=verdict]:checked")?.value;
  $("#verdict-effect").hidden = !(data.session.access.unflag_grants && picked && picked !== "FLAGGED");
}
for (const radio of $$("input[name=verdict]")) radio.addEventListener("change", showVerdictEffect);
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

const outcomeDialog = $("#outcome-dialog");

$("#change-outcome").addEventListener("click", () => {
  const s = data.session;
  setText($("#outcome-calculated"), `Calculated: ${OUTCOME_LABEL[s.computed_outcome] || "not decided"}. ${s.outcome_reason}`);
  for (const radio of $$("input[name=outcome]")) radio.checked = radio.value === s.outcome;
  $("#outcome-note-input").value = data.outcome_note || "";
  setText($("#outcome-error"), "");
  $("#outcome-note-input").removeAttribute("aria-invalid");
  $("#outcome-reset").hidden = !s.outcome_override;
  outcomeDialog.showModal();
});
$("#outcome-cancel").addEventListener("click", () => outcomeDialog.close());

async function saveOutcome(outcome, note) {
  const buttons = $$("#outcome-form .dialog__actions button");
  for (const b of buttons) b.disabled = true;
  try {
    await adminFetch(`${api}/outcome`, { method: "POST", json: { outcome, note } });
    await load();
    outcomeDialog.close();
  } catch (err) {
    if (err.status !== 401) setText($("#outcome-error"), err.message);
  } finally {
    for (const b of buttons) b.disabled = false;
  }
}

$("#outcome-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const chosen = $("input[name=outcome]:checked");
  const note = $("#outcome-note-input");
  if (!chosen) {
    setText($("#outcome-error"), "Choose an outcome.");
    return;
  }
  if (!note.value.trim()) {
    note.setAttribute("aria-invalid", "true");
    setText($("#outcome-error"), "Add a short note explaining the change.");
    note.focus();
    return;
  }
  saveOutcome(chosen.value, note.value.trim());
});
$("#outcome-reset").addEventListener("click", () => saveOutcome(null, null));

// ---------------------------------------------------------------- start

$("#resume-session").addEventListener("click", () => decision.open("resume", who(data)));
initMagnetic($("#pending-resume"));
$("#pending-resume").addEventListener("click", () => decision.open("resume", who(data)));
$("#pending-decline").addEventListener("click", () => decision.open("decline", who(data)));

$("#lock-unlock").addEventListener("click", () => decision.open("unlock", who(data)));
$("#lock-end").addEventListener("click", () => decision.open("end", who(data)));

$("#retry").addEventListener("click", load);

// ---------------------------------------------------------------- tabs

const tabs = $$("#detail-tabs [role=tab]");
const pill = initPill($("#detail-tabs"));
const tabName = (tab) => tab.id.replace(/^tab-/, "");

function showTab(name, { focus = false } = {}) {
  const target = tabs.find((t) => tabName(t) === name && !t.hidden) || tabs[0];
  for (const tab of tabs) {
    const on = tab === target;
    tab.setAttribute("aria-selected", String(on));
    tab.tabIndex = on ? 0 : -1;
    $(`#${tab.getAttribute("aria-controls")}`).hidden = !on;
  }
  pill.update();
  if (focus) target.focus();
  const hash = tabName(target) === "overview" ? "" : `#${tabName(target)}`;
  if (window.location.hash !== hash) history.replaceState(null, "", hash || window.location.pathname);
}

// Identity and Emails have a tab only when the session has something to show there.
function syncTabs() {
  $("#tab-identity").hidden = $("#identity").hidden;
  $("#tab-emails").hidden = $("#emails").hidden;
  const current = tabs.find((t) => t.getAttribute("aria-selected") === "true");
  if (current?.hidden) showTab("overview");
  else pill.update({ animate: false });
}
new MutationObserver(syncTabs).observe($("#emails"), { attributes: true, attributeFilter: ["hidden"] });

for (const tab of tabs) {
  tab.addEventListener("click", () => showTab(tabName(tab)));
  tab.addEventListener("keydown", (event) => {
    const shown = tabs.filter((t) => !t.hidden);
    const i = shown.indexOf(tab);
    const next = { ArrowRight: shown[(i + 1) % shown.length], ArrowLeft: shown[(i - 1 + shown.length) % shown.length],
                   Home: shown[0], End: shown.at(-1) }[event.key];
    if (!next) return;
    event.preventDefault();
    showTab(tabName(next), { focus: true });
  });
}
showTab(window.location.hash.slice(1) || "overview");

// ---------------------------------------------------------------- the PDF

// The report prints times in the reviewer's time zone, like this page.
const pdfButton = $("#download-pdf");
initDownload(pdfButton, {
  url: `${pdfButton.dataset.href}?tz=${encodeURIComponent(Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC")}`,
  fallbackName: () => `session-report-${(data?.session.candidate_id || id).replace(/[^\w.-]+/g, "_")}.pdf`,
  again: "Save PDF again",
});

connectLive({
  onUpdate: (session) => { if (session.id === id) refreshSoon(); },
  onDeleted: (deleted) => { if (deleted === id && !leaving) gone(); },
  onReconnect: load,
  onEmergency: (payload) => { if (payload.session_id === id) refreshSoon(); },
});

setInterval(() => {
  if (data?.session.status !== "live" || !data.session.started_at) return;
  setText($("#fact-length"), formatDuration(lengthMs(data.session)));
}, 1000);
setInterval(() => {
  if (data?.session.status === "live" && events.length) renderTimeline(data.session);
}, 10000);

load();
