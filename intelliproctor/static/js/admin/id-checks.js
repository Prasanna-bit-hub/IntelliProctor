// ID checks page: every ID that needs a reviewer. Candidates waiting now first (with the time
// left before they carry on flagged), then IDs that carried on and wait to be confirmed.
// Decisions: approve, reject (ends the session and blocks the ID), ask to retake, and delete an
// Aadhaar photo that shows the number. The server decides what each one does.
import { $, h, setText } from "../lib/dom.js";
import { adminFetch } from "./http.js";
import { connectLive, showIdCount } from "./live.js";
import { initHold } from "../ui/hold.js";

const root = $("#idq");
const list = $("#list");
const REFRESH_MS = 600;

const STATE = {
  held: ["waiting", "Waiting for you"],
  review: ["review", "Weak match: carried on"],
  allowed: ["flagged", "Carried on, flagged"],
};

let items = [];
let clockOffset = 0; // server time minus this computer's time
let rejecting = null;

const fixed = (x) => Number(x).toFixed(2);
const thresholdText = (x) => String(Math.round(x * 1000) / 1000);

function photo(label, url, missing) {
  const body = url
    ? h("a", { class: "idphoto__frame", href: url, target: "_blank", rel: "noopener",
               "aria-label": `${label}, opens full size in a new tab` },
        h("img", { src: url, alt: "", loading: "lazy", width: "240", height: "240" }))
    : h("span", { class: "idphoto__frame idphoto__frame--empty" }, missing);
  return h("figure", { class: "idphoto" }, body,
    h("figcaption", {}, h("span", { class: "idphoto__label" }, label)));
}

function cardFace(c) {
  if (c.similarity === null) {
    return c.band === "unreadable" ? "No face could be read on the ID."
      : "Not compared: no face was checked in.";
  }
  const word = { match: "a match", weak: "a weak match", no_match: "no match" }[c.band] ?? c.band;
  return `${fixed(c.similarity)} against the check-in face: ${word}. A match needs ${
    thresholdText(c.match_from)}; weak from ${thresholdText(c.weak_from)}.`;
}

function besideFace(c) {
  if (c.together_similarity === null) return "Not compared.";
  return c.together_similarity >= c.same_person_from
    ? `${fixed(c.together_similarity)}: the person who checked in is holding the ID.`
    : `${fixed(c.together_similarity)}: not the face that checked in (needs ${thresholdText(c.same_person_from)}).`;
}

function timeLeft(c) {
  if (c.state !== "held" || !c.held_at) return null;
  const deadline = Date.parse(c.held_at) + (c.timeout_min || 10) * 60_000;
  return deadline - (Date.now() + clockOffset);
}

function clockText(ms) {
  const s = Math.max(0, Math.ceil(ms / 1000));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
}

// The time left as a big clock, with what happens when it runs out.
function countdown(id, ms) {
  return h("div", { class: "idq__countdown", dataset: { countdown: id } },
    h("span", { class: "idq__clock display" }, clockText(ms)),
    h("span", { class: "idq__until" }, countdownText(ms)));
}

function countdownText(ms) {
  if (ms <= 0) return "Time’s up: they carry on, flagged.";
  return "left to decide. Then they carry on, flagged.";
}

// A hold-to-confirm button, for deleting the Aadhaar photos.
function holdButton(label, onConfirm) {
  const button = h("button", { type: "button", class: "button button--small button--danger hold", dataset: { holdMs: "1000" } },
    h("span", { class: "hold__fill", "aria-hidden": "true" }),
    h("span", { class: "hold__label" }, label));
  button.title = "Press and hold for 1 second.";
  initHold(button, { onConfirm });
  return button;
}

