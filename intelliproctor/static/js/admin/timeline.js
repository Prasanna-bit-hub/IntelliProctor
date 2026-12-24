// Horizontal event timeline: one lane per event type, bars placed by start time and as wide as
// the event lasted. Plain HTML, so every bar is a real button with a label.
import { h, setText } from "../lib/dom.js";
import { formatDuration, formatSeconds, lasted, SEVERITY_LABEL } from "../lib/format.js";

const RANK = { high: 0, medium: 1, low: 2 };
const STEPS_S = [5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600, 7200];
const MAX_TICKS = 8;

function ticks(totalMs) {
  const total = totalMs / 1000;
  const step = STEPS_S.find((s) => total / s <= MAX_TICKS) ?? STEPS_S.at(-1);
  const out = [];
  for (let s = 0; s <= total; s += step) out.push(s * 1000);
  return out;
}

/** Lanes ordered by severity, then by when each type first happened. */
function lanesOf(events) {
  const lanes = new Map();
  for (const e of events) {
    if (!lanes.has(e.type)) lanes.set(e.type, { type: e.type, label: e.label, severity: e.severity, events: [] });
    lanes.get(e.type).events.push(e);
  }
  return [...lanes.values()].sort((a, b) =>
    RANK[a.severity] - RANK[b.severity] || a.events[0].at - b.events[0].at);
}

/** Warnings and decisions, as markers in a lane of their own above the events. */
function notesLane(allNotes, totalMs) {
  // What happened after the exam's end (a request, a decision while stopped) is in the list below.
  const notes = allNotes.filter((n) => n.at <= totalMs + 1000);
  if (!notes.length) return null;
  return h("div", { class: "tl__lane tl__lane--notes", role: "group", "aria-label": "Warnings and decisions" },
    h("div", { class: "tl__label" }, h("span", { class: "tl__name" }, "Warnings and decisions")),
    h("div", { class: "tl__track" }, notes.map((n) => {
      const when = formatDuration(Math.min(n.at, totalMs));
      const mark = h("span", { class: `tl__note tl__note--${n.kind}`, role: "img",
                               "aria-label": `${n.title}, at ${when}`, title: `${n.title}, at ${when}` });
      mark.style.left = `${Math.min(Math.max(n.at / totalMs, 0), 1) * 100}%`;
      return mark;
    })));
}

/** Which question was on screen when, as a lane of numbered stretches. */
function questionsLane(path, totalMs) {
  const shown = path.filter((p) => p.number && p.at < totalMs);
  if (!shown.length) return null;
  return h("div", { class: "tl__lane tl__lane--questions", role: "group", "aria-label": "Question on screen" },
    h("div", { class: "tl__label" }, h("span", { class: "tl__name" }, "Question on screen")),
    h("div", { class: "tl__track" }, shown.map((p) => {
      const until = Math.min(p.until, totalMs);
      const words = `Question ${p.number}, ${formatDuration(p.at)} to ${formatDuration(until)}`;
      const part = h("span", { class: "tl__q", role: "img", "aria-label": words, title: words },
        h("span", { class: "mono" }, String(p.number)));
      part.style.left = `${(p.at / totalMs) * 100}%`;
      part.style.width = `${((until - p.at) / totalMs) * 100}%`;
      return part;
    })));
}

/**
 * `events` and `notes` carry `at` (ms from the start); `path` is the questions' { number, at,
 * until }. Returns { render(events, totalMs, notes, path), clear(message) }.
 */
