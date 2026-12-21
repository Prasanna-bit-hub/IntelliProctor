// Admin drive page: the tracks, their sections and question pools, and the dialogs that
// add and edit them. exam.js owns the drive; every change here sends the server's copy back
// through ctx.apply(), which renders the page again.
import { $, $$, h, setText } from "../lib/dom.js";
import { formatMarks, marksLabel } from "../lib/format.js";
import { plainText, renderInline, renderRich } from "../lib/richtext.js";
import { adminFetch } from "./http.js";

const LETTERS = "ABCDEF";
const MAX_OPTIONS = 6;
const DIFFICULTY = { easy: "Easy", medium: "Medium", hard: "Hard" };
const plural = (n, one, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;
const short = (text, n = 90) => {
  const plain = plainText(text);
  return plain.length > n ? `${plain.slice(0, n - 1)}…` : plain;
};

let ctx = null;
const openTracks = new Set();   // track ids shown open
const openPools = new Map();    // section id -> open?

// ---------------------------------------------------------------- reading the drive

function sectionIndex(exam) {
  const index = new Map();
  for (const track of exam.tracks) {
    for (const section of track.sections) index.set(section.id, { ...section, track });
  }
  return index;
}

function poolQuestions(exam, sectionId) {
  return exam.questions.filter((q) => q.section_id === sectionId);
}

/** How many questions one candidate on this track gets. */
function paperSize(track, index) {
  return track.sections.reduce((sum, s) => {
    const pool = s.shares_section_id ? index.get(s.shares_section_id) : s;
    return sum + (s.draw_count ?? pool?.pool_size ?? 0);
  }, 0);
}

function button(label, onclick, { primary = false, disabled = false, aria } = {}) {
  return h("button", {
    class: `button button--small${primary ? "" : " button--quiet"}`, type: "button",
    disabled: disabled || null, onclick, "aria-label": aria,
  }, label);
}

// ---------------------------------------------------------------- rendering

export function renderBank(exam) {
  const index = sectionIndex(exam);
  $("#tracks").replaceChildren(...exam.tracks.map((t, i) => trackItem(exam, t, i, index)));
  $("#add-track").hidden = exam.locked;
  $("#import-questions").hidden = exam.locked;
  const on = exam.tracks.filter((t) => t.enabled).length;
  setText($("#questions-sum"), exam.tracks.length
    ? `${plural(exam.tracks.length, "track")}, ${on} offered to candidates. ${plural(exam.question_count, "question")} in the bank.`
    : "No tracks yet.");
}

function trackItem(exam, track, index, sections) {
  const paper = paperSize(track, sections);
  const own = track.sections.filter((s) => !s.shares_section_id);
  const placeholders = own.reduce((n, s) => n + s.placeholders, 0);
  const facts = [
    `Pass mark ${track.pass_percent}%`,
    plural(track.sections.length, "section"),
    `${plural(paper, "question")} per candidate`,
  ];
  const last = index === exam.tracks.length - 1;
  const actions = h("div", { class: "track__actions" },
    button("Edit track", () => openTrack(track)),
    button(track.enabled ? "Stop offering" : "Offer to candidates", () => ctx.change(
      adminFetch(`${ctx.api}/tracks/${track.id}`, { method: "PATCH", json: { enabled: !track.enabled } }),
      track.enabled ? `${track.name} is no longer offered.` : `${track.name} is offered.`)),
    button("Move up", () => moveTrack(index, -1), { disabled: index === 0, aria: `Move ${track.name} up` }),
    button("Move down", () => moveTrack(index, 1), { disabled: last, aria: `Move ${track.name} down` }),
    exam.locked ? null : button("Add section", () => openSection(track)),
    exam.locked ? null : button("Delete track", () => deleteTrack(track)));

  const details = h("details", { class: "track", "data-off": track.enabled ? null : "",
                                 dataset: { id: String(track.id) } },
    h("summary", { class: "track__summary" },
      h("span", { class: "track__name" }, track.name),
      h("span", { class: "track__state" }, track.enabled ? "Offered" : "Not offered"),
      h("span", { class: "track__facts muted" }, facts.join(" · ")),
      placeholders ? h("span", { class: "tag tag--warn" }, plural(placeholders, "placeholder")) : null),
    h("div", { class: "track__body" },
      actions,
      track.sections.length
        ? h("ol", { class: "sections" }, track.sections.map((s, i) => sectionItem(exam, track, s, i, sections)))
        : h("p", { class: "muted" }, "No sections. Add one so candidates on this track have questions.")));
  details.open = openTracks.has(track.id);
  details.addEventListener("toggle", () => {
    if (details.open) openTracks.add(track.id);
    else openTracks.delete(track.id);
  });
  return details;
}

function sectionItem(exam, track, section, index, sections) {
  const shared = section.shares_section_id ? sections.get(section.shares_section_id) : null;
  const facts = [
    section.draw_count
      ? `${section.draw_count} of ${section.pool_size} questions per candidate`
      : `All ${plural(section.pool_size, "question")}`,
    section.time_limit_min ? `${section.time_limit_min} min` : null,
    section.cutoff_percent !== null ? `Cut-off ${section.cutoff_percent}%` : null,
  ].filter(Boolean);
  const last = index === track.sections.length - 1;
  const actions = h("div", { class: "section__actions" },
    exam.locked ? null : button("Edit section", () => openSection(track, section)),
    exam.locked || shared ? null : button("Add question", () => openQuestion(track, section), { primary: true }),
    exam.locked ? null : button("Move up", () => moveSection(track, index, -1),
                                { disabled: index === 0, aria: `Move ${section.name} up` }),
    exam.locked ? null : button("Move down", () => moveSection(track, index, 1),
                                { disabled: last, aria: `Move ${section.name} down` }),
    exam.locked ? null : button("Delete section", () => deleteSection(section)));

  let body;
  if (shared) {
    body = h("p", { class: "section__shared muted" },
      `Draws from ${shared.track.name} › ${shared.name}. Edit its questions there.`);
  } else {
    const questions = poolQuestions(exam, section.id);
    if (!questions.length) {
      body = h("p", { class: "section__empty muted" }, "No questions yet. Add one, or import a file.");
    } else {
      const pool = h("details", { class: "pool" },
        h("summary", null, `${plural(questions.length, "question")}${section.placeholders ? `, ${section.placeholders} still placeholders` : ""}`),
        h("ol", { class: "qlist" }, questions.map((q, i) => questionItem(exam, track, section, q, i, questions))));
      pool.open = openPools.get(section.id) ?? (questions.length <= 5 || section.placeholders > 0);
      pool.addEventListener("toggle", () => openPools.set(section.id, pool.open));
      body = pool;
    }
  }
  return h("li", { class: "section", dataset: { id: String(section.id) } },
    h("div", { class: "section__head" },
      h("h3", { class: "section__name" }, section.name),
      h("p", { class: "section__facts muted" }, facts.join(" · "))),
    actions, body);
}

function optionItem(option, index) {
  return h("li", { class: "q__opt", "data-correct": option.correct ? "" : null },
    h("span", { class: "q__letter mono", "aria-hidden": "true" }, LETTERS[index]),
    h("span", { class: "q__opt-text" }, renderInline(option.text)),
    option.correct && h("span", { class: "q__correct" }, h("span", { "aria-hidden": "true" }, "✓ "), "Correct"));
}

function questionItem(exam, track, section, q, index, list) {
  const n = index + 1;
  const scoring = q.negative_marks
    ? `${marksLabel(q.marks)}, −${formatMarks(q.negative_marks)} if wrong`
    : marksLabel(q.marks);
  const tags = [
    q.placeholder ? h("span", { class: "tag tag--warn" }, "Placeholder") : null,
    q.kind === "multi" ? h("span", { class: "tag" }, q.partial_marks ? "Several correct, partial marks" : "Several correct, all or nothing") : null,
    q.difficulty ? h("span", { class: "tag" }, DIFFICULTY[q.difficulty]) : null,
    ...q.tags.map((t) => h("span", { class: "tag tag--quiet" }, t)),
  ].filter(Boolean);
  const actions = exam.locked ? null : h("div", { class: "q__actions" },
    button("Move up", () => moveQuestion(list, index, -1), { disabled: index === 0, aria: `Move question ${n} up` }),
    button("Move down", () => moveQuestion(list, index, 1), { disabled: index === list.length - 1, aria: `Move question ${n} down` }),
    button("Edit", () => openQuestion(track, section, q), { aria: `Edit question ${n}` }),
    button("Delete", () => deleteQuestion(q, n), { aria: `Delete question ${n}` }));
  return h("li", { class: "q", "data-placeholder": q.placeholder ? "" : null, dataset: { id: q.id } },
    h("div", { class: "q__head" },
      h("span", { class: "q__n mono", "aria-hidden": "true" }, String(n)),
      h("div", { class: "q__text rich" }, h("span", { class: "visually-hidden" }, `Question ${n}: `), renderRich(q.text)),
      h("span", { class: "q__marks mono" }, scoring)),
    tags.length ? h("p", { class: "q__tags" }, tags) : null,
    q.image ? h("img", { class: "q__img", src: `/admin/question-images/${encodeURIComponent(q.id)}.jpg?v=${q.image}`,
                         alt: `Image for question ${n}`, loading: "lazy" }) : null,
    h("ol", { class: "q__options", "aria-label": "Options" }, q.options.map(optionItem)),
    q.explanation ? h("p", { class: "q__explain" }, h("span", null, "Explanation: "), q.explanation) : null,
    actions);
}

// ---------------------------------------------------------------- moving and deleting

async function moveIds(url, ids, index, by, message) {
  const [id] = ids.splice(index, 1);
  ids.splice(index + by, 0, id);
  await ctx.change(adminFetch(url, { method: "PUT", json: { ids } }), message);
}

const moveTrack = (index, by) => moveIds(`${ctx.api}/tracks/order`, ctx.exam().tracks.map((t) => t.id),
                                         index, by, `Track moved to position ${index + by + 1}.`);
const moveSection = (track, index, by) => moveIds(`${ctx.api}/tracks/${track.id}/sections/order`,
                                                  track.sections.map((s) => s.id), index, by,
                                                  `Section moved to position ${index + by + 1}.`);
const moveQuestion = (list, index, by) => moveIds(`${ctx.api}/questions/order`, list.map((q) => q.id),
                                                  index, by, `Question moved to position ${index + by + 1}.`);

function deleteTrack(track) {
  const count = ctx.exam().questions.filter((q) => track.sections.some((s) => s.id === q.section_id)).length;
  ctx.ask({
    title: `Delete ${track.name}?`,
    text: `Its ${plural(track.sections.length, "section")} and ${plural(count, "question")} are deleted too. You can’t undo this.`,
    yes: "Delete track",
    no: "Keep it",
    run: async () => ctx.apply((await adminFetch(`${ctx.api}/tracks/${track.id}`, { method: "DELETE" })).exam,
                               "Track deleted."),
  });
}

function deleteSection(section) {
  ctx.ask({
    title: `Delete ${section.name}?`,
    text: section.shares_section_id || !section.pool_size
      ? "You can’t undo this."
      : `Its ${plural(section.pool_size, "question")} are deleted too. You can’t undo this.`,
    yes: "Delete section",
    no: "Keep it",
    run: async () => ctx.apply((await adminFetch(`${ctx.api}/sections/${section.id}`, { method: "DELETE" })).exam,
                               "Section deleted."),
  });
}

function deleteQuestion(q, n) {
  ctx.ask({
    title: `Delete question ${n}?`,
    text: `“${short(q.text, 120)}”, its options${q.image ? " and its image" : ""} will be removed.`,
    yes: "Delete question",
    no: "Keep it",
    run: async () => ctx.apply((await adminFetch(`${ctx.api}/questions/${encodeURIComponent(q.id)}`, { method: "DELETE" })).exam,
                               "Question deleted."),
  });
}

// ---------------------------------------------------------------- shared dialog helpers

function clearErrors(form, prefix, fields) {
  for (const f of fields) setText($(`#${prefix}-${f}-error`), "");
  setText($(`#${prefix}-error`), "");
  for (const el of $$("[aria-invalid]", form)) el.removeAttribute("aria-invalid");
}

/** Show a server error on its field when the dialog has one, else at the bottom. */
function showError(prefix, err, inputs = {}) {
  if (err.status === 401) return;
  const field = err.body?.field;
  const slot = field && $(`#${prefix}-${field}-error`);
  if (slot) {
    setText(slot, err.message);
    const input = inputs[field] && $(inputs[field]);
    input?.setAttribute("aria-invalid", "true");
    input?.focus();
  } else {
    setText($(`#${prefix}-error`), err.message);
  }
}

const numberOrNull = (input) => (input.value.trim() === "" ? null : Number(input.value));

// ---------------------------------------------------------------- track dialog

const trackDialog = $("#track-dialog");
let editingTrack = null;

function openTrack(track = null) {
  editingTrack = track;
  clearErrors($("#track-form"), "t", ["name", "pass_percent"]);
  setText($("#track-title"), track ? `Edit ${track.name}` : "Add a track");
  $("#t-name").value = track?.name ?? "";
  $("#t-pass_percent").value = track?.pass_percent ?? ctx.exam().pass_percent;
  $("#t-enabled").checked = track ? track.enabled : true;
  trackDialog.showModal();
  $("#t-name").focus();
}

function wireTrackDialog() {
  $("#add-track").addEventListener("click", () => openTrack());
  $("#t-cancel").addEventListener("click", () => trackDialog.close());
  $("#track-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    clearErrors($("#track-form"), "t", ["name", "pass_percent"]);
    const json = { name: $("#t-name").value.trim(), pass_percent: numberOrNull($("#t-pass_percent")),
                   enabled: $("#t-enabled").checked };
    if (!json.name) {
      showError("t", { message: "Name is required.", body: { field: "name" } }, { name: "#t-name" });
      return;
    }
    try {
      const url = editingTrack ? `${ctx.api}/tracks/${editingTrack.id}` : `${ctx.api}/tracks`;
      const { exam } = await adminFetch(url, { method: editingTrack ? "PATCH" : "POST", json });
      if (!editingTrack) openTracks.add(exam.tracks[exam.tracks.length - 1].id);
      ctx.apply(exam, editingTrack ? "Track saved." : "Track added.");
      trackDialog.close();
    } catch (err) {
      showError("t", err, { name: "#t-name", pass_percent: "#t-pass_percent" });
    }
  });
}

