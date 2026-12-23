// Formatting shared by the admin pages (times are shown in the reviewer's local time zone).

const pad = (n) => String(n).padStart(2, "0");

/** 754000 -> "12:34", 3723000 -> "1:02:03". */
export function formatDuration(ms) {
  if (ms === null || ms === undefined || ms < 0) return "–";
  const total = Math.floor(ms / 1000);
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  return h ? `${h}:${pad(m)}:${pad(s)}` : `${m}:${pad(s)}`;
}

/** Seconds as words, to a tenth like the server's explanations: 5416 -> "5.4 s", 95000 -> "1 min 35 s". */
export function formatSeconds(ms) {
  const tenths = Math.round(ms / 100) / 10;
  if (tenths < 60) return `${tenths} s`;
  const s = Math.round(ms / 1000);
  return s % 60 ? `${Math.floor(s / 60)} min ${s % 60} s` : `${s / 60} min`;
}

/** How long an event went on, in words: "lasted 8 s", "still happening", "instant". */
export function lasted(event) {
  if (event.ongoing) return `still happening, ${formatSeconds(event.duration_ms)} so far`;
  return event.duration_ms ? `lasted ${formatSeconds(event.duration_ms)}` : "instant";
}

export function formatClock(iso) {
  if (!iso) return "–";
  const d = new Date(iso);
  return `${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

export function formatClockSeconds(iso) {
  return iso ? `${formatClock(iso)}:${pad(new Date(iso).getSeconds())}` : "–";
}

export function formatDay(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  const today = new Date();
  const yesterday = new Date(today);
  yesterday.setDate(today.getDate() - 1);
  if (d.toDateString() === today.toDateString()) return "Today";
  if (d.toDateString() === yesterday.toDateString()) return "Yesterday";
  return d.toLocaleDateString(undefined, { day: "numeric", month: "short",
    year: d.getFullYear() === today.getFullYear() ? undefined : "numeric" });
}

export const VERDICT_LABEL = { CLEAN: "Clean", REVIEW: "Review", FLAGGED: "Flagged" };
export const SEVERITY_LABEL = { high: "High", medium: "Medium", low: "Low" };
export const OUTCOME_LABEL = { eligible: "Eligible", needs_review: "Needs review", not_eligible: "Not eligible" };
export const PHASE_LABEL = { exam: "In the exam", setup: "Checking in", resuming: "Let back in, redoing the check",
                             away: "Left for a moment", locked: "Locked, waiting for a decision" };

const ENDED = { completed: "Submitted", auto_ended: "Ended automatically" };
const ENDED_BY = { admin: "Ended by a reviewer", connection_lost: "Connection lost",
                   id_rejected: "Ended: ID rejected" };

/** How an ended session ended, in the same words as the PDF and the CSV. */
export function endedLabel(s) {
  return ENDED[s.status] || ENDED_BY[s.end_reason] || "Ended early";
}

/** Marks without trailing zeros: 2 -> "2", 2.5 -> "2.5", 0.25 -> "0.25". */
export function formatMarks(value) {
  const n = Number(value) || 0;
  return String(Math.round(n * 100) / 100);
}

/** "1 mark", "2.5 marks". */
export function marksLabel(value) {
  return `${formatMarks(value)} ${Number(value) === 1 ? "mark" : "marks"}`;
}

/** A time per question: "45 seconds", "2 minutes", "90 seconds". */
export function formatLimit(seconds) {
  const [n, unit] = seconds % 60 ? [seconds, "second"] : [seconds / 60, "minute"];
  return `${n} ${unit}${n === 1 ? "" : "s"}`;
}
