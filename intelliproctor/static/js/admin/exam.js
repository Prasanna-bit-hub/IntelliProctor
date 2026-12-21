// Admin exam editor: questions (add, edit, reorder, delete), settings, check-in, duplicate.
import { $, $$, h, setText } from "../lib/dom.js";
import { formatMarks, marksLabel } from "../lib/format.js";
import { adminFetch } from "./http.js";
import { initRoster } from "./roster.js";

const root = $("#exam-edit");
const api = `/admin/api/exams/${root.dataset.examId}`;
const LETTERS = "ABCDEF";
const MAX_OPTIONS = 6;
const SETTINGS = ["name", "code", "duration_min", "pass_percent", "eligibility_min_integrity",
                  "auto_end_below", "max_resumes"];
const FLAGS = ["shuffle_questions", "shuffle_options", "show_result_to_candidate"];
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
  setText($("#fact-questions"), `${plural(exam.question_count, "question")}, ${marksLabel(exam.total_marks)}`);
  setText($("#fact-sessions"), exam.session_count ? plural(exam.session_count, "candidate") : "No candidates yet");

  const toggle = $("#toggle-active");
  toggle.disabled = !exam.active && exam.question_count === 0; // the empty state says why
  setText(toggle, exam.active ? "Close check-in" : "Open for check-in");
  toggle.classList.toggle("button--quiet", exam.active);
  $("#copy-link").hidden = !exam.active;
  $("#delete-exam").hidden = exam.locked;
  $("#add-question").hidden = exam.locked;

  const lock = $("#lock-note");
  lock.hidden = !exam.locked;
  setText(lock, exam.locked
    ? `${plural(exam.session_count, "candidate has", "candidates have")} taken this exam, so its questions and code are fixed and every result keeps its meaning. To change them, duplicate the exam.`
    : "");
}

function optionItem(option, index) {
  return h("li", { class: "q__opt", "data-correct": option.correct || null },
    h("span", { class: "q__letter mono", "aria-hidden": "true" }, LETTERS[index]),
    h("span", { class: "q__opt-text" }, option.text),
    option.correct && h("span", { class: "q__correct" }, h("span", { "aria-hidden": "true" }, "✓ "), "Correct"));
}

function questionItem(q, index) {
  const last = index === exam.questions.length - 1;
  const actions = exam.locked ? null : h("div", { class: "q__actions" },
    h("button", { class: "button button--quiet button--small", type: "button", disabled: index === 0 || null,
                  onclick: () => move(index, -1), "aria-label": `Move question ${index + 1} up` }, "Move up"),
    h("button", { class: "button button--quiet button--small", type: "button", disabled: last || null,
                  onclick: () => move(index, 1), "aria-label": `Move question ${index + 1} down` }, "Move down"),
    h("button", { class: "button button--quiet button--small", type: "button",
                  onclick: () => openQuestion(q), "aria-label": `Edit question ${index + 1}` }, "Edit"),
    h("button", { class: "button button--quiet button--small", type: "button",
                  onclick: () => deleteQuestion(q, index), "aria-label": `Delete question ${index + 1}` }, "Delete"));
  const scoring = q.negative_marks
    ? `${marksLabel(q.marks)}, −${formatMarks(q.negative_marks)} if wrong`
    : marksLabel(q.marks);
  return h("li", { class: "q", dataset: { id: q.id } },
    h("div", { class: "q__head" },
      h("span", { class: "q__n mono", "aria-hidden": "true" }, String(index + 1)),
      h("p", { class: "q__text" }, h("span", { class: "visually-hidden" }, `Question ${index + 1}: `), q.text),
      h("span", { class: "q__marks mono" }, scoring)),
    h("ol", { class: "q__options", "aria-label": "Options" }, q.options.map(optionItem)),
    actions);
}

function renderQuestions() {
  $("#qlist").replaceChildren(...exam.questions.map(questionItem));
  $("#q-empty").hidden = exam.questions.length > 0;
  setText($("#questions-sum"), exam.questions.length
    ? `${plural(exam.questions.length, "question")} worth ${marksLabel(exam.total_marks)}, in the order candidates see them${exam.shuffle_questions ? " unless shuffled" : ""}.`
    : "None yet.");
}

function fillSettings() {
  const form = $("#settings-form");
  for (const key of SETTINGS) form.elements[key].value = exam[key];
  for (const key of FLAGS) form.elements[key].checked = Boolean(exam[key]);
  form.elements.code.readOnly = exam.locked;
  form.elements.code.title = exam.locked ? "Fixed: candidates have used this code" : "";
}