// ---------------------------------------------------------------- section dialog

const sectionDialog = $("#section-dialog");
let sectionTrack = null;
let editingSection = null;
const SECTION_FIELDS = ["name", "draw_count", "time_limit_min", "cutoff_percent", "shares_section_id"];

function openSection(track, section = null) {
  sectionTrack = track;
  editingSection = section;
  clearErrors($("#section-form"), "sec", SECTION_FIELDS);
  setText($("#section-title"), section ? `Edit ${section.name}` : "Add a section");
  setText($("#sec-where"), track.name);
  $("#sec-name").value = section?.name ?? "";
  for (const key of ["draw_count", "time_limit_min", "cutoff_percent"]) {
    $(`#sec-${key}`).value = section?.[key] ?? "";
  }
  // A section draws from its own questions, or from a section of any track that has its own.
  const exam = ctx.exam();
  const choices = [h("option", { value: "" }, "Its own questions")];
  for (const t of exam.tracks) {
    for (const s of t.sections) {
      if (s.shares_section_id || s.id === section?.id) continue;
      choices.push(h("option", { value: String(s.id) }, `Draw from ${t.name} › ${s.name} (${plural(s.pool_size, "question")})`));
    }
  }
  $("#sec-shares").replaceChildren(...choices);
  $("#sec-shares").value = section?.shares_section_id ? String(section.shares_section_id) : "";
  sectionDialog.showModal();
  $("#sec-name").focus();
}

