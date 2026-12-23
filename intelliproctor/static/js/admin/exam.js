// Admin drive page: the drive's head, readiness, settings, check-in, duplicate and delete.
// Tracks and questions are in bank.js, import in bank-import.js, the candidate list in
// candidates.js, who gets the text version in text-version.js and roster photos in roster.js.
import { $, $$, h, setText } from "../lib/dom.js";
import { initImport } from "./bank-import.js";
import { initBank, openFirstUnfinished, renderBank } from "./bank.js";
import { initCandidates } from "./candidates.js";
import { adminFetch } from "./http.js";
import { initDownload } from "./download.js";
import { initRoster } from "./roster.js";
import { initTextVersion } from "./text-version.js";
import { initMenuButton } from "../ui/menu.js";
import { initTilt } from "../ui/tilt.js";
import { initSwitch, initToggle, setToggle } from "../ui/toggle.js";

const root = $("#exam-edit");

// Settings and dialogs: numbers with a short range are sliders (09), on/off settings are
// switches (01). Both sit over native inputs, so the forms read them as usual.
for (const slider of $$(".tilt")) {
  const input = $(".tilt__input", slider);
  const { unit = "", zero } = input.dataset;
  const number = slider.dataset.for && document.getElementById(slider.dataset.for);
  if (number) { // the slider goes in steps; the number beside it takes any value and is saved
    const follow = () => {
      input.value = number.value || input.min;
      input.dispatchEvent(new Event("redraw"));
    };
    input.addEventListener("input", () => { number.value = input.value; });
    number.addEventListener("input", follow);
    number.addEventListener("filled", follow);
  }
  initTilt(slider, { format: (v) => (v === 0 && zero ? zero : `${v}${unit}`) });
}
for (const input of $$(".toggle__input")) initSwitch(input);
const api = `/admin/api/exams/${root.dataset.examId}`;
const SETTINGS = ["name", "code", "duration_min", "pass_percent", "eligibility_min_integrity",
                  "auto_end_below", "max_resumes", "id_approval_timeout_min", "attempts_allowed"];
