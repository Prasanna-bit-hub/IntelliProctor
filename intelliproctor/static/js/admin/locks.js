// Locked exams: the live panel above the sessions list, and the lock's card and history on the
// session page. Unlocking and ending go through the shared decision dialog; the server checks
// that whoever asks is an admin, and records who it was. When many exams of one drive locked at
// once because the network went away, they can be unlocked together.
import { $, h, setText } from "../lib/dom.js";
import { formatClock, formatDuration, formatSeconds } from "../lib/format.js";
import { initHold } from "../ui/hold.js";
import { createDecisionDialog } from "./emergency.js";
import { adminFetch } from "./http.js";

const SETTLE_MS = 300; // a network outage locks many exams at once: ask the server once for all

const size = (v) => `${Math.round(v.width)} × ${Math.round(v.height)}`;

/** How the page's size changed, when it did: evidence of a side panel. */
export function viewportLine(lock) {
  const { viewport_before: before, viewport_after: after } = lock;
  if (!before?.width || !after?.width || size(before) === size(after)) return null;
  return `The page went from ${size(before)} to ${size(after)}.`;
}

/** "Unlocked by ada@example.com at 14:02, back in the exam at 14:05. Away for 3:10." */
export function decisionLine(lock) {
  const when = lock.decided_at ? ` at ${formatClock(lock.decided_at)}` : "";
  const back = lock.resumed_at ? `, back in the exam at ${formatClock(lock.resumed_at)}` : "";
  const away = lock.away_seconds === null ? "" : ` Away for ${formatSeconds(lock.away_seconds * 1000)}.`;
  return `${lock.settled}${when}${back}.${away}`;
}

/** "Possible network outage: 12 sessions locked within a minute." */
export function outageLine(group) {
  const span = group.within_window
    ? `within ${group.window_s === 60 ? "a minute" : `${group.window_s} seconds`}`
    : `between ${formatClock(group.first_at)} and ${formatClock(group.last_at)}`;
  const rest = group.locks.length < group.sessions ? ` ${group.locks.length} still wait.` : "";
  return `Possible network outage: ${group.sessions} sessions locked ${span}.${rest}`;
}

function lockItem({ lock, session: s, earlier, waited_s: waited }, decide) {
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
      h("p", {}, "Waiting ", h("span", { class: "mono lock-wait", dataset: { waited } }, formatDuration(waited * 1000)),
        h("span", { class: "muted" }, `, since ${formatClock(lock.locked_at)}`)),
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

  const outage = createOutageDialog({ onDone: () => load() });
  let loadedAt = 0; // the waits are the server's, counted on from here: this clock may be wrong
  let timer = 0;

  async function load() {
    try {
      const { locked, outages = [] } = await adminFetch("/admin/api/locks");
      loadedAt = performance.now();
      root.hidden = locked.length === 0;
      setText($("#locks-count"), `${locked.length} waiting, longest first`);
      const names = new Map(locked.map(({ lock, session }) => [lock.id, session.candidate_name]));
      $("#outages").replaceChildren(...outages.map((group) => h("div", { class: "outage", role: "status" },
        h("div", {},
          h("p", { class: "outage__title" }, outageLine(group)),
          h("p", {}, `${group.exam_name}. They lost contact or reloaded, so it’s probably the network and not the candidates. Exams locked for another reason aren’t included.`)),
        h("button", { class: "button", type: "button", onclick: () => outage.open(group, names) }, "Unlock all of these"))));
      $("#locks-list").replaceChildren(...locked.map((item) => lockItem(item, dialog.open)));
    } catch (err) {
      if (err.status !== 401) console.warn("locked exams didn’t load", err);
    }
  }

  function refresh() {
    clearTimeout(timer);
    timer = setTimeout(load, SETTLE_MS);
  }

  setInterval(() => {
    const since = performance.now() - loadedAt;
    for (const el of root.querySelectorAll("[data-waited]")) {
      setText(el, formatDuration(Number(el.dataset.waited) * 1000 + since));
    }
  }, 1000);
  return { refresh };
}

/** Unlocking everyone in a possible outage: who it is, a note, and a button to hold. */
function createOutageDialog({ onDone }) {
  const dialog = $("#outage-dialog");
  const note = $("#outage-note");
  const problem = $("#outage-error");
  let group = null;

  const hold = initHold($("#outage-hold"), {
    onConfirm: async () => {
      if (!note.value.trim()) {
        note.setAttribute("aria-invalid", "true");
        setText(problem, "Add a note first, such as what happened to the network.");
        note.focus();
        hold.reset();
        return;
      }
      try {
        const reply = await adminFetch("/admin/api/locks/unlock-outage",
                                       { method: "POST", json: { locks: group.locks, note: note.value.trim() } });
        dialog.close();
        setText($("#announce"), `Unlocked ${reply.unlocked} ${reply.unlocked === 1 ? "exam" : "exams"}.${reply.skipped ? ` ${reply.skipped} had changed meanwhile and still wait for you.` : ""}`);
        onDone();
      } catch (err) {
        if (err.status !== 401) setText(problem, err.message);
      } finally {
        hold.reset();
      }
    },
  });
  $("#outage-cancel").addEventListener("click", () => dialog.close());

  return {
    open(next, names) {
      group = next;
      const n = group.locks.length;
      setText($("#outage-title"), `Unlock ${n} ${n === 1 ? "exam" : "exams"}?`);
      $("#outage-names").replaceChildren(...group.locks.map((id) => h("li", {}, names.get(id) || "Candidate")));
      note.value = "";
      note.removeAttribute("aria-invalid");
      setText(problem, "");
      hold.reset();
      dialog.showModal();
      note.focus();
    },
  };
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
      h("span", { class: "audit__title" }, x.label), h("span", { class: "muted" }, ` ${x.mode_label} mode`),
      h("p", { class: "audit__text" }, [x.detail, viewportLine(x), decisionLine(x)].filter(Boolean).join(" "),
        x.snapshot_url ? " " : null,
        x.snapshot_url ? h("button", { class: "link", type: "button", onclick: () => openPhoto(x.event_id) }, "View photo") : null),
      x.note && h("blockquote", { class: "audit__note" }, x.note)))));
}