function render({ settings = false } = {}) {
  renderHead();
  renderQuestions();
  if (settings) fillSettings();
  root.removeAttribute("aria-busy");
}

async function load() {
  try {
    exam = (await adminFetch(api)).exam;
    render({ settings: true });
  } catch (err) {
    if (err.status === 404) {
      pageError("This exam no longer exists.");
    } else if (err.status !== 401) {
      pageError(`The exam didn’t load: ${err.message}`);
    }
  }
}

/** Run a change, then show the exam the server sends back. */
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

$("#toggle-active").addEventListener("click", () => change(
  adminFetch(api, { method: "PATCH", json: { active: !exam.active } }),
  exam.active ? "Check-in closed." : "Open for check-in."));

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

initRoster({ api, ask, announce });

$("#delete-exam").addEventListener("click", () => ask({
  title: "Delete this exam?",
  text: `This deletes ${exam.name} and its ${plural(exam.question_count, "question")}. No candidate has taken it. You can’t undo this.`,
  yes: "Delete exam",
  no: "Keep exam",
  run: async () => {
    await adminFetch(api, { method: "DELETE" });
    window.location.assign("/admin/exams");
  },
}));

// ---------------------------------------------------------------- duplicate

const dupDialog = $("#dup-dialog");
$("#duplicate").addEventListener("click", () => {
  $("#dup-name").value = `Copy of ${exam.name}`.slice(0, 120);
  $("#dup-code").value = "";
  $("#dup-code").placeholder = `${exam.code}-2`;
  for (const id of ["dup-name-error", "dup-code-error", "dup-error"]) setText($(`#${id}`), "");
  dupDialog.showModal();
});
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

// ---------------------------------------------------------------- questions

async function move(index, by) {
  const ids = exam.questions.map((q) => q.id);
  const [id] = ids.splice(index, 1);
  ids.splice(index + by, 0, id);
  if (await change(adminFetch(`${api}/questions/order`, { method: "PUT", json: { ids } }),
                   `Question moved to position ${index + by + 1}.`)) {
    // Keep focus on the same control of the moved question.
    const label = by < 0 ? "up" : "down";
    const item = $(`#qlist li[data-id="${CSS.escape(id)}"]`);
    const button = item && [...item.querySelectorAll("button")].find((b) => b.textContent === `Move ${label}` && !b.disabled);
    (button || item?.querySelector("button"))?.focus();
  }
}

function deleteQuestion(q, index) {
  ask({
    title: `Delete question ${index + 1}?`,
    text: `“${q.text.length > 120 ? `${q.text.slice(0, 117)}…` : q.text}” and its options will be removed.${
      exam.questions.length === 1 && exam.active ? " It’s the last question, so check-in will close." : ""}`,
    yes: "Delete question",
    no: "Keep it",
    run: async () => {
      exam = (await adminFetch(`${api}/questions/${encodeURIComponent(q.id)}`, { method: "DELETE" })).exam;
      render();
      announce("Question deleted.");
    },
  });
}

const qDialog = $("#q-dialog");
const qForm = $("#q-form");
let editing = null; // question being edited, or null when adding
let draft = [];     // [{ text, correct }]

function renderOptions(focusIndex = null) {
  const list = $("#q-options");
  list.replaceChildren(...draft.map((option, i) => {
    const radio = h("input", { type: "radio", name: "q-correct", value: String(i),
                               "aria-label": `Option ${LETTERS[i]} is the correct answer` });
    radio.checked = option.correct;
    radio.addEventListener("change", () => {
      draft.forEach((o, j) => { o.correct = j === i; });
      setText($("#q-correct-error"), "");
    });
    const input = h("input", { class: "input", type: "text", maxlength: "500", value: option.text,
                               "aria-label": `Option ${LETTERS[i]}` });
    input.addEventListener("input", () => { draft[i].text = input.value; });
    const remove = h("button", { class: "button button--quiet button--small", type: "button",
                                 "aria-label": `Remove option ${LETTERS[i]}`,
                                 disabled: draft.length <= 2 || null }, "Remove");
    remove.addEventListener("click", () => {
      draft.splice(i, 1);
      renderOptions(Math.min(i, draft.length - 1));
    });
    return h("li", { class: "q-edit-opt" },
      h("label", { class: "q-edit-opt__pick" }, radio,
        h("span", { class: "mono", "aria-hidden": "true" }, LETTERS[i])),
      input, remove);
  }));
  $("#q-add-option").disabled = draft.length >= MAX_OPTIONS;
  if (focusIndex !== null) list.querySelectorAll("input.input")[focusIndex]?.focus();
}

