// Locked exams: the live panel above the sessions list, and the lock's card and history on the
// session page. Unlocking and ending go through the shared decision dialog; the server checks
// that whoever asks is an admin, and records who it was.
import { $, h, setText } from "../lib/dom.js";
import { formatClock, formatDuration } from "../lib/format.js";
import { createDecisionDialog, minutesAgo } from "./emergency.js";
import { adminFetch } from "./http.js";

const AGO_MS = 15000;

const size = (v) => `${Math.round(v.width)} × ${Math.round(v.height)}`;

/** How the page's size changed, when it did: evidence of a side panel. */
export function viewportLine(lock) {
  const { viewport_before: before, viewport_after: after } = lock;
  if (!before?.width || !after?.width || size(before) === size(after)) return null;
  return `The page went from ${size(before)} to ${size(after)}.`;
}

/** "Unlocked by ada@example.com at 14:02, back in the exam at 14:05." */
export function decisionLine(lock) {
  if (!lock.decision) return "Waiting for a decision.";
  const by = lock.decided_by ? ` by ${lock.decided_by}` : "";
  const back = lock.resumed_at ? `, back in the exam at ${formatClock(lock.resumed_at)}` : "";
  return `${lock.decision === "unlocked" ? "Unlocked" : "Exam ended"}${by} at ${formatClock(lock.decided_at)}${back}.`;
}

function lockItem({ lock, session: s, earlier }, decide) {
  const href = `/admin/sessions/${encodeURIComponent(s.id)}`;
  return h("li", { class: "request request--lock" },
    lock.snapshot_url
      ? h("a", { class: "lock-photo", href: `${href}#evidence`, "aria-label": `Photo from when ${s.candidate_name}’s exam locked. Open the evidence.` },
          h("img", { src: lock.snapshot_url, alt: "", width: "160", height: "120" }))
      : h("span", { class: "lock-photo lock-photo--none muted" }, lock.meta?.snapshot_purged ? "Photo expired" : "No photo"),
    h("div", { class: "request__who" },
      h("a", { href }, s.candidate_name),
      h("span", { class: "sub mono" }, s.candidate_id),
      h("span", { class: "sub" }, s.exam_name),
      h("span", { class: "sub" }, `Integrity ${s.integrity_score}`)),
    h("div", { class: "lock-why" },
      h("p", { class: "lock-why__reason" }, lock.label),
      h("p", { class: "muted" }, `Locked at ${formatClock(lock.locked_at)}, `,
        h("span", { dataset: { ago: lock.locked_at } }, minutesAgo(lock.locked_at)), "."),
      lock.detail && h("p", { class: "muted" }, lock.detail),
      viewportLine(lock) && h("p", { class: "muted" }, viewportLine(lock)),
      earlier.length ? h("details", {},
        h("summary", {}, `Locked ${earlier.length === 1 ? "once" : `${earlier.length} times`} before`),
        h("ul", { class: "request__events" }, earlier.map((x) => h("li", {},
          h("span", {}, x.label), h("span", { class: "mono muted" }, formatClock(x.locked_at))))))
        : h("p", { class: "muted" }, "Not locked before.")),
    h("div", { class: "request__actions" },
      h("button", { class: "button button--small", type: "button", onclick: () => decide("unlock", s) }, "Unlock"),
      h("button", { class: "button button--quiet button--small", type: "button", onclick: () => decide("end", s) }, "End exam")));
}

/** The "Locked exams" panel: hidden when none is waiting. */
export function createLocksPanel(root, { onDecided = () => {} } = {}) {
  const dialog = createDecisionDialog({ onDone: (session) => { onDecided(session); refresh(); } });

  async function refresh() {
    try {
      const { locked } = await adminFetch("/admin/api/locks");
      root.hidden = locked.length === 0;
      setText($("#locks-count"), `${locked.length} waiting`);
      $("#locks-list").replaceChildren(...locked.map((item) => lockItem(item, dialog.open)));
    } catch (err) {
      if (err.status !== 401) console.warn("locked exams didn’t load", err);
    }
  }

  setInterval(() => {
    for (const el of root.querySelectorAll("[data-ago]")) setText(el, minutesAgo(el.dataset.ago));
  }, AGO_MS);
  return { refresh };
}

/** On the session page: the waiting lock, and every lock with how it was settled. */
export function renderLocks(d, { openPhoto }) {
  const s = d.session;
  const waiting = d.locks.find((x) => s.locked && x.id === s.locked.id);
  $("#pending-lock").hidden = !waiting;
  if (waiting) {
    setText($("#lock-when"), `Locked at ${formatClock(waiting.locked_at)}`);
    setText($("#lock-reason"), waiting.label);
    setText($("#lock-facts"), [waiting.detail, viewportLine(waiting), "Their questions are hidden and the clock has stopped."].filter(Boolean).join(" "));
  }
  $("#locks").hidden = d.locks.length === 0;
  const start = Date.parse(s.started_at || s.created_at);
  $("#locks-history").replaceChildren(...d.locks.map((x) => h("li", {},
    h("span", { class: "mono muted" }, formatDuration(Math.max(0, Date.parse(x.locked_at) - start))),
    h("div", {},
      h("span", { class: "audit__title" }, x.label),
      h("p", { class: "audit__text" }, [x.detail, viewportLine(x), decisionLine(x)].filter(Boolean).join(" "),
        x.snapshot_url ? " " : null,
        x.snapshot_url ? h("button", { class: "link", type: "button", onclick: () => openPhoto(x.event_id) }, "View photo") : null),
      x.note && h("blockquote", { class: "audit__note" }, x.note)))));
}
