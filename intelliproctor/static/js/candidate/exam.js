// Step 4: the exam. Timer, the candidate's questions from the server, answer sheet,
// autosave, self-view and gentle notices. The answer key never reaches the browser.
import { enterFullscreen } from "../detectors/browser-events.js";
import { $, h, setText } from "../lib/dom.js";
import { formatMarks, marksLabel } from "../lib/format.js";
import { clock, sleep } from "../lib/net.js";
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

const pad = (n) => String(n).padStart(2, "0");

function formatRemaining(seconds) {
  const s = Math.max(0, seconds);
  const hours = Math.floor(s / 3600);
  const rest = `${pad(Math.floor((s % 3600) / 60))}:${pad(s % 60)}`;
  return hours ? `${hours}:${rest}` : rest;
}

/** Answers this tab still holds that are valid for the paper (a refresh mid-save). */
function localAnswers(saved, questions) {
  const out = {};
  for (const q of questions) {
    const value = saved?.[q.id];
    if (value === null || q.options.some((o) => o.id === value)) {
      if (value !== undefined) out[q.id] = value;
    }
  }
  return out;
}

/**
 * `times` is the server's reply to /start. onDone(reason) runs once, when the exam is over:
 * "submitted", "time_up" or "closed" (ended from the server side).
 */
