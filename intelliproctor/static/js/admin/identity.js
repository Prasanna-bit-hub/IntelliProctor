// Identity card on the session page: the photos side by side, the liveness result, and how
// closely the face matched the check-in reference during the exam. Similarities only: the
// server never sends embeddings. It's an aid for the reviewer, not proof of who someone is.
import { $, h, setText } from "../lib/dom.js";
import { formatClockSeconds, formatDuration } from "../lib/format.js";

const SVG_NS = "http://www.w3.org/2000/svg";
const W = 720;
const H = 200;
const PAD = { top: 16, right: 16, bottom: 30, left: 40 };
const STEPS_MIN = [1, 2, 5, 10, 15, 30, 60];

const STATE = {
  ok: { glyph: "\u2713", word: "Same person throughout" },
  warn: { glyph: "\u26A0", word: "Needs a look" },
  none: { glyph: "\u2013", word: "Not checked" },
};

const ISSUE = {
  mismatch: ["high", "Identity mismatch: two checks in a row didn’t match the check-in face. See the snapshot in the event log."],
  roster: ["high", "The check-in face doesn’t match the roster photo. Compare the two photos below."],
  liveness: ["medium", "Liveness not confirmed: the candidate didn’t complete the blink-and-turn check, so a photo held up to the camera can’t be ruled out. Compare the check-in photo by hand."],
  not_checked: ["medium", "No face was checked in, so the exam couldn’t compare faces."],
  id_waiting: ["high", "The face on the ID didn’t match: the candidate is waiting for a reviewer on the ID checks page."],
  id_review: ["medium", "ID check needs review: the face on the ID was only a weak match, or matched only the roster photo. Compare the ID photos below."],
  id_mismatch: ["high", "ID mismatch: the face on the ID didn’t match, and the candidate carried on. Compare the ID photos below."],
  id_rejected: ["high", "A reviewer rejected this ID. The session was ended, and the candidate ID can’t check in to the drive again."],
};

// The ID check, in a reviewer's words.
const ID_STATE = {
  not_started: "Not done yet",
  capturing: "Taking the ID photos",
  retake: "Asked to take the ID photos again",
  passed: "The face on the ID matched",
  review: "Carried on with a weak match",
  held: "Waiting for a reviewer",
  allowed: "Carried on, flagged",
  approved: "Approved by a reviewer",
  rejected: "Rejected by a reviewer",
};

function idCheckText(c) {
  let text = ID_STATE[c.state] ?? c.state;
  if (c.similarity !== null && c.similarity !== undefined) {
    text += `. Face on the ID ${fixed(c.similarity)} (a match needs ${thresholdText(c.match_from)})`;
  } else if (c.band === "unreadable") {
    text += ". No face could be read on the ID";
  }
  if (c.document_label) text += `. ${c.document_label}`;
  if (c.decided_by && ["approved", "rejected"].includes(c.state)) {
    text += `. ${c.state === "approved" ? "Approved" : "Rejected"} by ${c.decided_by}${c.decision_note ? `: “${c.decision_note}”` : ""}`;
  }
  return text.endsWith("”") ? text : `${text}.`;
}

const TRIGGER = {
  interval: "Regular check",
  face_back: "Face back in view",
  people: "After other people were seen",
  resume: "After a resume",
  rejoin: "After the page reloaded",
};
const RESULT = { match: "Matched", mismatch: "Didn’t match", skipped: "Skipped (face at an angle or too small)" };

function svg(tag, attrs = {}, ...children) {
  const el = document.createElementNS(SVG_NS, tag);
  for (const [k, v] of Object.entries(attrs)) if (v !== null && v !== undefined) el.setAttribute(k, String(v));
  for (const c of children.flat()) if (c) el.append(c instanceof Node ? c : document.createTextNode(String(c)));
  return el;
}

const fixed = (x) => Number(x).toFixed(2);
const thresholdText = (x) => String(Math.round(x * 1000) / 1000); // 0.363, not 0.36

function claim(d) {
  if (d.purged_at) {
    return `The face data for this session passed its retention period and was deleted on ${
      formatClockSeconds(d.purged_at)}. The similarity figures below are what’s left.`;
  }
  if (d.state === "none") return "No face was checked in for this session.";
  if (d.roster.photo_url && d.roster.matched) {
    return "The check-in face matched this candidate’s roster photo, and the exam compared later frames with the check-in. This supports your review; it doesn’t prove who took the exam.";
  }
  if (d.roster.photo_url && d.roster.matched === false) {
    return "The check-in face doesn’t match the roster photo for this candidate ID.";
  }
  return "There’s no roster photo for this candidate ID, so this only shows that the same person took the whole exam, not who they are.";
}

function photo(label, url, missing, note) {
  const body = url
    ? h("a", { class: "idphoto__frame", href: url, target: "_blank", rel: "noopener",
               "aria-label": `${label}, opens full size in a new tab` },
        h("img", { src: url, alt: "", loading: "lazy", width: "240", height: "240" }))
    : h("span", { class: "idphoto__frame idphoto__frame--empty" }, missing);
  return h("figure", { class: "idphoto" }, body,
    h("figcaption", {}, h("span", { class: "idphoto__label" }, label), note && h("span", { class: "muted" }, note)));
}

