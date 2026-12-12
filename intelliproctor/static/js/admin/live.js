// Live feed for reviewers: Socket.IO on the authenticated /admin namespace.
import { io } from "../../vendor/socket.io-client@4.8.4/socket.io.esm.min.js";
import { setText } from "../lib/dom.js";

const STATUS_TEXT = {
  connecting: "Connecting…",
  live: "Live updates on",
  reconnecting: "Reconnecting…",
  off: "Live updates off. Reload to retry.",
};

export function connectLive({ onUpdate = () => {}, onDeleted = () => {}, onReconnect = () => {} } = {}) {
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
  socket.on("session:update", (payload) => payload?.session && onUpdate(payload.session, payload.event));
  socket.on("session:deleted", (payload) => payload?.id && onDeleted(payload.id));
  return socket;
}
