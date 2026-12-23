// Step 4: the exam. Timer, the candidate's questions from the server in their sections,
// timed sections that open on request, answer sheet, autosave and gentle notices. The answer
// key never reaches the browser.
import { $, h, setText } from "../lib/dom.js";
import { formatMarks, marksLabel } from "../lib/format.js";
import { clock, sleep } from "../lib/net.js";
import { renderInline, renderRich } from "../lib/richtext.js";
import { initHold } from "../ui/hold.js";
import { handoff, showSkeleton } from "../ui/skeleton.js";
import { createAnswerSaver } from "./answers.js";
import { createToasts } from "./toasts.js";

const LETTERS = "ABCDEF";
const SUBMIT_ATTEMPTS = 3;
const ANNOUNCE_AT = { 300: "5 minutes left.", 60: "1 minute left." };
const SAVE_TEXT = {
  saving: "Saving…",
  saved: "Answers saved",
  offline: "Can’t reach the server. Your answers are kept in this tab and sent when you’re back online.",
};

const WARNING_TEXT = "The proctoring system has noticed several problems. Keep your face in view and stay on this page.";
const WARNING_TTL = 12000;

const pad = (n) => String(n).padStart(2, "0");
const plural = (n, one, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;

function formatRemaining(seconds) {
  const s = Math.max(0, seconds);
  const hours = Math.floor(s / 3600);
  const rest = `${pad(Math.floor((s % 3600) / 60))}:${pad(s % 60)}`;
  return hours ? `${hours}:${rest}` : rest;
}

/** A saved answer that fits the question: an option id, a list of them, or null. */
function validAnswer(q, value) {
  if (value === null) return true;
  const ids = q.options.map((o) => o.id);
  if (q.multi) return Array.isArray(value) && value.length > 0 && value.every((v) => ids.includes(v));
  return ids.includes(value);
}

/** Answers this tab still holds that are valid for the paper (a refresh mid-save). */
function localAnswers(saved, questions) {
  const out = {};
  for (const q of questions) {
    const value = saved?.[q.id];
    if (value !== undefined && validAnswer(q, value)) out[q.id] = value;
  }
  return out;
}

const isAnswered = (value) => value !== undefined && value !== null && !(Array.isArray(value) && !value.length);
const sameAnswer = (a, b) => JSON.stringify(a ?? null) === JSON.stringify(b ?? null);

// One hold on the submit button for the life of the page: the exam can run here again after a lock.
let submitHold = null;
let onHeld = () => {};

/**
 * `times` is the server's reply to /start, `view` the page's size when it passed the check just
 * before. One of these runs once: onDone(reason) when the exam is over ("submitted", "time_up"
 * or "closed": ended from the server side, by a reviewer or by the proctoring system, which the
 * caller asks the server about), or onLocked(report, photo) when the candidate left it, with the
 * questions already gone from the page.
 */
export function startExam({ api, proctor, times, view, onDone, onLocked, identity = null }) {
  const listeners = new AbortController();
  const { signal } = listeners;
  const toasts = createToasts();
  // Count down on the server's clock, so a wrong device clock or a refresh changes nothing.
  const skew = Date.parse(times.server_now) - clock();
  const now = () => clock() + skew;
  const endsAt = Date.parse(times.ends_at);
  const dialog = $("#submit-dialog");
  const warningDialog = $("#warning-dialog");
  let shownLevel = 0; // the highest warning this page has shown
  let questions = [];
  let sections = [];  // the paper's sections, as the server last described them
  let slots = [];     // what Previous/Next step through: questions, and closed timed sections
  let answers = {};
  let current = 0;
  let over = false;
  let timer = 0;
  const images = new Map(); // question id -> object URL

  const total = () => (sections.length ? sections.reduce((n, s) => n + s.questions, 0) : questions.length);
  const answered = () => questions.filter((q) => isAnswered(answers[q.id])).length;
  const sectionOf = (id) => sections.find((s) => s.id === id) || null;
  const sectionShut = (s) => Boolean(s && (s.closed || (s.ends_at && Date.parse(s.ends_at) <= now())));

  const saver = createAnswerSaver(api, {
    onState: (state) => {
      $("#save-state").dataset.state = state;
      setText($("#save-state"), SAVE_TEXT[state]);
    },
    onClosed: () => proctor.onClosed(),
    onLocked: () => leave(null, null),
    onTimeUp: () => finish("time_up"),
    onRejected: (questionId, err) => {
      if (err.code !== "section_closed") return;
      const q = questions.find((x) => x.id === questionId);
      const section = q && sectionOf(q.section);
      if (section) section.closed = true;
      toasts.show("section", "Time is up for that section, so its last change wasn’t saved.", { ttl: 8000 });
      renderSlot();
      if (section) showKeptAnswers(section);
    },
  });

  // ---------------------------------------------------------------- the paper

  /** Questions in section order; a timed section not yet opened is one gate slot. */
  function buildSlots() {
    if (!sections.length) {
      slots = questions.map((q, i) => ({ kind: "question", q, n: i + 1, section: null }));
      return;
    }
    slots = [];
    let n = 0;
    for (const section of sections) {
      if (!section.opened) {
        slots.push({ kind: "gate", section, first: n + 1 });
      } else {
        for (const q of questions.filter((x) => x.section === section.id)) {
          n += 1;
          slots.push({ kind: "question", q, n, section });
        }
      }
      if (!section.opened) n += section.questions;
    }
  }

  function setPaper(paper) {
    questions = paper.questions;
    sections = paper.sections || [];
    buildSlots();
  }

  // ---------------------------------------------------------------- questions

  function choose(q, optionId) {
    let value = optionId;
    if (q.multi) {
      const picked = new Set(Array.isArray(answers[q.id]) ? answers[q.id] : []);
      if (picked.has(optionId)) picked.delete(optionId);
      else picked.add(optionId);
      value = picked.size ? [...picked].sort((a, b) => a - b) : null;
    }
    answers[q.id] = value;
    api.save({ answers });
    saver.queue(q.id, value);
    renderSlot();
  }

  function marksLine(q) {
    const worth = `Worth ${marksLabel(q.marks)}.`;
    return q.negative_marks ? `${worth} A wrong answer loses ${formatMarks(q.negative_marks)}; a blank loses nothing.` : worth;
  }

  // Only mention marks when they differ between questions or a wrong answer costs marks.
  const marksMatter = () => questions.some((q) => q.negative_marks) || new Set(questions.map((q) => q.marks)).size > 1;

  async function showImage(q, n) {
    const img = $("#question-image");
    img.hidden = true;
    img.removeAttribute("src");
    if (!q.image) return;
    let url = images.get(q.id);
    if (!url) {
      try {
        url = URL.createObjectURL(await api.questionImage(q.id));
        images.set(q.id, url);
      } catch (err) {
        console.warn("question image didn’t load", err);
        return;
      }
    }
    if (slots[current]?.q?.id !== q.id) return; // moved on meanwhile
    img.src = url;
    img.alt = `Image for question ${n}`;
    img.hidden = false;
  }

  function renderGate(slot) {
    const { section } = slot;
    $("#question-body").hidden = true;
    $("#section-gate").hidden = false;
    setText($("#question-count"), `Questions ${slot.first} to ${slot.first + section.questions - 1} of ${total()}`);
    setText($("#gate-title"), section.name);
    setText($("#gate-text"), `${plural(section.questions, "question")}, ${plural(section.time_limit_min, "minute")}.`);
    setText($("#gate-error"), "");
    $("#gate-open").disabled = false;
  }

  function renderQuestion(slot) {
    const { q, n, section } = slot;
    const shut = sectionShut(section);
    $("#question-body").hidden = false;
    $("#section-gate").hidden = true;
    setText($("#question-count"), `Question ${n} of ${total()}`);
    $("#question-text").replaceChildren(renderRich(q.text));
    showImage(q, n);
    $("#question-marks").hidden = !marksMatter();
    setText($("#question-marks"), marksLine(q));
    $("#question-hint").hidden = !q.multi;
    $("#question-closed").hidden = !shut;
    const chosen = answers[q.id];
    const options = $("#question-options");
    options.setAttribute("role", q.multi ? "group" : "radiogroup");
    options.replaceChildren(...q.options.map((option, i) => {
      const on = q.multi ? Array.isArray(chosen) && chosen.includes(option.id) : chosen === option.id;
      const input = h("input", { type: q.multi ? "checkbox" : "radio", name: `q-${q.id}`, value: String(option.id),
                                 disabled: shut || null, onchange: () => choose(q, option.id) });
      input.checked = on;
      return h("label", { class: `option${q.multi ? " option--multi" : ""}` }, input,
        h("span", { class: "bubble", "aria-hidden": "true" }, LETTERS[i]),
        h("span", { class: "option__text" }, renderInline(option.text)));
    }));
    $("#question-clear").hidden = shut || !isAnswered(chosen);
  }

  function renderSlot({ focus = false } = {}) {
    const slot = slots[current];
    if (!slot) return;
    const section = slot.section;
    const label = $("#question-section");
    label.hidden = sections.length < 2;
    setText(label, section ? `Section ${sections.indexOf(section) + 1} of ${sections.length}: ${section.name}` : "");
    if (slot.kind === "gate") renderGate(slot);
    else renderQuestion(slot);
    $("#question-prev").disabled = current === 0;
    const last = current === slots.length - 1;
    setText($("#question-next"), last ? "Review and submit" : "Next");
    $("#question-next").classList.toggle("button--quiet", slot.kind === "gate");
    renderSheet();
    tickSection();
    if (focus) (slot.kind === "gate" ? $("#gate-title") : $("#question-text")).focus({ preventScroll: true });
  }

  function goTo(index) {
    current = Math.max(0, Math.min(index, slots.length - 1));
    renderSlot({ focus: true });
  }

  // The answer sheet mirrors a paper one: a row of bubbles per question, inked when answered,
  // grouped by section. A timed section not opened yet is one row that opens it.
  function sheetRow(slot, index) {
    if (slot.kind === "gate") {
      const { section } = slot;
      return h("li", { class: "sheet__gate" },
        h("button", { type: "button", class: "sheet__row sheet__row--gate", onclick: () => goTo(index),
                      "aria-current": index === current ? "true" : null },
          h("span", null, `${plural(section.questions, "question")}, ${section.time_limit_min} min`),
          h("span", { class: "muted" }, "Not opened"),
          sections.length > 1 ? null : h("span", { class: "visually-hidden" }, section.name)));
    }
    const { q, n } = slot;
    const chosen = answers[q.id];
    const inked = (id) => (q.multi ? Array.isArray(chosen) && chosen.includes(id) : chosen === id);
    const letters = q.options.map((o, j) => (inked(o.id) ? LETTERS[j] : null)).filter(Boolean);
    return h("li", {},
      h("button", { type: "button", class: "sheet__row", onclick: () => goTo(index),
                    "aria-current": index === current ? "true" : null,
                    "aria-label": `Question ${n}, ${letters.length ? `answered ${letters.join(" and ")}` : "not answered"}` },
        h("span", { class: "sheet__n mono" }, String(n)),
        q.options.map((o, j) => h("span", { class: "bubble bubble--s", "data-inked": inked(o.id) || null }, LETTERS[j]))));
  }

  function renderSheet() {
    const rows = [];
    let last = null;
    slots.forEach((slot, i) => {
      if (sections.length > 1 && slot.section !== last) {
        last = slot.section;
        rows.push(h("li", { class: "sheet__section", "aria-hidden": "true" }, last?.name || ""));
      }
      rows.push(sheetRow(slot, i));
    });
    $("#sheet").replaceChildren(...rows);
    const left = total() - answered();
    setText($("#sheet-summary"), left ? `${left} left to answer` : "All answered");
  }

  /** After a refused change, show the answers the server kept for a closed section. */
  async function showKeptAnswers(section) {
    try {
      const paper = await api.paper();
      for (const q of questions.filter((x) => x.section === section.id)) answers[q.id] = paper.answers[q.id] ?? null;
      api.save({ answers });
      renderSlot();
    } catch (err) {
      console.warn("couldn’t reload the saved answers", err);
    }
  }

  async function openGate() {
    const slot = slots[current];
    if (slot?.kind !== "gate") return;
    const button = $("#gate-open");
    button.disabled = true;
    setText($("#gate-error"), "");
    try {
      const paper = await api.openSection(slot.section.id);
      setPaper(paper);
      answers = { ...paper.answers, ...answers };
      current = Math.max(0, slots.findIndex((s) => s.kind === "question" && s.section?.id === slot.section.id));
      renderSlot({ focus: true });
      setText($("#exam-announce"), `${slot.section.name} is open.`);
    } catch (err) {
      if (err.code === "session_closed") {
        proctor.onClosed();
        return;
      }
      if (err.code === "exam_locked") {
        leave(null, null);
        return;
      }
      setText($("#gate-error"), err.status === 0
        ? "Can’t reach the server. Check your internet connection, then try again."
        : err.message);
      button.disabled = false;
    }
  }

  async function loadPaper() {
    for (let attempt = 1; !over; attempt += 1) {
      try {
        return await api.paper();
      } catch (err) {
        if (err.code === "session_closed") {
          proctor.onClosed();
          return null;
        }
        if (err.code === "exam_locked") {
          leave(null, null);
          return null;
        }
        setText($("#question-count"), "Can’t load your questions yet. Retrying…");
        await sleep(Math.min(10000, 1000 * attempt));
      }
    }
    return null;
  }

  // ---------------------------------------------------------------- timers

  function tickSection() {
    const section = slots[current]?.section;
    const box = $("#section-timer");
    const running = section?.time_limit_min && section.opened && section.ends_at;
    box.hidden = !running;
    if (!running) return;
    const seconds = Math.ceil((Date.parse(section.ends_at) - now()) / 1000);
    setText($("#section-time-left"), formatRemaining(seconds));
    setText($("#section-timer-label"), seconds > 0 ? `left in ${section.name}` : `${section.name} is over`);
    box.toggleAttribute("data-low", seconds <= 60);
    if (seconds <= 0 && !section.closed) {
      section.closed = true;
      setText($("#exam-announce"), `Time is up for ${section.name}. Your answers in it are kept.`);
      renderSlot();
    }
  }

  function tick() {
    const seconds = Math.ceil((endsAt - now()) / 1000);
    setText($("#time-left"), formatRemaining(seconds));
    $("#timer").toggleAttribute("data-low", seconds <= 300);
    if (ANNOUNCE_AT[seconds]) setText($("#exam-announce"), ANNOUNCE_AT[seconds]);
    if (seconds <= 0) finish("time_up");
    else tickSection();
  }

  // ---------------------------------------------------------------- warnings

  // The server keeps the score and decides the warnings; the page never sees the score itself.
  function onServerState(state) {
    if (over) return;
    if (state.warning >= 2 && !state.acknowledged) {
      if (!warningDialog.open) {
        if (dialog.open) dialog.close();
        toasts.clear("warning");
        warningDialog.showModal();
      }
    } else if (state.warning === 1 && shownLevel < 1) {
      toasts.show("warning", WARNING_TEXT, { ttl: WARNING_TTL });
    }
    shownLevel = Math.max(shownLevel, state.warning);
  }

  async function acknowledgeWarning() {
    warningDialog.close();
    try {
      await api.acknowledgeWarning();
    } catch (err) {
      console.warn("warning acknowledgement not sent", err); // the next state shows it again
    }
  }

  // ---------------------------------------------------------------- finishing

  const warnOnLeave = (event) => event.preventDefault();

  function teardown() {
    clearInterval(timer);
    listeners.abort();
    toasts.clearAll();
    if (dialog.open) dialog.close();
    if (warningDialog.open) warningDialog.close();
    for (const url of images.values()) URL.revokeObjectURL(url);
    images.clear();
  }

  /** Take the questions off the page: from here on there's nothing to read behind the lock. */
  function hideQuestions() {
    $("#question-text").replaceChildren();
    $("#question-options").replaceChildren();
    $("#sheet").replaceChildren();
    const img = $("#question-image");
    img.removeAttribute("src");
    img.hidden = true;
    $("#section-gate").hidden = true;
    $("#question-body").hidden = false;
    $("#question-body").classList.add("is-loading");
    showSkeleton($("#question-skeleton"));
    setText($("#question-count"), "Loading your questions…");
  }

  /** The exam is locked: by this page (`report` says why), or already on the server (null). */
  function leave(report, photo) {
    if (over) return;
    over = true;
    hideQuestions();
    onLocked(report, photo); // before the rest: the page may be closing
    saver.stop();
    teardown();
    proctor.stop();
  }

  async function submit() {
    for (let attempt = 1; ; attempt += 1) {
      try {
        return await api.finish(answers);
      } catch (err) {
        if (!err.retryable || attempt === SUBMIT_ATTEMPTS) throw err;
        await sleep(1000 * attempt);
      }
    }
  }

  async function finish(reason) {
    if (over) return;
    over = true;
    teardown();
    $("#exam-body").hidden = true; // nobody is watching any more, so nothing to read either
    $("#submitting").hidden = false;
    setText($("#submitting-text"), reason === "time_up" ? "Time’s up. Submitting your answers…" : "Submitting your answers…");
    $("#submit-retry").hidden = true;
    await Promise.all([proctor.stop(), saver.drain()]); // events and answers still queued
    try {
      const { status } = await submit();
      saver.stop();
      onDone(status === "completed" ? reason : "closed");
    } catch (err) {
      if (err.code === "exam_locked") { // locked in another tab meanwhile
        over = false;
        leave(null, null);
        return;
      }
      console.warn("submit failed", err);
      setText($("#submitting-text"), "Your answers haven’t been submitted yet. They’re saved in this tab: keep it open, check your internet connection, then submit again.");
      $("#submit-retry").hidden = false;
      $("#submit-retry").focus();
      over = false;
    }
  }

  function askToSubmit() {
    const left = total() - answered();
    const unopened = sections.filter((s) => !s.opened).map((s) => s.name);
    let text = left
      ? `${left} ${left === 1 ? "question is" : "questions are"} still unanswered.`
      : "You’ve answered every question.";
    if (unopened.length) text += ` You haven’t opened ${unopened.join(" or ")}.`;
    setText($("#submit-dialog-text"), `${text} You can’t change your answers after submitting.`);
    submitHold.reset();
    dialog.showModal();
  }

  // ---------------------------------------------------------------- wiring

  $("#question-prev").addEventListener("click", () => goTo(current - 1), { signal });
  $("#question-next").addEventListener("click", () => {
    if (current === slots.length - 1) askToSubmit();
    else goTo(current + 1);
  }, { signal });
  $("#question-clear").addEventListener("click", () => {
    const { q } = slots[current];
    answers[q.id] = null;
    api.save({ answers });
    saver.queue(q.id, null);
    renderSlot();
    $("#question-options input")?.focus();
  }, { signal });
  $("#gate-open").addEventListener("click", openGate, { signal });
  $("#exam-submit").addEventListener("click", askToSubmit, { signal });
  $("#submit-cancel").addEventListener("click", () => dialog.close(), { signal });
  // Held for 1.2 s, so a slip of the finger can't end the exam.
  onHeld = () => finish("submitted");
  submitHold ??= initHold($("#submit-confirm"), { onConfirm: () => onHeld() });
  $("#submit-retry").onclick = () => finish("submitted"); // outlives the exam's other listeners
  $("#warning-ack").addEventListener("click", acknowledgeWarning, { signal });
  // It has to be read: Escape doesn't dismiss it.
  warningDialog.addEventListener("cancel", (event) => event.preventDefault(), { signal });
  window.addEventListener("beforeunload", warnOnLeave, { signal });

  proctor.api = api;
  proctor.onToast = (type, message, _event, ttl) => toasts.show(type, message, { ttl });
  proctor.onClearToast = (type) => toasts.clear(type);
  proctor.onServerState = onServerState;
  proctor.onClosed = () => {
    if (over) return;
    over = true;
    saver.stop();
    teardown();
    onDone("closed");
  };

  proctor.onLocked = leave;

  $("#exam-body").hidden = false;
  $("#submitting").hidden = true;
  setText($("#exam-name"), api.exam.name);
  setText($("#exam-candidate"), [api.saved.candidateName, api.saved.track?.name].filter(Boolean).join(" · "));
  $("#exam-submit").disabled = true;
  $("#question-next").disabled = true;
  $("#question-prev").disabled = true;
  tick();
  if (over) return;
  timer = setInterval(tick, 500);
  proctor.start({ identity, view });
  if (over) return; // they had already left: locked

  const questionsIn = () => {
    $("#question-body").classList.remove("is-loading");
    return handoff($("#question-skeleton"));
  };

  loadPaper().then((paper) => {
    if (!paper || over) {
      $("#question-skeleton").hidden = true;
      $("#question-body").classList.remove("is-loading");
      return;
    }
    setPaper(paper);
    // The server has what was saved; this tab may hold a newer choice that hadn't gone yet,
    // except in a section whose time is up, where only what the server kept counts.
    const local = localAnswers(api.saved.answers, questions.filter((q) => !sectionShut(sectionOf(q.section))));
    answers = { ...paper.answers, ...local };
    for (const [id, option] of Object.entries(local)) {
      if (!sameAnswer(paper.answers[id], option)) saver.queue(id, option);
    }
    api.save({ answers });
    const firstOpen = slots.findIndex((s) => s.kind === "question" && !isAnswered(answers[s.q.id]) && !sectionShut(s.section));
    current = Math.max(0, firstOpen);
    $("#exam-submit").disabled = false;
    $("#question-next").disabled = false;
    renderSlot();
    questionsIn();
    setText($("#save-state"), Object.keys(paper.answers).length ? SAVE_TEXT.saved : "");
  });
}