function livenessText(live) {
  if (!live) return "Not done";
  const turns = `head turned ${Math.round(live.left_deg ?? 0)}° and ${Math.round(live.right_deg ?? 0)}°`;
  if (live.passed) return `Passed: ${live.blinks} blinks, ${turns}, in ${Math.round((live.ms ?? 0) / 1000)} s`;
  const tries = live.attempts === 1 ? "1 try" : `${live.attempts} tries`;
  return `Not confirmed after ${tries} (last try: ${live.blinks} blinks, ${turns})`;
}

function checksText(checks, live) {
  if (!checks.length) return live ? "None yet" : "None";
  const count = (r) => checks.filter((c) => c.result === r).length;
  const parts = [`${count("match")} matched`, `${count("mismatch")} didn’t match`];
  if (count("skipped")) parts.push(`${count("skipped")} skipped`);
  return `${checks.length} ${checks.length === 1 ? "check" : "checks"}: ${parts.join(", ")}`;
}

// ---------------------------------------------------------------------------- the chart

function minuteTicks(totalMin) {
  const step = STEPS_MIN.find((s) => totalMin / s <= 8) ?? 60;
  const out = [];
  for (let m = 0; m <= totalMin + 1e-9; m += step) out.push(m);
  return out;
}

/**
 * Similarity over time: a dot per check, joined by a line, the threshold as a dashed rule,
 * mismatch checks as crosses and the time an "Identity mismatch" was open shaded behind them.
 * Skipped checks have no similarity, so they sit as ticks on the time axis.
 */