function wireSectionDialog() {
  $("#sec-cancel").addEventListener("click", () => sectionDialog.close());
  $("#section-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    clearErrors($("#section-form"), "sec", SECTION_FIELDS);
    const shares = $("#sec-shares").value;
    const json = {
      name: $("#sec-name").value.trim(),
      draw_count: numberOrNull($("#sec-draw_count")),
      time_limit_min: numberOrNull($("#sec-time_limit_min")),
      cutoff_percent: numberOrNull($("#sec-cutoff_percent")),
      shares_section_id: shares ? Number(shares) : null,
    };
    const inputs = { name: "#sec-name", draw_count: "#sec-draw_count", time_limit_min: "#sec-time_limit_min",
                     cutoff_percent: "#sec-cutoff_percent", shares_section_id: "#sec-shares" };
    if (!json.name) {
      showError("sec", { message: "Name is required.", body: { field: "name" } }, inputs);
      return;
    }
    try {
      const url = editingSection ? `${ctx.api}/sections/${editingSection.id}` : `${ctx.api}/tracks/${sectionTrack.id}/sections`;
      const { exam } = await adminFetch(url, { method: editingSection ? "PATCH" : "POST", json });
      openTracks.add(sectionTrack.id);
      ctx.apply(exam, editingSection ? "Section saved." : "Section added.");
      sectionDialog.close();
    } catch (err) {
      showError("sec", err, inputs);
    }
  });
}