export function startExam({ api, proctor, times, onDone }) {
  const toasts = createToasts();
  // Count down on the server's clock, so a wrong device clock or a refresh changes nothing.
  const skew = Date.parse(times.server_now) - clock();
  const endsAt = Date.parse(times.ends_at);
  const dialog = $("#submit-dialog");
  let questions = [];
  let answers = {};
  let current = 0;
  let over = false;
  let timer = 0;

  const answered = () => questions.filter((q) => answers[q.id] !== undefined && answers[q.id] !== null).length;

  const saver = createAnswerSaver(api, {
    onState: (state) => {
      $("#save-state").dataset.state = state;
      setText($("#save-state"), SAVE_TEXT[state]);
    },
    onClosed: () => proctor.onClosed(),
    onTimeUp: () => finish("time_up"),
  });

  // ---------------------------------------------------------------- questions

  function choose(questionId, option) {
    answers[questionId] = option;
    api.save({ answers });
    saver.queue(questionId, option);
    renderQuestion();
  }

  function marksLine(q) {
    const worth = `Worth ${marksLabel(q.marks)}.`;
    return q.negative_marks ? `${worth} A wrong answer loses ${formatMarks(q.negative_marks)}; a blank loses nothing.` : worth;
  }

  // Only mention marks when they differ between questions or a wrong answer costs marks.
  const marksMatter = () => questions.some((q) => q.negative_marks) || new Set(questions.map((q) => q.marks)).size > 1;

  function renderQuestion({ focus = false } = {}) {
    const q = questions[current];
    setText($("#question-count"), `Question ${current + 1} of ${questions.length}`);
    setText($("#question-text"), q.text);
    $("#question-marks").hidden = !marksMatter();
    setText($("#question-marks"), marksLine(q));
    const chosen = answers[q.id];
    $("#question-options").replaceChildren(...q.options.map((option, i) => {
      const input = h("input", { type: "radio", name: `q-${q.id}`, value: String(option.id),
                                 onchange: () => choose(q.id, option.id) });
      input.checked = chosen === option.id;
      return h("label", { class: "option" }, input,
        h("span", { class: "bubble", "aria-hidden": "true" }, LETTERS[i]),
        h("span", { class: "option__text" }, option.text));
    }));
    $("#question-clear").hidden = chosen === undefined || chosen === null;
    $("#question-prev").disabled = current === 0;
    const last = current === questions.length - 1;
    setText($("#question-next"), last ? "Review and submit" : "Next question");
    renderSheet();
    if (focus) $("#question-text").focus({ preventScroll: true });
  }

  function goTo(index) {
    current = index;
    renderQuestion({ focus: true });
  }

  // The answer sheet mirrors a paper one: a row of bubbles per question, inked when answered.
  function renderSheet() {
    $("#sheet").replaceChildren(...questions.map((q, i) => {
      const chosen = q.options.findIndex((o) => o.id === answers[q.id]);
      return h("li", {},
        h("button", { type: "button", class: "sheet__row", onclick: () => goTo(i),
                      "aria-current": i === current ? "true" : null,
                      "aria-label": `Question ${i + 1}, ${chosen >= 0 ? `answered ${LETTERS[chosen]}` : "not answered"}` },
          h("span", { class: "sheet__n mono" }, String(i + 1)),
          q.options.map((_, j) => h("span", { class: "bubble bubble--s", "data-inked": j === chosen || null },
                                    LETTERS[j]))));
    }));
    const left = questions.length - answered();
    setText($("#sheet-summary"), left ? `${left} left to answer` : "All answered");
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
        setText($("#question-count"), "Can’t load your questions yet. Retrying…");
        await sleep(Math.min(10000, 1000 * attempt));
      }
    }
    return null;
  }

  // ---------------------------------------------------------------- timer

  function tick() {
    const seconds = Math.ceil((endsAt - (clock() + skew)) / 1000);
    setText($("#time-left"), formatRemaining(seconds));
    $("#timer").toggleAttribute("data-low", seconds <= 300);
    if (ANNOUNCE_AT[seconds]) setText($("#exam-announce"), ANNOUNCE_AT[seconds]);
    if (seconds <= 0) finish("time_up");
  }

  // ---------------------------------------------------------------- finishing

  const warnOnLeave = (event) => event.preventDefault();

  function teardown() {
    clearInterval(timer);
    window.removeEventListener("beforeunload", warnOnLeave);
    toasts.clearAll();
    if (dialog.open) dialog.close();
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
    $("#exam-body").inert = true;
    $("#submitting").hidden = false;
    setText($("#submitting-text"), reason === "time_up" ? "Time’s up. Submitting your answers…" : "Submitting your answers…");
    $("#submit-retry").hidden = true;
    await Promise.all([proctor.stop(), saver.drain()]); // events and answers still queued
    try {
      const { status, result } = await submit();
      saver.stop();
      onDone(status === "completed" ? reason : "closed", result);
    } catch (err) {
      console.warn("submit failed", err);
      setText($("#submitting-text"), "Your answers haven’t been submitted yet. They’re saved in this tab: keep it open, check your internet connection, then submit again.");
      $("#submit-retry").hidden = false;
      $("#submit-retry").focus();
      over = false;
    }
  }

  function askToSubmit() {
    const left = questions.length - answered();
    setText($("#submit-dialog-text"), left
      ? `${left} ${left === 1 ? "question is" : "questions are"} still unanswered. You can’t change your answers after submitting.`
      : "You’ve answered every question. You can’t change your answers after submitting.");
    dialog.showModal();
  }

  // ---------------------------------------------------------------- wiring

  $("#question-prev").addEventListener("click", () => goTo(current - 1));
  $("#question-next").addEventListener("click", () => {
    if (current === questions.length - 1) askToSubmit();
    else goTo(current + 1);
  });
  $("#question-clear").addEventListener("click", () => {
    choose(questions[current].id, null);
    $("#question-options input")?.focus();
  });
  $("#exam-submit").addEventListener("click", askToSubmit);
  $("#submit-cancel").addEventListener("click", () => dialog.close());
  $("#submit-confirm").addEventListener("click", () => finish("submitted"));
  $("#submit-retry").addEventListener("click", () => finish("submitted"));
  window.addEventListener("beforeunload", warnOnLeave);

  proctor.api = api;
  proctor.onToast = (type, message, _event, ttl) => toasts.show(type, message, {
    ttl,
    action: type === "fullscreen_exit" ? { label: "Return to fullscreen", run: enterFullscreen } : null,
  });
  proctor.onClearToast = (type) => toasts.clear(type);
  proctor.onClosed = () => {
    if (over) return;
    over = true;
    saver.stop();
    teardown();
    onDone("closed");
  };

  setText($("#exam-name"), api.exam.name);
  setText($("#exam-candidate"), api.saved.candidateName || "");
  $("#exam-submit").disabled = true;
  $("#question-next").disabled = true;
  $("#question-prev").disabled = true;
  tick();
  if (over) return;
  timer = setInterval(tick, 500);
  proctor.start();

  loadPaper().then((paper) => {
    if (!paper || over) return;
    questions = paper.questions;
    // The server has what was saved; this tab may hold a newer choice that hadn't gone yet.
    const local = localAnswers(api.saved.answers, questions);
    answers = { ...paper.answers, ...local };
    for (const [id, option] of Object.entries(local)) {
      if (paper.answers[id] !== option) saver.queue(id, option);
    }
    api.save({ answers });
    current = Math.max(0, questions.findIndex((q) => answers[q.id] === undefined || answers[q.id] === null));
    $("#exam-submit").disabled = false;
    $("#question-next").disabled = false;
    renderQuestion();
    setText($("#save-state"), Object.keys(paper.answers).length ? SAVE_TEXT.saved : "");
  });
}