function item(it) {
  const s = it.session;
  const c = it.id_check;
  const [kind, word] = STATE[c.state] ?? ["review", c.state];
  const facts = [
    ["ID", `${c.document_label}${c.document === "aadhaar" && c.masked_confirmed ? " (candidate confirmed the number is covered)" : ""}`],
    ["Face on the ID", cardFace(c)],
    ["Face beside the ID", besideFace(c)],
  ];
  if (it.roster_similarity !== null && it.roster_similarity !== undefined) {
    facts.push(["Roster photo", `${fixed(it.roster_similarity)} against the check-in face`]);
  }
  if (c.why_text) facts.push(["Why you’re asked", c.why_text]);
  if (c.tries) facts.push(["Tries", String(c.tries)]);
  if (c.images_deleted_reason === "number_visible") facts.push(["Photos", "Deleted: the Aadhaar number could be read."]);

  const act = (label, action, extra = {}) => h("button", {
    type: "button", class: `button button--small ${extra.quiet ? "button--quiet" : "button--pill"}`,
    onclick: () => decide(it, action, label) }, label);
  const actions = [
    act("Approve", "approve"),
    h("button", { type: "button", class: "button button--small button--quiet", onclick: () => openReject(it) }, "Reject…"),
    c.can_retake ? act("Ask to retake", "retake", { quiet: true }) : null,
    c.document === "aadhaar" && (c.card_photo_url || c.together_photo_url)
      ? holdButton("Number visible: hold to delete photos", () => decide(it, "delete-photos", "Photos deleted"))
      : null,
    h("a", { class: "button button--small button--quiet", href: `/admin/sessions/${encodeURIComponent(s.id)}` }, "Open session"),
  ];
  const left = timeLeft(c);
  return h("li", { class: `idq__item idq__item--${kind}`, dataset: { id: s.id } },
    h("div", { class: "idq__head" },
      h("div", null,
        h("p", { class: "label" }, s.candidate_id),
        h("h2", null, s.candidate_name),
        h("p", { class: "idq__meta" }, [s.exam_name, s.track_name].filter(Boolean).map((t) => h("span", null, t)))),
      left === null ? null : countdown(s.id, left),
      h("span", { class: `idq__chip idq__chip--${kind}` }, word)),
    h("div", { class: "identity__photos idq__photos" },
      photo("ID close up", c.card_photo_url, c.images_deleted_at ? "Deleted" : "None"),
      photo("ID beside the face", c.together_photo_url, c.images_deleted_at ? "Deleted" : "None"),
      photo("Check-in photo", it.checkin_photo_url, "Not taken"),
      photo("Roster photo", it.roster_photo_url, "None for this candidate ID")),
    h("dl", { class: "identity__facts idq__facts" }, facts.flatMap(([k, v]) => [h("dt", null, k), h("dd", null, v)])),
    h("div", { class: "idq__actions" }, actions),
    h("p", { class: "field-error", dataset: { error: s.id }, role: "alert" }));
}

function render() {
  const waiting = items.filter((it) => it.id_check.state === "held").length;
  setText($("#summary"), items.length
    ? `${items.length} ${items.length === 1 ? "ID needs" : "IDs need"} a decision${waiting ? `, ${waiting} waiting now` : ""}.`
    : "");
  // Rebuilt only when something changed, so a refresh doesn't reload the photos.
  const key = JSON.stringify(items);
  if (list.dataset.key !== key) {
    list.dataset.key = key;
    list.replaceChildren(...items.map(item));
  }
  $("#state-empty").hidden = items.length > 0;
  showIdCount(items.length);
}

async function load() {
  try {
    const data = await adminFetch("/admin/api/id-checks");
    clockOffset = Date.parse(data.server_now) - Date.now();
    items = data.items;
    setText($("#page-error"), "");
    render();
  } catch (err) {
    if (err.status !== 401) setText($("#page-error"), err.message);
  } finally {
    root.setAttribute("aria-busy", "false");
  }
}

let pending = 0;
function refreshSoon() {
  pending ||= setTimeout(() => { pending = 0; load(); }, REFRESH_MS);
}

function showError(it, message) {
  setText(list.querySelector(`[data-error="${CSS.escape(it.session.id)}"]`), message);
}

async function decide(it, action, label, body = {}) {
  try {
    await adminFetch(`/admin/api/sessions/${encodeURIComponent(it.session.id)}/id-check/${action}`,
                     { method: "POST", json: body });
    setText($("#announce"), `${it.session.candidate_name}: ${label.toLowerCase()} done.`);
    await load();
  } catch (err) {
    if (err.status !== 401) showError(it, err.message);
  }
}

// ---------------------------------------------------------------- reject

const dialog = $("#reject-dialog");
function openReject(it) {
  rejecting = it;
  setText($("#reject-text"), `${it.session.candidate_name}’s session ends now and their outcome becomes Not eligible. `
    + "Their candidate ID, and this card, can’t check in to the drive again.");
  $("#reject-reason").value = "";
  setText($("#reject-error"), "");
  dialog.showModal();
  $("#reject-reason").focus();
}
$("#reject-cancel").addEventListener("click", () => dialog.close());
$("#reject-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const reason = $("#reject-reason").value.trim();
  if (!reason) {
    setText($("#reject-error"), "Say why, in a few words.");
    return;
  }
  const button = $("#reject-confirm");
  button.disabled = true;
  try {
    await adminFetch(`/admin/api/sessions/${encodeURIComponent(rejecting.session.id)}/id-check/reject`,
                     { method: "POST", json: { reason } });
    dialog.close();
    setText($("#announce"), `${rejecting.session.candidate_name}’s ID was rejected.`);
    await load();
  } catch (err) {
    if (err.status !== 401) setText($("#reject-error"), err.message);
  } finally {
    button.disabled = false;
  }
});

// ---------------------------------------------------------------- live

setInterval(() => {
  let expired = false;
  for (const it of items) {
    const el = list.querySelector(`[data-countdown="${CSS.escape(it.session.id)}"]`);
    const left = timeLeft(it.id_check);
    if (!el || left === null) continue;
    setText(el.querySelector(".idq__clock"), clockText(left));
    setText(el.querySelector(".idq__until"), countdownText(left));
    if (left <= 0) expired = true;
  }
  if (expired) refreshSoon(); // the server moves them on when asked
}, 1000);

connectLive({ onUpdate: refreshSoon, onIdCheck: refreshSoon, onReconnect: load });
load();
