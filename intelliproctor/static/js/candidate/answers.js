// Autosave: each answer goes to the server shortly after it's chosen, one request at a time,
// so a later choice always lands after an earlier one. Offline: retried with backoff, and the
// answers stay in this tab (sessionStorage) until they're through.
import { sleep } from "../lib/net.js";

const DEBOUNCE_MS = 400;
const MAX_BACKOFF_MS = 15000;

/**
 * onState(state): "saving" | "saved" | "offline". onClosed(status): the session ended
 * on the server side. onLocked(): the exam is locked. onTimeUp(): the server no longer accepts changes. onRejected(id, err):
 * the server refused one answer for good (its section's time is up, say).
 */
export function createAnswerSaver(api, { onState = () => {}, onClosed = () => {}, onLocked = () => {},
                                         onTimeUp = () => {}, onRejected = () => {} } = {}) {
  const pending = new Map(); // question id -> option id, a list of them, or null to clear
  let timer = 0;
  let running = false;
  let failures = 0;
  let stopped = false;

  function schedule(ms) {
    clearTimeout(timer);
    timer = setTimeout(flush, ms);
  }

  async function flush() {
    if (running || stopped) return;
    running = true;
    while (pending.size && !stopped) {
      const [questionId, option] = pending.entries().next().value;
      try {
        await api.saveAnswer(questionId, option);
        failures = 0;
        // A newer choice for the same question may have arrived meanwhile: keep that one.
        if (pending.get(questionId) === option) pending.delete(questionId);
      } catch (err) {
        if (err.code === "session_closed") {
          stopped = true;
          onClosed(err.body?.status);
          break;
        }
        if (err.code === "exam_locked") {
          stopped = true; // the choice stays in this tab, and goes when they're back in the exam
          onLocked();
          break;
        }
        if (err.code === "time_up") {
          stopped = true;
          pending.clear();
          onTimeUp();
          break;
        }
        if (!err.retryable) {
          console.warn("answer not saved", questionId, err);
          pending.delete(questionId);
          onRejected(questionId, err);
          continue;
        }
        failures += 1;
        onState("offline");
        running = false;
        schedule(Math.min(MAX_BACKOFF_MS, 1000 * 2 ** failures));
        return;
      }
    }
    running = false;
    if (!stopped) onState(pending.size ? "saving" : "saved");
  }

  return {
    queue(questionId, option) {
      if (stopped) return;
      pending.set(questionId, option);
      onState("saving");
      schedule(DEBOUNCE_MS);
    },
    /** Send what's waiting now; resolves when it's through or after `timeoutMs`. */
    async drain(timeoutMs = 4000) {
      clearTimeout(timer);
      const end = performance.now() + timeoutMs;
      flush();
      while ((running || pending.size) && !stopped && performance.now() < end) await sleep(100);
      return pending.size === 0;
    },
    stop() {
      stopped = true;
      clearTimeout(timer);
    },
  };
}