function clearQuestionErrors() {
  for (const id of ["text", "options", "correct", "marks", "negative_marks"]) setText($(`#q-${id}-error`), "");
  setText($("#q-error"), "");
  for (const el of $$("[aria-invalid]", qForm)) el.removeAttribute("aria-invalid");
}

function openQuestion(q = null) {
  editing = q;
  clearQuestionErrors();
  setText($("#q-title"), q ? `Edit question ${exam.questions.indexOf(q) + 1}` : "Add a question");
  $("#q-text").value = q?.text ?? "";
  draft = q ? q.options.map((o) => ({ ...o })) : [0, 1, 2, 3].map(() => ({ text: "", correct: false }));
  $("#q-marks").value = q ? formatMarks(q.marks) : "1";
  $("#q-negative").value = q ? formatMarks(q.negative_marks) : "0";
  renderOptions();
  qDialog.showModal();
  $("#q-text").focus();
}

$("#add-question").addEventListener("click", () => openQuestion());
$("#q-cancel").addEventListener("click", () => qDialog.close());
$("#q-add-option").addEventListener("click", () => {
  draft.push({ text: "", correct: false });
  renderOptions(draft.length - 1);
});

const QUESTION_FIELDS = { text: "#q-text", marks: "#q-marks", negative_marks: "#q-negative" };

function showQuestionError(field, message) {
  setText($(`#q-${field}-error`), message);
  const input = QUESTION_FIELDS[field] && $(QUESTION_FIELDS[field]);
  if (input) {
    input.setAttribute("aria-invalid", "true");
    input.focus();
  } else {
    $("#q-options input")?.focus();
  }
}

const MARKS_PATTERN = /^\d{1,3}(\.\d{1,2})?$/;

// The common mistakes, caught before sending. The server checks everything again.
function questionProblem({ text, options, marks, negative_marks: negative }) {
  if (!text.trim()) return ["text", "Question is required."];
  const seen = [];
  for (const [i, option] of options.entries()) {
    const value = option.text.trim().toLocaleLowerCase();
    if (!value) return ["options", `Option ${LETTERS[i]} is empty.`];
    if (seen.includes(value)) return ["options", `Option ${LETTERS[i]} repeats an earlier option.`];
    seen.push(value);
  }
  if (options.filter((o) => o.correct).length !== 1) return ["correct", "Mark exactly one option as correct."];
  if (!MARKS_PATTERN.test(marks) || Number(marks) < 0.01 || Number(marks) > 100) {
    return ["marks", "Marks must be from 0.01 to 100, with at most two decimal places."];
  }
  if (!MARKS_PATTERN.test(negative) || Number(negative) > 100) {
    return ["negative_marks", "Negative marks must be from 0 to 100, with at most two decimal places."];
  }
  if (Number(negative) > Number(marks)) return ["negative_marks", "Negative marks can't be more than the question's marks."];
  return null;
}

qForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  clearQuestionErrors();
  const payload = {
    text: $("#q-text").value,
    options: draft.map((o) => ({ text: o.text, correct: o.correct })),
    marks: $("#q-marks").value.trim(),
    negative_marks: $("#q-negative").value.trim() || "0",
  };
  const problem = questionProblem(payload);
  if (problem) {
    showQuestionError(...problem);
    return;
  }
  const save = $("#q-save");
  save.disabled = true;
  try {
    const url = editing ? `${api}/questions/${encodeURIComponent(editing.id)}` : `${api}/questions`;
    exam = (await adminFetch(url, { method: editing ? "PUT" : "POST", json: payload })).exam;
    render();
    qDialog.close();
    announce(editing ? "Question saved." : "Question added.");
  } catch (err) {
    const field = err.body?.field;
    if (field && $(`#q-${field}-error`)) {
      showQuestionError(field, err.message);
    } else if (err.status !== 401) {
      setText($("#q-error"), err.message);
    }
  } finally {
    save.disabled = false;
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
  const problem = settingsProblem(json);
  if (problem) {
    showSettingError(...problem);
    return;
  }
  const save = $("#settings-save");
  save.disabled = true;
  try {
    exam = (await adminFetch(api, { method: "PATCH", json })).exam;
    render({ settings: true });
    setText($("#settings-status"), "Saved");
  } catch (err) {
    const field = err.body?.field;
    if (SETTINGS.includes(field)) {
      showSettingError(field, err.message);
    } else if (err.status !== 401) {
      setText($("#settings-status"), `Not saved: ${err.message}`);
    }
  } finally {
    save.disabled = false;
  }
});

// The CSV prints times in the reviewer's time zone, like the PDF report.
const csv = $("#download-csv");
csv.href += `?tz=${encodeURIComponent(Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC")}`;

load();
