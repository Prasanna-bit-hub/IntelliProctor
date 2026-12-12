// Step 4: the exam. Timer, sample questions, answer sheet, self-view and gentle notices.
import { enterFullscreen } from "../detectors/browser-events.js";
import { $, h, setText } from "../lib/dom.js";
import { clock, sleep } from "../lib/net.js";
import { QUESTIONS } from "./questions.js";
import { createToasts } from "./toasts.js";

const LETTERS = ["A", "B", "C", "D"];
const SUBMIT_ATTEMPTS = 3;
const ANNOUNCE_AT = { 300: "5 minutes left.", 60: "1 minute left." };

const pad = (n) => String(n).padStart(2, "0");

function formatRemaining(seconds) {
  const s = Math.max(0, seconds);
  const hours = Math.floor(s / 3600);
  const rest = `${pad(Math.floor((s % 3600) / 60))}:${pad(s % 60)}`;
  return hours ? `${hours}:${rest}` : rest;
}

/**
 * `times` is the server's reply to /start. onDone(reason) runs once, when the exam is over:
 * "submitted", "time_up" or "closed" (ended from the server side).
 */
export function startExam({ api, proctor, times, onDone }) {
  const toasts = createToasts();
  const answers = { ...(api.saved.answers || {}) };
  // Count down on the server's clock, so a wrong device clock or a refresh changes nothing.
  const skew = Date.parse(times.server_now) - clock();
  const endsAt = Date.parse(times.ends_at);
  const dialog = $("#submit-dialog");
  let current = Math.max(0, QUESTIONS.findIndex((q) => answers[q.id] === undefined));
  let over = false;
  let timer = 0;

  // ---------------------------------------------------------------- questions

  function choose(questionId, letter) {
    answers[questionId] = letter;
    api.save({ answers });
    renderSheet();
  }

  function renderQuestion({ focus = false } = {}) {
    const q = QUESTIONS[current];
    setText($("#question-count"), `Question ${current + 1} of ${QUESTIONS.length}`);
    setText($("#question-text"), q.text);
    $("#question-options").replaceChildren(...q.options.map((option, i) => {
      const letter = LETTERS[i];
      const input = h("input", { type: "radio", name: q.id, value: letter,
                                 onchange: () => choose(q.id, letter) });
      input.checked = answers[q.id] === letter;
      return h("label", { class: "option" }, input,
        h("span", { class: "bubble", "aria-hidden": "true" }, letter),
        h("span", { class: "option__text" }, option));
    }));
    $("#question-prev").disabled = current === 0;
    const last = current === QUESTIONS.length - 1;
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
    $("#sheet").replaceChildren(...QUESTIONS.map((q, i) => {
      const answer = answers[q.id];
      return h("li", {},
        h("button", { type: "button", class: "sheet__row", onclick: () => goTo(i),
                      "aria-current": i === current ? "true" : null,
                      "aria-label": `Question ${i + 1}, ${answer ? `answered ${answer}` : "not answered"}` },
          h("span", { class: "sheet__n mono" }, String(i + 1)),
          LETTERS.map((letter) => h("span", { class: "bubble bubble--s",
                                              "data-inked": answer === letter }, letter))));
    }));
    const left = QUESTIONS.length - Object.keys(answers).length;
    setText($("#sheet-summary"), left ? `${left} left to answer` : "All answered");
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
    await proctor.stop(); // ends open events and delivers everything still queued
    try {
      const { status } = await submit();
      onDone(status === "completed" ? reason : "closed");
    } catch (err) {
      console.warn("submit failed", err);
      setText($("#submitting-text"), "Your answers haven’t been submitted yet. They’re saved in this tab: keep it open, check your internet connection, then submit again.");
      $("#submit-retry").hidden = false;
      $("#submit-retry").focus();
      over = false;
    }
  }

  function askToSubmit() {
    const left = QUESTIONS.length - Object.keys(answers).length;
    setText($("#submit-dialog-text"), left
      ? `${left} ${left === 1 ? "question is" : "questions are"} still unanswered. You can’t change your answers after submitting.`
      : "You’ve answered every question. You can’t change your answers after submitting.");
    dialog.showModal();
  }

  // ---------------------------------------------------------------- wiring

  $("#question-prev").addEventListener("click", () => goTo(current - 1));
  $("#question-next").addEventListener("click", () => {
    if (current === QUESTIONS.length - 1) askToSubmit();
    else goTo(current + 1);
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
    teardown();
    onDone("closed");
  };

  setText($("#exam-name"), api.exam.name);
  setText($("#exam-candidate"), api.saved.candidateName || "");
  renderQuestion();
  tick();
  if (!over) {
    timer = setInterval(tick, 500);
    proctor.start();
  }
}
