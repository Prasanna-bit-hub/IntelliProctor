// Live feed for reviewers: Socket.IO on the authenticated /admin namespace.
import { io } from "../../vendor/socket.io-client@4.8.4/socket.io.esm.min.js";
import { $, h, setText } from "../lib/dom.js";

const STATUS_TEXT = {
  connecting: "Connecting…",
  live: "Live updates on",
  reconnecting: "Reconnecting…",
  off: "Live updates off. Reload to retry.",
};

/** The count on the Sessions link: emergency requests and locked exams waiting. */
export function showWaiting(counts) {
  const badge = $("#emergency-count");
  if (!badge) return;
  Object.assign(badge.dataset, counts);
  const emergency = Number(badge.dataset.emergency) || 0;
  const locked = Number(badge.dataset.locked) || 0;
  badge.hidden = !(emergency + locked);
  setText(badge, String(emergency + locked));
  const parts = [
    locked ? `${locked} locked ${locked === 1 ? "exam" : "exams"}` : null,
    emergency ? `${emergency} emergency ${emergency === 1 ? "request" : "requests"}` : null,
  ].filter(Boolean);
  setText($("#emergency-count-label"), parts.length ? ` (${parts.join(" and ")} waiting)` : "");
}

/** The count on the ID checks link. */
export function showIdCount(count) {
  const badge = $("#id-count");
  if (!badge) return;
  badge.hidden = !count;
  setText(badge, String(count));
  setText($("#id-count-label"), count
    ? ` (${count} ${count === 1 ? "ID needs" : "IDs need"} a decision)` : "");
}

const TOAST_MS = 15000;

/** A reviewer's toast: stays 15 s, or until dismissed. Never steals focus. */
export function adminToast(message, { href = null, linkText = "Review" } = {}) {
  const region = $("#admin-toasts");
  if (!region) return null;
  const toast = h("div", { class: "admin-toast" },
    h("p", {}, message),
    h("div", { class: "admin-toast__actions" },
      href && h("a", { class: "link", href }, linkText),
      h("button", { class: "link", type: "button", onclick: () => toast.remove() }, "Dismiss")));
  region.append(toast);
  setTimeout(() => toast.remove(), TOAST_MS);
  return toast;
}

// When a network goes away many exams lock at once: one toast that counts, not one for each.
let lockToast = null;
function onLockDefault(payload) {
  const more = Boolean(lockToast?.isConnected);
  lockToast?.remove();
  lockToast = more
    ? adminToast(`${payload.waiting} exams are locked and waiting for you.`, { href: "/admin/sessions", linkText: "Open sessions" })
    : adminToast(`${payload.candidate_name}’s exam is locked: ${payload.label}.`,
                 { href: `/admin/sessions/${encodeURIComponent(payload.session_id)}`, linkText: "Open session" });
}

function onEmergencyDefault(payload) {
  if (payload.kind !== "new") return;
  adminToast(`Emergency request from ${payload.candidate_name}: “${payload.request?.reason ?? ""}”`,
             { href: `/admin/sessions/${encodeURIComponent(payload.session_id)}`, linkText: "Open session" });
}

export function connectLive({ onUpdate = () => {}, onDeleted = () => {}, onReconnect = () => {},
                              onEmergency = () => {}, onLock = () => {}, onIdCheck = () => {} } = {}) {
  const indicator = document.getElementById("conn");
  const text = document.getElementById("conn-text");
  const show = (state) => {
    if (!indicator) return;
    indicator.dataset.state = state;
    setText(text, STATUS_TEXT[state]);
  };

  // WebSocket first: a long-polling session goes stale when the browser freezes a background tab.
  const socket = io("/admin", {
    withCredentials: true, transports: ["websocket", "polling"], tryAllTransports: true,
  });
  let connectedBefore = false;
  show("connecting");
  socket.on("connect", () => {
    show("live");
    if (connectedBefore) onReconnect(); // we may have missed updates while away
    connectedBefore = true;
  });
  socket.on("disconnect", (reason) => {
    show(reason === "io server disconnect" ? "off" : "reconnecting");
  });
  socket.on("connect_error", () => show(socket.active ? "reconnecting" : "off"));
  socket.on("session:update", (payload) => {
    if (!payload?.session) return;
    const { session, event } = payload;
    if (event?.type === "heartbeat_gap" && event.ongoing) {
      adminToast(`${session.candidate_name}’s exam page has gone quiet.`,
                 { href: `/admin/sessions/${encodeURIComponent(session.id)}`, linkText: "Open session" });
    }
    onUpdate(session, event);
  });
  socket.on("session:deleted", (payload) => payload?.id && onDeleted(payload.id));
  socket.on("emergency", (payload) => {
    if (!payload) return;
    showWaiting({ emergency: payload.pending });
    onEmergencyDefault(payload);
    onEmergency(payload);
  });
  socket.on("lock", (payload) => {
    if (!payload) return;
    showWaiting({ locked: payload.waiting });
    if (payload.kind === "locked") onLockDefault(payload);
    onLock(payload);
  });
  socket.on("idcheck", (payload) => {
    if (!payload) return;
    showIdCount(payload.pending);
    if (payload.kind === "waiting" && !location.pathname.startsWith("/admin/id-checks")) {
      adminToast(`${payload.candidate_name} is waiting for you to check their ID.`,
                 { href: "/admin/id-checks", linkText: "Check ID" });
    }
    onIdCheck(payload);
  });
  socket.on("access", (payload) => {
    if (payload?.kind !== "duplicate") return;
    adminToast(`Someone tried to check in as ${payload.candidate_name} (${payload.candidate_id}), who is in the exam now.`,
               { href: `/admin/sessions/${encodeURIComponent(payload.session_id)}#evidence`, linkText: "Open session" });
  });
  return socket;
}