// ---------------------------------------------------------------- question dialog

const qDialog = $("#q-dialog");
const qForm = $("#q-form");
let qSection = null;
let editing = null; // question being edited, or null when adding
let draft = [];     // [{ text, correct }]
let kind = "single";
const Q_FIELDS = ["text", "options", "correct", "marks", "negative_marks", "tags", "explanation", "image"];
const Q_INPUTS = { text: "#q-text", marks: "#q-marks", negative_marks: "#q-negative", tags: "#q-tags",
                   explanation: "#q-explanation", image: "#q-image" };

function renderOptions(focusIndex = null) {
  const list = $("#q-options");
  const multi = kind === "multi";
  list.replaceChildren(...draft.map((option, i) => {
    const pick = h("input", { type: multi ? "checkbox" : "radio", name: "q-correct", value: String(i),
                              "aria-label": `Option ${LETTERS[i]} is ${multi ? "a" : "the"} correct answer` });
    pick.checked = option.correct;
    pick.addEventListener("change", () => {
      if (multi) option.correct = pick.checked;
      else draft.forEach((o, j) => { o.correct = j === i; });
      setText($("#q-correct-error"), "");
    });
    const input = h("input", { class: "input", type: "text", maxlength: "1000", value: option.text,
                               "aria-label": `Option ${LETTERS[i]}` });
    input.addEventListener("input", () => { draft[i].text = input.value; });
    const remove = button("Remove", () => {
      draft.splice(i, 1);
      renderOptions(Math.min(i, draft.length - 1));
    }, { disabled: draft.length <= 2, aria: `Remove option ${LETTERS[i]}` });
    return h("li", { class: "q-edit-opt" },
      h("label", { class: "q-edit-opt__pick" }, pick, h("span", { class: "mono", "aria-hidden": "true" }, LETTERS[i])),
      input, remove);
  }));
  $("#q-add-option").disabled = draft.length >= MAX_OPTIONS;
  setText($("#q-options-hint"), multi
    ? "Select every correct answer. 2 to 6 options."
    : "Select the one correct answer. 2 to 6 options.");
  $("#q-partial-row").hidden = !multi;
  if (focusIndex !== null) list.querySelectorAll("input.input")[focusIndex]?.focus();
}

