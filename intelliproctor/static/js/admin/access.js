// Check-in access: the Unflag / Allow retake / Block / Unblock dialog, the menu items that open
// it (the sessions list and the session page share both), and the words for where a candidate
// ID stands. The server decides what each one may do; this only asks, and says what will happen.
import { $, $$, h, setText } from "../lib/dom.js";
import { formatClock, formatDay } from "../lib/format.js";
import { initHold } from "../ui/hold.js";
import { adminFetch } from "./http.js";

// Session log entries about the candidate ID. They're shown together, across the attempts, as
// the access history, so the session's own log leaves them out (access.HISTORY on the server).
const HISTORY = new Set(["unflagged", "retake_allowed", "retake_withdrawn", "retake_started",
  "access_blocked", "access_unblocked", "checkin_refused", "name_differs"]);
export const isAccessEntry = (entry) => HISTORY.has(entry.kind);

const ENDED_EARLY = ["auto_ended", "terminated"];
export const endedEarly = (s) => ENDED_EARLY.includes(s.status);

/** Whether a reviewer can put this session back to live (the server checks again). */
export const resumable = (s) => endedEarly(s) && s.end_reason !== "id_rejected" && s.access.latest && !s.access.blocked;

export const atTime = (iso) => `${formatDay(iso).toLowerCase()} at ${formatClock(iso)}`;

/** Can't check in until a reviewer does something: the Blocked tab. */
export const needsReviewer = (s) => s.access.blocked || (s.access.latest && s.access.state === "review");

/** Short lines under "2 / 2" in the sessions list. */
export function accessNotes(a) {
  const notes = [];
  if (a.blocked) notes.push(a.all_exams ? "Blocked, all exams" : "Blocked");
  else if (a.state === "review") notes.push("Held for review");
  else if (a.state === "open" && a.counts) notes.push("Can check in again");
  if (a.latest && a.refused_at) notes.push(`Tried again ${atTime(a.refused_at)}`);
  return notes;
}

const FRESH = (name) => `This attempt ended early, so ${name} never finished. Unflagging it also lets them check in for a fresh attempt.`;

const KINDS = {
  unflag: (s) => ({
    title: `Unflag ${s.candidate_name}?`,
    text: "The new verdict replaces Flagged, and the outcome is worked out again from it.",
    effect: s.access.unflag_grants ? FRESH(s.candidate_name)
      : endedEarly(s) ? "It doesn’t add another attempt."
        : "This only changes the verdict and the outcome. To let them take the exam again, use Allow retake.",
    save: "Unflag",
  }),
  retake: (s) => ({
    title: `Allow ${s.candidate_name} a retake?`,
    text: `They can check in once more, as attempt ${s.access.attempt + 1}, with a new paper. This attempt stays as it is.`,
    save: "Allow retake",
  }),
  block: (s) => ({
    title: `Block ${s.candidate_id}?`,
    text: `This candidate ID can’t check in to ${s.exam_name} until someone unblocks it. They’re told to contact the exam admin, not why.`,
    effect: s.status === "live" ? "Their exam keeps running. To stop it as well, use End exam now." : null,
    hold: true,
  }),
  unblock: (s) => ({
    title: `Unblock ${s.candidate_id}?`,
    text: "The block is lifted. The other rules still apply, so if their last attempt is flagged or used up, they also need a retake.",
    save: "Unblock",
  }),
  "unblock-row": (row) => ({
    title: `Unblock ${row.candidate_id}?`,
    text: row.all_exams ? "They can check in to exams again, where the other rules allow it."
      : `They can check in to ${row.exam_name} again, where the other rules allow it.`,
    save: "Unblock",
  }),
};

