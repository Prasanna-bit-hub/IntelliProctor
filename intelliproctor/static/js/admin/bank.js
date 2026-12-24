// Admin drive page: the tracks, their sections and question pools, and the dialogs that
// add and edit them. exam.js owns the drive; every change here sends the server's copy back
// through ctx.apply(), which renders the page again.
//
// A drive with up to 500 questions sends them with the drive (exam.questions). A larger
// bank sends none: each pool's questions are fetched a page at a time when it is opened.
// Either way a pool lists 50 at a time, and can be filtered by topic, status and text.
import { $, $$, h, setText } from "../lib/dom.js";
import { formatLimit, formatMarks, marksLabel } from "../lib/format.js";
import { plainText, renderInline, renderRich } from "../lib/richtext.js";
import { adminFetch } from "./http.js";

const LETTERS = "ABCDEF";
const MAX_OPTIONS = 6;
const DIFFICULTIES = ["easy", "medium", "hard", "expert"];
const DIFFICULTY = { easy: "Easy", medium: "Medium", hard: "Hard", expert: "Expert" };
const POOL_PAGE = 50;
const plural = (n, one, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;
const short = (text, n = 90) => {
  const plain = plainText(text);
  return plain.length > n ? `${plain.slice(0, n - 1)}…` : plain;
};
const topicName = (topic) => topic || "No topic";

let ctx = null;
const openTracks = new Set();   // track ids shown open
const openPools = new Map();    // section id -> open?
const poolViews = new Map();    // section id -> { topic, status, q }: the pool's filters

// ---------------------------------------------------------------- reading the drive

function sectionIndex(exam) {
  const index = new Map();
  for (const track of exam.tracks) {
    for (const section of track.sections) index.set(section.id, { ...section, track });
  }
  return index;
}

/** How many questions one candidate on this track gets. */
function paperSize(track, index) {
  return track.sections.reduce((sum, s) => {
    const pool = s.shares_section_id ? index.get(s.shares_section_id) : s;
    return sum + Math.min(s.draw_count ?? pool?.pool_size ?? 0, pool?.pool_size ?? 0);
  }, 0);
}

function button(label, onclick, { primary = false, disabled = false, aria, describedby } = {}) {
  return h("button", {
    class: `button button--small${primary ? "" : " button--quiet"}`, type: "button",
    disabled: disabled || null, onclick, "aria-label": aria, "aria-describedby": describedby,
  }, label);
}

// ---------------------------------------------------------------- rendering

export function renderBank(exam) {
  const index = sectionIndex(exam);
  $("#tracks").replaceChildren(...exam.tracks.map((t, i) => trackItem(exam, t, i, index)));
  $("#add-track").hidden = exam.locked;
  $("#import-questions").hidden = exam.locked;
  const on = exam.tracks.filter((t) => t.enabled).length;
  const inactive = exam.inactive_count ? ` ${plural(exam.inactive_count, "inactive question")} kept for past papers.` : "";
  setText($("#questions-sum"), exam.tracks.length
    ? `${plural(exam.tracks.length, "track")}, ${on} offered to candidates. ${plural(exam.question_count, "question")} in the bank.${inactive}`
    : "No tracks yet.");
}

function trackItem(exam, track, index, sections) {
  const paper = paperSize(track, sections);
  const own = track.sections.filter((s) => !s.shares_section_id);
  const placeholders = own.reduce((n, s) => n + s.placeholders, 0);
  const empty = track.question_count === 0;
  const emptyId = `track-${track.id}-empty`;
  const facts = empty
    ? [`Pass mark ${track.pass_percent}%`, plural(track.sections.length, "section")]
    : [`Pass mark ${track.pass_percent}%`, plural(track.sections.length, "section"),
       `${plural(paper, "question")} per candidate`];
  const last = index === exam.tracks.length - 1;
  const actions = h("div", { class: "track__actions" },
    button("Edit track", () => openTrack(track)),
    button(track.enabled ? "Stop offering" : "Offer to candidates", () => ctx.change(
      adminFetch(`${ctx.api}/tracks/${track.id}`, { method: "PATCH", json: { enabled: !track.enabled } }),
      track.enabled ? `${track.name} is no longer offered.` : `${track.name} is offered.`),
    { disabled: empty && !track.enabled, describedby: empty ? emptyId : null }),
    button("Move up", () => moveTrack(index, -1), { disabled: index === 0, aria: `Move up: ${track.name}` }),
    button("Move down", () => moveTrack(index, 1), { disabled: last, aria: `Move down: ${track.name}` }),
    exam.locked ? null : button("Add section", () => openSection(track)),
    exam.locked ? null : button("Delete track", () => deleteTrack(track)));

  const details = h("details", { class: "track", "data-off": track.enabled ? null : "",
                                 dataset: { id: String(track.id) } },
    h("summary", { class: "track__summary" },
      h("span", { class: "track__name" }, track.name),
      h("span", { class: "track__state" }, track.enabled ? "Offered" : "Not offered"),
      h("span", { class: "track__facts muted" }, facts.join(" · ")),
      empty ? h("span", { class: "tag tag--warn", id: emptyId },
                track.enabled ? "0 questions: import a file" : "0 questions: import a file to enable") : null,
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

/** "3–4" when the round-robin's last round may or may not reach a topic. */
const range = (p) => (p.low === p.high ? String(p.low) : `${p.low}–${p.high}`);

function sectionItem(exam, track, section, index, sections) {
  const shared = section.shares_section_id ? sections.get(section.shares_section_id) : null;
  const draws = section.draw_count !== null && section.draw_count < section.pool_size;
  const facts = [
    draws
      ? `${section.draw_count} of ${section.pool_size} questions per candidate`
      : `All ${plural(section.pool_size, "question")}`,
    section.time_limit_min ? `${section.time_limit_min} min` : null,
    section.question_limit_s ? `${formatLimit(section.question_limit_s)} per question` : null,
    section.cutoff_percent !== null ? `Cut-off ${section.cutoff_percent}%` : null,
    section.inactive ? `${section.inactive} inactive` : null,
  ].filter(Boolean);
  const warnings = [];
  if (section.draw_count && section.pool_size && section.pool_size < 3 * section.draw_count) {
    warnings.push(`The pool is under 3× the draw (${section.pool_size} for ${section.draw_count}), so candidates share many questions.`);
  }
  if (draws && section.max_draw < section.draw_count) {
    warnings.push(`The topic counts and cap allow only ${section.max_draw} questions.`);
  }
  const last = index === track.sections.length - 1;
  const actions = h("div", { class: "section__actions" },
    exam.locked ? null : button("Edit section", () => openSection(track, section)),
    exam.locked || shared ? null : button("Add question", () => openQuestion(track, section), { primary: true }),
    exam.locked ? null : button("Move up", () => moveSection(track, index, -1),
                                { disabled: index === 0, aria: `Move up: ${section.name}` }),
    exam.locked ? null : button("Move down", () => moveSection(track, index, 1),
                                { disabled: last, aria: `Move down: ${section.name}` }),
    exam.locked ? null : button("Delete section", () => deleteSection(section)));

  const spread = [];
  if (section.plan) {
    spread.push(h("p", { class: "spread muted" },
      h("span", { class: "spread__label" }, "Each paper: "),
      section.plan.filter((p) => p.high > 0).map((p) => `${topicName(p.topic)} ${range(p)}`).join(" · ")));
  }
  const mix = DIFFICULTIES.filter((level) => section.difficulty_mix?.[level]);
  if (mix.length) {
    spread.push(h("p", { class: "spread muted" },
      h("span", { class: "spread__label" }, "Difficulty: "),
      mix.map((level) => `${section.difficulty_mix[level]}% ${DIFFICULTY[level].toLowerCase()}`).join(" · ")));
  }

  let body;
  if (shared) {
    body = h("p", { class: "section__shared muted" },
      `Draws from ${shared.track.name} › ${shared.name}. Edit its questions there.`);
  } else if (!section.pool_size && !section.inactive) {
    body = h("p", { class: "section__empty muted" }, "No questions yet. Add one, or import a file.");
  } else {
    body = poolItem(exam, track, section);
  }
  return h("li", { class: "section", dataset: { id: String(section.id) } },
    h("div", { class: "section__head" },
      h("h3", { class: "section__name" }, section.name),
      h("p", { class: "section__facts muted" }, facts.join(" · "))),
    warnings.length ? h("ul", { class: "section__warnings" }, warnings.map((w) => h("li", { class: "tag tag--warn" }, w))) : null,
    ...spread, actions, body);
}

// ---------------------------------------------------------------- a pool's questions

function poolItem(exam, track, section) {
  const total = section.pool_size + section.inactive;
  const label = `${plural(section.pool_size, "question")}${section.placeholders ? `, ${section.placeholders} still placeholders` : ""}${section.inactive ? `, and ${section.inactive} inactive` : ""}`;
  const content = h("div", { class: "pool__content" });
  const pool = h("details", { class: "pool" }, h("summary", null, label), content);
  pool.open = openPools.get(section.id) ?? (total <= 5 || section.placeholders > 0);
  const show = () => { if (pool.open && !content.childElementCount) poolContent(exam, track, section, content); };
  pool.addEventListener("toggle", () => {
    openPools.set(section.id, pool.open);
    show();
  });
  show();
  return pool;
}

function poolContent(exam, track, section, content) {
  const view = poolViews.get(section.id) ?? { topic: null, status: "", q: "" };
  poolViews.set(section.id, view);
  const list = h("ol", { class: "qlist" });
  const status = h("p", { class: "pool__status muted", role: "status" });
  const more = button("Show more", () => load(true));
  more.hidden = true;
  let loaded = [];

  async function load(append = false) {
    setText(status, "Loading…");
    try {
      const page = await fetchPool(exam, section, view, append ? loaded.length : 0);
      loaded = append ? loaded.concat(page.questions) : page.questions;
      const filtered = view.topic !== null || view.status || view.q;
      const movable = exam.questions_inline && !filtered && !exam.locked;
      const all = movable ? loaded : null;
      list.replaceChildren(...loaded.map((q, i) => questionItem(exam, track, section, q, i, all)));
      more.hidden = loaded.length >= page.total;
      setText(status, page.total === 0 ? "No questions match."
        : loaded.length < page.total ? `Showing ${loaded.length} of ${page.total}.`
          : filtered ? `${plural(page.total, "question")} match.` : "");
    } catch (err) {
      if (err.status !== 401) setText(status, `The questions didn’t load: ${err.message}`);
    }
  }

  const topics = section.topics ?? [];
  const tools = [];
  if (topics.length > 1 || section.inactive || section.pool_size > POOL_PAGE) {
    const id = `pool-${section.id}`;
    const topic = h("select", { class: "input input--small", id: `${id}-topic` },
      h("option", { value: "*" }, "All topics"),
      topics.map((t) => h("option", { value: t.topic }, `${topicName(t.topic)} (${t.count})`)));
    topic.value = view.topic === null ? "*" : view.topic;
    topic.addEventListener("change", () => { view.topic = topic.value === "*" ? null : topic.value; load(); });
    const state = h("select", { class: "input input--small", id: `${id}-status` },
      h("option", { value: "" }, "Active and inactive"),
      h("option", { value: "active" }, "Active only"),
      h("option", { value: "inactive" }, "Inactive only"));
    state.value = view.status;
    state.addEventListener("change", () => { view.status = state.value; load(); });
    const find = h("input", { class: "input input--small", id: `${id}-q`, type: "search",
                              placeholder: "Text or ID", value: view.q, autocomplete: "off" });
    let timer = null;
    find.addEventListener("input", () => {
      clearTimeout(timer);
      timer = setTimeout(() => { view.q = find.value.trim(); load(); }, 250);
    });
    tools.push(h("div", { class: "pool__tools" },
      h("label", { for: `${id}-topic` }, h("span", { class: "visually-hidden" }, "Topic"), topic),
      h("label", { for: `${id}-status` }, h("span", { class: "visually-hidden" }, "Status"), state),
      h("label", { for: `${id}-q` }, h("span", { class: "visually-hidden" }, "Find a question"), find)));
  }
  content.replaceChildren(...tools, list, status, more);
  load();
}

/** A page of a pool: from the drive when it carries its questions, else from the server. */
async function fetchPool(exam, section, view, offset) {
  if (exam.questions_inline) {
    const find = view.q.toLocaleLowerCase();
    const found = exam.questions.filter((q) => q.section_id === section.id
      && (view.topic === null || (q.topic ?? "") === view.topic)
      && (view.status !== "active" || q.active) && (view.status !== "inactive" || !q.active)
      && (!find || plainText(q.text).toLocaleLowerCase().includes(find)
          || (q.external_id ?? "").toLocaleLowerCase() === find));
    return { questions: found.slice(offset, offset + POOL_PAGE), total: found.length };
  }
  const params = new URLSearchParams({ offset: String(offset), limit: String(POOL_PAGE) });
  if (view.topic !== null) params.set("topic", view.topic);
  if (view.status) params.set("status", view.status);
  if (view.q) params.set("q", view.q);
  return adminFetch(`${ctx.api}/sections/${section.id}/questions?${params}`);
}

function optionItem(option, index) {
  return h("li", { class: "q__opt", "data-correct": option.correct ? "" : null },
    h("span", { class: "q__letter mono", "aria-hidden": "true" }, LETTERS[index]),
    h("span", { class: "q__opt-text" }, renderInline(option.text)),
    option.correct && h("span", { class: "q__correct" }, h("span", { "aria-hidden": "true" }, "✓ "), "Correct"));
}

/** ``list`` is the whole pool in order when its questions can be moved, else null. */
function questionItem(exam, track, section, q, index, list) {
  const n = q.position + 1;
  const scoring = q.negative_marks
    ? `${marksLabel(q.marks)}, −${formatMarks(q.negative_marks)} if wrong`
    : marksLabel(q.marks);
  const tags = [
    q.active ? null : h("span", { class: "tag tag--warn" }, "Inactive: not drawn"),
    q.placeholder ? h("span", { class: "tag tag--warn" }, "Placeholder") : null,
    q.external_id ? h("span", { class: "tag tag--quiet mono" }, q.external_id) : null,
    q.topic ? h("span", { class: "tag" }, q.topic) : null,
    q.kind === "multi" ? h("span", { class: "tag" }, q.partial_marks ? "Several correct, partial marks" : "Several correct, all or nothing") : null,
    q.difficulty ? h("span", { class: "tag" }, DIFFICULTY[q.difficulty]) : null,
    ...q.tags.map((t) => h("span", { class: "tag tag--quiet" }, t)),
  ].filter(Boolean);
  const actions = exam.locked ? null : h("div", { class: "q__actions" },
    list ? button("Move up", () => moveQuestion(list, index, -1), { disabled: index === 0, aria: `Move up: question ${n}` }) : null,
    list ? button("Move down", () => moveQuestion(list, index, 1), { disabled: index === list.length - 1, aria: `Move down: question ${n}` }) : null,
    button("Edit", () => openQuestion(track, section, q), { aria: `Edit question ${n}` }),
    button("Delete", () => deleteQuestion(q, n), { aria: `Delete question ${n}` }));
  return h("li", { class: "q", "data-placeholder": q.placeholder ? "" : null, "data-inactive": q.active ? null : "",
                   dataset: { id: q.id } },
    h("div", { class: "q__head" },
      h("span", { class: "q__n mono", "aria-hidden": "true" }, String(n)),
      h("div", { class: "q__text rich" }, h("span", { class: "visually-hidden" }, `Question ${n}: `), renderRich(q.text)),
      h("span", { class: "q__marks mono" }, scoring)),
    tags.length ? h("p", { class: "q__tags" }, tags) : null,
    q.image ? h("img", { class: "q__img", src: `/admin/question-images/${encodeURIComponent(q.id)}.jpg?v=${q.image}`,
                         alt: `Image for question ${n}`, loading: "lazy" }) : null,
    h("ol", { class: "q__options", "aria-label": "Options" }, q.options.map(optionItem)),
    q.explanation ? h("p", { class: "q__explain" }, h("span", null, "Explanation: "), q.explanation) : null,
    q.source ? h("p", { class: "q__explain" }, h("span", null, "Source: "), q.source) : null,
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
  const count = track.sections.filter((s) => !s.shares_section_id)
    .reduce((n, s) => n + s.pool_size + s.inactive, 0);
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
  const count = section.pool_size + section.inactive;
  ctx.ask({
    title: `Delete ${section.name}?`,
    text: section.shares_section_id || !count
      ? "You can’t undo this."
      : `Its ${plural(count, "question")} are deleted too. You can’t undo this.`,
    yes: "Delete section",
    no: "Keep it",
    run: async () => ctx.apply((await adminFetch(`${ctx.api}/sections/${section.id}`, { method: "DELETE" })).exam,
                               "Section deleted."),
  });
}

function deleteQuestion(q, n) {
  ctx.ask({
    title: `Delete question ${n}?`,
    text: `“${short(q.text, 120)}”, its options${q.image ? " and its image" : ""} will be removed.${q.external_id ? " To stop drawing it but keep it, mark it inactive instead." : ""}`,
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
  clearErrors($("#track-form"), "t", ["name", "pass_percent", "enabled"]);
  setText($("#track-title"), track ? `Edit ${track.name}` : "Add a track");
  $("#t-name").value = track?.name ?? "";
  $("#t-pass_percent").value = track?.pass_percent ?? ctx.exam().pass_percent;
  $("#t-pass_percent").dispatchEvent(new Event("input")); // redraws the slider
  // A new track has no questions yet, so it can't be offered until it has some.
  $("#t-enabled-row").hidden = !track;
  $("#t-enabled").checked = Boolean(track?.enabled);
  $("#t-enabled").disabled = Boolean(track && !track.enabled && track.question_count === 0);
  setText($("#t-enabled-hint"), track && track.question_count === 0
    ? "This track has no questions yet. Import a file for it, then offer it." : "");
  trackDialog.showModal();
  $("#t-name").focus();
}

function wireTrackDialog() {
  $("#add-track").addEventListener("click", () => openTrack());
  $("#t-cancel").addEventListener("click", () => trackDialog.close());
  $("#track-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    clearErrors($("#track-form"), "t", ["name", "pass_percent", "enabled"]);
    const json = { name: $("#t-name").value.trim(), pass_percent: numberOrNull($("#t-pass_percent")) };
    if (editingTrack) json.enabled = $("#t-enabled").checked;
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
      showError("t", err, { name: "#t-name", pass_percent: "#t-pass_percent", enabled: "#t-enabled" });
    }
  });
}

// ---------------------------------------------------------------- section dialog

const sectionDialog = $("#section-dialog");
let sectionTrack = null;
let editingSection = null;
const SECTION_FIELDS = ["name", "draw_count", "time_limit_min", "question_limit_s", "cutoff_percent", "shares_section_id",
                        "topic_quotas", "topic_cap", "difficulty_mix"];

/** The pool a section in the dialog would draw from: its own, or the shared one chosen. */
function dialogPool() {
  const shares = $("#sec-shares").value;
  if (shares) return sectionIndex(ctx.exam()).get(Number(shares)) ?? null;
  return editingSection && !editingSection.shares_section_id ? editingSection : null;
}

/** The topic table and difficulty counts for the chosen pool. */
function renderSpreadFields(quotas = {}) {
  const pool = dialogPool();
  const topics = pool?.topics ?? [];
  $("#sec-spread").hidden = topics.length < 2;
  $("#sec-topics").replaceChildren(...topics.map((t, i) => {
    const id = `sec-topic-${i}`;
    const input = h("input", { class: "input input--small mono", id, type: "number", inputmode: "numeric",
                               min: "0", max: String(Math.min(t.count, 500)), "data-topic": t.topic });
    input.value = quotas[t.topic] ?? "";
    return h("tr", null,
      h("th", { scope: "row" }, h("label", { for: id }, topicName(t.topic))),
      h("td", { class: "mono" }, String(t.count)),
      h("td", null, input));
  }));
  const levels = pool?.difficulties ?? {};
  for (const level of DIFFICULTIES) {
    setText($(`#sec-mix-${level}-count`), `${levels[level] ?? 0} in the pool`);
  }
}

function openSection(track, section = null) {
  sectionTrack = track;
  editingSection = section;
  clearErrors($("#section-form"), "sec", SECTION_FIELDS);
  setText($("#section-title"), section ? `Edit ${section.name}` : "Add a section");
  setText($("#sec-where"), track.name);
  $("#sec-name").value = section?.name ?? "";
  for (const key of ["draw_count", "time_limit_min", "question_limit_s", "cutoff_percent", "topic_cap"]) {
    $(`#sec-${key}`).value = section?.[key] ?? "";
  }
  for (const level of DIFFICULTIES) $(`#sec-mix-${level}`).value = section?.difficulty_mix?.[level] ?? "";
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
  renderSpreadFields(section?.topic_quotas ?? {});
  sectionDialog.showModal();
  $("#sec-name").focus();
}

function wireSectionDialog() {
  $("#sec-cancel").addEventListener("click", () => sectionDialog.close());
  $("#sec-shares").addEventListener("change", () => renderSpreadFields());
  $("#section-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    clearErrors($("#section-form"), "sec", SECTION_FIELDS);
    const shares = $("#sec-shares").value;
    const quotas = {};
    for (const input of $$("#sec-topics input")) {
      if (input.value.trim() !== "") quotas[input.dataset.topic] = Number(input.value);
    }
    const mix = {};
    for (const level of DIFFICULTIES) {
      const value = $(`#sec-mix-${level}`).value.trim();
      if (value !== "") mix[level] = Number(value);
    }
    const json = {
      name: $("#sec-name").value.trim(),
      draw_count: numberOrNull($("#sec-draw_count")),
      time_limit_min: numberOrNull($("#sec-time_limit_min")),
      question_limit_s: numberOrNull($("#sec-question_limit_s")),
      cutoff_percent: numberOrNull($("#sec-cutoff_percent")),
      shares_section_id: shares ? Number(shares) : null,
      topic_cap: numberOrNull($("#sec-topic_cap")),
      difficulty_mix: Object.keys(mix).length ? mix : null,
    };
    // Topic counts belong to the pool shown; after switching pools they are set afresh.
    if (!$("#sec-spread").hidden) json.topic_quotas = Object.keys(quotas).length ? quotas : null;
    const inputs = { name: "#sec-name", draw_count: "#sec-draw_count", time_limit_min: "#sec-time_limit_min",
                     question_limit_s: "#sec-question_limit_s",
                     cutoff_percent: "#sec-cutoff_percent", shares_section_id: "#sec-shares",
                     topic_cap: "#sec-topic_cap", difficulty_mix: "#sec-mix-medium",
                     topic_quotas: "#sec-topics input" };
    if (!json.name) {
      showError("sec", { message: "Name is required.", body: { field: "name" } }, inputs);
      return;
    }
    const total = Object.values(mix).reduce((a, b) => a + b, 0);
    if (Object.keys(mix).length && total !== 100) {
      showError("sec", { message: `The difficulty mix adds up to ${total}%. Make it 100%.`,
                         body: { field: "difficulty_mix" } }, inputs);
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
const Q_FIELDS = ["text", "options", "correct", "marks", "negative_marks", "tags", "explanation", "image",
                  "topic", "source", "active"];
const Q_INPUTS = { text: "#q-text", marks: "#q-marks", negative_marks: "#q-negative", tags: "#q-tags",
                   explanation: "#q-explanation", image: "#q-image", topic: "#q-topic", source: "#q-source",
                   active: "#q-active" };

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
  const show = text.includes("`") || text.trim().includes("\n");
  $("#q-preview").hidden = !show;
  if (show) $("#q-preview-body").replaceChildren(renderRich(text));
}

function openQuestion(track, section, q = null) {
  qSection = section;
  editing = q;
  clearErrors(qForm, "q", Q_FIELDS);
  const n = q ? q.position + 1 : null;
  setText($("#q-title"), q ? (q.placeholder ? `Replace placeholder ${n}` : `Edit question ${n}`) : "Add a question");
  setText($("#q-where"), `${track.name} › ${section.name}${q?.external_id ? ` · ID ${q.external_id}, from an imported file` : ""}`);
  // A placeholder is replaced, not edited: start from an empty question.
  const fresh = !q || q.placeholder;
  $("#q-text").value = fresh ? "" : q.text;
  draft = fresh ? [0, 1, 2, 3].map(() => ({ text: "", correct: false })) : q.options.map((o) => ({ ...o }));
  $("#q-marks").value = q ? formatMarks(q.marks) : "1";
  $("#q-negative").value = q ? formatMarks(q.negative_marks) : "0";
  $("#q-partial").checked = Boolean(q?.partial_marks);
  $("#q-difficulty").value = q?.difficulty ?? "";
  $("#q-topic").value = fresh ? "" : q?.topic ?? "";
  $("#q-topics").replaceChildren(...(section.topics ?? []).filter((t) => t.topic)
    .map((t) => h("option", { value: t.topic })));
  $("#q-tags").value = q ? q.tags.join(", ") : "";
  $("#q-explanation").value = q?.explanation ?? "";
  $("#q-source").value = fresh ? "" : q?.source ?? "";
  $("#q-active").checked = q ? q.active : true;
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
      topic: $("#q-topic").value.trim() || null,
      tags: $("#q-tags").value,
      explanation: $("#q-explanation").value.trim() || null,
      source: $("#q-source").value.trim() || null,
      active: $("#q-active").checked,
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
      const url = editing ? `${ctx.api}/questions/${encodeURIComponent(editing.id)}` : `${ctx.api}/questions`;
      const added = !editing;
      const body = await adminFetch(url, { method: editing ? "PUT" : "POST", json: payload });
      saved = true;
      ctx.apply(body.exam);
      editing = body.question; // a failed image upload retries as an edit
      const exam = (await saveImage(body.question.id)) || body.exam;
      ctx.apply(exam, added ? "Question added." : "Question saved.");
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