function drawChart(plot, tip, d, { startMs, totalMs, events }) {
  const points = d.checks.map((c) => ({ ...c, t: Math.max(0, Date.parse(c.at) - startMs) }));
  const scored = points.filter((p) => p.similarity !== null);
  const lo = Math.min(0, ...scored.map((p) => p.similarity));
  const spanMs = Math.max(totalMs, ...points.map((p) => p.t), 60_000);
  const x = (t) => PAD.left + (t / spanMs) * (W - PAD.left - PAD.right);
  const y = (s) => PAD.top + ((1 - s) / (1 - lo)) * (H - PAD.top - PAD.bottom);
  const base = H - PAD.bottom;

  const grid = [lo, 0.5, 1].filter((v, i, a) => a.indexOf(v) === i).map((v) => svg("g", {},
    svg("line", { class: "simchart__grid", x1: PAD.left, x2: W - PAD.right, y1: y(v), y2: y(v) }),
    svg("text", { class: "simchart__axis", x: PAD.left - 8, y: y(v) + 4, "text-anchor": "end" }, fixed(v))));
  const xticks = minuteTicks(spanMs / 60_000).map((m) => svg("text", {
    class: "simchart__axis", x: x(m * 60_000), y: base + 20, "text-anchor": "middle" }, `${m} min`));

  const bands = events.filter((e) => e.type === "identity_mismatch").map((e) => {
    const from = x(Math.max(0, e.at));
    const to = x(Math.min(spanMs, e.at + (e.duration_ms || 0)));
    return svg("rect", { class: "simchart__band", x: from, y: PAD.top, width: Math.max(to - from, 3),
                         height: base - PAD.top });
  });

  const threshold = [
    svg("line", { class: "simchart__threshold", x1: PAD.left, x2: W - PAD.right, y1: y(d.threshold), y2: y(d.threshold) }),
    svg("text", { class: "simchart__label", x: W - PAD.right, y: y(d.threshold) - 6, "text-anchor": "end" },
        `Match needs ${thresholdText(d.threshold)}`),
  ];
  const path = scored.length > 1
    ? svg("polyline", { class: "simchart__line", points: scored.map((p) => `${x(p.t)},${y(p.similarity)}`).join(" ") })
    : null;
  const marks = points.map((p) => {
    if (p.similarity === null) {
      return svg("line", { class: "simchart__skip", x1: x(p.t), x2: x(p.t), y1: base - 7, y2: base });
    }
    const [cx, cy] = [x(p.t), y(p.similarity)];
    if (p.result === "mismatch") {
      const r = 5;
      return svg("g", { class: "simchart__miss" },
        svg("line", { x1: cx - r, y1: cy - r, x2: cx + r, y2: cy + r }),
        svg("line", { x1: cx - r, y1: cy + r, x2: cx + r, y2: cy - r }));
    }
    return svg("circle", { class: "simchart__dot", cx, cy, r: 4 });
  });

  // Hit targets bigger than the marks, for the tooltip.
  const hits = points.map((p) => {
    const cy = p.similarity === null ? base - 4 : y(p.similarity);
    const hit = svg("circle", { class: "simchart__hit", cx: x(p.t), cy, r: 11 });
    hit.addEventListener("pointerenter", () => {
      setText(tip, `${formatDuration(p.t)} into the exam. ${TRIGGER[p.trigger] ?? p.trigger}: ${
        p.similarity === null ? RESULT.skipped : `${RESULT[p.result]}, ${fixed(p.similarity)}`}`);
      tip.hidden = false;
      const box = plot.getBoundingClientRect();
      const left = (x(p.t) / W) * box.width;
      tip.style.left = `${Math.min(Math.max(left, 90), box.width - 90)}px`;
      tip.style.top = `${(cy / H) * box.height}px`;
    });
    hit.addEventListener("pointerleave", () => { tip.hidden = true; });
    return hit;
  });

  const lowest = scored.length ? Math.min(...scored.map((p) => p.similarity)) : null;
  const label = scored.length
    ? `Face similarity at ${points.length} checks. Lowest ${fixed(lowest)}; a match needs ${thresholdText(d.threshold)}. The table below has every check.`
    : "No scored checks yet.";
  plot.replaceChildren(svg("svg", { viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": label },
    bands, grid, threshold, path, marks, xticks, hits), tip);
}

function checksTable(d, startMs) {
  return h("table", { class: "sessions simchart__table" },
    h("thead", {}, h("tr", {},
      h("th", { scope: "col" }, "Into the exam"), h("th", { scope: "col" }, "Why"),
      h("th", { scope: "col" }, "Result"), h("th", { scope: "col", class: "num" }, "Similarity"))),
    h("tbody", {}, d.checks.map((c) => h("tr", {},
      h("td", { class: "mono" }, formatDuration(Math.max(0, Date.parse(c.at) - startMs))),
      h("td", {}, TRIGGER[c.trigger] ?? c.trigger),
      h("td", {}, c.result === "mismatch" ? h("span", { class: "sev sev--high" }, RESULT.mismatch) : RESULT[c.result]),
      h("td", { class: "num mono" }, c.similarity === null ? "–" : fixed(c.similarity))))));
}

/** Render the card. `ctx`: { startMs, totalMs, events, live } from the page. */
export function renderIdentity(d, ctx) {
  const section = $("#identity");
  if (!d) {
    section.hidden = true;
    return;
  }
  section.hidden = false;
  const state = STATE[d.state] ?? STATE.none;
  const badge = $("#identity-state");
  badge.dataset.state = d.state;
  setText(badge, `${state.glyph} ${state.word}`);
  setText($("#identity-claim"), claim(d));

  $("#identity-issues").replaceChildren(...d.issues.map((issue) => {
    const [severity, text] = ISSUE[issue] ?? ["medium", issue];
    return h("li", {}, h("span", { class: `sev sev--${severity}` }, severity === "high" ? "High" : "Medium"), " ", text);
  }));

  const roster = d.roster;
  const rosterNote = roster.similarity === null || roster.similarity === undefined ? null
    : `Similarity ${fixed(roster.similarity)}: ${roster.matched ? "matches" : "doesn’t match"}`;
  // Rebuilt only when something in them changed, so live refreshes don't reload the images.
  const photos = $("#identity-photos");
  const idc = d.id_check;
  const key = JSON.stringify([roster.photo_url, rosterNote, d.checkin_photo_url, d.id_card_photo_url,
                              d.enrolled_at, d.purged_at, idc?.card_photo_url, idc?.together_photo_url,
                              idc?.images_deleted_at]);
  if (photos.dataset.key !== key) photos.dataset.key = key;
  else return renderRest(d, ctx);
  const idGone = idc?.images_deleted_at ? "Deleted" : "Not taken";
  photos.replaceChildren(
    photo("Roster photo", roster.photo_url, "None uploaded for this candidate ID", rosterNote),
    photo("Check-in photo", d.checkin_photo_url, d.purged_at ? "Deleted" : "Not taken", d.checkin_photo_url && d.enrolled_at && `Taken ${formatClockSeconds(d.enrolled_at)}`),
    // A drive with the ID check has its two ID photos; one without has V3's optional photo.
    ...(idc?.required
      ? [photo("ID close up", idc.card_photo_url, idGone, null),
         photo("ID beside the face", idc.together_photo_url, idGone, null)]
      : [photo("ID card photo", d.id_card_photo_url, d.purged_at ? "Deleted" : "Not added", null)]),
  );
  return renderRest(d, ctx);
}

function renderRest(d, ctx) {
  const facts = [
    ["Liveness", livenessText(d.liveness)],
    ["Checks during the exam", checksText(d.checks, ctx.live)],
    ["Match threshold", `${thresholdText(d.threshold)} similarity or more (a server setting)`],
  ];
  const idc = d.id_check;
  if (idc?.required) {
    facts.splice(1, 0, ["ID check", idc.needs_decision
      ? h("span", {}, `${idCheckText(idc)} `, h("a", { href: "/admin/id-checks" }, "Decide on the ID checks page"))
      : idCheckText(idc)]);
  }
  $("#identity-facts").replaceChildren(...facts.flatMap(([k, v]) => [h("dt", {}, k), h("dd", {}, v)]));

  const chart = $("#identity-chart");
  chart.hidden = !d.checks.length;
  if (d.checks.length) {
    drawChart($("#simchart-plot"), h("p", { class: "simchart__tip", hidden: true, role: "presentation" }), d, ctx);
    $("#simchart-table").replaceChildren(checksTable(d, ctx.startMs));
  }
}