/** open(kind, session or blocked row). onDone(reply, kind) runs once the server has done it. */
export function createAccessDialog({ onDone = () => {} } = {}) {
  const dialog = $("#access-dialog");
  const note = $("#access-note");
  const save = $("#access-save");
  const holdButton = $("#access-hold");
  let kind = null;
  let target = null;

  async function send() {
    const text = note.value.trim();
    if (!text) {
      note.setAttribute("aria-invalid", "true");
      setText($("#access-error"), "Add a short note, so other reviewers know why.");
      note.focus();
      hold.reset();
      return;
    }
    const json = { note: text };
    if (kind === "unflag") json.verdict = $("input[name=access-verdict]:checked").value;
    if (kind === "block") json.all_exams = $("#access-all").checked;
    const url = kind === "unblock-row" ? `/admin/api/access/blocked/${target.id}/unblock`
      : `/admin/api/sessions/${encodeURIComponent(target.id)}/access/${kind}`;
    save.disabled = true;
    try {
      const reply = await adminFetch(url, { method: "POST", json });
      dialog.close();
      onDone(reply, kind);
    } catch (err) {
      if (err.status !== 401) setText($("#access-error"), err.message);
      hold.reset();
    } finally {
      save.disabled = false;
    }
  }

  const hold = initHold(holdButton, { onConfirm: send });
  $("#access-cancel").addEventListener("click", () => dialog.close());
  note.addEventListener("input", () => {
    note.removeAttribute("aria-invalid");
    setText($("#access-error"), "");
  });
  $("#access-form").addEventListener("submit", (event) => {
    event.preventDefault();
    if (!KINDS[kind](target).hold) send(); // a block only goes through the held button
  });

  function open(nextKind, item) {
    kind = nextKind;
    target = item;
    const words = KINDS[kind](item);
    setText($("#access-title"), words.title);
    setText($("#access-text"), words.text);
    setText($("#access-effect"), words.effect || "");
    $("#access-effect").hidden = !words.effect;
    $("#access-verdicts").hidden = kind !== "unflag";
    $$("input[name=access-verdict]")[0].checked = true;
    $("#access-all-row").hidden = kind !== "block";
    $("#access-all").checked = false;
    save.hidden = Boolean(words.hold);
    holdButton.hidden = !words.hold;
    setText(save, words.save || "");
    hold.reset();
    note.value = "";
    note.removeAttribute("aria-invalid");
    setText($("#access-error"), "");
    dialog.showModal();
    note.focus();
  }
  return { open };
}

/** The ⋯ menu's access items for a session, or none. ``resume`` opens the resume dialog. */
export function accessItems(s, open, resume) {
  const a = s.access;
  const items = [];
  if (s.verdict === "FLAGGED") items.push({ label: "Unflag…", onSelect: () => open("unflag", s) });
  if (resumable(s)) items.push({ label: "Resume attempt…", onSelect: () => resume(s) });
  if (a.latest && ["review", "used"].includes(a.state)) {
    items.push({ label: "Allow retake…", onSelect: () => open("retake", s) });
  }
  items.push(a.blocked ? { label: "Unblock candidate ID…", onSelect: () => open("unblock", s) }
    : { label: "Block candidate ID…", danger: true, onSelect: () => open("block", s) });
  return items;
}

/** What the reviewer hears after a decision. */
export function doneText(reply, kind) {
  const name = reply.session?.candidate_name;
  return {
    unflag: `${name} was unflagged.${reply.granted ? " They can check in for a fresh attempt." : ""}`,
    retake: `${name} can check in once more.`,
    block: `${reply.session?.candidate_id} was blocked.`,
    unblock: `${reply.session?.candidate_id} was unblocked.`,
    "unblock-row": "The candidate ID was unblocked.",
  }[kind];
}

/** The blocked candidate IDs, shown with the Blocked tab: also those with no session here. */
export function createBlockedPanel(root, { open }) {
  const list = $("#blocked-list");
  function render(rows) {
    setText($("#blocked-count"), `${rows.length} ${rows.length === 1 ? "ID" : "IDs"}`);
    $("#blocked-none").hidden = rows.length > 0;
    list.replaceChildren(...rows.map((row) => h("li", { class: "blocked" },
      h("span", { class: "blocked__id mono" }, row.candidate_id),
      h("div", {},
        h("span", { class: "blocked__scope" }, row.all_exams ? "All exams" : row.exam_name || row.exam_code || "An exam"),
        h("span", { class: "sub" }, [row.by && `by ${row.by}`, row.at && atTime(row.at)].filter(Boolean).join(", "))),
      h("p", { class: "blocked__reason" }, row.reason || ""),
      h("button", { class: "button button--quiet button--small", type: "button",
                    onclick: () => open("unblock-row", row) }, "Unblock…"))));
  }
  return {
    render,
    async show(visible) {
      root.hidden = !visible;
      if (!visible) return;
      try {
        render((await adminFetch("/admin/api/access/blocked")).blocked);
      } catch (err) {
        if (err.status !== 401) console.warn("blocked IDs didn’t load", err);
      }
    },
  };
}
