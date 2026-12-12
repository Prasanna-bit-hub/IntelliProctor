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

/** Seconds as words for explanations: 8000 -> "8 s", 95000 -> "1 min 35 s". */
export function formatSeconds(ms) {
  const s = Math.round(ms / 1000);
  if (s < 60) return `${s} s`;
  const m = Math.floor(s / 60);
  return s % 60 ? `${m} min ${s % 60} s` : `${m} min`;
}

export function formatClock(iso) {
  if (!iso) return "–";
  const d = new Date(iso);
  return `${pad(d.getHours())}:${pad(d.getMinutes())}`;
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