const FLAGS = ["shuffle_questions", "shuffle_options", "id_check", "roster_only"];
const CHOICES = ["selection_mode", "release_policy", "id_policy", "lock_mode"];
const LOCK_MODE = { strict: "Strict", grace: "Grace", flag_only: "Flag only" };
const idDocumentBoxes = () => $$('#settings-form input[name="id_documents"]');
const plural = (n, one, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;

let exam = null;

const announce = (text) => setText($("#announce"), text);
const pageError = (text = "") => setText($("#page-error"), text);

// ---------------------------------------------------------------- render

function renderHead() {
  document.title = `${exam.name} – IntelliProctor review`;
  setText($("#exam-title"), exam.name);
  setText($("#fact-code"), exam.code);
  setText($("#fact-checkin"), exam.active ? "Open for check-in" : "Closed");
  setText($("#fact-tracks"), `${plural(exam.track_count, "track")} offered`);
  setText($("#fact-questions"), `${plural(exam.question_count, "question")} in the bank`);
  setText($("#fact-sessions"), exam.session_count ? plural(exam.session_count, "candidate") : "No candidates yet");

  const toggle = $("#toggle-active");
  toggle.disabled = !exam.active && exam.problems.length > 0; // the readiness box says why
  setToggle(toggle, exam.active, { animate: false });
  $("#copy-link").hidden = !exam.active;

  const lock = $("#lock-note");
  lock.hidden = !exam.locked;
  setText(lock, exam.locked
    ? `${plural(exam.session_count, "candidate has", "candidates have")} checked in to this drive, so its sections, questions and code are fixed and every result keeps its meaning. You can still rename tracks, change their pass marks and choose which are offered. To change more, duplicate the drive.`
    : "");

  const box = $("#readiness");
  box.hidden = exam.problems.length === 0;
  setText($("#readiness-lead"), exam.active
    ? "Check-in is open, but:"
    : `Before you open check-in, fix ${exam.problems.length === 1 ? "this" : `these ${exam.problems.length} things`}:`);
  $("#readiness-list").replaceChildren(...exam.problems.map((p) => h("li", null, p)));
}

function fillSettings() {
  const form = $("#settings-form");
  for (const key of SETTINGS) {
    const input = form.elements[key];
    input.value = exam[key];
    // Redraws the slider, or the one that follows this number.
    input.dispatchEvent(new Event(input.type === "range" ? "input" : "filled"));
  }
  for (const key of FLAGS) form.elements[key].checked = Boolean(exam[key]);
  for (const key of CHOICES) form.elements[key].value = exam[key];
  for (const box of idDocumentBoxes()) box.checked = exam.id_documents.includes(box.value);
  form.elements.code.readOnly = exam.locked;
  form.elements.code.title = exam.locked ? "Fixed: candidates have used this code" : "";
}

function render({ settings = false } = {}) {
  renderHead();
  renderBank(exam);
  if (settings) fillSettings();
  root.removeAttribute("aria-busy");
}

async function load() {
  try {
    exam = (await adminFetch(api)).exam;
    openFirstUnfinished(exam);
    render({ settings: true });
  } catch (err) {
    if (err.status === 404) {
      pageError("This drive no longer exists.");
    } else if (err.status !== 401) {
      pageError(`The drive didn’t load: ${err.message}`);
    }
  }
}

/** Show the drive the server sent back after a change. */
function apply(next, message) {
  exam = next;
  render();
  if (message) announce(message);
}

/** Run a change, then show the drive the server sends back. */
async function change(promise, message) {
  pageError();
  try {
    exam = (await promise).exam;
    render();
    if (message) announce(message);
    return true;
  } catch (err) {
    if (err.status !== 401) pageError(err.message);
    return false;
  }
}

// ---------------------------------------------------------------- check-in, link, delete

initToggle($("#toggle-active"), {
  onChange: async (active) => {
    const done = await change(adminFetch(api, { method: "PATCH", json: { active } }),
                              active ? "Open for check-in." : "Check-in closed.");
    if (!done) setToggle($("#toggle-active"), exam.active); // the server refused: flip back
  },
});

$("#copy-link").addEventListener("click", async (event) => {
  try {
    await navigator.clipboard.writeText(exam.link);
    setText(event.currentTarget, "Copied");
    setTimeout(() => setText($("#copy-link"), "Copy candidate link"), 1800);
  } catch {
    announce(`Copy this link: ${exam.link}`);
  }
});

const confirmDialog = $("#confirm");

function ask({ title, text, yes, no, run }) {
  setText($("#confirm-title"), title);
  setText($("#confirm-text"), text);
  setText($("#confirm-yes"), yes);
  setText($("#confirm-no"), no);
  setText($("#confirm-error"), "");
  $("#confirm-yes").onclick = async () => {
    $("#confirm-yes").disabled = true;
    try {
      await run();
      confirmDialog.close();
    } catch (err) {
      if (err.status !== 401) setText($("#confirm-error"), err.message);
    } finally {
      $("#confirm-yes").disabled = false;
    }
  };
  confirmDialog.showModal();
}
$("#confirm-no").addEventListener("click", () => confirmDialog.close());

const ctx = { api, ask, announce, apply, change, exam: () => exam };
initBank(ctx);
initImport(ctx);
initCandidates(ctx);
initTextVersion({ api, announce });
initRoster({ api, ask, announce });

// Duplicate, and Delete drive (held to confirm) while no candidate has checked in.
initMenuButton($("#exam-menu"), () => {
  if (!exam) return [];
  const items = [{ label: "Duplicate drive", onSelect: openDuplicate }];
  if (!exam.locked) {
    items.push({ separator: true }, {
      label: "Delete drive", danger: true, hold: true, hint: "Hold",
      onSelect: async () => {
        try {
          await adminFetch(api, { method: "DELETE" });
          window.location.assign("/admin/exams");
        } catch (err) {
          if (err.status !== 401) pageError(`${err.message} Try again.`);
        }
      },
    });
  }
  return items;
}, { label: "Drive actions" });

// ---------------------------------------------------------------- duplicate

const dupDialog = $("#dup-dialog");
function openDuplicate() {
  $("#dup-name").value = `Copy of ${exam.name}`.slice(0, 120);
  $("#dup-code").value = "";
  $("#dup-code").placeholder = `${exam.code}-2`;
  for (const id of ["dup-name-error", "dup-code-error", "dup-error"]) setText($(`#${id}`), "");
  dupDialog.showModal();
}
$("#dup-cancel").addEventListener("click", () => dupDialog.close());
$("#dup-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  for (const id of ["dup-name-error", "dup-code-error", "dup-error"]) setText($(`#${id}`), "");
  try {
    const { exam: copy } = await adminFetch(`${api}/duplicate`, {
      method: "POST",
      json: { name: $("#dup-name").value, code: $("#dup-code").value.trim().toUpperCase() || null },
    });
    window.location.assign(`/admin/exams/${copy.id}`);
  } catch (err) {
    const field = ["name", "code"].includes(err.body?.field) ? err.body.field : null;
    if (field) setText($(`#dup-${field}-error`), err.message);
    else if (err.status !== 401) setText($("#dup-error"), err.message);
  }
});