export function createTimeline(root, { onSelect }) {
  const tip = h("div", { class: "tl__tip", role: "presentation", hidden: true });
  let current = null; // the one bar in the tab order
  let order = [];

  function showTip(mark, e) {
    tip.replaceChildren(
      h("strong", {}, e.duration_ms || e.ongoing
        ? `${formatSeconds(e.duration_ms)}${e.ongoing ? " so far" : ""}` : "Instant"),
      h("span", {}, e.label),
      e.detail && h("span", { class: "tl__detail" }, e.detail),
      h("span", { class: "muted" }, `${SEVERITY_LABEL[e.severity]} severity, at ${formatDuration(e.at)}${
        e.question ? `, on question ${e.question}` : ""}`));
    tip.hidden = false;
    const box = root.getBoundingClientRect();
    const m = mark.getBoundingClientRect();
    const left = Math.min(Math.max(m.left - box.left + m.width / 2 - tip.offsetWidth / 2, 0),
      box.width - tip.offsetWidth);
    tip.style.left = `${left}px`;
    tip.style.top = `${m.top - box.top - tip.offsetHeight - 6}px`;
  }
  const hideTip = () => { tip.hidden = true; };

  function bar(e, totalMs) {
    const mark = h("button", {
      type: "button", class: `tl__mark tl__mark--${e.severity}`, dataset: { id: e.id, ongoing: e.ongoing },
      tabindex: e.id === current ? "0" : "-1",
      "aria-label": `${e.label}, ${SEVERITY_LABEL[e.severity].toLowerCase()} severity, at ${formatDuration(e.at)}, ${lasted(e)}${
        e.question ? `, on question ${e.question}` : ""}${e.detail ? `. ${e.detail}` : ""}${
        e.has_snapshot ? ", has a snapshot" : ""}`,
      onclick: () => { setCurrent(e.id); onSelect(e); },
      onpointerenter: () => showTip(mark, e), onpointerleave: hideTip,
      onfocus: () => showTip(mark, e), onblur: hideTip,
    });
    mark.style.left = `${Math.min((e.at / totalMs) * 100, 100)}%`;
    mark.style.width = `${Math.min(e.duration_ms, totalMs - e.at) / totalMs * 100}%`;
    return mark;
  }

  function setCurrent(id, focus = false) {
    current = id;
    for (const m of root.querySelectorAll(".tl__mark")) {
      const on = m.dataset.id === id;
      m.tabIndex = on ? 0 : -1;
      if (on && focus) m.focus();
    }
  }

  root.addEventListener("keydown", (event) => {
    const i = order.indexOf(current);
    const next = { ArrowRight: i + 1, ArrowDown: i + 1, ArrowLeft: i - 1, ArrowUp: i - 1,
                   Home: 0, End: order.length - 1 }[event.key];
    if (next === undefined || !order.length) return;
    event.preventDefault();
    setCurrent(order[Math.min(Math.max(next, 0), order.length - 1)], true);
  });

  return {
    render(events, totalMs, notes = [], path = []) {
      const focused = root.contains(document.activeElement) ? document.activeElement.dataset.id : null;
      order = events.map((e) => e.id);
      if (!order.includes(current)) current = order[0] ?? null;
      const at = ticks(totalMs);
      const grid = h("div", { class: "tl__grid", "aria-hidden": "true" }, at.map((ms) => {
        const line = h("span", { class: "tl__line" });
        line.style.left = `${(ms / totalMs) * 100}%`;
        return line;
      }));
      const axis = h("div", { class: "tl__axis mono", "aria-hidden": "true" }, at.map((ms) => {
        const label = h("span", {}, formatDuration(ms));
        label.style.left = `${(ms / totalMs) * 100}%`;
        return label;
      }));
      const lanes = lanesOf(events).map((lane) => h("div", { class: "tl__lane", role: "group", "aria-label": lane.label },
        h("div", { class: "tl__label" },
          h("span", { class: `sev sev--${lane.severity}` }, h("span", { class: "visually-hidden" }, `${SEVERITY_LABEL[lane.severity]}: `)),
          h("span", { class: "tl__name", title: lane.label }, lane.label),
          lane.events.length > 1 && h("span", { class: "muted mono" }, `${lane.events.length}×`)),
        h("div", { class: "tl__track" }, lane.events.map((e) => bar(e, totalMs)))));
      hideTip();
      root.replaceChildren(grid, notesLane(notes, totalMs) ?? "", questionsLane(path, totalMs) ?? "", ...lanes, axis, tip);
      if (focused) setCurrent(focused, true);
    },
    clear(message) {
      const p = h("p", { class: "muted" });
      setText(p, message);
      root.replaceChildren(p);
    },
  };
}