function setKind(next) {
  kind = next;
  for (const radio of $$('input[name="q-kind"]')) radio.checked = radio.value === kind;
  if (kind === "single") {
    // Keep only the first correct option.
    let seen = false;
    for (const o of draft) {
      if (o.correct && seen) o.correct = false;
      if (o.correct) seen = true;
    }
  }
  renderOptions();
}

function renderPreview() {
  const text = $("#q-text").value;
  const show = text.includes("`");
  $("#q-preview").hidden = !show;
  if (show) $("#q-preview-body").replaceChildren(renderRich(text));
}

function openQuestion(track, section, q = null) {
  qSection = section;
  editing = q;
  clearErrors(qForm, "q", Q_FIELDS);
  const n = q ? poolQuestions(ctx.exam(), section.id).findIndex((x) => x.id === q.id) + 1 : null;
  setText($("#q-title"), q ? (q.placeholder ? `Replace placeholder ${n}` : `Edit question ${n}`) : "Add a question");
  setText($("#q-where"), `${track.name} › ${section.name}`);
  // A placeholder is replaced, not edited: start from an empty question.
  const fresh = !q || q.placeholder;
  $("#q-text").value = fresh ? "" : q.text;
  draft = fresh ? [0, 1, 2, 3].map(() => ({ text: "", correct: false })) : q.options.map((o) => ({ ...o }));
  $("#q-marks").value = q ? formatMarks(q.marks) : "1";
  $("#q-negative").value = q ? formatMarks(q.negative_marks) : "0";
  $("#q-partial").checked = Boolean(q?.partial_marks);
  $("#q-difficulty").value = q?.difficulty ?? "";
  $("#q-tags").value = q ? q.tags.join(", ") : "";
  $("#q-explanation").value = q?.explanation ?? "";
  $("#q-image").value = "";
  $("#q-image-remove").checked = false;
  const current = $("#q-image-current");
  current.hidden = !q?.image;
  $("#q-image-remove-row").hidden = !q?.image;
  if (q?.image) current.src = `/admin/question-images/${encodeURIComponent(q.id)}.jpg?v=${q.image}`;
  else current.removeAttribute("src");
  setKind(q?.kind ?? "single");
  renderPreview();
  qDialog.showModal();
  $("#q-text").focus();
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
  const correct = options.filter((o) => o.correct).length;
  if (kind === "single" && correct !== 1) return ["correct", "Mark exactly one option as correct."];
  if (kind === "multi" && correct < 1) return ["correct", "Mark at least one option as correct."];
  if (!MARKS_PATTERN.test(marks) || Number(marks) < 0.01 || Number(marks) > 100) {
    return ["marks", "Marks must be from 0.01 to 100, with at most two decimal places."];
  }
  if (!MARKS_PATTERN.test(negative) || Number(negative) > 100) {
    return ["negative_marks", "Negative marks must be from 0 to 100, with at most two decimal places."];
  }
  if (Number(negative) > Number(marks)) return ["negative_marks", "Negative marks can’t be more than the question’s marks."];
  const file = $("#q-image").files[0];
  if (file && file.size > 2_000_000) return ["image", "Use an image under 2 MB."];
  return null;
}