// ---------------------------------------------------------------- settings

const settingsForm = $("#settings-form");

function clearSettingErrors() {
  for (const key of SETTINGS) {
    setText($(`#s-${key}-error`), "");
    settingsForm.elements[key].removeAttribute("aria-invalid");
  }
}

settingsForm.addEventListener("input", () => setText($("#settings-status"), "Unsaved changes"));

function showSettingError(field, message) {
  setText($(`#s-${field}-error`), message);
  settingsForm.elements[field].setAttribute("aria-invalid", "true");
  settingsForm.elements[field].focus();
  setText($("#settings-status"), "Not saved");
}

const CODE_PATTERN = /^[A-Z0-9][A-Z0-9-]{1,31}$/;

function settingsProblem(json) {
  if (!json.name) return ["name", "Name is required."];
  if (json.code !== undefined && !CODE_PATTERN.test(json.code)) {
    return ["code", "Use 2 to 32 capital letters, digits or dashes, such as MATH-101."];
  }
  for (const key of SETTINGS) {
    const input = settingsForm.elements[key];
    if (input.type === "number" && !input.validity.valid) {
      return [key, `Enter a whole number from ${input.min} to ${input.max}.`];
    }
  }
  return null;
}

settingsForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  clearSettingErrors();
  pageError();
  const json = {};
  for (const key of SETTINGS) {
    const value = settingsForm.elements[key].value.trim();
    json[key] = key === "name" || key === "code" ? value : (value === "" ? "" : Number(value));
  }
  json.code = json.code.toUpperCase();
  if (exam.locked) delete json.code;
  for (const key of FLAGS) json[key] = settingsForm.elements[key].checked;
  for (const key of CHOICES) json[key] = settingsForm.elements[key].value;
  json.id_documents = idDocumentBoxes().filter((b) => b.checked).map((b) => b.value);
  setText($("#s-id_documents-error"), "");
  const problem = settingsProblem(json);
  if (problem) {
    showSettingError(...problem);
    return;
  }
  if (!json.id_documents.length) {
    setText($("#s-id_documents-error"), "Accept at least one kind of ID.");
    setText($("#settings-status"), "Not saved");
    idDocumentBoxes()[0].focus();
    return;
  }
  const save = $("#settings-save");
  const send = async (extra = {}) => {
    exam = (await adminFetch(api, { method: "PATCH", json: { ...json, ...extra } })).exam;
    render({ settings: true });
    setText($("#settings-status"), "Saved");
  };
  setText($("#s-lock_mode-error"), "");
  save.disabled = true;
  try {
    await send();
  } catch (err) {
    const field = err.body?.field;
    if (err.code === "live_sessions") {
      setText($("#settings-status"), "Not saved yet");
      ask({
        title: `Switch to ${LOCK_MODE[json.lock_mode]}?`,
        text: `${err.message} They read the old rule before they started.`,
        yes: `Switch to ${LOCK_MODE[json.lock_mode]}`,
        no: `Keep ${LOCK_MODE[exam.lock_mode]}`,
        run: () => send({ confirm_live: true }),
      });
    } else if (SETTINGS.includes(field)) {
      showSettingError(field, err.message);
    } else if (field === "id_documents" || field === "lock_mode") {
      setText($(`#s-${field}-error`), err.message);
      setText($("#settings-status"), "Not saved");
    } else if (err.status !== 401) {
      setText($("#settings-status"), `Not saved: ${err.message}`);
      if (err.body?.problems) pageError(err.body.problems.join(" "));
    }
  } finally {
    save.disabled = false;
  }
});

// The CSV prints times in the reviewer’s time zone, like the PDF report.
const csv = $("#download-csv");
initDownload(csv, {
  url: `${csv.dataset.href}?tz=${encodeURIComponent(Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC")}`,
  fallbackName: () => `results-${exam?.code || "drive"}.csv`,
  again: "Save CSV again",
});

load();
