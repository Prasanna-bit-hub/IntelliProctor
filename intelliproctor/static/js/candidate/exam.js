// Step 4: the exam. Timers, the candidate's questions in their sections, timed sections that open
// on request, answer sheet, autosave and gentle notices. The server first sends only the paper's
// outline; what a question says comes when it's opened, and goes from this page when the
// candidate moves on. The answer key never reaches the browser.
import { $, h, setText } from "../lib/dom.js";
import { formatLimit, formatMarks, marksLabel } from "../lib/format.js";
import { enterFullscreen } from "../detectors/browser-events.js";
import { RELOADED } from "../engine/leave-watch.js";
import { clock, sleep } from "../lib/net.js";
import { initHold } from "../ui/hold.js";
import { handoff, showSkeleton } from "../ui/skeleton.js";
import { createAnswerSaver } from "./answers.js";
import { createQuestionView, LETTERS } from "./question-view.js";
import { createToasts } from "./toasts.js";

const SKELETON_AFTER = 250; // ms: most questions arrive sooner
const SUBMIT_ATTEMPTS = 3;
const ANNOUNCE_AT = { 300: "5 minutes left.", 60: "1 minute left." };
const SAVE_TEXT = {
  saving: "Saving…",
  saved: "Answers saved",
  offline: "Can’t reach the server. Your answers are kept in this tab and sent when you’re back online.",
};

const WARNING_TEXT = "The proctoring system has noticed several problems. Keep your face in view and stay on this page.";
const WARNING_TTL = 12000;
// Where nothing locks. Said as facts: a reviewer decides what they mean.
const RECORDED = {
  tab_hidden: "You left this page. That was recorded.",
  window_blur: "You went to another window. That was recorded.",
  fullscreen_exit: "You left fullscreen. That was recorded.",
  viewport_shrunk: "Something opened beside the exam. That was recorded. Close it to carry on.",
  page_overlay: "Something is covering part of the exam. That was recorded. Close it to carry on.",
  phone_confirmed: "The camera saw a phone. That was recorded. Put it out of reach.",
};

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
 * questions already gone from the page. onState(state) gets what the server says meanwhile.
 */