async function saveImage(questionId) {
  const file = $("#q-image").files[0];
  const url = `${ctx.api}/questions/${encodeURIComponent(questionId)}/image`;
  if (file) {
    const form = new FormData();
    form.append("image", file);
    return (await adminFetch(url, { method: "POST", form })).exam;
  }
  if ($("#q-image-remove").checked) return (await adminFetch(url, { method: "DELETE" })).exam;
  return null;
}

function wireQuestionDialog() {
  $("#q-cancel").addEventListener("click", () => qDialog.close());
  $("#q-add-option").addEventListener("click", () => {
    draft.push({ text: "", correct: false });
    renderOptions(draft.length - 1);
  });
  for (const radio of $$('input[name="q-kind"]')) radio.addEventListener("change", () => setKind(radio.value));
  $("#q-text").addEventListener("input", renderPreview);
  qForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    clearErrors(qForm, "q", Q_FIELDS);
    const payload = {
      section_id: qSection.id,
      kind,
      text: $("#q-text").value,
      options: draft.map((o) => ({ text: o.text, correct: o.correct })),
      marks: $("#q-marks").value.trim(),
      negative_marks: $("#q-negative").value.trim() || "0",
      partial_marks: kind === "multi" && $("#q-partial").checked,
      difficulty: $("#q-difficulty").value || null,
      tags: $("#q-tags").value,
      explanation: $("#q-explanation").value.trim() || null,
    };
    const problem = questionProblem(payload);
    if (problem) {
      showError("q", { message: problem[1], body: { field: problem[0] } }, Q_INPUTS);
      if (!Q_INPUTS[problem[0]]) $("#q-options input")?.focus();
      return;
    }
    const save = $("#q-save");
    save.disabled = true;
    let saved = false;
    try {
      const before = new Set(ctx.exam().questions.map((q) => q.id));
      const url = editing ? `${ctx.api}/questions/${encodeURIComponent(editing.id)}` : `${ctx.api}/questions`;
      let { exam } = await adminFetch(url, { method: editing ? "PUT" : "POST", json: payload });
      saved = true;
      ctx.apply(exam);
      const id = editing ? editing.id : exam.questions.find((q) => !before.has(q.id))?.id;
      editing = exam.questions.find((q) => q.id === id) ?? editing; // a failed image upload retries as an edit
      exam = (id && await saveImage(id)) || exam;
      ctx.apply(exam, before.has(id) ? "Question saved." : "Question added.");
      qDialog.close();
    } catch (err) {
      if (saved && err.body?.field !== "image") setText($("#q-error"), `The question was saved, but not its image: ${err.message}`);
      else showError("q", err, Q_INPUTS);
    } finally {
      save.disabled = false;
    }
  });
}

// ---------------------------------------------------------------- start

/** ctx: { api, exam(), apply(exam, message), change(promise, message), ask, announce } */
export function initBank(context) {
  ctx = context;
  wireTrackDialog();
  wireSectionDialog();
  wireQuestionDialog();
}

/** Open the first track that needs attention, the first time the page loads. */
export function openFirstUnfinished(exam) {
  if (openTracks.size) return;
  const index = sectionIndex(exam);
  const track = exam.tracks.find((t) => t.enabled && t.sections.some((s) => {
    const pool = s.shares_section_id ? index.get(s.shares_section_id) : s;
    return !pool || pool.pool_size === 0 || pool.placeholders > 0;
  })) || (exam.tracks.length === 1 ? exam.tracks[0] : null);
  if (track) openTracks.add(track.id);
}