export function startExam({ api, proctor, times, view, onDone, onLocked, onState = () => {}, identity = null }) {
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
  let loaded = null;  // what the server sent for the question on screen: { id, text, …, asText }
  let turn = 0;       // counts the moves between questions, so a late reply is dropped
  let arriving = Promise.resolve();
  const page = createQuestionView({
    signal,
    loadImage: (id) => api.questionImage(id),
  });

  const total = () => (sections.length ? sections.reduce((n, s) => n + s.questions, 0) : questions.length);
  const answered = () => questions.filter((q) => isAnswered(answers[q.id])).length;
  const sectionOf = (id) => sections.find((s) => s.id === id) || null;
  const timeIsUp = (x) => Boolean(x && (x.closed || (x.ends_at && Date.parse(x.ends_at) <= now())));
  /** Whose time is up, so that the question can't be seen or changed: "section", "question", "". */
  const shutBy = (q) => (timeIsUp(sectionOf(q.section)) ? "section" : timeIsUp(q) ? "question" : "");

  const saver = createAnswerSaver(api, {
    onState: (state) => {
      $("#save-state").dataset.state = state;
      setText($("#save-state"), SAVE_TEXT[state]);
    },
    onClosed: () => proctor.onClosed(),
    onLocked: () => leave(null, null),
    onTimeUp: () => finish("time_up"),
    onRejected: (questionId, err) => {
      const what = { section_closed: "section", question_closed: "question" }[err.code];
      const q = questions.find((x) => x.id === questionId);
      if (!what || !q) return;
      const section = sectionOf(q.section);
      if (what === "section" && section) section.closed = true;
      else q.closed = true;
      toasts.show("section", `Time is up for that ${what}, so its last change wasn’t saved.`, { ttl: 8000 });
      renderSlot();
      showKeptAnswers(what === "section" ? questions.filter((x) => x.section === q.section) : [q]);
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
    setAnswer(q, value);
    page.choose(q, value);
  }

  function setAnswer(q, value) {
    answers[q.id] = value;
    api.save({ answers });
    saver.queue(q.id, value);
    $("#question-clear").hidden = !isAnswered(value);
    renderSheet();
  }

  function marksLine(q) {
    const worth = `Worth ${marksLabel(q.marks)}.`;
    return q.negative_marks ? `${worth} A wrong answer loses ${formatMarks(q.negative_marks)}; a blank loses nothing.` : worth;
  }

  // Only mention marks when they differ between questions or a wrong answer costs marks.
  const marksMatter = () => questions.some((q) => q.negative_marks) || new Set(questions.map((q) => q.marks)).size > 1;

  /** "10 questions, 15 minutes, 90 seconds for each question", as far as the section has limits. */
  const sectionFacts = (s, minute, each) => [
    plural(s.questions, "question"),
    s.time_limit_min ? (minute === "min" ? `${s.time_limit_min} min` : plural(s.time_limit_min, minute)) : null,
    s.question_limit_s ? `${formatLimit(s.question_limit_s)} ${each}` : null,
  ].filter(Boolean).join(", ");

  function gateNote(section) {
    const perQuestion = "Each question’s clock starts when you open that question, and keeps running if you go to another one. When it runs out, you can’t see the question or change its answer.";
    if (!section.time_limit_min) return perQuestion;
    const whole = "Its clock starts when you open it. When its time is up, its answers can’t change. You can still move between sections.";
    return section.question_limit_s ? `${whole} ${perQuestion}` : whole;
  }

  function closedText(what, q) {
    const chosen = [answers[q.id]].flat();
    const letters = q.options.map((o, i) => (chosen.includes(o.id) ? LETTERS[i] : null)).filter(Boolean);
    return `Time is up for this ${what}. ${letters.length ? `You answered ${letters.join(" and ")}.` : "You left this question blank."}`;
  }

  function renderGate(slot) {
    const { section } = slot;
    $("#question-body").hidden = true;
    $("#section-gate").hidden = false;
    setText($("#question-count"), `Questions ${slot.first} to ${slot.first + section.questions - 1} of ${total()}`);
    setText($("#gate-title"), section.name);
    setText($("#gate-text"), `${sectionFacts(section, "minute", "for each question")}.`);
    setText($("#gate-note"), gateNote(section));
    setText($("#gate-error"), "");
    $("#gate-open").disabled = false;
  }

  function renderQuestion(slot) {
    const { q, n } = slot;
    const shut = shutBy(q);
    const ready = !shut && loaded?.id === q.id;
    $("#question-body").hidden = false;
    $("#section-gate").hidden = true;
    setText($("#question-count"), `Question ${n} of ${total()}`);
    if (ready) {
      page.show(q, n, loaded, { asText: loaded.asText, chosen: answers[q.id], onChoose: (id) => choose(q, id) });
    } else {
      page.clear();
    }
    $("#question-marks").hidden = !marksMatter();
    setText($("#question-marks"), marksLine(q));
    $("#question-hint").hidden = !(ready && q.multi);
    $("#question-closed").hidden = !shut;
    if (shut) setText($("#question-closed"), closedText(shut, q));
    $("#question-clear").hidden = !ready || !isAnswered(answers[q.id]);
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
    tickQuestion();
    if (focus) (slot.kind === "gate" ? $("#gate-title") : $("#question-text")).focus({ preventScroll: true });
  }

  function goTo(index) {
    current = Math.max(0, Math.min(index, slots.length - 1));
    openSlot({ focus: true });
  }

  /** Show the slot the candidate moved to. A question is asked for each time it's opened: the
   *  page holds one at a time, and the server times each visit. */
  function openSlot({ focus = false } = {}) {
    const { q } = slots[current];
    turn += 1;
    if (q && loaded?.id === q.id && !shutBy(q)) {
      renderSlot({ focus });
      return;
    }
    loaded = null;
    showProblem("");
    const waiting = q && !shutBy(q);
    const body = $("#question-body");
    if (waiting && body.offsetHeight) body.style.minHeight = `${body.offsetHeight}px`; // no jump while it's empty
    renderSlot({ focus: focus && !waiting });
    if (waiting) loadQuestion(q, { focus });
    else settle();
  }

  /** The question is in, or there's nothing to wait for. */
  function settle() {
    const body = $("#question-body");
    body.style.minHeight = "";
    if (!body.classList.contains("is-loading")) return Promise.resolve();
    body.classList.remove("is-loading");
    return handoff($("#question-skeleton"));
  }

  function showProblem(text, { retry = false } = {}) {
    $("#question-problem").hidden = !text;
    $("#question-retry").hidden = !retry;
    setText($("#question-problem-text"), text);
  }

  async function loadQuestion(q, { focus }) {
    const mine = turn;
    const stale = () => over || mine !== turn;
    const skeleton = setTimeout(() => {
      if (stale() || $("#question-body").classList.contains("is-loading")) return;
      $("#question-body").classList.add("is-loading");
      showSkeleton($("#question-skeleton"));
    }, SKELETON_AFTER);
    await arriving.catch(() => {}); // one at a time, so the server knows which one was opened last
    for (let attempt = 1; !stale(); attempt += 1) {
      try {
        arriving = api.openQuestion(q.id);
        const { question, as_text: asText, ends_at: end, closed } = await arriving;
        if (stale()) break;
        Object.assign(q, { ends_at: end, closed });
        loaded = { ...question, asText };
        showProblem("");
        renderSlot({ focus });
        settle();
        break;
      } catch (err) {
        if (stale()) break;
        if (err.code === "session_closed") proctor.onClosed();
        else if (err.code === "exam_locked") leave(null, null);
        else if (err.code === "time_up") finish("time_up");
        else if (err.code === "section_closed" || err.code === "question_closed") {
          (err.code === "section_closed" ? sectionOf(q.section) : q).closed = true;
          renderSlot({ focus });
          settle();
        } else if (err.retryable) {
          showProblem("Can’t load this question yet. Retrying…");
          await sleep(Math.min(10000, 1000 * attempt));
          continue;
        } else {
          showProblem(err.message, { retry: true });
          settle();
        }
        break;
      }
    }
    clearTimeout(skeleton);
  }

  // The answer sheet mirrors a paper one: a row of bubbles per question, inked when answered,
  // grouped by section. A timed section not opened yet is one row that opens it.
  function sheetRow(slot, index) {
    if (slot.kind === "gate") {
      const { section } = slot;
      return h("li", { class: "sheet__gate" },
        h("button", { type: "button", class: "sheet__row sheet__row--gate", onclick: () => goTo(index),
                      "aria-current": index === current ? "true" : null },
          h("span", null, sectionFacts(section, "min", "each")),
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
                    "data-shut": shutBy(q) || null,
                    "aria-label": `Question ${n}, ${letters.length ? `answered ${letters.join(" and ")}` : "not answered"}${shutBy(q) ? ", time is up" : ""}` },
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

  /** After a refused change, show the answers the server kept for the questions it closed. */
  async function showKeptAnswers(closed) {
    try {
      const paper = await api.paper();
      for (const q of closed) answers[q.id] = paper.answers[q.id] ?? null;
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
      setText($("#exam-announce"), `${slot.section.name} is open.`);
      goTo(slots.findIndex((s) => s.kind === "question" && s.section?.id === slot.section.id));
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
      loaded = null;
      setText($("#exam-announce"), `Time is up for ${section.name}. Your answers in it are kept.`);
      renderSlot();
    }
  }

  function tickQuestion() {
    const q = slots[current]?.q;
    const running = Boolean(q?.ends_at && !q.closed && !shutBy({ section: q.section }));
    $("#question-timer").hidden = !running;
    if (!running) return;
    const seconds = Math.ceil((Date.parse(q.ends_at) - now()) / 1000);
    setText($("#question-time-left"), formatRemaining(seconds));
    $("#question-timer").toggleAttribute("data-low", seconds <= 10);
    if (seconds === 10) setText($("#exam-announce"), "10 seconds left for this question.");
    if (seconds > 0) return;
    q.closed = true;
    loaded = null;
    setText($("#exam-announce"), "Time is up for this question. Your answer is kept.");
    renderSlot();
  }

  function tick() {
    const seconds = Math.ceil((endsAt - now()) / 1000);
    setText($("#time-left"), formatRemaining(seconds));
    $("#timer").toggleAttribute("data-low", seconds <= 300);
    if (ANNOUNCE_AT[seconds]) setText($("#exam-announce"), ANNOUNCE_AT[seconds]);
    if (seconds <= 0) {
      finish("time_up");
      return;
    }
    tickSection();
    tickQuestion();
  }

  // ---------------------------------------------------------------- warnings

  // The server keeps the score and decides the warnings; the page never sees the score itself.
  /** This drive doesn't lock: say that it was seen, and offer the way back to fullscreen. */
  function onRecorded(report, sent) {
    if (report?.reason === RELOADED) {
      // The page is closing. If the server doesn't hear it from here, the next page tells it.
      api.save({ pendingLock: report });
    } else if (report) {
      const back = { label: "Go back to fullscreen", run: async () => {
        if (await enterFullscreen()) toasts.clear("outside");
      } };
      const text = RECORDED[report.reason] || "That was recorded.";
      if (report.reason === "fullscreen_exit") toasts.show("outside", text, { action: back });
      else toasts.show("recorded", text, { ttl: WARNING_TTL });
    } else if (api.saved.pendingLock?.id === sent.id) {
      api.save({ pendingLock: null });
    }
  }

  function onServerState(state) {
    if (over) return;
    onState(state);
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
    turn += 1;
    loaded = null;
    page.clear();
  }

  /** Take the questions off the page: from here on there's nothing to read behind the lock. */
  function hideQuestions() {
    loaded = null;
    page.clear();
    showProblem("");
    $("#question-closed").hidden = true;
    $("#question-body").style.minHeight = "";
    $("#sheet").replaceChildren();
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
    setAnswer(q, null);
    page.choose(q, null);
    $("#question-options input")?.focus();
  }, { signal });
  $("#question-retry").addEventListener("click", () => openSlot({ focus: true }), { signal });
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
  proctor.onRecorded = onRecorded;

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

  loadPaper().then((paper) => {
    if (!paper || over) {
      $("#question-skeleton").hidden = true;
      $("#question-body").classList.remove("is-loading");
      return;
    }
    setPaper(paper);
    page.mark(paper.watermark);
    // The server has what was saved; this tab may hold a newer choice that hadn't gone yet,
    // except where the time is up, where only what the server kept counts.
    const local = localAnswers(api.saved.answers, questions.filter((q) => !shutBy(q)));
    answers = { ...paper.answers, ...local };
    for (const [id, option] of Object.entries(local)) {
      if (!sameAnswer(paper.answers[id], option)) saver.queue(id, option);
    }
    api.save({ answers });
    const firstOpen = slots.findIndex((s) => s.kind === "question" && !isAnswered(answers[s.q.id]) && !shutBy(s.q));
    current = Math.max(0, firstOpen);
    $("#exam-submit").disabled = false;
    $("#question-next").disabled = false;
    openSlot();
    setText($("#save-state"), Object.keys(paper.answers).length ? SAVE_TEXT.saved : "");
  });
}
